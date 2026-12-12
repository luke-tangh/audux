"""Run the documented command in a fresh process with a simulated user profile."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_restore_drill_ignores_inherited_data_and_home(tmp_path):
    home = tmp_path / "home"
    inherited = tmp_path / "existing-library"
    home.mkdir()
    inherited.mkdir()
    sentinel = inherited / "database.sqlite"
    sentinel.write_bytes(b"do not open or replace")
    result = subprocess.run(
        [sys.executable, "evals/v0_6/backup_restore_drill.py"],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "AUDUX_DATA_DIR": str(inherited),
            "HOME": str(home),
            "USERPROFILE": str(home),
        },
        capture_output=True, text=True, timeout=90, check=True,
    )
    report = json.loads(result.stdout)
    assert report["ok"] and report["revisions_after_restore"] == 500
    assert not Path(report["temporary_runtime"]).exists()
    assert not (home / ".audux").exists()
    assert list(inherited.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"do not open or replace"
