"""Offline tests for ops/dailies_index.py (Wave 3 Slice 19).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import json
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import pytest

from animepipe.ops.dailies_index import (
    DailiesIndexResult,
    DailiesShotEntry,
    build_dailies_index,
)

WORKSPACE_TOKEN = "/work" "space/"


def _write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _receipt(
    shot_id: str,
    stage: str,
    outputs: list[Any],
    *,
    passed: bool = True,
    errors: list[str] | None = None,
    ts: str = "2026-12-20T09:00:00Z",
) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": f"hash-{shot_id}-{stage}",
        "output_paths": outputs,
        "output_hashes": ["0" * 64] * len(outputs),
        "stochastic": False,
        "passed": passed,
        "errors": errors or [],
        "cost_usd": 0.0,
        "timestamp_utc": ts,
    }


def _canonical(runs: Path, shot: str, stage: str, outputs: list[Any], **kw: Any) -> Path:
    return _write(runs / "receipts" / shot / f"{stage}.receipt.json", _receipt(shot, stage, outputs, **kw))


def _entry(result: DailiesIndexResult, shot_id: str) -> DailiesShotEntry:
    return next(s for s in result.shots if s.shot_id == shot_id)


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        for k, v in attrs:
            self.attrs.append((k, v or ""))
            if k in ("href", "src"):
                self.urls.append(v or "")


def _pages(out: Path) -> tuple[str, str]:
    return (out / "dailies.md").read_text(encoding="utf-8"), (out / "dailies.html").read_text(encoding="utf-8")


def _md_links(md: str) -> list[str]:
    return [unquote(m) for m in re.findall(r"\]\(<([^>]*)>\)", md)]


@pytest.fixture
def run(tmp_path: Path) -> Path:
    runs = tmp_path / "ws" / "runs"
    for shot, stage in (("shot_a", "puppet_2d"), ("shot_b", "skinning")):
        _touch(runs / shot / stage / f"{shot}.mp4")
        _canonical(runs, shot, stage, [f"{shot}/{stage}/{shot}.mp4"])
        _touch(runs / shot / "post" / f"{shot}_post.mp4")
        _canonical(runs, shot, "post", [f"{shot}/post/{shot}_post.mp4"])
    return runs


# --------------------------------------------------------------------------- #
# Basics
# --------------------------------------------------------------------------- #
def test_builds_markdown_and_html_with_all_shots(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    assert isinstance(result, DailiesIndexResult)
    assert result.markdown_path == "dailies.md" and result.html_path == "dailies.html"
    assert [s.shot_id for s in result.shots] == ["shot_a", "shot_b"]
    assert result.shot_count == 2
    md, page = _pages(out)
    assert md.startswith("# animepipe Dailies\n")
    assert page.startswith("<!DOCTYPE html>")
    assert _entry(result, "shot_a").clips == ("../runs/shot_a/post/shot_a_post.mp4", "../runs/shot_a/puppet_2d/shot_a.mp4")
    assert _entry(result, "shot_a").stages == ("post", "puppet_2d")
    assert result.counts() == {"shots": 2, "PASS": 2, "WARN": 0, "FAIL": 0, "keepers": 0}
    assert json.dumps(result.to_dict())


def test_custom_title_and_creates_output_dir(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "nested" / "deep" / "index"
    result = build_dailies_index(run, out, title="Review Index")
    assert result.title == "Review Index"
    md, page = _pages(out)
    assert "# Review Index" in md and "<title>Review Index</title>" in page


def test_empty_runs_dir_writes_empty_index(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    out = tmp_path / "dailies"
    result = build_dailies_index(runs, out)
    assert result.shots == ()
    md, page = _pages(out)
    assert "(no shots)" in md and "No shots found." in page


def test_missing_runs_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(NotADirectoryError):
        build_dailies_index(tmp_path / "missing", tmp_path / "dailies")


def test_output_dir_that_is_a_file_raises(run: Path, tmp_path: Path) -> None:
    target = _touch(tmp_path / "file")
    with pytest.raises(NotADirectoryError):
        build_dailies_index(run, target)


def test_non_string_title_raises(run: Path, tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        build_dailies_index(run, tmp_path / "dailies", title=cast(Any, 5))


# --------------------------------------------------------------------------- #
# Canonical receipt precedence and tie-breaking
# --------------------------------------------------------------------------- #
def test_canonical_receipt_beats_fallback_copy_even_if_fallback_sorts_first(run: Path, tmp_path: Path) -> None:
    # "aaa/..." sorts before "receipts/...", so sorted-order alone would pick the fallback.
    _touch(run / "shot_a" / "post" / "fallback_post.mp4")
    _write(run / "aaa" / "post.receipt.json", _receipt("shot_a", "post", ["shot_a/post/fallback_post.mp4"], passed=False))
    result = build_dailies_index(run, tmp_path / "ws" / "dailies")
    a = _entry(result, "shot_a")
    assert "../runs/shot_a/post/shot_a_post.mp4" in a.clips
    assert "../runs/shot_a/post/fallback_post.mp4" not in a.clips
    assert a.qa_status == "PASS"
    assert "aaa/post.receipt.json" in result.skipped_receipts


def test_fallback_receipt_used_when_no_canonical_receipt(run: Path, tmp_path: Path) -> None:
    _touch(run / "shot_c" / "post" / "shot_c_post.mp4")
    _write(run / "shot_c" / "post.receipt.json", _receipt("shot_c", "post", ["shot_c/post/shot_c_post.mp4"]))
    result = build_dailies_index(run, tmp_path / "ws" / "dailies")
    assert _entry(result, "shot_c").clips == ("../runs/shot_c/post/shot_c_post.mp4",)


def test_duplicate_canonical_receipt_first_sorted_path_wins(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _touch(runs / "shot_a" / "post" / "first.mp4")
    _touch(runs / "shot_a" / "post" / "second.mp4")
    _write(runs / "receipts" / "post.receipt.json", _receipt("shot_a", "post", ["shot_a/post/first.mp4"]))
    _write(runs / "receipts" / "shot_a" / "post.receipt.json", _receipt("shot_a", "post", ["shot_a/post/second.mp4"]))
    result = build_dailies_index(runs, tmp_path / "dailies")
    assert _entry(result, "shot_a").clips == ("../runs/shot_a/post/first.mp4",)
    assert result.skipped_receipts == ("receipts/shot_a/post.receipt.json",)


def test_nested_runs_store_is_canonical(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    runs = ws / "runs"
    _touch(runs / "shot_a" / "post" / "canonical.mp4")
    _canonical(runs, "shot_a", "post", ["shot_a/post/canonical.mp4"])
    _touch(runs / "shot_a" / "post" / "stale.mp4")
    _write(ws / "a_old" / "post.receipt.json", _receipt("shot_a", "post", ["shot_a/post/stale.mp4"]))
    _write(
        ws / "keepers" / "shot_a_keeper_handoff.json",
        {"shot_id": "shot_a", "output_path": "keepers/x.mp4", "sha256": "0" * 64},
    )
    result = build_dailies_index(ws, ws / "index")
    a = _entry(result, "shot_a")
    assert a.clips == ("../runs/shot_a/post/canonical.mp4",)
    assert a.keeper_status == "KEEPER"


def test_nested_store_sibling_keepers_found_when_scanning_runs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    runs = ws / "runs"
    _touch(runs / "shot_a" / "post" / "a.mp4")
    _canonical(runs, "shot_a", "post", ["shot_a/post/a.mp4"])
    _write(ws / "keepers" / "shot_a_keeper_handoff.json", {"shot_id": "shot_a"})
    result = build_dailies_index(runs, ws / "index")
    a = _entry(result, "shot_a")
    assert a.keeper_status == "KEEPER"
    assert a.keeper_handoff == "../keepers/shot_a_keeper_handoff.json"


def test_malformed_receipt_is_skipped(run: Path, tmp_path: Path) -> None:
    _write(run / "receipts" / "shot_a" / "broken.receipt.json", {"shot_id": "shot_a"})
    (run / "receipts" / "shot_b" / "bad.receipt.json").write_text("{not json", encoding="utf-8")
    result = build_dailies_index(run, tmp_path / "ws" / "dailies")
    assert result.skipped_receipts == ("receipts/shot_a/broken.receipt.json", "receipts/shot_b/bad.receipt.json")
    md, page = _pages(tmp_path / "ws" / "dailies")
    assert "Skipped or Duplicate Receipts" in md and "Skipped or Duplicate Receipts" in page


def test_symlinked_receipts_are_ignored(run: Path, tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside" / "receipts" / "shot_z" / "post.receipt.json", _receipt("shot_z", "post", []))
    (run / "receipts" / "shot_z").symlink_to(outside.parent, target_is_directory=True)
    result = build_dailies_index(run, tmp_path / "ws" / "dailies")
    assert "shot_z" not in [s.shot_id for s in result.shots]


# --------------------------------------------------------------------------- #
# QA badges
# --------------------------------------------------------------------------- #
def test_qa_report_badges_pass_warn_fail(run: Path, tmp_path: Path) -> None:
    _touch(run / "shot_c" / "post" / "c.mp4")
    _canonical(run, "shot_c", "post", ["shot_c/post/c.mp4"])
    _write(run / "shot_a" / "qa.json", {"command": "qa", "passed": True, "clip": {"passed": True, "warnings": []}})
    _write(run / "shot_b" / "qa.json", {"command": "qa", "passed": True, "clip": {"passed": True, "warnings": ["dark"]}})
    _write(run / "shot_c" / "shot_c_qa.json", {"passed": False, "warnings": []})
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    assert _entry(result, "shot_a").qa_status == "PASS"
    assert _entry(result, "shot_b").qa_status == "WARN"
    assert _entry(result, "shot_c").qa_status == "FAIL"
    assert _entry(result, "shot_b").qa_source == "../runs/shot_b/qa.json"
    _, page = _pages(out)
    assert 'class="badge badge-warn">WARN<' in page and 'class="badge badge-fail">FAIL<' in page


def test_receipt_status_used_without_qa_report(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _canonical(runs, "shot_f", "post", [], passed=False)
    _canonical(runs, "shot_w", "post", [], errors=["loudness off"])
    _canonical(runs, "shot_p", "post", [])
    result = build_dailies_index(runs, tmp_path / "dailies")
    assert _entry(result, "shot_f").qa_status == "FAIL"
    assert _entry(result, "shot_w").qa_status == "WARN"
    assert _entry(result, "shot_p").qa_status == "PASS"
    assert _entry(result, "shot_p").qa_source == "receipts"


def test_qa_report_overrides_receipt_status(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _canonical(runs, "shot_f", "post", [], passed=False)
    _write(runs / "qa" / "shot_f.json", {"shot_id": "shot_f", "passed": True})
    result = build_dailies_index(runs, tmp_path / "dailies")
    assert _entry(result, "shot_f").qa_status == "PASS"


# --------------------------------------------------------------------------- #
# Contact sheets, keepers, reels
# --------------------------------------------------------------------------- #
def test_contact_sheets_collected_from_disk_and_receipts(run: Path, tmp_path: Path) -> None:
    _touch(run / "shot_a" / "post" / "shot_a_contact_sheet.png")
    _touch(run / "shot_b" / "post" / "sheet_b.png")
    _canonical(run, "shot_b", "qa_sheet", ["shot_b/post/sheet_b.png"])
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    assert _entry(result, "shot_a").contact_sheets == ("../runs/shot_a/post/shot_a_contact_sheet.png",)
    assert _entry(result, "shot_b").contact_sheets == ("../runs/shot_b/post/sheet_b.png",)
    _, page = _pages(out)
    assert '<img class="sheet" src="../runs/shot_a/post/shot_a_contact_sheet.png"' in page


def test_keeper_status_from_handoff(run: Path, tmp_path: Path) -> None:
    _write(run / "keepers" / "shot_b_keeper_handoff.json", {"shot_id": "shot_b"})
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    assert _entry(result, "shot_b").keeper_status == "KEEPER"
    assert _entry(result, "shot_a").keeper_status == "-"
    md, page = _pages(out)
    assert "[KEEPER](<../runs/keepers/shot_b_keeper_handoff.json>)" in md
    assert 'href="../runs/keepers/shot_b_keeper_handoff.json"' in page


def test_dailies_reel_with_recorded_absolute_path_is_relocated(run: Path, tmp_path: Path) -> None:
    dailies = tmp_path / "ws" / "dailies"
    _touch(dailies / "dailies_reel.mp4")
    _write(
        dailies / "dailies.receipt.json",
        _receipt("dailies_reel", "dailies", ["/original/location/ws/dailies/dailies_reel.mp4",
                                             "/original/location/ws/dailies/sequence.json"]),
    )
    result = build_dailies_index(tmp_path / "ws", dailies)
    assert result.reels == ("dailies_reel.mp4",)
    assert "dailies_reel" not in [s.shot_id for s in result.shots]
    md, page = _pages(dailies)
    assert "/original/" not in md + page


def test_external_output_is_labelled_not_linked(run: Path, tmp_path: Path) -> None:
    outside = _touch(tmp_path / "elsewhere" / "clip.mp4")
    _canonical(run, "shot_a", "skinning", [str(outside)])
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    assert "<external>" in _entry(result, "shot_a").clips
    md, page = _pages(out)
    assert "elsewhere" not in md + page


# --------------------------------------------------------------------------- #
# HTML escaping (XSS safety)
# --------------------------------------------------------------------------- #
XSS = '<script>alert("x")</script>'


def test_html_escapes_title_and_shot_ids(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    shot = 'shot_"<img src=x onerror=alert(1)>'
    _canonical(runs, shot, "post", [])
    _canonical(runs, XSS, "post", [])
    out = tmp_path / "dailies"
    build_dailies_index(runs, out, title=XSS + "'&")
    md, page = _pages(out)
    parser = _Links()
    parser.feed(page)
    assert "script" not in parser.tags and "img" not in parser.tags
    assert not any(k.startswith("on") for k, _ in parser.attrs)
    assert "<script>" not in page and "<script>" not in md
    assert "&lt;script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_html_escapes_file_names_in_links(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    name = 'a"><script>alert(1)</script>.mp4'
    _touch(runs / "shot_a" / "post" / name)
    _canonical(runs, "shot_a", "post", [f"shot_a/post/{name}"])
    out = tmp_path / "dailies"
    build_dailies_index(runs, out)
    _, page = _pages(out)
    parser = _Links()
    parser.feed(page)
    assert "script" not in parser.tags
    assert "<script>" not in page
    assert parser.urls and all((out / unquote(u)).resolve().is_file() for u in parser.urls)


# --------------------------------------------------------------------------- #
# Relative links and portability
# --------------------------------------------------------------------------- #
def test_all_links_are_relative_and_resolve(run: Path, tmp_path: Path) -> None:
    _touch(run / "shot_a" / "post" / "shot_a contact_sheet.png")
    out = tmp_path / "ws" / "index"
    build_dailies_index(run, out)
    md, page = _pages(out)
    parser = _Links()
    parser.feed(page)
    links = parser.urls + _md_links(md)
    assert links
    for link in links:
        assert not link.startswith(("/", "file:", "http:", "https:", "//"))
        assert (out / unquote(link)).resolve().exists(), link
    assert "%20" in page


def test_zero_workspace_or_absolute_paths_in_outputs(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "ws" / "dailies"
    result = build_dailies_index(run, out)
    md, page = _pages(out)
    blob = md + page + json.dumps(result.to_dict())
    assert WORKSPACE_TOKEN not in blob
    assert str(tmp_path) not in blob
    assert "file://" not in blob


def test_output_inside_runs_dir_uses_relative_links(run: Path) -> None:
    out = run / "dailies_index"
    result = build_dailies_index(run, out)
    assert _entry(result, "shot_a").clips[0].startswith("../shot_a/")


def test_no_external_cdn_or_scripts(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "ws" / "dailies"
    build_dailies_index(run, out)
    _, page = _pages(out)
    parser = _Links()
    parser.feed(page)
    assert "script" not in parser.tags and "link" not in parser.tags
    assert "http://" not in page and "https://" not in page and "@import" not in page
    assert "#0f172a" in page  # dark slate background


def test_moved_workspace_gives_identical_output(run: Path, tmp_path: Path) -> None:
    out1 = tmp_path / "ws" / "dailies"
    build_dailies_index(run, out1)
    before = _pages(out1)
    moved = tmp_path / "moved_copy"
    shutil.copytree(tmp_path / "ws", moved)
    shutil.rmtree(tmp_path / "ws")
    out2 = moved / "dailies"
    build_dailies_index(moved / "runs", out2)
    assert _pages(out2) == before


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
def test_repeated_runs_are_byte_identical(run: Path, tmp_path: Path) -> None:
    _write(run / "shot_b" / "qa.json", {"passed": True, "warnings": ["w"]})
    _write(run / "keepers" / "shot_a_keeper_handoff.json", {"shot_id": "shot_a"})
    _touch(run / "shot_a" / "contact-sheet.jpg")
    out = tmp_path / "ws" / "dailies"
    r1 = build_dailies_index(run, out)
    p1 = [(out / n).read_bytes() for n in ("dailies.md", "dailies.html")]
    r2 = build_dailies_index(run, out)
    p2 = [(out / n).read_bytes() for n in ("dailies.md", "dailies.html")]
    assert p1 == p2
    assert r1 == r2
    assert sorted(p.name for p in out.iterdir()) == ["dailies.html", "dailies.md"]


def test_relative_runs_dir_argument_matches_absolute(run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_a = tmp_path / "ws" / "d_abs"
    build_dailies_index(run, out_a)
    monkeypatch.chdir(tmp_path)
    out_r = tmp_path / "ws" / "d_rel"
    build_dailies_index(Path("ws") / "runs", out_r)
    # Different output folders shift "../" prefixes identically, so compare after normalising the folder name.
    a = [t.replace("d_abs", "D") for t in _pages(out_a)]
    b = [t.replace("d_rel", "D") for t in _pages(out_r)]
    assert a == b


def test_real_smoke_run_if_present(tmp_path: Path) -> None:
    smoke = Path(__file__).resolve().parents[1] / "runs" / "v0_smoke_clean"
    if not smoke.is_dir():
        pytest.skip("smoke run not present")
    copy = tmp_path / "smoke"
    shutil.copytree(smoke, copy)
    out = tmp_path / "index"
    result = build_dailies_index(copy, out)
    assert result.shot_count == 3
    assert sum(1 for s in result.shots if s.keeper_status == "KEEPER") == 1
    assert result.reels == ("../smoke/dailies/dailies_reel.mp4",)
    md, page = _pages(out)
    assert WORKSPACE_TOKEN not in md + page
