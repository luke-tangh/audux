"""Model inputs, evidence and approvals across overlapping library sessions."""

import asyncio
import json
import sqlite3

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import agent_tasks, provider_runtime, scanner, tasks
from app import organization_tasks as worker
from app.models import (
    AgentMessage,
    AgentConversation,
    SavedView,
    AgentRun,
    AITask,
    AudioItem,
    AudioTag,
    OrganizationRun,
    Playlist,
    PlaylistItem,
    Tag,
    TranscriptSegment,
)
from app.schemas import AgentScope, SavedViewQuery
from app.services import agent_operation_service as operations
from app.services import agent_service as agent, deletion_preview
from app.services import organization_run_service as runs
from app.services import retrieval_service, tag_service, saved_view_service
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture


class TestOperationBoundaries(WorkflowFixture):
    def replace_recording(self):
        tone(self.path, 9)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            s.get(AudioItem, self.aid).title_user = "Replacement"
            s.commit()

    @pytest.mark.parametrize("single", [True, False])
    def test_explicit_upload_review_binds_recording_and_title(self, single):
        scope = (
            {"kind": "audio", "audio_id": self.aid}
            if single
            else {"kind": "selection", "audio_ids": [self.aid]}
        )
        options = dict(
            transcribe_missing=True,
            generate_corrections=False,
            generate_tags=False,
            generate_description=False,
            generate_chapters=False,
        )
        route = "/organization-runs"
        payload = dict(scope=scope, options=options)

        def preview():
            return self.client.post(
                route + "/preview", headers=self.headers, json=payload
            ).json()

        first = preview()
        self.replace_recording()
        second = preview()
        assert (
            first["members"][0]["media_version"]
            != second["members"][0]["media_version"]
        )
        assert second["members"][0]["title"] == "Replacement"
        with Session(self.engine) as s:
            s.get(AudioItem, self.aid).title_user = "Updated"
            s.commit()
        for info in [first, second]:
            result = self.client.post(
                route,
                headers=self.headers,
                json={**payload, "preview_fingerprint": info["fingerprint"]},
            )
            assert result.status_code == 409
        with Session(self.engine) as s:
            assert not s.exec(select(OrganizationRun)).all()
            assert not s.exec(select(AITask)).all()
        payload["preview_fingerprint"] = preview()["fingerprint"]
        assert (
            self.client.post(route, headers=self.headers, json=payload).status_code
            == 200
        )
        assert (
            self.client.post(route, headers=self.headers, json=payload).status_code
            == 409
        )

    def test_manual_membership_rejects_replacement_but_allows_intentional_duplicates(
        self,
    ):
        old = self.media_params(self.aid)
        self.replace_recording()
        with Session(self.engine) as s:
            playlist = Playlist(name="queue")
            s.add(playlist)
            s.commit()
            route = f"/playlists/{playlist.id}/items"

        def add(version):
            return self.client.post(
                route, headers=self.headers, json={"audio_id": self.aid, **version}
            )

        assert add(old).status_code == 409
        assert [
            add(self.media_params(self.aid)).json()["order_index"] for _ in range(2)
        ] == [0, 1]

    def test_replayed_retry_cannot_call_analysis_twice(self, monkeypatch):
        self.segment()
        calls = []

        async def complete(**kwargs):
            calls.append(1)
            content = (
                "invalid" if len(calls) == 1 else json.dumps({"description": str(4)})
            )
            return {"choices": [{"message": {"content": content}}]}

        monkeypatch.setattr(provider_runtime, "call_openai_compatible_chat", complete)
        preview = self.client.post(
            self.url + "/analysis-preview",
            headers=self.headers,
            params=self.media_params(self.aid),
        ).json()
        tid = self.client.post(
            self.url + "/analyze",
            headers=self.headers,
            params={"fingerprint": preview["fingerprint"]},
        ).json()["id"]

        def post(action, attempt):
            return self.client.post(
                f"/ai-tasks/{tid}/{action}",
                headers=self.headers,
                params={"expected_attempt": attempt},
            )

        post("cancel", 0).raise_for_status()
        post("retry", 0).raise_for_status()
        asyncio.run(tasks._worker_iteration())
        with Session(self.engine) as s:
            assert s.get(AITask, tid).status == "failed"
        assert post("retry", 0).status_code == 409
        assert calls == [1]
        post("retry", 1).raise_for_status()
        post("cancel", 2).raise_for_status()
        assert post("retry", 1).status_code == 409
        post("retry", 2).raise_for_status()
        asyncio.run(tasks._worker_iteration())
        assert calls == [1, 1]

    def test_old_cancel_does_not_touch_restarted_upload(self):
        rid = self.organize(upload=True)
        self.attach(rid)
        self.cancel(rid)
        with Session(self.engine) as s:
            previous = runs.cancel_run(s, rid, expected_attempt=1)
            assert previous["status"] == "canceled"
            assert not any(step["status"] == "running" for step in previous["steps"])
        assert self.restart(rid)["attempt"] == 2
        activities = self.client.get("/activities", headers=self.headers).json()[
            "items"
        ]
        assert (
            next(row for row in activities if row["source"] == "organization")[
                "attempt"
            ]
            == 2
        )
        with Session(self.engine) as s:
            worker.claim_next_pending_run(s)
        tid = self.attach(rid)
        url = f"/organization-runs/{rid}/cancel"
        assert (
            self.client.post(
                url, headers=self.headers, params={"expected_attempt": 1}
            ).status_code
            == 409
        )
        with Session(self.engine) as s:
            assert s.get(AITask, tid).status == "pending"
            assert s.get(OrganizationRun, rid).status == "running"
        runs.recover_interrupted_runs(self.engine)
        with Session(self.engine) as s:
            step = next(
                x
                for x in runs.get_run_status(s, rid)["steps"]
                if x["stage"] == "transcribe"
            )
            assert step["status"] == "interrupted" and step["finished_at"]

    def tag_proposals(self):
        sid = self.segment()
        rid = self.organize()
        with Session(self.engine) as s:
            revision = s.get(TranscriptSegment, sid).transcript_id
            ids = [
                runs.add_proposal(
                    s,
                    run_id=rid,
                    audio_id=self.aid,
                    kind="tag",
                    source_transcript_id=revision,
                    source_segment_id=sid,
                    original_value=None,
                    proposed_value={"name": name},
                    evidence=[{"start_seconds": 0, "segment_id": sid}],
                ).id
                for name in ("first", "existing")
            ]
            s.commit()
        worker._finish_enrichment_stage(rid, 2, 0)
        return rid, ids

    def test_evidence_cannot_play_replacement(self):
        rid, _ = self.tag_proposals()
        with Session(self.engine) as s:
            version = runs.get_run(s, rid)["proposals"][0]["evidence_media_version"]
            assert version == self.media_params(self.aid)["media_version"]
        self.replace_recording()
        with Session(self.engine) as s:
            for proposal in runs.get_run(s, rid)["proposals"]:
                assert (
                    proposal["status"] == "stale"
                    and not proposal["evidence_media_version"]
                )

    @pytest.mark.parametrize("change", ["rename", "recreate", "new"])
    def test_accepted_tag_identity_is_atomic(self, change):
        rid, ids = self.tag_proposals()
        with Session(self.engine) as s:
            tag = Tag(name="existing")
            s.add(tag)
            s.commit()
            tag_id = tag.id
        self.decide(ids[0]).raise_for_status()
        assert self.decide(ids[1]).json()["proposed_value"]["tag_id"] == tag_id
        with Session(self.engine) as s:
            tag = s.get(Tag, tag_id)
            if change == "rename":
                tag.name = "changed"
            elif change == "recreate":
                s.delete(tag)
                s.flush()
                s.add(Tag(name="existing"))
            else:
                s.add(Tag(name="first"))
            s.commit()
        result = self.client.post(
            f"/organization-runs/{rid}/apply",
            headers=self.headers,
            json={**self.review_params(rid), "categories": ["tag"]},
        )
        assert (
            result.status_code == 409
            and result.json()["detail"]["code"] == "organization.tag_changed"
        )
        with Session(self.engine) as s:
            assert not s.exec(select(AudioTag)).all()
            assert runs.get_run(s, rid)["proposal_counts"] == {"accepted": 2}

    @staticmethod
    def proposal(aid):
        return {
            "tool_calls": [
                {
                    "function": {
                        "name": "propose_accept_tags",
                        "arguments": json.dumps(
                            {"audio_ids": [aid], "tag_names": ["fixture"]}
                        ),
                    }
                }
            ]
        }

    @pytest.mark.parametrize("when", ["during", "after", "approval"])
    def test_segment_prompt_binds_effective_title(self, when):
        self.segment()
        rid = self.agent_run()
        with Session(self.engine) as s:
            cid = s.get(AgentRun, rid).conversation_id
            rows = retrieval_service.search_segments(s, str(11), AgentScope())["items"]
            assert rows[0]["matched_fields"] == ["transcript"]
            prompt, sources = agent_tasks._source_prompt(rows, 10000)
            assert rows[0]["audio_title"] in prompt
            message = (
                self.proposal(self.aid) if when == "approval" else {"content": "[C1]"}
            )
            if when == "during":
                s.get(AudioItem, self.aid).title_user = "edited"
            agent_tasks._stage_response(
                s, rid, message, sources, frozenset([self.aid]), cid
            )
            s.commit()
            if when == "approval":
                plan = operations.get_plan_for_run(s, rid)
                s.get(AudioItem, self.aid).title_user = "edited"
                s.commit()
                with pytest.raises(ServiceError) as stale:
                    operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
                assert stale.value.code == "agent.operation_target_stale"
                assert not s.exec(select(AudioTag)).all()
                return
            answer = s.exec(
                select(AgentMessage).where(AgentMessage.role == "assistant")
            ).one()
            if when == "after":
                s.get(AudioItem, self.aid).title_user = rows[0]["audio_title"]
                s.commit()
                assert agent._messages(s, [answer])[0]["citations"]
                s.get(AudioItem, self.aid).title_user = "edited"
                s.commit()
            assert not agent._messages(s, [answer])[0]["citations"]

    def populate(self, count):
        with Session(self.engine) as s:
            s.add_all(
                AudioItem(
                    file_path=str(self.path.with_name(f"{i}.wav")), file_name=f"{i}.wav"
                )
                for i in range(count - 1)
            )
            s.commit()
            return list(s.exec(select(AudioItem.id).order_by(AudioItem.id)))

    def test_unlisted_target_rejected_even_inside_frozen_scope(self):
        ids = self.populate(101)
        rid = self.agent_run()
        sources = [{"audio_id": self.aid}]
        assert agent_tasks._proposal_targets(frozenset(ids[:100]), sources) == set(
            ids[:100]
        )
        with Session(self.engine) as s:
            cid = s.get(AgentRun, rid).conversation_id
            for target in [ids[-1], ids[-1] + 1]:
                with pytest.raises(ServiceError) as denied:
                    agent_tasks._stage_response(
                        s, rid, self.proposal(target), sources, frozenset(ids), cid
                    )
                assert denied.value.status_code == 403
                s.rollback()
            assert not operations.get_plan_for_run(s, rid)

    def test_playlist_plan_has_bounded_reads_and_respects_concurrent_append(self):
        ids = self.populate(100)
        rid = self.agent_run()
        reads = []

        def observe(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                reads.append(1)

        with Session(self.engine) as s:
            playlists = [Playlist(name=name) for name in ("one", "two")]
            s.add_all(playlists)
            s.flush()
            p, q = [item.id for item in playlists]
            s.add(PlaylistItem(playlist_id=p, audio_id=ids[0], order_index=3))
            s.commit()
            actions = [
                dict(
                    tool_name="add_to_playlist",
                    arguments=dict(playlist_id=pid, audio_ids=targets),
                )
                for pid, targets in [(p, ids), (p, ids[:2]), (q, ids[:2])]
            ]
            event.listen(self.engine, "before_cursor_execute", observe)
            try:
                plan = operations.create_plan_from_proposals(s, rid, actions)
                assert len(reads) < 16
                with Session(self.engine) as other:
                    other.add(
                        PlaylistItem(playlist_id=p, audio_id=ids[0], order_index=10)
                    )
                    other.commit()
                reads.clear()
                operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
                assert len(reads) < 18
            finally:
                event.remove(self.engine, "before_cursor_execute", observe)
            rows = s.exec(
                select(PlaylistItem).order_by(
                    PlaylistItem.playlist_id, PlaylistItem.order_index
                )
            ).all()
            assert [row.order_index for row in rows] == [3, 10, *range(11, 110), 0, 1]
            assert [row.audio_id for row in rows] == [ids[0], *ids, *ids[:2]]

    @pytest.mark.parametrize("when", ["decision", "apply", "hidden"])
    def test_organization_review_binds_effective_title(self, monkeypatch, when):
        sid = self.segment()
        with Session(self.engine) as s:
            s.get(AudioItem, self.aid).title_user = "a"
            s.commit()
        rid, rows = self.generate(
            monkeypatch, {"description": {"text": "a", "segment_ids": [sid]}}
        )
        pid = rows[0]["id"]
        assert not rows[0]["title_changed"]
        if when == "apply":
            self.decide(pid).raise_for_status()
        revision = self.review_params(rid)
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            if when == "hidden":
                item.title_original = "b"
            else:
                item.title_user = "b"
            s.commit()
            shown = runs.list_proposals(s, rid, 10, 0)["items"][0]
            assert shown["title_changed"] == (when != "hidden")

        if when == "decision":
            assert (
                self.decide(pid).json()["detail"]["code"]
                == "organization.title_changed"
            )
        else:
            if when == "hidden":
                self.decide(pid).raise_for_status()
                revision = self.review_params(rid)
            response = self.client.post(
                f"/organization-runs/{rid}/apply",
                headers=self.headers,
                json={**revision, "categories": ["description"]},
            )
            if when == "hidden":
                response.raise_for_status()
                return
            assert response.json()["detail"]["code"] == "organization.title_changed"
            self.decide(pid, "pending").raise_for_status()
        self.decide(pid, "rejected").raise_for_status()
        with Session(self.engine) as s:
            assert not s.get(AudioItem, self.aid).description_user

    @pytest.mark.parametrize("change", ["rename", "reuse", "create"])
    def test_agent_tag_intent_cannot_change_after_preview(self, change):
        rid = self.agent_run()
        with Session(self.engine) as s:
            if change != "create":
                s.add(Tag(id=1, name="first"))
            s.add(Tag(id=2, name="second"))
            s.commit()
            plan = operations.create_plan_from_proposals(
                s,
                rid,
                [
                    dict(
                        tool_name="accept_tags",
                        arguments=dict(
                            audio_ids=[self.aid], tag_names=["first", "new"]
                        ),
                    )
                ],
            )
            before = plan["items"][0]["before"]
            assert before["tag_id"] == (None if change == "create" else 1)
            with Session(self.engine) as other:
                if change != "create":
                    tag_service.update_tag(other, 1, "changed")
                if change != "rename":
                    tag_service.update_tag(other, 2, "first")
            with pytest.raises(ServiceError) as stale:
                operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
            assert stale.value.code == "agent.operation_target_stale"
            assert not s.exec(select(AudioTag)).all()
            assert not s.exec(select(Tag).where(Tag.name == "new")).all()

    def test_tag_plan_reads_and_creates_each_shared_tag_once(self):
        ids = self.populate(100)
        rid = self.agent_run()
        reads = []
        with Session(self.engine) as s:
            s.add(Tag(name="Original"))
            s.commit()

            @event.listens_for(self.engine, "before_cursor_execute")
            def count(conn, cursor, statement, *args):
                if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                    reads.append(1)

            plan = operations.create_plan_from_proposals(
                s,
                rid,
                [
                    dict(
                        tool_name="accept_tags",
                        arguments=dict(
                            audio_ids=ids, tag_names=["original", "New", "new"]
                        ),
                    ),
                    dict(
                        tool_name="accept_tags",
                        arguments=dict(audio_ids=ids, tag_names=["NEW"]),
                    ),
                ],
            )
            assert len(plan["items"]) == 200 and len(reads) < 16
            reads.clear()
            operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
            assert len(reads) < 18
            assert set(s.exec(select(Tag.name))) == {"Original", "New"}
            assert len(s.exec(select(AudioTag)).all()) == 200

    def test_view_name_normalization_is_shared(self):
        rid = self.agent_run()
        with Session(self.engine) as s:
            with pytest.raises(ServiceError) as manual:
                saved_view_service.create_saved_view(s, "  ", SavedViewQuery())
            with pytest.raises(ServiceError) as proposed:
                operations.create_plan_from_proposals(
                    s,
                    rid,
                    [
                        {
                            "tool_name": "create_saved_view",
                            "arguments": {"name": "  ", "query": {}},
                        }
                    ],
                )
            assert (
                proposed.value.code == manual.value.code == "saved_view.name_required"
            )
            assert not s.exec(select(SavedView)).all()

    def test_delete_history_uses_subqueries_below_parameter_limit(self):
        rid = self.agent_run()
        with Session(self.engine) as s:
            run = s.get(AgentRun, rid)
            cid = run.conversation_id
            with pytest.raises(ServiceError) as conflict:
                agent.delete_conversation(s, cid, deletion_preview.conversation(s, cid)["revision"])
            assert conflict.value.code == "agent.run_active"
            run.status = "done"
            other = AgentConversation(scope_json=run.scope_json)
            s.add(other)
            s.flush()
            s.add_all(
                AgentMessage(conversation_id=cid, role="user", content=str(n))
                for n in range(65)
            )
            s.add(AgentMessage(conversation_id=other.id, role="user", content=str(0)))
            oid = other.id
            s.commit()
            connection = s.connection().connection.driver_connection
            limit = sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER
            previous = connection.setlimit(limit, 32)
            try:
                assert agent.delete_conversation(s, cid, deletion_preview.conversation(s, cid)["revision"])["ok"]
            finally:
                connection.setlimit(limit, previous)
            assert list(s.exec(select(AgentMessage.conversation_id))) == [oid]
            assert not s.get(AgentRun, rid)
