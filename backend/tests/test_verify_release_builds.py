import json
import subprocess
from pathlib import Path

import pytest

import verify_release_builds as builds

SHA = "a" * 40
REPO = "owner/example"


def _run(number):
    return {
        "id": number,
        "path": builds.WORKFLOW,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "conclusion": "success",
        "repository": {"full_name": REPO},
    }


def _jobs(mode):
    names = [f"Build {mode} artifacts on {name}" for name in builds.PLATFORMS]
    if mode == "signed":
        names.append(builds.ASSEMBLY_JOB)
    return [{"name": name, "conclusion": "success"} for name in names]


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    data = {
        "workflows/release.yml/runs": [_run(20), _run(10)],
        "runs/10/jobs": _jobs("unsigned"),
        "runs/20/jobs": _jobs("signed"),
    }

    def query(command, *, timeout):
        *args, path = command
        assert args == ["gh", "api", "--paginate", "--slurp"]
        endpoint, params = path.removeprefix(f"repos/{REPO}/actions/").split("?")
        key = "jobs" if endpoint.endswith("/jobs") else "workflow_runs"
        if key == "workflow_runs":
            assert {
                "branch=main",
                "event=workflow_dispatch",
                "status=success",
                f"head_sha={SHA}",
            } <= set(params.split("&"))
        # Split results across pages, including the attestation job.
        rows = data[endpoint]
        return json.dumps([{key: rows[:1]}, {key: rows[1:]}]).encode()

    monkeypatch.setattr(builds.subprocess, "check_output", query)
    return data


def test_both_builds_are_discovered_without_manual_inputs(api, capsys):
    builds.verify()
    result = capsys.readouterr().out
    assert SHA in result and "unsigned 10, attested 20" in result


def test_abbreviated_commit_cannot_qualify(monkeypatch, api):
    monkeypatch.setenv("GITHUB_SHA", SHA[:7])
    with pytest.raises(ValueError, match="full release commit SHA"):
        builds.verify()


@pytest.mark.parametrize(
    "key,bad",
    [
        ("head_sha", "b" * 40),
        ("head_branch", "topic"),
        ("conclusion", "failure"),
        ("path", ".github/workflows/ci.yml"),
        ("event", "push"),
        ("repository", {"full_name": "fork/x"}),
        ("id", "../10"),
    ],
)
def test_unrelated_run_cannot_qualify(api, key, bad):
    api["workflows/release.yml/runs"][0][key] = bad
    with pytest.raises(ValueError, match="signed manual build"):
        builds.verify()


@pytest.mark.parametrize("ids", [[], [10], [20], [20, 20]])
def test_two_distinct_builds_are_required(api, ids):
    api["workflows/release.yml/runs"] = [_run(i) for i in ids]
    with pytest.raises(ValueError, match="Missing successful"):
        builds.verify()


def test_one_run_cannot_satisfy_both_modes(api):
    api["workflows/release.yml/runs"] = [_run(20), _run(20)]
    api["runs/20/jobs"].extend(_jobs("unsigned"))
    with pytest.raises(ValueError, match="Missing successful"):
        builds.verify()


@pytest.mark.parametrize("run_id,index", [(10, 0), (20, 0), (20, -1)])
@pytest.mark.parametrize("conclusion", ["skipped", "failure"])
def test_platform_and_assembly_jobs_must_succeed(api, run_id, index, conclusion):
    api[f"runs/{run_id}/jobs"][index]["conclusion"] = conclusion
    with pytest.raises(ValueError, match="Missing successful"):
        builds.verify()


def test_partial_matrices_cannot_be_combined_across_runs(api):
    api["workflows/release.yml/runs"].append(_run(30))
    api["runs/30/jobs"] = [api["runs/10/jobs"].pop()]
    with pytest.raises(ValueError, match="unsigned"):
        builds.verify()


def test_incomplete_run_does_not_hide_a_valid_pair(api):
    api["workflows/release.yml/runs"].insert(0, _run(30))
    api["runs/30/jobs"] = _jobs("signed")[:-1]
    builds.verify()


def test_api_failure_blocks_publication(monkeypatch, api):
    def offline(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "gh")

    monkeypatch.setattr(builds.subprocess, "check_output", offline)
    with pytest.raises(subprocess.CalledProcessError):
        builds.verify()


def test_release_workflow_checks_before_build_and_publication():
    root = Path(__file__).resolve().parents[2]
    workflow = (root / builds.WORKFLOW).read_text(encoding="utf-8")
    context = workflow.split("  release-context:", 1)[1].split("  build-lite:", 1)[0]
    assert "actions: read" in context
    checks = [
        step
        for step in context.split("      - name:")
        if "python3 backend/verify_release_builds.py" in step
    ]
    assert len(checks) == 1 and "if: github.event_name == 'push'" in checks[0]
    assert "needs: [quality-gates, release-context]" in workflow
    assert f"name: {builds.ASSEMBLY_JOB}" in workflow
    assert (
        "name: Build ${{ needs.release-context.outputs.mode }} artifacts on ${{ matrix.name }}"
        in workflow
    )
    for platform in builds.PLATFORMS:
        assert f"- name: {platform}" in workflow
    assert workflow.index("backend/release_artifacts.py verify") < workflow.index(
        "Upload release candidate"
    )
    publish = workflow.split("  publish-release:", 1)[1]
    assert (
        "github.event_name == 'push' && needs.release-context.outputs.mode == 'signed'"
        in publish
    )
    assert 'cmp release-assets/SHA256SUMS "${verify_dir}/SHA256SUMS"' in publish
    assert publish.index("backend/release_artifacts.py checksums") < publish.index(
        "gh release edit"
    )
