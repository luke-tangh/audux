import asyncio
import json
import os
import uuid

import pytest
from app import agent_tasks as at
from app import db, scanner
from app import organization_tasks as ot
from app import provider_runtime as pr
from app.models import (
    AITask,
    AudioItem,
    OrganizationRunTarget,
    Tag,
    Transcript,
    TranscriptChapter,
)
from app.schemas import (
    AgentScope,
    OrganizationRunCreate,
    OrganizationRunOptions,
    TranscriptCreate,
)
from app.search import search_audio_ids
from app.services import agent_operation_service as ops
from app.services import agent_service as ag
from app.services import ai_service as ai
from app.services import archive_service as ar
from app.services import audio_service as au
from app.services import organization_run_service as org
from app.services import playback_service as play
from app.services import relink_service
from app.services import retrieval_service as ret
from app.services import transcript_service as tr
from app.services.errors import ServiceError
from sqlalchemy import event, insert
from sqlmodel import Session, SQLModel, create_engine, select
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone
from tests.test_settings_service import asr_values, llm_values
from tests.api_test_support import confirmed_conversation


class TestConfirmedWrites(ConfirmedInputsFixture):
    def timed(self, words):
        payload = dict(
            full_text=" ".join(words),
            source_type="manual",
            segments=[
                dict(
                    segment_index=i,
                    start_seconds=i / len(words),
                    end_seconds=(i + 1) / len(words),
                    text=w,
                )
                for i, w in enumerate(words)
            ],
        )
        with Session(self.engine) as s:
            return tr.save_transcript(s, self.aid, TranscriptCreate(**self.transcript_target(self.aid), **payload))[
                "transcript"
            ]["id"]

    def start(self, upload):
        payload = OrganizationRunCreate(
            options=OrganizationRunOptions(transcribe_missing=upload)
        )
        with Session(self.engine) as s:
            preview = org.preview_run(s, payload)
            payload.preview_fingerprint = preview["fingerprint"]
            rid = org.create_run(s, payload)["id"]
            assert ot.claim_next_pending_run(s).id == rid
        return rid, preview

    @pytest.mark.parametrize(
        "confirmation, status",
        [
            ({}, 422),
            ({"preview_fingerprint": ""}, 422),
            ({"preview_fingerprint": "0" * 64}, 409),
        ],
    )
    def test_organization_requires_current_preview(self, confirmation, status):
        response = self.client.post(
            "/organization-runs",
            headers=self.headers,
            json={"options": {"transcribe_missing": True}, **confirmation},
        )
        assert response.status_code == status

    @pytest.mark.parametrize("change", ["manual", "title", "failed"])
    def test_org_changed(self, change, monkeypatch):
        if change == "title":
            self.timed([str(111)])
        rid, _ = self.start(change != "title")
        marker = uuid.uuid4().hex
        if change == "manual":
            self.timed([marker])
        if change == "failed":
            ot._preflight_batch(rid, 0, 0, 0)
            ids = ot._prepare_transcriptions(rid, True)
            jobs = ot._attach_tasks(rid, tuple(ids))
            with Session(self.engine) as s:
                ai.cancel_ai_task(s, jobs[0], 0)
            self.timed([marker])
            ot._complete_transcriptions(rid, len(ids))
        if change == "title":
            with Session(self.engine) as s:
                au.update_audio_item(s, self.aid, {"title_user": marker})
        sent = []

        async def fake(**kwargs):
            sent.append(marker in kwargs["messages"][-1]["content"])
            return {"choices": [{"message": {"content": "{}"}}]}

        monkeypatch.setattr(pr, "call_openai_compatible_chat", fake)
        if change == "failed":
            asyncio.run(ot._run_validation_stage(rid))
            asyncio.run(
                ot._enrich(
                    rid, OrganizationRunOptions(transcribe_missing=True).model_dump()
                )
            )
        else:
            asyncio.run(ot.execute_run(rid))
        assert not sent

    def test_manual_revision_after_preflight_prevents_upload(self):
        run_id, _ = self.start(True)
        ot._preflight_batch(run_id, 0, 0, 0)
        targets = ot._prepare_transcriptions(run_id, True)
        assert targets == [self.aid]
        manual = self.timed([str(77)])
        assert ot._attach_tasks(run_id, tuple(targets)) == []
        ot._complete_transcriptions(run_id, 1)
        with Session(self.engine) as session:
            assert not session.exec(select(AITask)).all()
            assert session.get(Transcript, manual).is_current
            target = session.exec(select(OrganizationRunTarget)).one()
            assert target.status == "conflict" and target.source_transcript_id is None

    def test_import(self, monkeypatch):
        monkeypatch.setattr(ar, "ARCHIVES_DIR", self.root_path / "archives")
        monkeypatch.setattr(ar, "IMPORTS_DIR", self.root_path / "imports")
        with Session(self.engine) as s:
            record = ar.create_archive(s)
        data = (ar.ARCHIVES_DIR / record["file_name"]).read_bytes()
        e = create_engine("sqlite:///" + str(self.root_path / "other.sqlite"))

        @event.listens_for(e, "connect")
        def fk(c, r):
            c.execute("PRAGMA foreign_keys=ON")

        SQLModel.metadata.create_all(e)
        db.create_current_schema_objects(e)
        orig = ar._normalized_import_tables
        with Session(e) as s:
            plan = ar.import_dry_run(s, data)

            def interleave(tables, archive_id):
                if archive_id == plan["archive_id"]:
                    with Session(e) as other:
                        other.add(Tag(name="existing"))
                        other.commit()
                return orig(tables, archive_id)

            monkeypatch.setattr(ar, "_normalized_import_tables", interleave)
            with pytest.raises(ServiceError) as error:
                ar.execute_import(s, plan["archive_id"], plan["fingerprint"])
            assert error.value.code == "archive.import_conflict"
            assert s.exec(select(Tag)).one().name == "existing"
            assert not s.exec(select(AudioItem)).all()
        e.dispose()

    def test_new_transcript_race(self, monkeypatch):
        delegate = tr.lock_media

        def interleave(s, a, **kw):
            p = self.upload_params(audio_id=self.aid)
            res = self.client.post(
                self.url + "/transcribe", headers=self.headers, params=p
            )
            assert res.status_code == 200
            return delegate(s, a, **kw)

        monkeypatch.setattr(tr, "lock_media", interleave)
        with Session(self.engine) as s:
            with pytest.raises(ServiceError) as error:
                tr.save_transcript(s, self.aid, TranscriptCreate(**self.transcript_target(self.aid), full_text=str(7)))
            assert error.value.status_code == 409
            assert s.get(AudioItem, self.aid).transcript_status == "pending"
            assert s.exec(select(AITask)).one().status == "pending"
            assert not s.exec(select(Transcript)).all()

    def test_position(self):
        another = self.path.with_name("other.wav")
        tone(another, 5)
        with Session(self.engine) as s:
            pos = s.get(AudioItem, self.aid).media_version
            play.update_playback_position(s, self.aid, 0.3, pos)
            item = au.relocate_audio_item(s, self.aid, str(another), **self.location_params(self.aid))
            assert item.media_version != pos and item.last_position_seconds == 0
            with pytest.raises(ServiceError) as error:
                play.update_playback_position(s, self.aid, 0.7, pos)
            assert error.value.code == "audio.media_changed"
            assert item.last_position_seconds == 0
        for action in ["playback-events", "play-count"]:
            result = self.client.post(
                self.url + "/" + action,
                headers=self.headers,
                json={"media_version": pos},
            )
            assert result.status_code == 409

    def test_agent_stale(self, monkeypatch):
        from app.providers import LLMCapabilities

        with Session(self.engine) as s:
            au.update_audio_item(s, self.aid, {"title_user": str(1)})
        rid = self.agent_run()

        async def capabilities(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        async def complete(**kwargs):
            assert "[C1]" in kwargs["messages"][-1]["content"]
            f = {
                "name": "propose_update_metadata",
                "arguments": json.dumps({"audio_id": self.aid, "author_user": str(55)}),
            }
            return {"choices": [{"message": {"tool_calls": [{"function": f}]}}]}

        monkeypatch.setattr(pr, "probe_openai_compatible_capabilities", capabilities)
        monkeypatch.setattr(pr, "call_openai_compatible_chat", complete)
        asyncio.run(at.execute_agent_run(rid))
        with Session(self.engine) as s:
            plan = ops.get_plan_for_run(s, rid)
            au.update_audio_item(s, self.aid, {"title_user": str(2)})
            assert not search_audio_ids(s, str(1))
        with Session(self.engine) as s:
            with pytest.raises(ServiceError) as error:
                ops.approve_and_execute(s, plan["id"], plan["fingerprint"])
            assert error.value.code == "agent.operation_target_stale"
            assert s.get(AudioItem, self.aid).author_user != str(55)

    def test_chapter(self, monkeypatch):
        from app.schemas import TranscriptChapterCreate

        old = self.timed([str(1)])

        def concurrently(session):
            self.timed([str(2)])
            db.reserve_writer(session)

        monkeypatch.setattr(tr, "reserve_writer", concurrently)
        with Session(self.engine) as s:
            with pytest.raises(ServiceError) as error:
                tr.create_chapter(
                    s,
                    self.aid,
                    TranscriptChapterCreate(
                        expected_revision_id=old,
                        title="test",
                        start_seconds=0,
                        end_seconds=0.5,
                    ),
                )
            assert error.value.status_code == 409
            assert not s.exec(select(TranscriptChapter)).all()

    @pytest.mark.parametrize(
        "section, prefix, form",
        [("llm", "llm", llm_values), ("asr", "asr.external", asr_values)],
    )
    def test_stale_save_cannot_reinstate_consent(self, section, prefix, form):
        url = "https://example.test/v1"
        allow = prefix + ".allow_remote_endpoint"
        values = form(
            **{
                prefix + ".endpoint": url,
                prefix + ".model_name": "fixture",
                allow: "true",
            }
        )
        route = "/settings/" + section

        def revision():
            return self.client.get(route, headers=self.headers).json()["revision"]

        def save(version, settings, approval=None):
            return self.client.put(
                route,
                headers=self.headers,
                json={
                    "expected_revision": version,
                    "values": settings,
                    "credential": "keep",
                    "approved_endpoint": approval,
                },
            )

        approved = save(revision(), values, url)
        assert approved.status_code == 200
        current = save(
            approved.json()["revision"], {**values, prefix + ".timeout": "61"}
        )
        assert current.status_code == 200
        old = current.json()["revision"]
        revoked = {**values, allow: "false"}
        if section == "asr":
            revoked["asr.provider"] = "disabled"
        assert save(old, revoked).status_code == 200
        assert save(old, values, url).status_code == 409
        assert save(revision(), values).status_code == 400
        with Session(self.engine) as s:
            from app.settings_reader import ProviderSettings

            assert ProviderSettings.read(s, section).values[allow] == "false"

    @pytest.mark.parametrize(
        "section,prefix,form",
        [("llm", "llm", llm_values), ("asr", "asr.external", asr_values)],
    )
    def test_stale_clear_cannot_remove_a_new_credential(self, section, prefix, form):
        url = "/settings/" + section
        values = form(
            **{prefix + ".endpoint": self.endpoint, prefix + ".model_name": "fixture"}
        )

        def save(version, action):
            update = dict(values)
            if action == "replace":
                update[prefix + ".api_key"] = uuid.uuid4().hex
            return self.client.put(
                url,
                headers=self.headers,
                json={
                    "values": update,
                    "credential": action,
                    "expected_revision": version,
                },
            )

        initial = self.client.get(url, headers=self.headers).json()["revision"]
        old = save(initial, "replace").json()["revision"]
        cleared = save(old, "clear").json()["revision"]
        replacement = save(cleared, "replace")
        assert replacement.status_code == 200
        assert save(cleared, "clear").status_code == 409
        snapshot = self.client.get(url, headers=self.headers).json()
        assert snapshot == replacement.json()
        assert any(
            row["key"] == prefix + ".has_api_key" and row["value"] == "true"
            for row in snapshot["items"]
        )

    def test_org_retry(self):
        rid, _ = self.start(True)
        ot._finish(rid, "failed")
        os.utime(
            self.path,
            ns=(
                self.path.stat().st_atime_ns,
                self.path.stat().st_mtime_ns + 5000000000,
            ),
        )
        with Session(self.engine) as s:
            preview = org.preview_retry(s, rid)
            org.retry_run(s, rid, fingerprint=preview["fingerprint"])
            assert ot.claim_next_pending_run(s).id == rid
        ot._preflight_batch(rid, 0, 0, 0)
        ids = ot._prepare_transcriptions(rid, True)
        jobs = ot._attach_tasks(rid, tuple(ids))
        with Session(self.engine) as s:
            target = s.exec(select(OrganizationRunTarget)).one()
            assert target.status == "ready" and len(jobs) == 1

    def test_batch_checks_roots_once_and_isolates_a_missing_file(self):
        paths = [self.path.with_name(f"{i}.wav") for i in range(499)]
        for path in paths:
            tone(path, 0)
        with Session(self.engine) as session:
            session.execute(
                insert(AudioItem),
                [
                    dict(
                        file_path=str(path),
                        file_name=path.name,
                        library_root_id=self.root_id,
                    )
                    for path in paths
                ],
            )
            session.commit()
        plan = self.batch("transcribe")
        paths[0].rename(paths[0].with_suffix(".hold"))
        queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def count(c, cr, statement, *a):
            queries.append(statement)

        res = self.submit(plan)
        roots = sum("FROM library_roots" in x for x in queries)
        assert res["created"] == 499 and roots == 1
        assert (
            len(res["errors"]) == 1
            and res["errors"][0]["error"] == "audio.file_missing"
        )
        assert len(queries) < 550

    @pytest.mark.parametrize("move_first", [True, False])
    def test_scanner_follows_the_renamed_copy(self, move_first):
        with Session(self.engine) as s:
            candidate = self.path.with_name("other.wav")
            tone(candidate, 0)
            scanner.scan_library_root(s, self.root_id)
            assert len(s.exec(select(AudioItem)).all()) == 2
            self.revision()
            source, removed = (
                (self.path, candidate) if move_first else (candidate, self.path)
            )
            removed.rename(removed.with_suffix(".hold"))
            source.rename(source.with_name("moved.wav"))
            scanner.scan_library_root(s, self.root_id)
            records = s.exec(select(AudioItem).order_by(AudioItem.id)).all()
            assert records[1 if move_first else 0].is_missing
            assert records[0 if move_first else 1].file_name == "moved.wav"
            assert records[0].transcript_status == "done"

    def test_unidentified_copy_remains_available_for_manual_relink(self):
        other = self.path.with_name("other.wav")
        tone(other, 0)
        with Session(self.engine) as session:
            scanner.scan_library_root(session, self.root_id)
            for path in [self.path, other]:
                path.rename(path.with_suffix(".hold"))
            copy = self.path.parent / "copies" / self.path.name
            copy.parent.mkdir()
            tone(copy, 0)
            scanner.scan_library_root(session, self.root_id)
            records = session.exec(select(AudioItem)).all()
            assert len(records) == 2 and all(row.is_missing for row in records)
            preview = relink_service.preview_safe_relink(session, self.aid, str(copy))
            relink_service.commit_safe_relink(
                session, self.aid, str(copy), **preview["confirmation"]
            )
            assert session.get(AudioItem, self.aid).file_path == str(copy)

    def test_saved_view_freeze(self, monkeypatch):
        from app.models import SavedView
        from app.schemas import AgentRunCreate, SavedViewQuery

        with Session(self.engine) as s:
            query = SavedViewQuery(q=self.path.name)
            view = SavedView(name="view", query_json=query.model_dump_json())
            s.add(view)
            s.commit()
            scope = AgentScope(kind="saved_view", saved_view_id=view.id)
            conversation = ag.create_conversation(
                s, confirmed_conversation(s, scope)
            )
            original = ag.resolve_scope
            another = self.path.with_name("switch.wav")
            tone(another, 3)

            def interleave(session, scope):
                resolved = original(session, scope)
                assert self.aid in resolved.audio_ids
                # A second writer must not enter between scope resolution and version capture.
                from sqlalchemy.exc import OperationalError

                with Session(self.engine) as other:
                    other.connection().exec_driver_sql("PRAGMA busy_timeout=1")
                    with pytest.raises(OperationalError, match="locked"):
                        other.connection().exec_driver_sql("BEGIN IMMEDIATE")
                return resolved

            monkeypatch.setattr(ag, "resolve_scope", interleave)
            ag.create_run(s, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content="switch"))
            rid = at.claim_next_pending_agent_run(s).id
            au.relocate_audio_item(s, self.aid, str(another), **self.location_params(self.aid))
        context = at._load_agent_run_context(rid)
        assert not context["allowed_ids"]

    def test_delayed_patch(self):
        another = self.path.with_name("switch.wav")
        tone(another, 4)
        with Session(self.engine) as s:
            original = s.get(AudioItem, self.aid).media_version
            updated = au.relocate_audio_item(s, self.aid, str(another), **self.location_params(self.aid))
            assert original != updated.media_version
        res = self.client.request(
            "PATCH",
            self.url,
            headers=self.headers,
            json={
                "media_version": original,
                "changes": {"title_user": "draft"},
                "expected": {"title_user": ""},
            },
        )
        assert res.status_code == 409

    def test_timed_evidence_requires_all_query_terms_in_one_segment(self):
        self.timed([str(111), str(222)])
        with Session(self.engine) as session:
            query = "111 222"
            assert search_audio_ids(session, query) == [self.aid]
            scope = AgentScope(kind="audio", audio_id=self.aid)
            assert not ret.search_segments(session, query, scope)["items"]

    def test_plan_rejects_duplicate_metadata_writes(self):
        rid = self.agent_run()
        with Session(self.engine) as session:
            proposals = [
                {
                    "tool_name": "update_metadata",
                    "arguments": {"audio_id": self.aid, "title_user": str(i)},
                }
                for i in [1, 2]
            ]
            with pytest.raises(ServiceError) as error:
                ops.create_plan_from_proposals(session, rid, proposals)
            assert error.value.code == "agent.operation_invalid"
            assert ops.get_plan_for_run(session, rid) is None

    @pytest.mark.parametrize("source", ["description", "segment", "substring"])
    def test_evidence_keeps_the_match(self, source):
        with Session(self.engine) as s:
            marker = uuid.uuid4().hex
            text = "x " * 2550 + marker
            if source == "segment":
                self.timed([text])
            else:
                if source == "substring":
                    text = "x" * 5100 + marker + "x"
                au.update_audio_item(s, self.aid, {"description_user": text})
            res = ret.search_segments(
                s, marker, AgentScope(kind="audio", audio_id=self.aid)
            )["items"]
            prompt, sources = at._source_prompt(res, 12000)
            assert (
                len(sources) == 1
                and marker in prompt
                and marker in sources[0]["text"][:1000]
            )

    def test_relink_cost(self, monkeypatch):
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    dict(
                        file_path=str(self.path.parent / f"a{i}.wav"),
                        file_name=f"a{i}.wav",
                        library_root_id=self.root_id,
                    )
                    for i in range(300)
                ],
            )
            s.commit()
            self.path.rename(self.path.with_suffix(".hold"))
            for i in range(6):
                tone(self.path.with_name(f"temp{i}.wav"), 1)
            tests = []
            same = relink_service._path_key

            def counted(*args):
                tests.append(1)
                return same(*args)

            monkeypatch.setattr(relink_service, "_path_key", counted)
            rows = relink_service.find_relink_candidates(s, self.aid)
            assert len(rows["candidates"]) == 6 and 300 <= len(tests) <= 310

    @pytest.mark.parametrize(
        "params, status",
        [({}, 422), ({"fingerprint": ""}, 422), ({"fingerprint": "0" * 64}, 409)],
    )
    def test_retry_requires_current_preview(self, params, status):
        rid, _ = self.start(True)
        ot._finish(rid, "failed")
        response = self.client.post(
            "/organization-runs/" + str(rid) + "/retry",
            headers=self.headers,
            params=params,
        )
        assert response.status_code == status
