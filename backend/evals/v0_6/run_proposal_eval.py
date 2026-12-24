"""Check proposal filtering, evidence, diffs and tag recovery against fixed synthetic output."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="audux-proposals-") as folder:
        os.environ["AUDUX_DATA_DIR"] = folder
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from sqlmodel import Session, select
        from app import db, organization_tasks, provider_runtime
        from app.models import AudioItem, Setting, TranscriptSegment
        from app.schemas import OrganizationRunCreate
        from app.services.organization_run_service import create_run, get_run, preview_run
        from app.services.transcript_service import create_transcript_revision

        fixture = json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))
        sample = next(row for row in fixture["samples"] if row["key"] == "mixed_terms_numbers")
        db.create_db_and_tables()
        try:
            with Session(db.engine) as session:
                audio = AudioItem(
                    file_name="fixture.wav",
                    file_path=str(Path(folder) / "fixture.wav"),
                    duration_seconds=12,
                )
                session.add_all(
                    [
                        audio,
                        Setting(key="llm.endpoint", value="http://127.0.0.1:1/v1"),
                        Setting(key="llm.model_name", value="offline"),
                    ]
                )
                session.flush()
                create_transcript_revision(
                    session,
                    audio,
                    full_text="PostgreSQL\n傅里叶变换\nAPI lazy",
                    language="zh",
                    model_name=None,
                    source_type="manual",
                    segments=[
                        dict(segment_index=i, start_seconds=i, end_seconds=i + 1, text=text)
                        for i, text in enumerate(["PostgreSQL", "傅里叶变换", "API lazy"])
                    ],
                )
                session.commit()
                db_id, signal_id, segment = session.exec(
                    select(TranscriptSegment.id).order_by(TranscriptSegment.segment_index)
                ).all()
                payload = OrganizationRunCreate()
                payload.preview_fingerprint = preview_run(session, payload)["fingerprint"]
                run_id = create_run(session, payload)["id"]
                assert organization_tasks.claim_next_pending_run(session).id == run_id

            # Deliberately include a bad segment reference and a duplicate.
            recorded = {
                "corrections": [
                    {"segment_id": segment, "new_text": "API latency"},
                    {"segment_id": -1, "new_text": "unbound"},
                ],
                "tags": [
                    {"name": name, "segment_ids": [ref]}
                    for name, ref in [
                        ("数据库", db_id),
                        ("信号处理", signal_id),
                        ("API", segment),
                        ("API", segment),
                    ]
                ]
                + [{"name": "unbound", "segment_ids": [-1]}],
            }
            response = {"choices": [{"message": {"content": json.dumps(recorded)}}]}
            with patch.object(provider_runtime, "call_openai_compatible_chat", return_value=response):
                asyncio.run(organization_tasks.execute_run(run_id))
            with Session(db.engine) as session:
                proposals = get_run(session, run_id)["proposals"]
            assert all(
                row["evidence"][0]["segment_id"] in (db_id, signal_id, segment) for row in proposals
            )
            corrections = [row for row in proposals if row["kind"] == "correction"]
            tags = [row["proposed_value"]["name"] for row in proposals if row["kind"] == "tag"]
            expected = set(sample["tag_expectations"])
            diff = sample["correction_diff"]
            matched = (
                len(corrections) == 1 and corrections[0]["original_value"]["text"] == diff["before"]
            )
            matched = matched and corrections[0]["proposed_value"]["text"] == diff["after"]
            matched = matched and corrections[0]["diff"] == [
                {"op": "replace", "before": "z", "after": "tenc"}
            ]
            scores = {
                "correction_exact": int(matched),
                "tag_precision": len(expected.intersection(tags)) / max(1, len(tags)),
                "tag_recall": len(expected.intersection(tags)) / len(expected),
            }
            print(json.dumps(scores))
            assert all(score == 1 for score in scores.values())
        finally:
            db.engine.dispose()


if __name__ == "__main__":
    main()
