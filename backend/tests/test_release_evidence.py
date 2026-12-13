from pathlib import Path

import pytest

import release_evidence as evidence

SHA = "a" * 40
REPO = "owner/example"


def _run(number, path):
    return {
        "id": number,
        "path": path,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "conclusion": "success",
        "repository": {"full_name": REPO},
    }


def _jobs(names):
    return {"jobs": [{"name": name, "conclusion": "success"} for name in names]}


@pytest.fixture
def api(monkeypatch, tmp_path):
    for key, value in {
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": SHA,
        "GITHUB_REPOSITORY": REPO,
        "CHECKLIST_PASSED": "true",
        "UNSIGNED_RUN": "10",
        "SIGNED_RUN": "20",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "LINUX_RESULTS": "480,481,321,0,2",
        "WINDOWS_RESULTS": "500,480,432,0,0",
        "MACOS_RESULTS": "540,540,543,0,1",
    }.items():
        monkeypatch.setenv(key, value)
    data = {
        "runs/10": _run(10, evidence.RELEASE),
        "runs/20": _run(20, evidence.RELEASE),
        "runs/10/jobs": _jobs(
            [f"Build unsigned artifacts on {p}" for p in evidence.PLATFORMS]
        ),
        "runs/20/jobs": _jobs(
            [f"Build signed artifacts on {p}" for p in evidence.PLATFORMS]
            + [evidence.ASSEMBLY_JOB]
        ),
        "workflows/release-evidence.yml/runs": {
            "workflow_runs": [_run(30, evidence.EVIDENCE)]
        },
        "runs/30/jobs": _jobs([evidence.ACCEPTANCE_JOB]),
    }
    monkeypatch.setattr(evidence, "_api", lambda path: data[path.split("?")[0]])
    return data


def test_record_and_verify(api, tmp_path):
    evidence.record()
    summary = (tmp_path / "summary").read_text()
    assert SHA in summary and "Internal run 10, attested candidate 20" in summary
    for name in evidence.PLATFORMS:
        assert name in summary
    evidence.verify()


@pytest.mark.parametrize(
    "key,bad",
    [
        ("head_sha", "b" * 40),
        ("head_branch", "topic"),
        ("conclusion", "failure"),
        ("path", ".github/workflows/ci.yml"),
        ("event", "push"),
        ("repository", {"full_name": "fork/x"}),
    ],
)
def test_release_requires_same_main_commit_and_workflow(api, key, bad):
    api["runs/10"][key] = bad
    api["workflows/release-evidence.yml/runs"]["workflow_runs"][0][key] = bad
    with pytest.raises(ValueError):
        evidence.record()
    with pytest.raises(ValueError):
        evidence.verify()


@pytest.mark.parametrize(
    "key,bad",
    [
        ("GITHUB_REF", "refs/tags/main"),
        ("CHECKLIST_PASSED", "false"),
        ("SIGNED_RUN", "10"),
        ("SIGNED_RUN", "../10"),
        ("LINUX_RESULTS", "479,480,10,0,0"),
        ("MACOS_RESULTS", "480,479,10,0,0"),
        ("WINDOWS_RESULTS", "480,480,10,1,0"),
        ("MACOS_RESULTS", "480,480,0,0,0"),
        ("LINUX_RESULTS", "480,480,NaN,0,0"),
        ("WINDOWS_RESULTS", "480,480,10,0,0\nextra"),
    ],
)
def test_invalid_evidence_cannot_be_recorded(api, monkeypatch, tmp_path, key, bad):
    monkeypatch.setenv(key, bad)
    with pytest.raises(ValueError):
        evidence.record()
    assert not (tmp_path / "summary").exists()


def test_wrong_mode_missing_platform_or_skipped_assembly_blocks_record(api):
    jobs = api["runs/20/jobs"]
    api["runs/20/jobs"] = api["runs/10/jobs"]
    with pytest.raises(ValueError):
        evidence.record()
    api["runs/20/jobs"] = jobs
    jobs["jobs"][-1]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        evidence.record()
    jobs["jobs"][-1]["conclusion"] = "success"
    jobs["jobs"].pop(0)
    with pytest.raises(ValueError):
        evidence.record()


def test_missing_or_skipped_evidence_blocks_tag(api):
    api["runs/30/jobs"]["jobs"][0]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        evidence.verify()
    api["workflows/release-evidence.yml/runs"]["workflow_runs"].clear()
    with pytest.raises(ValueError):
        evidence.verify()


def test_release_workflow_gates_are_wired_to_the_checked_job_names():
    root = Path(__file__).resolve().parents[2]
    build = (root / evidence.RELEASE).read_text(encoding="utf-8")
    record = (root / evidence.EVIDENCE).read_text(encoding="utf-8")
    assert f"name: {evidence.ACCEPTANCE_JOB}" in record
    assert "python3 backend/release_evidence.py record" in record
    context = build.split("  release-context:", 1)[1].split("  build-lite:", 1)[0]
    assert "python3 backend/release_evidence.py verify" in context
    assert "actions: read" in context
    assert f"name: {evidence.ASSEMBLY_JOB}" in build
    assert (
        "name: Build ${{ needs.release-context.outputs.mode }} artifacts on ${{ matrix.name }}"
        in build
    )
    for name in evidence.PLATFORMS:
        assert f"- name: {name}" in build
    assert build.index("backend/release_artifacts.py verify") < build.index(
        "Upload release candidate"
    )
    assert 'cmp release-assets/SHA256SUMS "${verify_dir}/SHA256SUMS"' in build
    assert build.index("backend/release_artifacts.py checksums") < build.index(
        "gh release edit"
    )
