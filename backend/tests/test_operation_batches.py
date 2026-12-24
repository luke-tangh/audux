"""Exercise the proposal boundary and bound repeated reads in batch operations."""

import json

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import agent_tasks, scanner
from app.models import AgentRun, AITask, AudioItem, AudioTag, Playlist, Tag
from app.schemas import SavedViewQuery
from app.services import agent_operation_service as operations, playlist_service, tag_service
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone


class TestOperationBatches(ConfirmedInputsFixture):
    def publish(self, run_id, name, arguments):
        with Session(self.engine) as session:
            cid = session.get(AgentRun, run_id).conversation_id
        calls = [{"function": {"name": name, "arguments": json.dumps(args)}} for args in arguments]
        agent_tasks._publish_response(run_id, {"tool_calls": calls}, [], frozenset([self.aid]), cid)

    @pytest.mark.parametrize("count", [19, 20, 21])
    def test_tool_limit_never_publishes_partial_plan(self, count):
        rid = self.agent_run()
        args = [{"audio_ids": [self.aid], "tag_names": [f"tag{i}"]} for i in range(count)]
        with Session(self.engine) as session:
            if count > 20:
                with pytest.raises(ServiceError) as error:
                    self.publish(rid, "propose_accept_tags", args)
                assert error.value.code == "agent.too_many_tool_calls"
                assert operations.get_plan_for_run(session, rid) is None
                assert session.get(AgentRun, rid).status != "done"
            else:
                self.publish(rid, "propose_accept_tags", args)
                plan = operations.get_plan_for_run(session, rid)
                assert len(plan["items"]) == count
                operations.approve_and_execute(session, plan["id"], plan["fingerprint"])
                assert len(session.exec(select(AudioTag)).all()) == count

    def test_overlapping_transcription_calls_create_one_task(self):
        rid = self.agent_run()
        self.publish(rid, "propose_queue_transcription", [{"audio_ids": [self.aid]}] * 2)
        with Session(self.engine) as session:
            plan = operations.get_plan_for_run(session, rid)
            assert len(plan["items"]) == 1
            result = operations.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert result["status"] == "done"
            assert session.exec(select(AITask)).one().audio_id == self.aid

    @pytest.fixture
    def reads(self):
        queries = []

        def count(conn, cursor, statement, *args):
            if statement.startswith("SELECT"):
                queries.append(statement)

        event.listen(self.engine, "before_cursor_execute", count)
        try:
            yield queries
        finally:
            event.remove(self.engine, "before_cursor_execute", count)

    def recordings(self):
        for n in range(1, 25):
            tone(self.path.with_name(f"file{n}.wav"), n)
        with Session(self.engine) as session:
            scanner.scan_library_root(session, self.root_id)
            return sorted(session.exec(select(AudioItem.id)))

    def test_bulk_transcription_bounds_reads_and_deduplicates_targets(self, reads):
        ids = self.recordings()
        rid = self.agent_run()
        proposals = [{"tool_name": "queue_transcription", "arguments": {"audio_ids": group}}
                     for group in (ids[:20], ids[10:])]
        with Session(self.engine) as session:
            reads.clear()
            plan = operations.create_plan_from_proposals(session, rid, proposals)
            assert len(reads) < 16
            assert [item["audio_id"] for item in plan["items"]] == ids
            reads.clear()
            operations.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert len(reads) < 18
            assert sorted(session.exec(select(AITask.audio_id))) == ids

    def test_merge_overlaps_and_cache_is_scoped_to_one_navigation_read(self, reads):
        ids = self.recordings()
        with Session(self.engine) as session:
            source, target = Tag(name="source"), Tag(name="target")
            session.add_all([source, target])
            session.flush()
            sid, tid = source.id, target.id
            session.add_all(AudioTag(audio_id=i, tag_id=sid) for i in ids)
            session.add_all(AudioTag(audio_id=i, tag_id=tid) for i in ids[10:])
            query = SavedViewQuery(tag_ids=[tid]).model_dump_json()
            session.add_all(Playlist(name=f"smart{n}", kind="smart", query_json=query,
                                     query_schema_version=1) for n in range(25))
            session.commit()
            reads.clear()
            rows = playlist_service.list_playlists(session)
            assert len(reads) <= 5
            assert len(rows) == 25 and {p["current_count"] for p in rows} == {15}
            reads.clear()
            assert tag_service.merge_tag(session, sid, tid, expected_source_name="source", expected_target_name="target")["created_links"] == 10
            assert len(reads) <= 8
            assert {p["current_count"] for p in playlist_service.list_playlists(session)} == {25}
            assert sorted(session.exec(select(AudioTag.audio_id))) == ids

    def test_changed_input_rolls_back_other_approved_uploads(self):
        tone(self.path.with_name("second.wav"), 2)
        with Session(self.engine) as session:
            scanner.scan_library_root(session, self.root_id)
            ids = sorted(session.exec(select(AudioItem.id)), reverse=True)
        rid = self.agent_run()
        with Session(self.engine) as session:
            plan = operations.create_plan_from_proposals(
                session, rid, [{"tool_name": "queue_transcription", "arguments": {"audio_ids": ids}}]
            )
            tone(self.path, 8)
            with pytest.raises(ServiceError) as error:
                operations.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert error.value.code == "audio.media_changed"
            assert session.exec(select(AITask)).all() == []
            assert set(session.exec(select(AudioItem.transcript_status))) == {"none"}
