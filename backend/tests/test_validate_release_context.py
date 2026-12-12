from collections.abc import Callable
from pathlib import Path

import pytest

from validate_release_context import (
    ReleaseContext,
    ReleaseContextError,
    main,
    validate_release_context,
)


def _repository(tmp_path: Path, version: str = "2.2.3") -> Path:
    (tmp_path / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    for locale in ("en", "zh-CN"):
        notes = tmp_path / "docs" / locale / "releases" / f"v{version}.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text(f"# Audux v{version}\n", encoding="utf-8")
    return tmp_path


def _validate_push(
    repository: Path,
    *,
    ref: str = "refs/tags/v2.2.3",
    ref_name: str = "v2.2.3",
    is_ancestor: Callable[[str, str], bool] = lambda _commit, _main_ref: True,
) -> ReleaseContext:
    return validate_release_context(
        repository_root=repository,
        event_name="push",
        ref=ref,
        ref_name=ref_name,
        sha="release-commit",
        signed_preflight=False,
        is_ancestor=is_ancestor,
    )


@pytest.mark.parametrize("version", ["2.0.0", "2.2.3", "2.123.456"])
def test_accepts_strict_stable_v2_versions(tmp_path: Path, version: str) -> None:
    repository = _repository(tmp_path, version)

    context = _validate_push(
        repository,
        ref=f"refs/tags/v{version}",
        ref_name=f"v{version}",
    )

    assert context.mode == "signed"
    assert context.version == version


@pytest.mark.parametrize(
    "version",
    ["0.9.9", "1.0.0", "3.0.0", "2.2", "2.2.3-beta.1", "2.02.3", "2.2.03", "v2.2.3"],
)
def test_rejects_versions_outside_strict_stable_v2(tmp_path: Path, version: str) -> None:
    repository = _repository(tmp_path, version)

    with pytest.raises(ReleaseContextError, match="stable v2.x version"):
        _validate_push(repository)


def test_rejects_tag_that_does_not_exactly_match_version(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    with pytest.raises(ReleaseContextError, match="must be exactly v2.2.3"):
        _validate_push(repository, ref="refs/tags/v2.2.4", ref_name="v2.2.4")


def test_rejects_release_commit_outside_main(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    with pytest.raises(ReleaseContextError, match="not an ancestor"):
        _validate_push(repository, is_ancestor=lambda _commit, _main_ref: False)


@pytest.mark.parametrize("event_name", ["push", "workflow_dispatch"])
@pytest.mark.parametrize("locale", ["en", "zh-CN"])
@pytest.mark.parametrize("problem", ["missing", "empty"])
def test_signed_builds_require_both_localized_release_notes(
    tmp_path: Path, event_name: str, locale: str, problem: str
) -> None:
    repository = _repository(tmp_path)
    notes = repository / "docs" / locale / "releases" / "v2.2.3.md"
    if problem == "missing":
        notes.unlink()
    else:
        notes.write_text("  \n", encoding="utf-8")

    with pytest.raises(ReleaseContextError, match=f"{problem} {locale} release notes"):
        if event_name == "push":
            _validate_push(repository)
        else:
            validate_release_context(
                repository_root=repository,
                event_name=event_name,
                ref="refs/heads/main",
                ref_name="main",
                sha="main-commit",
                signed_preflight=True,
            )


def test_signed_preflight_requires_main(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    context = validate_release_context(
        repository_root=repository,
        event_name="workflow_dispatch",
        ref="refs/heads/main",
        ref_name="main",
        sha="main-commit",
        signed_preflight=True,
    )
    assert context.mode == "signed"

    with pytest.raises(ReleaseContextError, match="must run from refs/heads/main"):
        validate_release_context(
            repository_root=repository,
            event_name="workflow_dispatch",
            ref="refs/heads/topic",
            ref_name="topic",
            sha="topic-commit",
            signed_preflight=True,
        )


@pytest.mark.parametrize("branch", ["main", "topic", "fix/lite"])
def test_unsigned_preflight_does_not_require_notes(tmp_path: Path, branch: str) -> None:
    (tmp_path / "VERSION").write_text("2.2.3\n", encoding="utf-8")

    context = validate_release_context(
        repository_root=tmp_path,
        event_name="workflow_dispatch",
        ref=f"refs/heads/{branch}",
        ref_name=branch,
        sha="topic-commit",
        signed_preflight=False,
    )

    assert context.mode == "unsigned"


@pytest.mark.parametrize("signed", [True, False])
def test_manual_build_rejects_tags(tmp_path: Path, signed: bool) -> None:
    with pytest.raises(ReleaseContextError, match="must run from a branch"):
        validate_release_context(
            repository_root=_repository(tmp_path),
            event_name="workflow_dispatch",
            ref="refs/tags/v2.2.3",
            ref_name="v2.2.3",
            sha="tag-commit",
            signed_preflight=signed,
        )


def test_cli_appends_github_outputs(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    output = tmp_path / "github-output"

    result = main(
        [
            "--repository-root",
            str(repository),
            "--event-name",
            "workflow_dispatch",
            "--ref",
            "refs/heads/topic",
            "--ref-name",
            "topic",
            "--sha",
            "topic-commit",
            "--signed-preflight",
            "false",
            "--github-output",
            str(output),
        ]
    )

    assert result == 0
    assert output.read_text(encoding="utf-8") == "mode=unsigned\nversion=2.2.3\n"
