"""A retry and every page must still refer to the inputs shown to the user."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import insert
from sqlmodel import Session, select

from app import scanner
from app.models import AudioItem, OrganizationRunTarget, Playlist, PlaylistItem
from app.schemas import AgentScope, OrganizationRunCreate, OrganizationRunOptions, SavedViewQuery
from app.services import organization_run_service as runs
from app.services.errors import ServiceError
from tests.api_test_support import confirmed_organization
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture


class TestResultBoundaries(WorkflowFixture):
    @pytest.mark.parametrize("moment", ["before", "after", "unscanned"])
    def test_retry_rejects_replaced_file(self, moment):
        rid = self.organize(True, claim=False)
        with Session(self.engine) as s:
            runs.cancel_run(s, rid, expected_attempt=1)
            old = s.exec(select(OrganizationRunTarget.media_version)).one()
            if moment == "after":
                preview = runs.preview_retry(s, rid)
            tone(self.path, 7)
            if moment != "unscanned":
                scanner.scan_library_root(s, self.root_id)
                assert s.get(AudioItem, self.aid).media_version != old
            with pytest.raises(ServiceError) as exc:
                if moment == "after":
                    runs.retry_run(s, rid, fingerprint=preview["fingerprint"])
                else:
                    runs.preview_retry(s, rid)
            assert exc.value.code == "organization.source_changed"
            s.rollback()
            assert s.exec(select(OrganizationRunTarget.media_version)).one() == old

    @pytest.mark.parametrize("kind", ["library", "smart", "manual"])
    def test_reorder_between_pages_invalidates_only_page_order(self, kind):
        with Session(self.engine) as s:
            s.execute(insert(AudioItem), [
                dict(file_path=str(self.path.with_name(f"{i}.wav")), file_name=f"{i}.wav",
                     updated_at="2000-01-01") for i in range(120)
            ])
            last = max(s.exec(select(AudioItem.id)))
            path = "/audio-items"
            if kind != "library":
                playlist = Playlist(name="ordered", kind=kind)
                if kind == "smart":
                    playlist.query_json = SavedViewQuery().model_dump_json()
                    playlist.query_schema_version = 1
                s.add(playlist)
                s.flush()
                path = f"/playlists/{playlist.id}/items"
                if kind == "manual":
                    s.add_all(PlaylistItem(playlist_id=playlist.id, audio_id=i, order_index=i)
                              for i in s.exec(select(AudioItem.id)))
            s.commit()

            def page(offset):
                response = self.client.get(path, params={"limit": 120, "offset": offset}, headers=self.headers)
                assert response.status_code == 200
                return response.json()

            first = page(0)
            assert first["page_revision"] == page(120)["page_revision"]
            if kind == "manual":
                s.exec(select(PlaylistItem).where(PlaylistItem.audio_id == last)).one().order_index = -1
            else:
                s.get(AudioItem, last).updated_at = "2099-01-01"
            s.commit()
            second = page(120)
            assert first["result_revision"] == second["result_revision"]
            assert first["page_revision"] != second["page_revision"]
            assert len({row["id"] for row in page(0)["items"] + second["items"]}) == 121

    @pytest.mark.parametrize("copy_first", [True, False])
    def test_move_beats_identical_new_copy_in_either_order(self, monkeypatch, copy_first):
        self.revision()
        copy = self.path.with_name("copy.wav")
        moved = self.path.with_name("moved.wav")
        shutil.copyfile(self.path, copy)
        self.path.rename(moved)
        names = [copy.name, moved.name]
        if not copy_first:
            names.reverse()
        with Session(self.engine) as s:
            with monkeypatch.context() as patch:
                patch.setattr(Path, "walk", lambda path, **kw: iter([(path, [], names)]))
                scanner.scan_library_root(s, self.root_id)
            scanner.scan_library_root(s, self.root_id)
            assert s.get(AudioItem, self.aid).file_name == moved.name
            assert s.get(AudioItem, self.aid).transcript_status == "done"
            assert len(s.exec(select(AudioItem)).all()) == 2

    def test_hard_links_remain_available_for_manual_selection(self):
        moved = self.path.rename(self.path.with_name("moved.wav"))
        self.path.with_name("link.wav").hardlink_to(moved)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            assert s.exec(select(AudioItem)).one().is_missing

    def test_candidate_budget_can_continue_past_rejected_files(self, monkeypatch):
        from app.services import relink_service

        later = self.path.parent / "later"
        later.mkdir()
        moved = self.path.rename(later / self.path.name)
        for n in range(51):
            tone(self.path.with_name(f"other{n}.wav"), n + 1)
        path = f"/library-health/audio/{self.aid}/relink-candidates"

        def page(offset):
            response = self.client.get(path, params={"offset": offset}, headers=self.headers)
            assert response.status_code == 200
            return response.json()

        assert page(0)["candidates"][0]["path"] == str(moved)
        monkeypatch.setattr(relink_service, "RELINK_CHECK_BUDGET", 50)
        first = page(0)
        assert first["next_offset"] == 50
        assert not any(c["eligible"] for c in first["candidates"])
        last = page(first["next_offset"])
        assert last["candidates"][0]["eligible"]
        assert last["next_offset"] is None

    def test_export_keeps_playback_fields_without_search_evidence(self):
        from app.services import playlist_service

        query = "uniquefixture"
        body = dict(**self.transcript_target(self.aid), source_type="manual", full_text=query)
        assert self.client.post(self.url + "/transcript", headers=self.headers, json=body).status_code == 200
        with Session(self.engine) as s:
            playlist = Playlist(name="smart", kind="smart", query_schema_version=1,
                                query_json=SavedViewQuery(q=query).model_dump_json())
            s.add(playlist)
            audio = s.get(AudioItem, self.aid)
            audio.title_user = "one\r\ntwo\rthree"
            s.commit()

            def export(fmt):
                return playlist_service.export_playlist_response(s, playlist.id, fmt).body.decode()

            row = json.loads(export("json"))["items"][0]["audio"]
            assert row["title_user"] == audio.title_user
            assert "search_hits" not in row and query not in json.dumps(row)
            assert "scan_stamp" not in row and "content_sha256" not in row
            assert export("m3u").splitlines()[2:] == [str(self.path)]
            audio.file_path += "\nextra"
            s.commit()
            with pytest.raises(ServiceError) as error:
                export("m3u")
            assert error.value.code == "playlist.invalid_m3u_path"

    def test_restore_does_not_cancel_replacement_media(self):
        from app.models import AITask
        from app.services import backup_service

        tid = self.enqueue()
        tone(self.path, 5)
        with Session(self.engine) as session:
            scanner.scan_library_root(session, self.root_id)
            backup_service._cancel_model_work(session, "2026-01-01")
            session.commit()
            assert session.get(AITask, tid).status == "canceled"
            assert session.get(AudioItem, self.aid).transcript_status == "none"

    def test_playlist_retry_uses_frozen_members_but_rejects_new_content(self):
        with Session(self.engine) as session:
            playlist = Playlist(name="manual")
            session.add(playlist)
            session.flush()
            entry = PlaylistItem(playlist_id=playlist.id, audio_id=self.aid, order_index=0)
            session.add(entry)
            session.commit()
            request = OrganizationRunCreate(
                scope=AgentScope(kind="playlist", playlist_id=playlist.id),
                options=OrganizationRunOptions(
                    transcribe_missing=True, generate_chapters=False, generate_tags=False,
                    generate_description=False, generate_corrections=False,
                ),
            )
            rid = runs.create_run(session, confirmed_organization(session, request))["id"]
            runs.cancel_run(session, rid, expected_attempt=1)
            session.delete(entry)
            session.commit()
            assert runs.preview_retry(session, rid)["asr_ids"] == [self.aid]
            tone(self.path, 9)
            scanner.scan_library_root(session, self.root_id)
            with pytest.raises(ServiceError) as error:
                runs.preview_retry(session, rid)
            assert error.value.code == "organization.source_changed"

    def test_restore_clears_analysis_indicator_for_changed_source(self):
        from app.models import AITask
        from app.modules.jobs import analysis
        from app.services import backup_service

        with Session(self.engine) as session:
            audio = session.get(AudioItem, self.aid)
            task = analysis.stage(session, audio, {
                "provider_revision": "local", "source": analysis.current_source(session, audio)
            })
            session.commit()
            task_id = task.id
            self.revision()
            backup_service._cancel_model_work(session, "2026-01-01")
            session.commit()
            assert session.get(AITask, task_id).status == "canceled"
            assert session.get(AudioItem, self.aid).ai_status == "none"

    def test_manual_entries_with_same_recording_do_not_share_a_page_position(self):
        with Session(self.engine) as session:
            playlist = Playlist(name="repeat")
            session.add(playlist)
            session.flush()
            entries = [PlaylistItem(playlist_id=playlist.id, audio_id=self.aid, order_index=n)
                       for n in range(2)]
            session.add_all(entries)
            session.commit()
            path = f"/playlists/{playlist.id}/items"
            before = self.client.get(path, headers=self.headers).json()
            entries[0].order_index = 2
            session.commit()
            after = self.client.get(path, headers=self.headers).json()
            assert before["result_revision"] == after["result_revision"]
            assert before["page_revision"] != after["page_revision"]
            assert [item["playlist_item_id"] for item in after["items"]] == [entries[1].id, entries[0].id]
