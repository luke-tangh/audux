"""Record manual Lite acceptance on main and require it for the tagged commit."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from release_artifacts import PLATFORMS

RELEASE = ".github/workflows/release.yml"
EVIDENCE = ".github/workflows/release-evidence.yml"
ACCEPTANCE_JOB = "Validate Lite release evidence"
ASSEMBLY_JOB = "Assemble and attest Lite release candidate"


def _api(endpoint: str) -> dict:
    path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/{endpoint}"
    return json.loads(subprocess.check_output(["gh", "api", path], timeout=60))


def _matches(run: dict, workflow: str) -> bool:
    return (
        run["path"] == workflow
        and run["event"] == "workflow_dispatch"
        and run["head_branch"] == "main"
        and run["head_sha"] == os.environ["GITHUB_SHA"]
        and run["conclusion"] == "success"
        and run["repository"]["full_name"] == os.environ["GITHUB_REPOSITORY"]
    )


def _successful_jobs(run_id: int) -> set[str]:
    jobs = _api(f"runs/{run_id}/jobs?per_page=100")["jobs"]
    return {job["name"] for job in jobs if job["conclusion"] == "success"}


def check_build(run_id: str, mode: str) -> None:
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError(f"Expected a numeric {mode} workflow run ID")
    run = _api(f"runs/{run_id}")
    if not _matches(run, RELEASE) or run["id"] != int(run_id):
        raise ValueError(
            f"Expected a successful {mode} manual build on the same main commit"
        )
    expected = {f"Build {mode} artifacts on {name}" for name in PLATFORMS}
    if mode == "signed":
        expected.add(ASSEMBLY_JOB)
    if not expected <= _successful_jobs(run["id"]):
        raise ValueError(f"Missing successful {mode} build jobs in run {run_id}")


def metrics(value: str) -> list[int]:
    if not re.fullmatch(r"[0-9]+(,[0-9]+){4}", value):
        raise ValueError(
            "Enter Lite minutes,MCP minutes,peak MiB,orphan processes,failed tasks"
        )
    values = [int(field) for field in value.split(",")]
    lite, mcp, peak, orphans, _failed = values
    if min(lite, mcp) < 480 or peak == 0 or orphans:
        raise ValueError(
            "Require 8h each for Lite and MCP, measured peak memory and no orphans"
        )
    return values


def record() -> None:
    if (
        os.environ["GITHUB_REF"] != "refs/heads/main"
        or os.environ["CHECKLIST_PASSED"] != "true"
    ):
        raise ValueError("Confirm smoke tests and recovery on all platforms from main")
    unsigned, signed = os.environ["UNSIGNED_RUN"], os.environ["SIGNED_RUN"]
    if unsigned == signed:
        raise ValueError("Two distinct build runs are required")
    check_build(unsigned, "unsigned")
    check_build(signed, "signed")
    lines = [
        f"## Lite acceptance for `{os.environ['GITHUB_SHA']}`",
        f"Internal run {unsigned}, attested candidate {signed}. Smoke tests and recovery passed.",
        "",
        "| Platform | Lite min | MCP min | Peak MiB | Orphans | Failed tasks |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in PLATFORMS:
        values = metrics(os.environ[name.split("-")[0].upper() + "_RESULTS"])
        lines.append("| " + " | ".join([name, *map(str, values)]) + " |")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(*lines, sep="\n", file=summary)


def verify() -> None:
    sha = os.environ["GITHUB_SHA"]
    runs = _api(
        "workflows/release-evidence.yml/runs?event=workflow_dispatch"
        f"&branch=main&status=success&head_sha={sha}&per_page=100"
    )
    for run in runs["workflow_runs"]:
        if _matches(run, EVIDENCE) and ACCEPTANCE_JOB in _successful_jobs(run["id"]):
            print(f"Verified release evidence for {sha} in run {run['id']}")
            return
    raise ValueError(f"No successful release evidence for {sha} on main")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["record", "verify"])
    if parser.parse_args().command == "record":
        record()
    else:
        verify()
