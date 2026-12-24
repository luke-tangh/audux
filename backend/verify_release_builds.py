"""Verify both manual main builds for the commit targeted by a Lite release tag."""

import json
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from release_artifacts import PLATFORMS

WORKFLOW = ".github/workflows/release.yml"
ASSEMBLY_JOB = "Assemble and attest Lite release candidate"


def _rows(endpoint: str, key: str) -> Iterator[dict]:
    path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/{endpoint}"
    pages = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", path], timeout=60
    )
    for page in json.loads(pages):
        yield from page[key]


def _matching_runs(sha: str) -> Iterator[int]:
    endpoint = (
        f"workflows/{Path(WORKFLOW).name}/runs?event=workflow_dispatch"
        f"&branch=main&status=success&head_sha={sha}&per_page=100"
    )
    for run in _rows(endpoint, "workflow_runs"):
        if (
            run["path"] == WORKFLOW
            and run["event"] == "workflow_dispatch"
            and run["head_branch"] == "main"
            and run["head_sha"] == sha
            and run["conclusion"] == "success"
            and run["repository"]["full_name"] == os.environ["GITHUB_REPOSITORY"]
            and type(run["id"]) is int
            and run["id"] > 0
        ):
            yield run["id"]


def verify() -> None:
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Expected the full release commit SHA")

    required = {
        mode: {f"Build {mode} artifacts on {platform}" for platform in PLATFORMS}
        for mode in ("unsigned", "signed")
    }
    required["signed"].add(ASSEMBLY_JOB)
    builds: dict[str, int] = {}
    for run_id in _matching_runs(sha):
        if run_id in builds.values():
            continue
        jobs = {
            job["name"]
            for job in _rows(f"runs/{run_id}/jobs?per_page=100", "jobs")
            if job["conclusion"] == "success"
        }
        # Each run must contain its entire platform matrix and count only once.
        for mode, names in required.items():
            if mode not in builds and names <= jobs:
                builds[mode] = run_id
                break
        if len(builds) == len(required):
            print(
                f"Verified main builds for {sha}: unsigned {builds['unsigned']}, "
                f"attested {builds['signed']}"
            )
            return

    missing = ", ".join(mode for mode in required if mode not in builds)
    raise ValueError(f"Missing successful {missing} manual build on main for {sha}")


if __name__ == "__main__":
    try:
        verify()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
