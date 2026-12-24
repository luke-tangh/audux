"""Offline write-cost drill. All paths, media and rows are synthetic."""

import json
import os
import statistics
import sys
import tempfile
import time
import wave
from pathlib import Path


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="audux-index-") as workspace:
        root = Path(workspace)
        os.environ["AUDUX_DATA_DIR"] = str(root / "data")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from app import db, scanner
        from app.models import (
            AudioItem,
            AudioTag,
            LibraryRoot,
            Tag,
            Transcript,
            TranscriptSegment,
        )
        from app.modules.retrieval.indexes import refresh_indexes, stage_index_refresh
        from app.schemas import AgentScope
        from app.services.retrieval_service import search_segments
        from sqlalchemy import event, insert
        from sqlmodel import Session

        db.create_db_and_tables()
        folder = root / "media"
        folder.mkdir()
        for i in range(100):
            with wave.open(str(folder / f"{i}.wav"), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
                wav.writeframes(bytes(1600))

        statements = 0

        @event.listens_for(db.engine, "before_cursor_execute")
        def count(*args):
            nonlocal statements
            statements += 1

        metrics = {}

        def measure(name, action):
            start = time.perf_counter()
            before = statements
            result = action()
            metrics[name] = {
                "ms": round((time.perf_counter() - start) * 1000, 3),
                "sql": statements - before,
            }
            return result

        with Session(db.engine) as session:
            library = LibraryRoot(path=str(folder))
            session.add(library)
            session.commit()

            def scan():
                return scanner.scan_library_root(session, library.id)

            assert measure("first_scan", scan)["imported"] == 100
            assert measure("repeat_scan", scan)["imported"] == 0
            start = 101
            for size in [1000, 10000, 50000]:
                for begin in range(start, size + 1, 1000):
                    session.execute(
                        insert(AudioItem),
                        [
                            dict(file_name=f"{i}.wav", file_path=str(root / f"{i}.wav"))
                            for i in range(begin, min(size + 1, begin + 1000))
                        ],
                    )
                refresh_indexes(session, range(start, size + 1))
                session.commit()
                samples = []
                for audio_id in range(1, 11):
                    t = time.perf_counter()
                    refresh_indexes(session, [audio_id])
                    samples.append(1000 * (time.perf_counter() - t))
                metrics[f"single_refresh_{size}_median_ms"] = round(
                    statistics.median(samples), 3
                )
                session.commit()
                start = size + 1

            def tag():
                label = Tag(name="fixture")
                session.add(label)
                session.flush()
                session.add(AudioTag(audio_id=1, tag_id=label.id))
                stage_index_refresh(session, 1)
                session.commit()

            measure("tag", tag)
            audio = session.get(AudioItem, 1)
            audio.title_user = "longrecording"
            revision = Transcript(
                media_version=audio.media_version, audio_id=1, full_text=str(1)
            )
            session.add(revision)
            session.flush()
            session.execute(
                insert(TranscriptSegment),
                [
                    dict(
                        transcript_id=revision.id,
                        segment_index=i,
                        start_seconds=i,
                        end_seconds=i + 1,
                        text=str(i),
                    )
                    for i in range(10000)
                ],
            )
            stage_index_refresh(session, 1)
            session.commit()

            def rebuild():
                refresh_indexes(session, [1])
                session.commit()

            measure("rebuild_10000_segments", rebuild)
            scope = AgentScope(kind="audio", audio_id=1)
            result = measure(
                "title_search_10000_segments",
                lambda: search_segments(session, "longrecording", scope),
            )
            assert [row["matched_fields"] for row in result["items"]] == [["title"]]
            assert metrics["title_search_10000_segments"]["sql"] <= 5
        print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
