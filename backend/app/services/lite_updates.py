"""Read public release metadata on demand. Lite never downloads or executes an update."""

import json
import re

import httpx

from ..platform_target import target_triple
from ..version import APP_VERSION
from .errors import ServiceError


LATEST_RELEASE = "https://api.github.com/repos/luke-tangh/audux/releases/latest"
MAX_RELEASE_BYTES = 512 * 1024
STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def _version(value: str) -> tuple[int, ...]:
    match = STABLE_VERSION.fullmatch(value)
    if not match or len(value) > 64:
        raise ValueError("Expected a stable version")
    return tuple(map(int, match.groups()))


def _read_release() -> dict:
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", LATEST_RELEASE, headers={"Accept": "application/vnd.github+json"}) as response:
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_bytes():
                if len(content) + len(chunk) > MAX_RELEASE_BYTES:
                    raise ValueError("Release metadata too large")
                content.extend(chunk)
    return json.loads(content)


def check_for_update() -> dict:
    try:
        release = _read_release()
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            raise ValueError("Not a published stable release")
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v"):
            raise ValueError("Missing release tag")
        latest = tag[1:]
        newer = _version(latest) > _version(APP_VERSION)
        assets = release.get("assets", [])
        if not isinstance(assets, list):
            raise ValueError("Invalid assets")
        names = {row["name"] for row in assets if isinstance(row, dict) and isinstance(row.get("name"), str)}
    except (httpx.HTTPError, ValueError, RecursionError) as error:
        raise ServiceError(
            502, "Could not check the latest stable release. Try the downloads page.",
            "lite.update_check_failed",
        ) from error

    try:
        archive = f"audux-lite-{target_triple()}.zip"
    except RuntimeError:
        archive = None
    return {
        "current_version": APP_VERSION,
        "latest_version": latest,
        "available": newer,
        "archive_name": archive if {archive, "SHA256SUMS"} <= names else None,
    }
