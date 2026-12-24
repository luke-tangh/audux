"""Check legacy database refusal and current snapshot recovery on Linux."""

import argparse
import hashlib
import io
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import wave
from contextlib import closing, contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
REVISIONS = {
    "0.9.0-beta.1": "0a0d4edccbc204d498de75a82fc6761772cd9c65",
    "1.0.0": "310d0f9ab0b2cc92b42f94ea54a3ec2331d1ea7b",
}
TABLES = (
    "app_schema",
    "library_roots",
    "audio_items",
    "tags",
    "audio_tags",
    "playlists",
    "playlist_items",
    "transcripts",
    "transcript_segments",
    "ai_tasks",
    "settings",
)
MEDIA = "测试 #1.wav"
BACKUPS = "/maintenance/database-backups"


def fixture_app(version: str, seed: bool) -> None:
    # Only called in a child process with the chosen backend on sys.path.
    from sqlmodel import Session
    from app import db, models as m
    from app.search import rebuild_audio_search_index
    from app.services import backup_service
    from app.version import APP_VERSION

    assert APP_VERSION == version
    assert db.DB_PATH == Path.home() / ".audux" / "database.sqlite"
    db.create_db_and_tables()
    with Session(db.engine) as session:
        if not seed:
            assert session.get(m.AudioItem, 1).title_user == "原始标题"
            assert session.get(m.Transcript, 2).is_current
            return

        media = Path.home() / "media" / MEDIA
        media.parent.mkdir()
        with wave.open(str(media), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(bytes(64000))

        session.add_all(
            [
                m.LibraryRoot(id=1, path=str(media.parent)),
                m.Tag(id=1, name="测试标签"),
                m.Playlist(id=1, name="测试列表"),
                m.Setting(key="scanner.hash_strategy", value="sampled"),
            ]
        )
        session.flush()
        session.add(
            m.AudioItem(
                id=1,
                library_root_id=1,
                file_path=str(media),
                file_name=media.name,
                file_ext=".wav",
                title_user="原始标题",
                duration_seconds=2,
                last_position_seconds=0.75,
                play_count=4,
                is_favorite=True,
                transcript_status="done",
            )
        )
        session.flush()
        # The two historical backends predate content-bound revisions.
        revision_fields = (
            {} if version in REVISIONS
            else {"media_version": session.get(m.AudioItem, 1).media_version}
        )
        session.add_all(
            [
                m.AudioTag(audio_id=1, tag_id=1),
                m.PlaylistItem(playlist_id=1, audio_id=1, order_index=0),
                m.AITask(audio_id=1, task_type="transcribe", status="done"),
                m.Transcript(
                    id=1, audio_id=1, full_text="初稿", is_current=False, **revision_fields
                ),
            ]
        )
        session.flush()
        session.add(
            m.Transcript(
                id=2,
                audio_id=1,
                parent_revision_id=1,
                revision_number=2,
                source_type="manual",
                full_text="auduxmigration 校订",
                **revision_fields,
            )
        )
        session.flush()
        session.add(
            m.TranscriptSegment(
                transcript_id=2,
                segment_index=0,
                start_seconds=0,
                end_seconds=1,
                text="auduxmigration 校订",
            )
        )
        session.commit()
        rebuild_audio_search_index(session, 1)
        if version == "1.0.0":
            target = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
            backup_service.prepare_application_update(session, target)
        else:
            backup_service.create_database_backup(session, "legacy")


def contents(path: Path) -> dict:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in TABLES
        }


@contextmanager
def lite(binary: Path, home: Path, env: dict[str, str]):
    log = home / "lite.log"
    with (
        log.open("w") as output,
        subprocess.Popen(
            [binary, "--no-browser"],
            cwd=home,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 60
            while process.poll() is None and time.monotonic() < deadline:
                match = re.search(r"Open: (http://127\.0\.0\.1:\d+)", log.read_text())
                if match:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError(
                    "Lite failed to start in the isolated data directory"
                )
            with httpx.Client(
                base_url=match[1],
                trust_env=False,
                timeout=15,
                headers={"X-Audux-Client": "audux"},
            ) as client:
                token = client.get("/auth/token").raise_for_status().json()["token"]
                client.headers["X-Audux-Token"] = token
                yield client
                client.post("/lite/shutdown").raise_for_status()
            assert process.wait(timeout=20) == 0
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()


def check_library(client: httpx.Client) -> None:
    item = client.get("/audio-items/1").raise_for_status().json()
    assert item["audio"]["title_user"] == "原始标题"
    assert item["audio"]["last_position_seconds"] == 0.75
    assert item["tags"][0]["name"] == "测试标签"
    assert (
        client.get("/playlists/1").raise_for_status().json()["items"][0]["audio"]["id"]
        == 1
    )
    revisions = (
        client.get("/audio-items/1/transcript/revisions").raise_for_status().json()
    )
    assert len(revisions) == 2
    result = client.post(
        "/search/segments", json={"query": "auduxmigration", "mode": "fts"}
    )
    assert result.raise_for_status().json()["items"][0]["audio_id"] == 1
    audio = client.get(
        "/audio-items/1/file",
        params={"media_version": item["audio"]["media_version"]},
        headers={"Range": "bytes=0-3"},
    )
    assert audio.status_code == 206 and audio.content == b"RIFF"
    assert client.get("/lite/preferences").raise_for_status().json() == {}


def verify(binary: Path, version: str, home: Path) -> None:
    # Never pass through the developer's HOME, AUDUX_DATA_DIR or credentials.
    env = {
        "HOME": str(home),
        "AUDUX_DATA_DIR": str(home / ".audux"),
        "LANG": "C.UTF-8",
        "PATH": os.environ["PATH"],
        "PYTHONNOUSERSITE": "1",
    }
    if version in REVISIONS:
        unpack_historical_backend(version, home)

    def fixture(seed: bool):
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "from verify_lite_upgrade import fixture_app; "
                f"fixture_app({version!r}, {seed})",
            ],
            cwd=(home if version in REVISIONS else ROOT) / "backend",
            env=env | {"PYTHONPATH": str(ROOT / "scripts")},
            check=True,
            timeout=60,
        )

    fixture(seed=True)
    database = home / ".audux" / "database.sqlite"
    media = home / "media" / MEDIA
    original = contents(database)
    assert all(original.values())
    digest = hashlib.sha256(media.read_bytes()).digest()
    if version in REVISIONS:
        verify_refusal(binary, home, env, database)
    else:
        verify_restore(binary, home, env, database, original, version)
    assert contents(database) == original
    fixture(seed=False)
    assert contents(database) == original
    assert hashlib.sha256(media.read_bytes()).digest() == digest
    scenario = "old library preserved" if version in REVISIONS else "snapshot restored"
    print(f"PASS {version} {scenario}", flush=True)


def unpack_historical_backend(version: str, home: Path) -> None:
    try:
        archive = subprocess.check_output(
            ["git", "archive", REVISIONS[version], "backend/app"], cwd=ROOT
        )
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"Cannot load Audux {version}. Use a checkout with full Git history."
        ) from exc
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(home, filter="data")


def verify_refusal(
    binary: Path, home: Path, env: dict[str, str], database: Path
) -> None:
    def hashes():
        return {
            path.name: hashlib.sha256(path.read_bytes()).digest()
            for path in [
                database,
                *database.parent.joinpath("backups").glob("*.sqlite"),
            ]
        }

    original = hashes()
    assert len(original) > 1
    run = subprocess.run(
        [binary, "--no-browser"],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert run.returncode != 0
    assert "Database schema version 6 is not supported" in run.stdout + run.stderr
    assert original == hashes(), "Legacy database or snapshot changed"


def verify_restore(
    binary: Path,
    home: Path,
    env: dict[str, str],
    database: Path,
    original: dict,
    version: str,
) -> None:
    with lite(binary, home, env) as client:
        check_library(client)
        [snapshot] = client.get(BACKUPS).raise_for_status().json()
        assert snapshot["app_version"] == version
        assert snapshot["kind"] == "manual"
        endpoint = f"{BACKUPS}/{snapshot['id']}"
        record = client.post(endpoint + "/validate").raise_for_status().json()
        assert record["restore_compatible"] and record["sha256"] == snapshot["sha256"]
        assert contents(database) == original, "Opening Lite changed legacy rows"
        client.patch(
            "/audio-items/1",
            json={
                "media_version": client.get("/audio-items/1").raise_for_status().json()["audio"]["media_version"],
                "changes": {"title_user": "Lite"},
                "expected": {"title_user": "原始标题"},
            },
        ).raise_for_status()
        prefs = {"audux-theme": "dark", "volume": "0.25"}
        client.patch("/lite/preferences", json=prefs).raise_for_status()
    changed = contents(database)

    with lite(binary, home, env) as client:
        assert client.get("/lite/preferences").raise_for_status().json() == prefs
        assert (
            client.get("/audio-items/1")
            .raise_for_status()
            .json()["audio"]["title_user"]
            == "Lite"
        )
        preflight = client.post(endpoint + "/restore/preflight").raise_for_status().json()
        assert preflight["ok"]
        pending = client.post(
            endpoint + "/restore", json={"expected_sha256": preflight["backup"]["sha256"]}
        ).raise_for_status().json()

    with lite(binary, home, env) as client:
        status = client.get("/maintenance/database-restore").raise_for_status().json()
        assert status["pending"] is None
        assert status["last_result"]["status"] == "succeeded"
        assert status["last_result"]["snapshot_id"] == snapshot["id"]
        check_library(client)

    assert (
        contents(database.parent / "backups" / pending["safety_snapshot_id"]) == changed
    )
    assert contents(database) == original


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "binary", type=Path, help="Path to the extracted Linux audux-lite"
    )
    args = parser.parse_args()
    if not __debug__ or not sys.platform.startswith("linux"):
        parser.error("Run on Linux with Python assertions enabled")
    current = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    for version in [*REVISIONS, current]:
        with tempfile.TemporaryDirectory(prefix="audux-upgrade-") as tmp:
            verify(args.binary.resolve(strict=True), version, Path(tmp).resolve())
