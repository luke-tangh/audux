"""Run the privacy-free v0.7 Segment retrieval and scope baseline."""

import asyncio
import json
import os
import sys
import tempfile
import time
import wave
from pathlib import Path
from unittest.mock import patch


def unsupported_answer_rate(session, cases, sample_ids) -> float:
    """Challenge the real Agent evidence guard with a deterministic fake model."""
    from app import agent_tasks, provider_runtime
    from app.models import Setting
    from app.providers import LLMCapabilities
    from app.schemas import AgentConversationCreate, AgentRunCreate, AgentScope
    from app.services.agent_service import create_conversation, create_run, get_run, preview_scope

    session.add_all(
        [
            Setting(key="llm.endpoint", value="http://127.0.0.1:1/v1"),
            Setting(key="llm.model_name", value="offline-eval"),
        ]
    )
    session.commit()
    unsupported = 0
    invented = "This unsupported claim should never be shown."
    with (
        patch.object(
            provider_runtime,
            "probe_openai_compatible_capabilities",
            return_value=LLMCapabilities(tool_calling=True),
        ),
        patch.object(
            provider_runtime,
            "call_openai_compatible_chat",
            return_value={"choices": [{"message": {"content": invented + " [C1]"}}]},
        ),
    ):
        for case in cases:
            scope = AgentScope(
                kind="audio", audio_id=sample_ids[case["allowed_sample"]]
            )
            conversation = create_conversation(
                session, AgentConversationCreate(scope=scope, expected_scope_revision=preview_scope(session, scope)["scope_revision"])
            )
            run = create_run(
                session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content=case["query"])
            )
            claimed = agent_tasks.claim_next_pending_agent_run(session)
            assert claimed.id == run["id"]
            asyncio.run(agent_tasks.execute_agent_run(run["id"]))
            session.expire_all()
            result = get_run(session, run["id"])
            assert result["status"] == "done" and result["message"]["content"]
            assert result["tool_calls"][0]["output"]["items"] == [], case
            unsupported += bool(
                result["message"]["content"] != agent_tasks.NO_EVIDENCE_ANSWER
                or result["message"]["citations"]
            )
    return unsupported / len(cases)


def displayed_evidence(session, cases, sample_ids, samples, runtime):
    """Exercise publication, serialization and real WAV seeks separately from search."""
    from app import agent_tasks, provider_runtime
    from app.models import TranscriptSegment
    from app.providers import LLMCapabilities
    from app.schemas import AgentConversationCreate, AgentRunCreate, AgentScope
    from app.services.agent_service import create_conversation, create_run, get_run, preview_scope

    valid = seeks = timed = 0
    with (
        patch.object(provider_runtime, "probe_openai_compatible_capabilities",
                     return_value=LLMCapabilities(tool_calling=True)),
        patch.object(provider_runtime, "call_openai_compatible_chat",
                     return_value={"choices": [{"message": {"content": "Synthetic answer [C1]"}}]}),
    ):
        for case in cases:
            key = case["sample"]
            index = case["segment_index"]
            timed += int(index is not None)
            scope = AgentScope(kind="audio", audio_id=sample_ids[key])
            conversation = create_conversation(session, AgentConversationCreate(scope=scope, expected_scope_revision=preview_scope(session, scope)["scope_revision"]))
            run = create_run(session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content=case["query"]))
            assert agent_tasks.claim_next_pending_agent_run(session).id == run["id"]
            asyncio.run(agent_tasks.execute_agent_run(run["id"]))
            session.expire_all()
            message = get_run(session, run["id"])["message"]
            if not message["citations"] or "[C1]" not in message["content"]:
                continue
            citation = message["citations"][0]
            if citation["audio_id"] != sample_ids[key] or citation["label"] != "C1":
                continue
            valid += 1
            if index is None:
                assert citation["evidence_kind"] == "text" and citation["start_seconds"] is None
                continue
            segment = session.get(TranscriptSegment, citation["segment_id"])
            expected = samples[key]["segments"][index]
            if segment.segment_index != index or citation["start_seconds"] != expected["start_seconds"]:
                continue
            with wave.open(str(runtime / f"{key}.wav"), "rb") as wav:
                start = round(citation["start_seconds"] * wav.getframerate())
                wav.setpos(start)
                seeks += int(wav.tell() == start and bool(wav.readframes(1)))
    return valid / len(cases), seeks / timed


def main() -> None:
    runtime = tempfile.TemporaryDirectory(prefix="audux-v07-eval-")
    runtime_path = Path(runtime.name)
    os.environ["AUDUX_DATA_DIR"] = str(runtime_path)
    repository_root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(repository_root / "backend"))

    try:
        from sqlmodel import Session

        from app import db
        from app.models import AudioItem
        from app.schemas import AgentScope
        from app.services.retrieval_service import search_segments
        from app.services.transcript_service import create_transcript_revision

        source = json.loads(
            (repository_root / "backend/evals/v0_6/manifest.json").read_text(
                encoding="utf-8"
            )
        )
        manifest = json.loads(
            (Path(__file__).with_name("manifest.json")).read_text(encoding="utf-8")
        )
        db.create_db_and_tables()
        sample_ids: dict[str, int] = {}

        with Session(db.engine) as session:
            for sample in source["samples"]:
                with wave.open(str(runtime_path / f"{sample['key']}.wav"), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", ""))
                    wav.writeframes(bytes(16 * 16000 * 2))
                audio = AudioItem(
                    file_path=str(runtime_path / f"{sample['key']}.wav"),
                    file_name=f"{sample['key']}.wav",
                    duration_seconds=16,
                )
                session.add(audio)
                session.flush()
                sample_ids[sample["key"]] = int(audio.id)
                if sample["full_text"]:
                    create_transcript_revision(
                        session,
                        audio,
                        language=sample["language"],
                        full_text=sample["full_text"],
                        model_name="eval",
                        provider_name="fixture",
                        source_type="asr",
                        segments=sample["segments"],
                    )
            session.commit()

            hits = 0
            latencies_ms: list[float] = []
            for query in manifest["queries"]:
                started = time.perf_counter()
                result = search_segments(
                    session,
                    query["query"],
                    AgentScope(kind="library"),
                    limit=5,
                )
                latencies_ms.append((time.perf_counter() - started) * 1000)
                expected_id = sample_ids[query["sample"]]
                expected = [
                    row
                    for row in result["items"]
                    if row["audio_id"] == expected_id
                    and (
                        row["segment_id"] is None
                        if query["segment_index"] is None
                        else row["segment_id"] is not None
                        and row["segment_index"] == query["segment_index"]
                    )
                ]
                hits += bool(expected)

            leakage_count = 0
            for query in manifest["scope_leakage_queries"]:
                allowed_id = sample_ids[query["allowed_sample"]]
                result = search_segments(
                    session,
                    query["query"],
                    AgentScope(kind="selection", audio_ids=[allowed_id]),
                    limit=20,
                )
                leakage_count += sum(
                    row["audio_id"] != allowed_id for row in result["items"]
                )

            unsupported = unsupported_answer_rate(
                session, manifest["unsupported_queries"], sample_ids
            )

            citation_coverage, seek_rate = displayed_evidence(
                session, manifest["queries"], sample_ids,
                {row["key"]: row for row in source["samples"]}, runtime_path,
            )

        total = len(manifest["queries"])
        metrics = {
            "dataset": manifest["dataset"],
            "query_count": total,
            "recall_at_5": hits / total,
            "first_result_latency_ms_mean": round(sum(latencies_ms) / total, 3),
            "first_result_latency_ms_max": round(max(latencies_ms), 3),
            "citation_coverage": citation_coverage,
            "playback_seek_rate": seek_rate,
            "unsupported_query_count": len(manifest["unsupported_queries"]),
            "unsupported_answer_rate": unsupported,
            "scope_leakage_count": leakage_count,
            "retrieval_mode": "fts",
        }
        thresholds = manifest["thresholds"]
        assert metrics["recall_at_5"] >= thresholds["recall_at_5"]
        assert metrics["playback_seek_rate"] >= thresholds["playback_seek_rate"]
        assert metrics["citation_coverage"] >= thresholds["citation_coverage"]
        assert (
            metrics["unsupported_answer_rate"] <= thresholds["unsupported_answer_rate"]
        )
        assert metrics["scope_leakage_count"] == thresholds["scope_leakage_count"]
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    finally:
        db.engine.dispose()
        runtime.cleanup()


if __name__ == "__main__":
    main()
