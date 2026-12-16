"""Tests for the link checker. Run: `uv run --no-project --with pytest pytest tools/docs`."""

from __future__ import annotations

from pathlib import Path

import check_links as cl
import pytest


def test_extract_finds_inline_images_references_and_html_links() -> None:
    text = (
        "See [the guide](docs/guide.md#setup) and [![Badge](https://img.example/b.svg)](LICENSE).\n"
        "[ref]: https://example.org/ref\n"
        '<a href="docs/other.md">other</a>\n'
    )
    targets = [target for _, target in cl.extract(text)]
    assert targets == [
        "docs/guide.md#setup",
        "https://img.example/b.svg",
        "LICENSE",
        "https://example.org/ref",
        "docs/other.md",
    ]


def test_extract_skips_fenced_and_inline_code() -> None:
    text = "Use `[x](not-a-link.md)` here.\n```\n[y](also-not.md)\n```\n[z](real.md)\n"
    assert [target for _, target in cl.extract(text)] == ["real.md"]


def test_extract_reports_line_numbers() -> None:
    text = "one\ntwo [a](a.md)\nthree\n"
    assert cl.extract(text) == [(2, "a.md")]


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("Load test", "load-test"),
        ("API reference (OpenAPI)", "api-reference-openapi"),
        ("What `stays` here?", "what-stays-here"),
        ("Hosted: one box", "hosted-one-box"),
    ],
)
def test_slugify_matches_github_style(heading: str, anchor: str) -> None:
    assert cl.slugify(heading) == anchor


def test_headings_numbers_repeated_headings() -> None:
    text = "# Title\n## Notes\n## Notes\n```\n# not a heading\n```\n"
    assert cl.headings(text) == {"title", "notes", "notes-1"}


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "page.md").write_text("# Page\n\n## Part one\n", encoding="utf-8")
    (tmp_path / "docs" / "ok.md").write_text("[up](page.md#part-one)\n", encoding="utf-8")
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "private.md").write_text("secret\n", encoding="utf-8")
    cl.anchors_of.cache_clear()
    return tmp_path


def test_relative_link_to_existing_file_and_anchor_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert cl.check_relative(root / "docs" / "ok.md", "page.md#part-one", root) is None


def test_missing_file_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    message = cl.check_relative(root / "docs" / "ok.md", "gone.md", root)
    assert message == "target does not exist"


def test_missing_anchor_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    message = cl.check_relative(root / "docs" / "ok.md", "page.md#nowhere", root)
    assert message == "no heading for the anchor #nowhere"


def test_private_folder_is_reported_even_when_it_exists(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    message = cl.check_relative(root / "docs" / "ok.md", "../notes/private.md", root)
    assert message == "points into a private folder"


def test_link_outside_the_repository_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    message = cl.check_relative(root / "docs" / "ok.md", "../../elsewhere.md", root)
    assert message == "points outside the repository"


def test_link_to_a_folder_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert cl.check_relative(root / "docs" / "ok.md", ".", root) == "points at a folder; link to a file"


def test_check_files_reports_problems_with_file_and_line(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    bad = root / "README.md"
    bad.write_text("intro\n\n[broken](docs/none.md)\n[mail](mailto:a@example.org)\n", encoding="utf-8")
    problems, warnings = cl.check_files([bad], root, offline=True)
    assert [(p.path, p.line, p.target) for p in problems] == [("README.md", 3, "docs/none.md")]
    assert warnings == []


def test_offline_mode_skips_external_links(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text("[site](https://example.invalid/page)\n", encoding="utf-8")
    problems, _ = cl.check_files([page], root, offline=True)
    assert problems == []


def test_external_failure_status_is_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text("[gone](https://example.org/gone)\n", encoding="utf-8")
    monkeypatch.setattr(cl, "probe", lambda url: (404, ""))
    problems, _ = cl.check_files([page], root, offline=False)
    assert [p.message for p in problems] == ["answered 404"]


def test_rate_limited_external_link_is_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text("[busy](https://example.org/busy)\n", encoding="utf-8")
    monkeypatch.setattr(cl, "probe", lambda url: (429, ""))
    problems, warnings = cl.check_files([page], root, offline=False)
    assert problems == []
    assert len(warnings) == 1


def test_each_external_url_is_probed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text("[a](https://example.org/x) and [b](https://example.org/x)\n", encoding="utf-8")
    calls: list[str] = []

    def fake(url: str) -> tuple[int, str]:
        calls.append(url)
        return 200, ""

    monkeypatch.setattr(cl, "probe", fake)
    cl.check_files([page], root, offline=False)
    assert calls == ["https://example.org/x"]


def test_the_real_readme_and_docs_have_no_broken_internal_links() -> None:
    problems, _ = cl.check_files(cl.default_files(cl.REPO), cl.REPO, offline=True)
    assert problems == [], "\n".join(str(p) for p in problems)


def test_own_repository_blob_link_is_checked_against_the_checkout(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text(
        f"[ok]({cl.OWN_REPO}blob/main/docs/page.md#part-one) "
        f"[gone]({cl.OWN_REPO}blob/main/docs/none.md)\n",
        encoding="utf-8",
    )
    problems, _ = cl.check_files([page], root, offline=True)
    assert [p.target for p in problems] == [f"{cl.OWN_REPO}blob/main/docs/none.md"]


def test_own_repository_tree_link_needs_a_folder(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    page = root / "README.md"
    page.write_text(f"[docs]({cl.OWN_REPO}tree/main/docs) [x]({cl.OWN_REPO}tree/main/nope)\n", encoding="utf-8")
    problems, _ = cl.check_files([page], root, offline=True)
    assert [p.target for p in problems] == [f"{cl.OWN_REPO}tree/main/nope"]


def test_other_github_links_are_still_external(tmp_path: Path) -> None:
    assert cl.own_repo_path("https://github.com/someone/else/blob/main/x.md") is None
    assert cl.own_repo_path(f"{cl.OWN_REPO}pull/1") is None
