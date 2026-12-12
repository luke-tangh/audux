import build_third_party_notices
from build_third_party_notices import PackageNotice, render_notices


def test_render_notices_is_deterministic_and_deduplicates_license_texts() -> None:
    packages = [
        PackageNotice("npm", "zeta", "2.0", "MIT", ("shared license",)),
        PackageNotice("Python", "Alpha", "1.0", "MIT", ("shared license",)),
        PackageNotice("npm", "missing", "3.0", "Apache-2.0", ()),
    ]

    rendered = render_notices(packages)

    assert rendered.index("[npm] missing") < rendered.index("[npm] zeta")
    assert rendered.index("[npm] zeta") < rendered.index("[Python] Alpha")
    assert rendered.count("shared license") == 1
    assert "PACKAGES WITHOUT A BUNDLED LICENSE FILE" in rendered
    assert "[npm] missing 3.0" in rendered


def test_build_notices_separates_lite_and_companion_dependencies(tmp_path, monkeypatch):
    for name in ("npm", "python"):
        monkeypatch.setattr(
            build_third_party_notices, f"{name}_notices",
            lambda name=name: [PackageNotice(name, "example", "1", "MIT", ("notice",))],
        )
    for include_npm in (False, True):
        result = build_third_party_notices.build_notices(
            tmp_path / "notices", include_python=True, include_npm=include_npm
        ).read_text(encoding="utf-8")
        assert "[python] example" in result
        assert ("[npm] example" in result) == include_npm
