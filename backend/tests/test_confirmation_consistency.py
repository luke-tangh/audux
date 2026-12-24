"""Confirmation boundaries, read snapshots and repeatable transcript validation."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app.models import (
    AudioItem,
    AudioTag,
    Playlist,
    PlaylistItem,
    Tag,
    Transcript,
    TranscriptIssue,
)
from app.schemas import AgentRunCreate, TranscriptIssueUpdate
from tests.api_test_support import confirmed_conversation
from app.services import (
    agent_service,
    audio_service,
    deletion_preview,
    export_service,
    playback_service,
    tag_service,
    transcript_service,
)
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import ConfirmedInputsFixture


class TestConfirmationConsistency(ConfirmedInputsFixture):
    def test_conversation_deletion_rechecks_messages_after_cancel(self):
        with Session(self.engine) as s:
            conversation = agent_service.create_conversation(s, confirmed_conversation(s))
        cid = conversation["id"]
        url = f"/agent/conversations/{cid}"
        old = self.deletion_params(url)
        with Session(self.engine) as s:
            run = agent_service.create_run(s, cid, AgentRunCreate(
                content=str(1), expected_scope_revision=conversation["scope_revision"]
            ))
            assert agent_service.cancel_run(s, run["id"])["status"] == "canceled"
        assert self.client.request("DELETE", url, headers=self.headers, json=old).status_code == 409
        assert len(self.client.get(url, headers=self.headers).json()["messages"]) == 1
        assert self.client.request("DELETE", url, headers=self.headers, json=self.deletion_params(url)).is_success

    def test_transcript_deletion_rechecks_chapters_on_same_revision(self):
        revision = self.revision()
        url = self.url + "/transcript"
        old = self.deletion_params(url)
        created = self.client.post(url + "/chapters", headers=self.headers, json={
            "expected_revision_id": revision["id"], "title": "section",
            "start_seconds": 0, "end_seconds": 0.5,
        })
        assert created.is_success
        assert self.client.request("DELETE", url, headers=self.headers, json=old).status_code == 409
        preview = self.client.get(url + "/deletion-preview", headers=self.headers).json()
        assert preview["chapter_count"] == preview["entry_count"] == 1
        assert preview["expected_revision_id"] == old["expected_revision_id"]


    @pytest.mark.parametrize("change", ["metadata", "revision", "heartbeat"])
    def test_removal_checks_dependent_content(self, change):
        params = self.deletion_params(self.url)
        with Session(self.engine) as s:
            if change == "metadata":
                audio_service.update_audio_item(s, self.aid, {"title_user": "edited"})
            elif change == "revision":
                self.revision()
            else:
                playback_service.update_playback_position(
                    s, self.aid, 0.2, params["media_version"]
                )
        response = self.client.request(
            "DELETE", self.url, headers=self.headers, json=params
        )
        assert self.path.exists()
        if change == "heartbeat":
            assert response.status_code == 200
            return
        assert response.status_code == 409
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid)
            assert (
                deletion_preview.audio(s, self.aid)["revision"]
                != params["expected_revision"]
            )
            if change == "revision":
                assert s.exec(select(Transcript.is_current)).one()

    @pytest.mark.parametrize("change", ["name", "member"])
    def test_playlist_removal_rechecks_occurrences_and_name(self, change):
        with Session(self.engine) as s:
            row = Playlist(name="old")
            s.add(row)
            s.flush()
            s.add(PlaylistItem(playlist_id=row.id, audio_id=self.aid, order_index=0))
            s.commit()
            path = f"/playlists/{row.id}"
            params = self.deletion_params(path)
            if change == "name":
                row.name = "updated"
            else:
                s.add(
                    PlaylistItem(playlist_id=row.id, audio_id=self.aid, order_index=1)
                )
            s.commit()
        assert (
            self.client.request(
                "DELETE", path, headers=self.headers, json=params
            ).status_code
            == 409
        )
        with Session(self.engine) as s:
            assert len(s.exec(select(PlaylistItem)).all()) == (
                2 if change == "member" else 1
            )

    @pytest.mark.parametrize("change", ["source", "target"])
    def test_merge_cannot_follow_a_renamed_tag(self, change):
        with Session(self.engine) as s:
            source, target = Tag(name="source"), Tag(name="target")
            s.add_all([source, target])
            s.flush()
            sid, tid = source.id, target.id
            s.add(AudioTag(audio_id=self.aid, tag_id=sid))
            s.commit()
            (target if change == "target" else source).name = "other"
            s.flush()
            s.add(Tag(name=change))
            s.commit()
        response = self.client.post(
            f"/tags/{sid}/merge",
            headers=self.headers,
            json={
                "target_tag_id": tid,
                "expected_source_name": "source",
                "expected_target_name": "target",
            },
        )
        assert response.status_code == 409
        with Session(self.engine) as s:
            assert s.get(Tag, sid)
            assert s.exec(select(AudioTag.tag_id)).all() == [sid]

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_metadata_and_tags_share_a_snapshot(self, fmt, monkeypatch):
        original = export_service.tags_by_audio_id

        def interleave(session, ids):
            with Session(self.engine) as other:
                item = audio_service.update_audio_item(
                    other, self.aid, {"title_user": "after-edit"}
                )
                tag_service.add_tags_to_audio(
                    other, self.aid, ["after-tag"], media_version=item.media_version
                )
            return original(session, ids)

        with Session(self.engine) as s:
            monkeypatch.setattr(export_service, "tags_by_audio_id", interleave)
            result = export_service.export_metadata_response(s, fmt).body
            assert b"after-edit" not in result and b"after-tag" not in result
            monkeypatch.setattr(export_service, "tags_by_audio_id", original)
        with Session(self.engine) as s:
            fresh = export_service.export_metadata_response(s, fmt).body
            assert b"after-edit" in fresh and b"after-tag" in fresh

    def test_revalidate_preserves_decisions_and_reconciles_duplicates(self):
        with Session(self.engine) as s:
            revision = transcript_service.create_transcript_revision(
                s,
                s.get(AudioItem, self.aid),
                language=None,
                full_text=str(1),
                model_name=None,
                source_type="asr",
                segments=[],
                quality_metrics={"average_confidence": 0.2},
            )
            s.commit()
            issue = s.exec(
                select(TranscriptIssue).where(
                    TranscriptIssue.code == "review.low_confidence"
                )
            ).one()
            iid = issue.id
            transcript_service.update_transcript_issue(
                s,
                self.aid,
                iid,
                TranscriptIssueUpdate(
                    expected_revision_id=revision.id,
                    expected_updated_at=issue.updated_at,
                    status="dismissed",
                    closed_reason="checked",
                ),
            )
            report = transcript_service.revalidate_transcript(s, self.aid)[
                "validation_report"
            ]
            assert not report["new_issue_ids"]
            assert s.get(TranscriptIssue, iid).status == "dismissed"
            revision.quality_metrics_json = json.dumps({"average_confidence": 0.1})
            s.commit()

        barrier = Barrier(2)

        def revalidate():
            with Session(self.engine) as worker:
                barrier.wait(timeout=5)
                return transcript_service.revalidate_transcript(worker, self.aid)[
                    "validation_report"
                ]

        with ThreadPoolExecutor(2) as pool:
            reports = list(pool.map(lambda _: revalidate(), range(2)))
        (new_id,) = [i for report in reports for i in report["new_issue_ids"]]
        assert any(new_id in report["still_open_issue_ids"] for report in reports)
        with Session(self.engine) as s:
            current = s.get(TranscriptIssue, new_id)
            duplicate = TranscriptIssue(**current.model_dump(exclude={"id"}))
            s.add(duplicate)
            s.commit()
            report = transcript_service.revalidate_transcript(s, self.aid)[
                "validation_report"
            ]
            assert report["closed_issue_ids"] == [duplicate.id]
            assert new_id in report["still_open_issue_ids"]
            with pytest.raises(ServiceError) as conflict:
                transcript_service.update_transcript_issue(
                    s,
                    self.aid,
                    duplicate.id,
                    TranscriptIssueUpdate(
                        expected_revision_id=current.transcript_id,
                        expected_updated_at=duplicate.updated_at,
                        status="open",
                    ),
                )
            assert conflict.value.status_code == 409
