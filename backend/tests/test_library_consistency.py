"""Regression cases for concurrent library changes and interrupted workflows."""

import shutil
from pathlib import Path

import pytest
from sqlalchemy import insert
from sqlmodel import Session, select

from app import scanner
from app.models import (
    AudioItem,
    AudioTag,
    LibraryHealthTask,
    OrganizationAuditEvent,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    ScanTask,
    Tag,
    Transcript,
    audio_title,
)
from app.schemas import OrganizationRunCreate, OrganizationRunOptions
from app.services import (
    audio_media_service,
    audio_service,
    health_service,
    health_task_service,
    library_service,
    organization_run_service as runs,
    relink_service as relink,
)
from app.services.errors import ServiceError
from tests.api_test_support import confirmed_organization
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone


class TestLibraryConsistency(ConfirmedInputsFixture):
    @pytest.mark.parametrize("custom, original", [("custom", "embedded"), ("", "embedded"), (None, None)])
    def test_title_fallback_matches_projection(self, custom, original):
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            item.title_user = custom
            item.title_original = original
            projected = s.exec(select(AudioItem.title_user, AudioItem.title_original, AudioItem.file_name)).one()
            assert audio_title(item) == audio_title(projected) == (custom or original or self.path.name)

    @pytest.mark.parametrize("operation", ["retry", "audit"])
    def test_history_confirmation_is_bound_to_attempt_and_events(self, operation):
        self.revision()
        with Session(self.engine) as s:
            create = OrganizationRunCreate(options=OrganizationRunOptions(generate_tags=False))
            rid = runs.create_run(s, confirmed_organization(s, create))["id"]
            runs.cancel_run(s, rid, expected_attempt=1)
        path = f"/organization-runs/{rid}"
        old = self.deletion_params(path)
        with Session(self.engine) as s:
            if operation == "retry":
                runs.retry_run(s, rid, fingerprint=runs.preview_retry(s, rid)["fingerprint"])
                runs.cancel_run(s, rid, expected_attempt=2)
            else:
                s.add(OrganizationAuditEvent(run_id=rid, event_type="review", detail_json="{}"))
                s.commit()
            models = [OrganizationAuditEvent, OrganizationRunStep, OrganizationRunTarget]

            def graph():
                return [s.exec(select(m.id).where(m.run_id == rid).order_by(m.id)).all() for m in models]

            before = graph()
            assert all(before)
            assert self.client.request("DELETE", path + "?confirm=true", headers=self.headers, json=old).status_code == 409
            assert graph() == before and s.get(OrganizationRun, rid)
        response = self.client.request("DELETE", path + "?confirm=true", headers=self.headers,
                                       json=self.deletion_params(path))
        assert response.status_code == 200

    @pytest.mark.parametrize("change", ["rename", "add", "remove", "swap"])
    def test_stale_tag_confirmation_preserves_current_links(self, change):
        other = self.add_audio(self.path.with_name("other.wav"), root_id=self.root_id)
        with Session(self.engine) as s:
            tag = Tag(name="initial")
            s.add(tag)
            s.flush()
            tid = tag.id
            if change != "rename":
                s.add(AudioTag(audio_id=self.aid, tag_id=tid))
            s.commit()
        path = f"/tags/{tid}"
        old = self.deletion_params(path)
        with Session(self.engine) as s:
            if change == "rename":
                s.get(Tag, tid).name = "later"
            if change in ("remove", "swap"):
                s.delete(s.get(AudioTag, (self.aid, tid)))
            if change in ("add", "swap"):
                s.add(AudioTag(audio_id=other.id, tag_id=tid))
            s.commit()
            current = s.exec(select(AudioTag.audio_id).order_by(AudioTag.audio_id)).all()
        response = self.client.request("DELETE", path, headers=self.headers, json=old,
                                       params={"force": change != "rename"})
        assert response.status_code == 409
        with Session(self.engine) as s:
            assert s.get(Tag, tid).name == ("later" if change == "rename" else "initial")
            assert s.exec(select(AudioTag.audio_id).order_by(AudioTag.audio_id)).all() == current

    @pytest.mark.parametrize("mode", ["queue", "relink"])
    def test_no_writer_during_queue_or_relink_probes(self, mode, monkeypatch):
        candidate = self.path.rename(self.path.with_name("moved.wav"))
        with Session(self.engine) as s:
            extra = []
            for n in range(499):
                path = candidate.with_name(f"{n}.wav")
                path.touch()
                extra.append(dict(file_path=str(path), file_name=path.name, library_root_id=self.root_id))
            s.execute(insert(AudioItem), extra)
            s.add(ScanTask(root_id=self.root_id, status="running"))
            s.commit()
            ids = list(s.exec(select(AudioItem.id).order_by(AudioItem.id)))
            tid = s.exec(select(ScanTask.id)).one()
            confirmed = relink.preview_safe_relink(s, self.aid, str(candidate))["confirmation"]
            mod, name = (audio_service, "probe_media") if mode == "queue" else (relink, "_path_key")
            real = getattr(mod, name)
            calls = 0

            def observe(*args):
                nonlocal calls
                calls += 1
                assert not s.connection().connection.driver_connection.in_transaction
                if calls == 2:
                    with Session(self.engine) as other:
                        other.connection().exec_driver_sql("PRAGMA busy_timeout=25")
                        assert library_service.cancel_scan_task(other, tid).status == "cancel_requested"
                return real(*args)

            monkeypatch.setattr(mod, name, observe)
            if mode == "queue":
                assert len(audio_service.resolve_playback_queue(s, ids)["items"]) == 499
            else:
                result = relink.commit_safe_relink(s, self.aid, str(candidate), **confirmed)
                assert result["preserved"]
            assert calls >= 499

    @pytest.mark.parametrize("change", ["restore", "replace", "candidate", "occupied", "new_root"])
    def test_relink_rechecks_files_and_ownership_after_hash(self, change, monkeypatch):
        self.revision()
        directory = self.path.parent / "sub"
        directory.mkdir()
        candidate = self.path.rename(directory / self.path.name)
        digest = relink.verified_digest

        def interleave(path):
            value = digest(path)
            if change == "restore":
                shutil.copyfile(path, self.path)
            elif change == "replace":
                tone(self.path, 2)
            elif change == "candidate":
                tone(candidate, 4)
            elif change == "new_root":
                self.add_library_root(directory)
            else:
                self.add_audio(candidate, root_id=self.root_id)
            return value

        with Session(self.engine) as s:
            preview = relink.preview_safe_relink(s, self.aid, str(candidate))
            monkeypatch.setattr(relink, "verified_digest", interleave)
            with pytest.raises(ServiceError) as err:
                relink.commit_safe_relink(s, self.aid, str(candidate), **preview["confirmation"])
            assert err.value.status_code == 409
        with Session(self.engine) as s:
            assert Path(s.get(AudioItem, self.aid).file_path) == self.path
            assert s.exec(select(Transcript.is_current)).one()

    @pytest.mark.parametrize("change", ["owner", "identical_copy"])
    def test_relink_preview_binds_candidate_identity_and_owner(self, change):
        folder = self.path.parent / "child"
        folder.mkdir()
        moved = self.path.rename(folder / self.path.name)
        with Session(self.engine) as s:
            preview = relink.preview_safe_relink(s, self.aid, str(moved))
        if change == "owner":
            self.add_library_root(folder)
        else:
            replacement = moved.with_suffix(".tmp")
            shutil.copy2(moved, replacement)
            replacement.replace(moved)
        with Session(self.engine) as s, pytest.raises(ServiceError) as conflict:
            relink.commit_safe_relink(s, self.aid, str(moved), **preview["confirmation"])
        assert conflict.value.code == "health.preview_stale"

    @pytest.mark.parametrize("enabled", [True, False])
    def test_nested_candidate_matches_commit_owner(self, enabled):
        child = self.add_library_root(self.path.parent / "sub", enabled=enabled)
        candidate = self.path.rename(Path(child.path) / self.path.name)
        with Session(self.engine) as s:
            found = relink.find_relink_candidates(s, self.aid, limit=1)
            assert found["next_offset"] is None
            assert [c["library_root_id"] for c in found["candidates"]] == [child.id]
            preview = relink.preview_safe_relink(s, self.aid, str(candidate))
            assert preview["candidate"]["library_root_id"] == child.id
            result = relink.commit_safe_relink(s, self.aid, str(candidate), **preview["confirmation"])
            assert result["audio"]["library_root_id"] == child.id
            assert bool(audio_service.resolve_playback_queue(s, [self.aid])["items"]) == enabled

    @pytest.mark.parametrize("claim", [None, "running", "canceled"])
    def test_health_dispatch_failure_only_releases_unclaimed_task(self, monkeypatch, claim):
        class BrokenThread:
            def __init__(self, *, args, **kwargs):
                self.tid = args[1]

            def start(self):
                if claim:
                    with Session(self_engine) as s:
                        s.get(LibraryHealthTask, self.tid).status = claim
                        s.commit()
                raise RuntimeError("synthetic failure")

        self_engine = self.engine
        monkeypatch.setattr(health_service, "Thread", BrokenThread)
        url = "/library-health/checks"
        assert self.client.post(url, headers=self.headers).status_code == 503
        with Session(self.engine) as s:
            row = s.exec(select(LibraryHealthTask)).one()
            assert row.status == (claim or "failed")
            if claim is None:
                assert self.client.post(f"/library-health/tasks/{row.id}/retry", headers=self.headers).status_code == 503
                assert s.exec(select(LibraryHealthTask.status)).all() == ["failed", "failed"]
                assert health_task_service.create_health_task(s).status == "pending"

    def test_missing_snapshot_reused_across_requests_until_refresh(self, monkeypatch):
        with Session(self.engine) as s:
            s.execute(insert(AudioItem), [
                dict(file_name=f"{i}.wav", file_path=str(self.path.with_name(f"{i}.wav")),
                     library_root_id=self.root_id, is_missing=True) for i in range(4000)
            ])
            s.commit()
        real = health_service.probe_media
        calls = 0

        def observe(*args):
            nonlocal calls
            calls += 1
            return real(*args)

        monkeypatch.setattr(health_service, "probe_media", observe)
        params = {}
        ids = set()
        for _ in range(20):
            page = self.client.get("/library-health", headers=self.headers, params=params).json()
            assert page["totals"]["missing"] == 4000
            ids.update(row["id"] for row in page["missing_audio"])
            params = dict(after_id=page["next_missing_id"], missing_snapshot=page["missing_snapshot"])
        assert params["after_id"] is None and len(ids) == calls == 4000
        self.path.with_name("0.wav").touch()
        assert self.client.get("/library-health", headers=self.headers).json()["totals"]["missing"] == 3999

    def test_replaced_file_requires_rescan_before_becoming_available(self):
        revision = self.revision()
        self.path.unlink()
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            row = s.get(AudioItem, self.aid)
            version, stamp = row.media_version, row.scan_stamp
            tone(self.path, 21)
            summary = health_service.get_library_health_summary(s)
            assert summary["totals"]["available"] == 0 and summary["missing_audio"][0]["needs_rescan"]
            resolved = audio_service.resolve_playback_queue(s, [self.aid])
            assert resolved["skipped"] == [{"audio_id": self.aid, "reason": "media_changed"}]
            assert row.is_missing and row.scan_stamp == stamp
            with pytest.raises(ServiceError) as error:
                audio_media_service.get_audio_file_response(s, self.aid, version)
            assert error.value.code == "audio.media_changed"
            scanner.scan_library_root(s, self.root_id)
            assert row.media_version != version and not s.get(Transcript, revision["id"]).is_current
            assert audio_service.resolve_playback_queue(s, [self.aid])["items"]
