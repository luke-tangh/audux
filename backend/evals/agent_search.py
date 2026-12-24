"""Time scoped evidence search with a frequent transcript-only term."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch


def run(directory: Path, count: int) -> None:
    os.environ["AUDUX_DATA_DIR"] = str(directory)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from sqlalchemy import insert, text
    from sqlmodel import Session

    from app import db
    from app.models import AudioItem, Transcript
    from app.modules.retrieval import candidates
    from app.modules.retrieval.indexes import stage_index_refresh
    from app.schemas import AgentScope
    from app.services.retrieval_service import search_segments

    db.create_db_and_tables()
    try:
        with Session(db.engine) as session:
            for start in range(1, count + 1, 2000):
                ids = range(start, min(start + 2000, count + 1))
                session.execute(
                    insert(AudioItem),
                    [
                        dict(
                            id=i,
                            file_path=str(directory / f"{i}.wav"),
                            file_name=f"{i}.wav",
                            media_version=f"m{i}",
                            title_original=f"audiometa file{i}",
                            duration_seconds=10,
                            transcript_status="done",
                        )
                        for i in ids
                    ],
                )
                session.execute(
                    insert(Transcript),
                    [
                        dict(
                            id=i,
                            audio_id=i,
                            media_version=f"m{i}",
                            full_text=" ".join(f"sample s{i}x{j}" for j in range(10)),
                        )
                        for i in ids
                    ],
                )
                session.execute(
                    text("""
                    WITH seq(n) AS (VALUES (0),(1),(2),(3),(4),(5),(6),(7),(8),(9))
                    INSERT INTO transcript_segments
                        (transcript_id, segment_index, start_seconds, end_seconds, text)
                    SELECT id, n, n, n + 1, printf('sample s%dx%d', id, n)
                    FROM transcripts, seq WHERE id >= :start
                """),
                    {"start": start},
                )
                stage_index_refresh(session, ids)
                session.commit()

            timings = {}

            def measured(stage, fn):
                def timed(*args, **kwargs):
                    started = perf_counter()
                    rows = fn(*args, **kwargs)
                    timings[stage] += (perf_counter() - started) * 1000
                    return rows

                return timed

            with (
                patch.object(
                    candidates,
                    "_metadata_rows",
                    measured("metadata_ms", candidates._metadata_rows),
                ),
                patch.object(
                    candidates,
                    "_segment_rows",
                    measured("segments_ms", candidates._segment_rows),
                ),
            ):
                for scope, term, expected in (
                    (AgentScope(kind="audio", audio_id=count), f"s{count}x3", 1),
                    (AgentScope(), "sample", 20),
                ):
                    timings = {"metadata_ms": 0.0, "segments_ms": 0.0}
                    started = perf_counter()
                    hits = search_segments(session, term, scope, limit=20)["items"]
                    timings["total_ms"] = (perf_counter() - started) * 1000
                    assert len(hits) == expected
                    if scope.kind == "audio":
                        assert hits[0]["audio_id"] == count
                    print(
                        json.dumps(
                            {
                                "recordings": count,
                                "segments": count * 10,
                                "scope": scope.kind,
                                "hits": len(hits),
                                **{k: round(v, 2) for k, v in timings.items()},
                            }
                        )
                    )
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recordings", type=int, default=100_000)
    args = parser.parse_args()
    if args.recordings < 20:
        parser.error("Use at least 20 recordings")
    with tempfile.TemporaryDirectory(prefix="audux-search-scale-") as temp:
        run(Path(temp), args.recordings)
