import re
from pathlib import Path
from urllib.parse import unquote, urlsplit


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DOCS_ROOT = REPOSITORY_ROOT / "docs"
EN_ROOT = DOCS_ROOT / "en"
ZH_CN_ROOT = DOCS_ROOT / "zh-CN"
LOCALIZED_ROOTS = {"en": EN_ROOT, "zh-CN": ZH_CN_ROOT}
MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def _project_markdown_files() -> list[Path]:
    return [
        *sorted(REPOSITORY_ROOT.glob("*.md")),
        *sorted(DOCS_ROOT.rglob("*.md")),
        *sorted((REPOSITORY_ROOT / ".github").glob("*.md")),
        *sorted((REPOSITORY_ROOT / "backend/evals").rglob("*.md")),
        REPOSITORY_ROOT / "backend/app/assets/README.md",
        REPOSITORY_ROOT / "frontend/tests/visual/README.md",
    ]


def _local_link(document: Path, target: str) -> tuple[Path, str] | None:
    # Release notes also render on GitHub Releases, so their links may be absolute.
    prefix = "https://github.com/luke-tangh/audux/blob/main/"
    link = urlsplit(target.strip().strip("<>"))
    if target.startswith(prefix):
        path = REPOSITORY_ROOT / unquote(link.path.split("/blob/main/", 1)[1])
    elif link.scheme or link.netloc:
        return None
    else:
        path = document.parent / unquote(link.path) if link.path else document
    return path.resolve(), unquote(link.fragment)


def _heading_ids(document: Path) -> set[str]:
    text = document.read_text(encoding="utf-8")
    headings = re.findall(r"(?m)^#{1,6} +(.+)$", text)
    anchors: set[str] = set()
    for heading in headings:
        base = re.sub(r"[^\w -]", "", heading.strip().lower()).replace(" ", "-")
        slug = base
        n = 0
        while slug in anchors:
            n += 1
            slug = f"{base}-{n}"
        anchors.add(slug)
    return anchors


def test_localized_documentation_has_matching_reader_oriented_sections() -> None:
    expected_sections = {
        "user-guide",
        "reference",
        "contributing",
        "project",
        "releases",
        "history",
    }

    assert (DOCS_ROOT / "README.md").is_file()
    for localized_root in LOCALIZED_ROOTS.values():
        assert (localized_root / "README.md").is_file()
        assert expected_sections == {
            path.name for path in localized_root.iterdir() if path.is_dir()
        }
        for section in expected_sections:
            assert (localized_root / section / "README.md").is_file()

    english_files = {path.relative_to(EN_ROOT) for path in EN_ROOT.rglob("*.md")}
    chinese_files = {path.relative_to(ZH_CN_ROOT) for path in ZH_CN_ROOT.rglob("*.md")}
    assert english_files == chinese_files


def test_legacy_chinese_document_paths_are_empty() -> None:
    legacy_paths = {
        "building.md",
        "compatibility.md",
        "configuration.md",
        "data-and-security.md",
        "development.md",
        "getting-started.md",
        "release-checklist.md",
        "releases",
        "roadmap.md",
        "security-advisories.md",
        "troubleshooting.md",
    }

    assert not legacy_paths.intersection(path.name for path in DOCS_ROOT.iterdir())
    assert not (REPOSITORY_ROOT / "PRD.md").exists()


def test_localized_pages_link_to_their_index_and_counterpart() -> None:
    for locale, localized_root in LOCALIZED_ROOTS.items():
        documents = list(localized_root.rglob("*.md"))
        assert documents
        for document in documents:
            text = document.read_text(encoding="utf-8")
            other = ZH_CN_ROOT if locale == "en" else EN_ROOT
            label = "简体中文" if locale == "en" else "English"
            target = other / document.relative_to(localized_root)
            links = {
                caption: _local_link(document, href)
                for caption, href in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", text)
            }
            assert links.get(label) == (target, ""), document
            if document.name != "README.md":
                home = (
                    "English documentation home" if locale == "en" else "中文文档首页"
                )
                assert links.get(home) == (localized_root / "README.md", ""), document
                assert (document.parent / "README.md", "") in links.values(), document


def test_project_markdown_relative_links_resolve() -> None:
    broken_links: list[str] = []

    for document in _project_markdown_files():
        for raw_target in MARKDOWN_LINK.findall(document.read_text(encoding="utf-8")):
            target = raw_target.strip().strip("<>")
            destination = _local_link(document, target)
            if destination is None:
                continue
            resolved, fragment = destination
            if not resolved.exists() or (
                fragment
                and resolved.suffix == ".md"
                and fragment not in _heading_ids(resolved)
            ):
                broken_links.append(
                    f"{document.relative_to(REPOSITORY_ROOT)} -> {target}"
                )

    assert broken_links == []
