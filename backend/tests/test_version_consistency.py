import json
import tomllib
from pathlib import Path

from app import db
from app.mcp_server import MCP_PROTOCOL_VERSION, LEGACY_PROTOCOL_VERSIONS
from app.services.archive_service import ARCHIVE_FORMAT_VERSION
from app.version import APP_VERSION


class TestVersionConsistency:
    def test_data_and_protocol_versions_are_frozen(self):
        assert db.CURRENT_SCHEMA_VERSION == 11
        assert ARCHIVE_FORMAT_VERSION == 5
        assert MCP_PROTOCOL_VERSION == "2026-07-28"
        assert LEGACY_PROTOCOL_VERSIONS == (
            "2025-11-25",
            "2025-06-18",
            "2024-11-05",
        )

    def test_release_version_is_consistent_across_layers(self):
        repository_root = Path(__file__).resolve().parents[2]
        expected = (repository_root / "VERSION").read_text(encoding="utf-8").strip()

        with (repository_root / "pyproject.toml").open("rb") as file:
            python_version = tomllib.load(file)["project"]["version"]

        with (repository_root / "uv.lock").open("rb") as file:
            [locked_python_version] = [
                package["version"]
                for package in tomllib.load(file)["package"]
                if package["name"] == "audux"
            ]

        with (repository_root / "frontend" / "package.json").open(
            encoding="utf-8"
        ) as file:
            frontend_version = json.load(file)["version"]

        lock_path = repository_root / "frontend" / "package-lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        assert {
            python_version,
            locked_python_version,
            frontend_version,
            lock["version"],
            lock["packages"][""]["version"],
            APP_VERSION,
        } == {expected}
