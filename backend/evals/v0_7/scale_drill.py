"""Exercise v0.7 retrieval, Agent cancellation and playback lookup with 10k items and broad search at 50k."""

import asyncio
import json
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path


def main() -> None:
    runtime = tempfile.TemporaryDirectory(prefix="audux-v07-scale-")
    runtime_path = Path(runtime.name)
    os.environ["AUDUX_DATA_DIR"] = str(runtime_path)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    tracemalloc.start()

    try:
        from sqlalchemy import case, event, insert, update
        from sqlmodel import Session

        from app import db, organization_tasks
        from app.schemas import OrganizationRunCreate
        from app.services import audio_service, organization_run_service
        from app.models import AudioItem, OrganizationRun, OrganizationRunTarget
        from app.modules.retrieval.indexes import stage_index_refresh
        from app.schemas import AgentConversationCreate, AgentRunCreate, AgentScope
        from app.services.agent_service import (
            cancel_run,
            create_conversation,
            preview_scope,
            create_run,
        )
        from app.services.retrieval_service import search_segments

        db.create_db_and_tables()
        item_count = 10_000
        with Session(db.engine) as session:
            rows = [
                AudioItem(
                    file_path=str(runtime_path / "library" / f"audio-{index}.mp3"),
                    file_name=f"audio-{index}.mp3",
                    title_original=f"Scale item needle{index}",
                    duration_seconds=60,
                )
                for index in range(item_count)
            ]
            session.add_all(rows)
            session.flush()
            stage_index_refresh(session, (int(row.id) for row in rows))
            session.commit()

            wall_started = time.perf_counter()
            cpu_started = time.process_time()
            result = search_segments(
                session,
                "needle9999",
                AgentScope(kind="library"),
                limit=20,
            )
            search_ms = (time.perf_counter() - wall_started) * 1000
            search_cpu_ms = (time.process_time() - cpu_started) * 1000
            assert result["items"] and result["items"][0]["audio_id"] == rows[-1].id

            last_id = rows[-1].id
            frequent_started = time.perf_counter()
            frequent = search_segments(
                session,
                "Scale",
                AgentScope(kind="audio", audio_id=last_id),
                limit=1,
            )
            frequent_ms = (time.perf_counter() - frequent_started) * 1000
            assert [row["audio_id"] for row in frequent["items"]] == [last_id]

            conversation = create_conversation(
                session,
                AgentConversationCreate(expected_scope_revision=preview_scope(session, AgentScope())["scope_revision"]),
            )
            run = create_run(
                session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content="needle9999")
            )
            cancel_started = time.perf_counter()
            canceled = cancel_run(session, run["id"])
            cancel_ms = (time.perf_counter() - cancel_started) * 1000
            assert canceled["status"] == "canceled"

            playback_started = time.perf_counter()
            playable = session.get(AudioItem, int(rows[item_count // 2].id))
            playback_lookup_ms = (time.perf_counter() - playback_started) * 1000
            assert playable is not None

        _, peak_bytes = tracemalloc.get_traced_memory()
        database_bytes = sum(
            path.stat().st_size
            for path in db.DB_PATH.parent.glob(f"{db.DB_PATH.name}*")
            if path.is_file()
        )
        metrics = {
            "item_count": item_count,
            "first_result_latency_ms": round(search_ms, 3),
            "frequent_scoped_query_ms": round(frequent_ms, 3),
            "search_cpu_ms": round(search_cpu_ms, 3),
            "agent_cancel_latency_ms": round(cancel_ms, 3),
            "playback_lookup_latency_ms": round(playback_lookup_ms, 3),
            "python_peak_allocated_bytes": peak_bytes,
            "database_bytes": database_bytes,
            "retrieval_mode": result["retrieval_mode"],
        }
        assert search_ms < 5_000
        assert frequent_ms < 5_000
        assert cancel_ms < 500
        assert playback_lookup_ms < 500
        assert database_bytes < 128 * 1024 * 1024
        tracemalloc.stop()
        with Session(db.engine) as session:
            payload = OrganizationRunCreate()
            payload.preview_fingerprint = organization_run_service.preview_run(session, payload)["fingerprint"]
            run = organization_run_service.create_run(session, payload, overview=True)
            assert run["target_count"] == item_count
            assert organization_tasks.claim_next_pending_run(session).id == run["id"]

        queries = 0

        def count_sql(*args):
            nonlocal queries
            queries += 1

        event.listen(db.engine, "before_cursor_execute", count_sql)
        started = time.perf_counter()
        try:
            asyncio.run(organization_tasks._run_preflight_stage(run["id"]))
        finally:
            event.remove(db.engine, "before_cursor_execute", count_sql)
        metrics["preflight_10k_ms"] = round((time.perf_counter() - started) * 1000, 3)
        metrics["preflight_sql_calls"] = queries
        assert queries < 500
        with Session(db.engine) as session:
            status = organization_run_service.get_run_status(session, run["id"])
            assert status["steps"][0]["processed_count"] == item_count
            metrics["organization_status_bytes"] = len(json.dumps(status).encode())
            assert metrics["organization_status_bytes"] < 8192
            for mode, failures in (("success", 0), ("mixed", item_count // 2), ("failed", item_count)):
                target = OrganizationRunTarget
                failed = target.audio_id <= failures
                session.execute(update(target).where(target.run_id == run["id"]).values(
                    status=case((failed, "failed"), else_="done"),
                    error_message=case((failed, "No transcript available"), else_=None),
                ))
                session.execute(update(OrganizationRun).where(OrganizationRun.id == run["id"]).values(
                    status="failed" if failures == item_count else "done", failed_count=failures,
                ))
                session.commit()
                overview = organization_run_service.get_run(session, run["id"], overview=True)
                assert len(overview["targets"]) == min(50, failures)
                assert sum(overview["failure_counts"].values()) == failures
                size = len(json.dumps(overview).encode())
                metrics[f"organization_{mode}_overview_bytes"] = size
                assert size < 32_768
            for start in range(item_count, 50_000, 1000):
                session.execute(insert(AudioItem), [
                    dict(file_path=str(runtime_path / "library" / f"audio-{i}.mp3"),
                         file_name=f"audio-{i}.mp3", title_original=f"Scale item needle{i}")
                    for i in range(start, start + 1000)
                ])
            stage_index_refresh(session, range(item_count + 1, 50_001))
            session.commit()
            started = time.perf_counter()
            page = audio_service.list_audio_items(session, q="Scale", limit=120)
            metrics["broad_search_50k_ms"] = round((time.perf_counter() - started) * 1000, 3)
            assert page["total"] == 50_000 and len(page["items"]) == 120
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    finally:
        tracemalloc.stop()
        db.engine.dispose()
        runtime.cleanup()


if __name__ == "__main__":
    main()
