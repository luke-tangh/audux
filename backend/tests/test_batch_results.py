"""Batch consent is bound to the results that populated the browser."""

import json

import pytest
from sqlalchemy import insert
from sqlmodel import Session, select

from app import scanner
from app.models import (
    AITask,
    AudioItem,
    AudioTag,
    BatchScope,
    Playlist,
    PlaylistItem,
    Setting,
    Tag,
    TaskBatch,
    Transcript,
)
from app.modules.jobs import batches
from app.schemas import SavedViewQuery
from app.services import library_service, playlist_service, tag_service
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture


class TestBatchResults(WorkflowFixture):
    @pytest.mark.parametrize("changed", [None, "metadata", "provider", "expired"])
    def test_preview_allows_other_writers_and_checks_changes(self, changed, monkeypatch):
        with Session(self.engine) as s:
            tid = library_service.create_scan_task(s, self.root_id).id
        original = batches.preview_file

        def interleave(roots, item):
            with Session(self.engine) as concurrent:
                concurrent.connection().exec_driver_sql("PRAGMA busy_timeout=20")
                assert not concurrent.exec(select(TaskBatch)).all()
                library_service.cancel_scan_task(concurrent, tid)
                if changed == "metadata":
                    concurrent.get(AudioItem, item.id).title_user = "edited"
                elif changed == "provider":
                    concurrent.get(Setting, "asr.external.model_name").value = "new"
                elif changed == "expired":
                    monkeypatch.setattr(batches, "PREVIEW_LIFETIME", -1)
                concurrent.commit()
            return original(roots, item)

        monkeypatch.setattr(batches, "preview_file", interleave)
        response = self.preview(self.page())
        assert response.status_code == (409 if changed else 200), response.text
        if changed:
            expected = {"metadata": "batch.results_changed", "provider": "batch.destination_changed", "expired": "batch.expired"}
            assert response.json()["detail"]["code"] == expected[changed]
        with Session(self.engine) as s:
            assert bool(s.exec(select(TaskBatch)).all()) == (changed is None)

    @pytest.mark.parametrize("change", ["none", "revision", "provider", "submit", "root"])
    def test_submit_checks_files_without_blocking_other_writers(self, change, monkeypatch):
        plan = self.preview(self.page()).json()
        with Session(self.engine) as s:
            tid = library_service.create_scan_task(s, self.root_id).id
        stamp = batches.file_stamp

        def check(path):
            monkeypatch.setattr(batches, "file_stamp", stamp)
            with Session(self.engine) as other:
                other.connection().exec_driver_sql("PRAGMA busy_timeout=20")
                library_service.cancel_scan_task(other, tid)
                if change == "root":
                    library_service.update_library_root(other, self.root_id, False)
                if change == "revision":
                    other.add(Transcript(audio_id=self.aid, media_version=other.get(AudioItem, self.aid).media_version,
                                         full_text=str(1)))
                    other.commit()
                if change == "provider":
                    other.get(Setting, "asr.external.model_name").value = "changed"
                    other.commit()
                if change == "submit":
                    assert batches.submit(other, plan["batch_id"])["created"] == 1
            return stamp(path)

        monkeypatch.setattr(batches, "file_stamp", check)
        if change == "root":
            result = self.client.post(f"/task-batches/{plan['batch_id']}/submit", headers=self.headers)
            assert result.status_code == 409
            with Session(self.engine) as s:
                assert not s.exec(select(AITask)).all()
            return
        result = self.submit(plan)
        expected = int(change in {"none", "submit"})
        assert result["created"] == expected
        with Session(self.engine) as s:
            assert len(s.exec(select(AITask.id)).all()) == expected

    def preview(self, page, kind="transcribe", **options):
        return self.client.post(
            "/task-batches/preview",
            headers=self.headers,
            json={"kind": kind, "result_revision": page["result_revision"], **options},
        )

    def page(self, path="/audio-items", **filters):
        response = self.client.get(path, params=filters, headers=self.headers)
        response.raise_for_status()
        return response.json()

    @pytest.mark.parametrize("kind", ["transcribe", "analyze"])
    def test_same_count_different_favorites_and_media(self, kind):
        other = self.add_audio(self.path.with_name("second.wav"), root_id=self.root_id)
        with Session(self.engine) as s:
            first, second = s.get(AudioItem, self.aid), s.get(AudioItem, other.id)
            first.is_favorite = True
            s.commit()
            filters = {"favorite": True}
            shown = self.page(**filters)
            first.is_favorite, second.is_favorite = False, True
            s.commit()
            updated = self.page(**filters)
            assert shown["total"] == updated["total"] == 1
            assert self.preview(shown, kind, filters=filters).status_code == 409
            assert self.preview(updated, kind, filters=filters).status_code == 200
            second.media_version = "replaced"
            s.commit()
            assert self.preview(updated, kind, filters=filters).status_code == 409
            assert not s.exec(select(AITask)).all()

    @pytest.mark.parametrize("smart", [True, False])
    def test_revision_covers_unloaded_pages_and_manual_duplicates(self, smart):
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    dict(
                        file_path=str(self.path.with_name(f"{n}.wav")),
                        file_name=f"{n}.wav",
                    )
                    for n in range(120)
                ],
            )
            playlist = Playlist(name="p")
            if smart:
                playlist.kind = "smart"
                playlist.query_json = SavedViewQuery().model_dump_json()
                playlist.query_schema_version = 1
            s.add(playlist)
            s.flush()
            ids = list(s.exec(select(AudioItem.id)))
            if not smart:
                s.add_all(
                    PlaylistItem(playlist_id=playlist.id, audio_id=aid, order_index=n)
                    for n, aid in enumerate([*ids, self.aid])
                )
            s.commit()
            pid = playlist.id
            path = f"/playlists/{pid}/items"
            shown = self.page(path, limit=1)
            assert shown["has_more"]
            assert (
                self.page(path, limit=1, offset=1)["result_revision"]
                == shown["result_revision"]
            )
            plan = self.preview(shown, "analyze", playlist_id=pid)
            assert plan.json()["count"] == len(ids)
            sample = plan.json()["sample"]
            assert len(sample) == len({item["audio_id"] for item in sample}) == 5
            assert all(item["title"] for item in sample)
            unseen = next(i for i in ids if i != shown["items"][0]["id"])
            s.get(AudioItem, unseen).media_version = "different"
            s.commit()
            assert self.preview(shown, "analyze", playlist_id=pid).status_code == 409

    def test_failed_batch_cannot_authorize_replacement_even_with_new_list(self):
        page = self.page()
        plan = self.preview(page).json()
        assert plan["sample"][0]["audio_id"] == self.aid
        tone(self.path, 9)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
        assert self.submit(plan)["errors"][0]["error"] == "audio.media_changed"
        for candidate in [page, self.page()]:
            retry = self.preview(candidate, retry_batch_id=plan["batch_id"])
            assert retry.status_code == 409
            assert retry.json()["detail"]["code"] == "batch.results_changed"
        with Session(self.engine) as s:
            assert not s.exec(select(AITask)).all()

    def test_preview_rejects_a_different_query_even_with_the_same_members(self):
        page = self.page()
        available = self.page(missing=False)
        assert available["total"] == page["total"] == 1
        assert self.preview(page, filters={"missing": False}).status_code == 409
        assert self.preview(available, filters={"missing": False}).status_code == 200

    def test_expired_batch_releases_its_scope(self):
        page = self.page()
        bid = self.preview(page).json()["batch_id"]
        with Session(self.engine) as s:
            assert s.get(BatchScope, bid) is not None
            s.get(TaskBatch, bid).created_at = 0
            s.commit()
        assert self.preview(page).status_code == 200
        with Session(self.engine) as s:
            assert s.get(TaskBatch, bid) is None
            assert s.get(BatchScope, bid) is None

    def test_retry_only_for_failed_unchanged_inputs(self, monkeypatch):
        other = self.add_audio(self.path.with_name("second.wav"), root_id=self.root_id)
        page = self.page()
        plan = self.preview(page).json()
        real = batches.file_stamp

        def temporary(path):
            if path == self.path:
                raise OSError()
            return real(path)

        with monkeypatch.context() as patch:
            patch.setattr(batches, "file_stamp", temporary)
            result = self.submit(plan)
        assert (
            self.preview(
                page, retry_batch_id=plan["batch_id"], filters={"missing": False}
            ).status_code
            == 409
        )
        assert result["created"] == 1
        assert result["errors"] == [
            {"audio_id": self.aid, "error": "audio.unavailable"}
        ]
        retry = self.preview(page, retry_batch_id=plan["batch_id"]).json()
        assert retry["count"] == self.submit(retry)["created"] == 1
        with Session(self.engine) as s:
            assert sorted(s.exec(select(AITask.audio_id))) == sorted(
                [self.aid, other.id]
            )

    def test_changed_analysis_input_invalidates_retry(self):
        page = self.page()
        plan = self.preview(page, "analyze").json()
        with Session(self.engine) as s:
            s.get(AudioItem, self.aid).title_user = "new"
            s.commit()
        assert self.submit(plan)["errors"][0]["error"] == "ai.source_changed"
        assert (
            self.preview(page, "analyze", retry_batch_id=plan["batch_id"]).status_code
            == 409
        )

    @pytest.mark.parametrize("excluded", [True, False])
    def test_invalid_smart_filter_blocks_download(self, excluded):
        with Session(self.engine) as s:
            tag = Tag(name="test")
            s.add(tag)
            s.flush()
            s.add(AudioTag(tag_id=tag.id, audio_id=self.aid))
            query = SavedViewQuery(
                **{("excluded_tag_ids" if excluded else "tag_ids"): [tag.id]}
            )
            p = Playlist(
                name="p",
                kind="smart",
                query_json=query.model_dump_json(),
                query_schema_version=1,
            )
            s.add(p)
            s.commit()
            pid = p.id
            from app.services import deletion_preview
            tag_service.delete_tag(s, tag.id, force=True, expected_revision=deletion_preview.tag(s, tag.id)["revision"])
            for fmt in ("json", "m3u"):
                with pytest.raises(ServiceError) as error:
                    playlist_service.export_playlist_response(s, pid, fmt)
                assert error.value.code == "scope.invalid_references"

    @pytest.mark.parametrize("size", [500, 501, 1001])
    def test_export_uses_one_snapshot(self, monkeypatch, size):
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    dict(
                        file_path=str(self.path.with_name(f"{n}.wav")),
                        file_name=f"{n}.wav",
                        updated_at="2000-01-01",
                    )
                    for n in range(size - 1)
                ],
            )
            p = Playlist(
                name="p",
                kind="smart",
                query_json=SavedViewQuery().model_dump_json(),
                query_schema_version=1,
            )
            s.add(p)
            s.commit()
            ids = list(s.exec(select(AudioItem.id).order_by(AudioItem.id)))
            original = playlist_service.audio_rows_with_tags_dicts
            pages = []

            def interleave(session, rows, **kwargs):
                if not pages:
                    with Session(self.engine) as other:
                        other.get(AudioItem, ids[-1]).updated_at = "2099-01-01"
                        other.commit()
                pages.append(len(rows))
                return original(session, rows, **kwargs)

            monkeypatch.setattr(
                playlist_service, "audio_rows_with_tags_dicts", interleave
            )
            data = json.loads(playlist_service.export_playlist_response(s, p.id).body)
            assert pages and max(pages) <= 500
            assert [row["audio"]["id"] for row in data["items"]] == ids
