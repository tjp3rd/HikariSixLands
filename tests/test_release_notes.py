"""Offline tests for ops/release_notes.py (Wave 7 Slice 6).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.release_notes as rn
from animepipe.ops.release_notes import (
    ReleaseDiff,
    ReleaseNotes,
    ReleaseNotesError,
    build_release_notes,
    diff_release_manifests,
    render_release_notes_markdown,
)
from animepipe.ops.release_packager import ReleaseManifest
from animepipe.ops.snapshot_verify import build_snapshot_inventory
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"


def _f(path: str, ch: str = "a", size: int | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"path": path, "sha256": ch * 64}
    if size is not None:
        entry["size_bytes"] = size
    return entry


def _before() -> dict[str, Any]:
    return {
        "format": "animepipe-release-package",
        "release_id": "v1.4",
        "version": 1,
        "files": [
            _f("animepipe/cli.py", "a"),
            _f("animepipe/ops/gc.py", "b"),
            _f("animepipe/ops/keeper.py", "c"),
            _f("docs/INDEX.md", "d"),
        ],
        "commands": ["gc", "doctor", "keeper"],
    }


def _after() -> dict[str, Any]:
    return {
        "format": "animepipe-release-package",
        "release_id": "v1.5",
        "version": 1,
        "files": [
            _f("animepipe/cli.py", "e"),
            _f("animepipe/ops/keeper.py", "c"),
            _f("animepipe/ops/release_notes.py", "f"),
            _f("docs/INDEX.md", "d"),
            _f("tests/test_release_notes.py", "1"),
        ],
        "commands": ["gc", "keeper", "release-notes"],
    }


def _write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# Exports and structure
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in ("ReleaseDiff", "build_release_notes", "diff_release_manifests"):
        assert name in rn.__all__
        assert hasattr(rn, name)
    assert rn.__all__ == sorted(rn.__all__)


def test_release_diff_is_frozen_with_required_fields() -> None:
    diff = diff_release_manifests(_before(), _after())
    names = [f.name for f in dataclasses.fields(ReleaseDiff)]
    assert names == [
        "from_version",
        "to_version",
        "added_files",
        "removed_files",
        "modified_files",
        "unchanged_count",
        "added_commands",
        "removed_commands",
        "added_modules",
        "removed_modules",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        diff.unchanged_count = 5


def test_diff_added_removed_modified_files_modules_commands() -> None:
    diff = diff_release_manifests(_before(), _after())
    assert diff.from_version == "v1.4"
    assert diff.to_version == "v1.5"
    assert diff.added_files == ("animepipe/ops/release_notes.py", "tests/test_release_notes.py")
    assert diff.removed_files == ("animepipe/ops/gc.py",)
    assert diff.modified_files == ("animepipe/cli.py",)
    assert diff.unchanged_count == 2
    assert diff.added_modules == ("animepipe.ops.release_notes",)
    assert diff.removed_modules == ("animepipe.ops.gc",)
    assert diff.added_commands == ("release-notes",)
    assert diff.removed_commands == ("doctor",)
    assert diff.has_changes is True


def test_to_dict_is_json_serializable_and_lists() -> None:
    diff = diff_release_manifests(_before(), _after())
    doc = diff.to_dict()
    assert doc["added_files"] == ["animepipe/ops/release_notes.py", "tests/test_release_notes.py"]
    assert doc["unchanged_count"] == 2
    assert doc["has_changes"] is True
    assert json.loads(json.dumps(doc)) == doc
    notes = build_release_notes(_before(), _after())
    ndoc = notes.to_dict()
    assert ndoc["diff"] == doc
    assert ndoc["markdown"] == notes.markdown
    assert json.loads(json.dumps(ndoc)) == ndoc


def test_identical_manifests_report_no_changes() -> None:
    notes = build_release_notes(_before(), _before())
    d = notes.diff
    assert d.added_files == d.removed_files == d.modified_files == ()
    assert d.added_modules == d.removed_modules == ()
    assert d.added_commands == d.removed_commands == ()
    assert d.unchanged_count == 4
    assert d.has_changes is False
    assert "No changes between the two manifests." in notes.markdown


def test_empty_manifests() -> None:
    d = diff_release_manifests({}, {})
    assert d.unchanged_count == 0
    assert d.from_version == d.to_version == "unspecified"
    assert d.has_changes is False


# --------------------------------------------------------------------------- #
# Determinism and sorting
# --------------------------------------------------------------------------- #
def test_deterministic_sorting_independent_of_input_order() -> None:
    b = _before()
    a = _after()
    b["files"] = list(reversed(b["files"]))
    a["files"] = list(reversed(a["files"]))
    b["commands"] = list(reversed(b["commands"]))
    a["commands"] = list(reversed(a["commands"]))
    first = build_release_notes(_before(), _after())
    second = build_release_notes(b, a)
    assert first == second
    assert first.markdown == second.markdown
    for seq in (
        second.diff.added_files,
        second.diff.removed_files,
        second.diff.modified_files,
    ):
        assert list(seq) == sorted(seq)


def test_many_files_sorted() -> None:
    b = {"files": [_f(f"animepipe/m{i:02d}.py", "a") for i in range(20)]}
    a = {"files": [_f(f"animepipe/n{i:02d}.py", "b") for i in range(20, 0, -1)]}
    d = diff_release_manifests(b, a)
    assert list(d.added_files) == sorted(d.added_files)
    assert list(d.removed_files) == sorted(d.removed_files)
    assert list(d.added_modules) == sorted(d.added_modules)
    assert len(d.added_files) == 20 and len(d.removed_files) == 20


# --------------------------------------------------------------------------- #
# Manifest shapes
# --------------------------------------------------------------------------- #
def test_files_as_mapping_and_string_list() -> None:
    b = {"files": {"a.txt": "a" * 64, "b.txt": {"sha256": "b" * 64}}}
    a = {"files": {"a.txt": "c" * 64, "c.txt": None}}
    d = diff_release_manifests(b, a)
    assert d.modified_files == ("a.txt",)
    assert d.removed_files == ("b.txt",)
    assert d.added_files == ("c.txt",)
    d2 = diff_release_manifests({"files": ["x.txt", "y.txt"]}, {"files": ["y.txt", "z.txt"]})
    assert d2.added_files == ("z.txt",)
    assert d2.removed_files == ("x.txt",)
    assert d2.unchanged_count == 1


def test_size_only_change_detected_without_digests() -> None:
    b = {"files": [{"path": "a.txt", "size_bytes": 3}, {"path": "b.txt", "size_bytes": 4}]}
    a = {"files": [{"path": "a.txt", "size_bytes": 9}, {"path": "b.txt", "size_bytes": 4}]}
    d = diff_release_manifests(b, a)
    assert d.modified_files == ("a.txt",)
    assert d.unchanged_count == 1


def test_digest_case_insensitive() -> None:
    d = diff_release_manifests({"files": [_f("a.txt", "a")]}, {"files": [_f("a.txt", "A")]})
    assert d.modified_files == ()
    assert d.unchanged_count == 1


def test_explicit_modules_and_cli_commands_and_object_entries() -> None:
    b = {"modules": ["animepipe.a", "animepipe.b"], "cli_commands": [{"name": "one"}, "two"]}
    a = {"modules": ["animepipe.b", "animepipe.c"], "cli_commands": ["two", {"name": "three"}]}
    d = diff_release_manifests(b, a)
    assert d.added_modules == ("animepipe.c",)
    assert d.removed_modules == ("animepipe.a",)
    assert d.added_commands == ("three",)
    assert d.removed_commands == ("one",)


def test_init_files_map_to_package_and_non_package_files_ignored() -> None:
    b = {"files": []}
    a = {
        "files": [
            "animepipe/ops/__init__.py",
            "animepipe/__init__.py",
            "tests/test_x.py",
            "animepipe/contract/schemas/x.json",
            "animepipe/bad-name.py",
        ]
    }
    d = diff_release_manifests(b, a)
    assert d.added_modules == ("animepipe", "animepipe.ops")


def test_version_label_sources() -> None:
    assert diff_release_manifests({"release_version": "1.0"}, {"version": "1.1"}).to_version == "1.1"
    assert diff_release_manifests({"release_version": "1.0"}, {}).from_version == "1.0"
    inv = {"format": "animepipe-snapshot-inventory", "version": 1, "files": []}
    assert diff_release_manifests(inv, inv).from_version == "unspecified"


def test_snapshot_inventory_object_and_release_manifest_object(tmp_path: Path) -> None:
    root_b = tmp_path / "b"
    root_a = tmp_path / "a"
    (root_b / "animepipe").mkdir(parents=True)
    (root_a / "animepipe").mkdir(parents=True)
    (root_b / "animepipe" / "x.py").write_bytes(b"one")
    (root_a / "animepipe" / "x.py").write_bytes(b"two")
    (root_a / "animepipe" / "y.py").write_bytes(b"new")
    inv_b = build_snapshot_inventory(root_b)
    inv_a = build_snapshot_inventory(root_a)
    d = diff_release_manifests(inv_b, inv_a)
    assert d.modified_files == ("animepipe/x.py",)
    assert d.added_files == ("animepipe/y.py",)
    assert d.added_modules == ("animepipe.y",)
    rm = ReleaseManifest(
        release_id="rel-1",
        safe_release_id="rel-1",
        files=({"path": "animepipe/x.py", "sha256": "a" * 64, "size_bytes": 1},),
        total_bytes=1,
    )
    d2 = diff_release_manifests(rm, rm)
    assert d2.from_version == "rel-1"
    assert d2.unchanged_count == 1


# --------------------------------------------------------------------------- #
# Path loading and symlink refusal
# --------------------------------------------------------------------------- #
def test_load_from_json_paths(tmp_path: Path) -> None:
    bp = _write(tmp_path / "before.json", _before())
    ap = _write(tmp_path / "after.json", _after())
    assert diff_release_manifests(bp, str(ap)) == diff_release_manifests(_before(), _after())
    assert diff_release_manifests(str(bp), _after()) == diff_release_manifests(_before(), _after())


def test_symlink_file_refused(tmp_path: Path) -> None:
    real = _write(tmp_path / "real.json", _before())
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(ReleaseNotesError, match="symlink"):
        diff_release_manifests(link, _after())
    with pytest.raises(ReleaseNotesError, match="symlink"):
        build_release_notes(_before(), str(link))


def test_symlink_ancestor_directory_refused(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_dir"
    _write(real_dir / "m.json", _before())
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ReleaseNotesError, match="symlink"):
        diff_release_manifests(link_dir / "m.json", _after())


def test_relative_path_symlink_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = _write(tmp_path / "real.json", _before())
    (tmp_path / "link.json").symlink_to(real)
    monkeypatch.chdir(tmp_path)
    assert diff_release_manifests("real.json", _after()).from_version == "v1.4"
    with pytest.raises(ReleaseNotesError, match="symlink"):
        diff_release_manifests("link.json", _after())


def test_bad_manifest_files(tmp_path: Path) -> None:
    with pytest.raises(ReleaseNotesError, match="does not exist"):
        diff_release_manifests(tmp_path / "missing.json", {})
    with pytest.raises(ReleaseNotesError, match="not a regular file"):
        diff_release_manifests(tmp_path, {})
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ReleaseNotesError, match="not valid"):
        diff_release_manifests(bad, {})
    lst = _write(tmp_path / "list.json", [1, 2])
    with pytest.raises(ReleaseNotesError, match="must be a mapping"):
        diff_release_manifests(lst, {})
    binary = tmp_path / "bin.json"
    binary.write_bytes(b"\xff\xfe")
    with pytest.raises(ReleaseNotesError, match="not valid"):
        diff_release_manifests(binary, {})


@pytest.mark.parametrize(
    "bad",
    [
        {"files": "a.txt"},
        {"files": [1]},
        {"files": [{"path": "/abs.txt"}]},
        {"files": [{"path": "../up.txt"}]},
        {"files": [{"path": "a/./b.txt"}]},
        {"files": [{"path": "a\\\\b.txt"}]},
        {"files": [{"path": ""}]},
        {"files": ["dup.txt", "dup.txt"]},
        {"files": [{"path": "a.txt", "sha256": "xyz"}]},
        {"files": [{"path": "a.txt", "size_bytes": -1}]},
        {"files": [{"path": "a.txt", "size_bytes": True}]},
        {"files": {"/abs.txt": None}},
        {"files": {"a.txt": 5}},
        {"modules": "animepipe.a"},
        {"modules": [""]},
        {"commands": [1]},
        {"release_id": ""},
        {"release_id": "a\nb"},
        42,
        None,
    ],
)
def test_invalid_manifests_rejected(bad: Any) -> None:
    with pytest.raises(ReleaseNotesError):
        diff_release_manifests(bad, {})
    with pytest.raises(ReleaseNotesError):
        diff_release_manifests({}, bad)


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #
def test_markdown_rendering_sections_and_counts() -> None:
    notes = build_release_notes(_before(), _after(), highlights=["Adds release notes"])
    md = notes.markdown
    assert isinstance(notes, ReleaseNotes)
    assert md.startswith("# animepipe v1.4 to v1.5 release notes\n")
    assert notes.title == "animepipe v1.4 to v1.5 release notes"
    assert "- From: `v1.4`" in md
    assert "- To: `v1.5`" in md
    assert "| Added files | 2 |" in md
    assert "| Removed files | 1 |" in md
    assert "| Modified files | 1 |" in md
    assert "| Unchanged files | 2 |" in md
    assert "## Highlights\n\n- Adds release notes" in md
    assert "## Added modules\n\n- `animepipe.ops.release_notes`" in md
    assert "## Removed commands\n\n- `doctor`" in md
    assert "## Modified files\n\n- `animepipe/cli.py`" in md
    assert md.endswith("\n") and not md.endswith("\n\n")
    order = [md.index(h) for h in ("## Summary", "## Highlights", "## Added modules", "## Added files")]
    assert order == sorted(order)


def test_markdown_custom_title_and_empty_sections() -> None:
    notes = build_release_notes(_before(), _before(), title="Custom Title")
    assert notes.title == "Custom Title"
    assert notes.markdown.startswith("# Custom Title\n")
    assert notes.markdown.count("_None_") == 7
    assert "## Highlights" not in notes.markdown
    assert notes.highlights == ()


def test_markdown_default_titles_without_versions() -> None:
    assert build_release_notes({}, {}).title == "animepipe release notes"
    assert build_release_notes({}, {"release_id": "v2"}).title == "animepipe v2 release notes"


def test_markdown_code_span_escaping() -> None:
    d = diff_release_manifests({"files": []}, {"files": ["we`ird.txt", "`lead.txt"]})
    md = render_release_notes_markdown(d)
    assert "- ``we`ird.txt``" in md
    assert "- `` `lead.txt ``" in md


def test_markdown_from_paths(tmp_path: Path) -> None:
    bp = _write(tmp_path / "b.json", _before())
    ap = _write(tmp_path / "a.json", _after())
    assert build_release_notes(bp, ap).markdown == build_release_notes(_before(), _after()).markdown


@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": ""},
        {"title": "a\nb"},
        {"title": 5},
        {"highlights": "single string"},
        {"highlights": [""]},
        {"highlights": [3]},
    ],
)
def test_invalid_options_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ReleaseNotesError):
        build_release_notes(_before(), _after(), **kwargs)


def test_render_rejects_non_diff() -> None:
    with pytest.raises(ReleaseNotesError):
        render_release_notes_markdown({})


def test_no_host_paths_in_output(tmp_path: Path) -> None:
    bp = _write(tmp_path / "b.json", _before())
    text = json.dumps(build_release_notes(bp, _after()).to_dict())
    assert str(tmp_path) not in text
    assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/release_notes.py", "tests/test_release_notes.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
        assert "encoding=" in text or rel.startswith("animepipe")
    mod = (root / "animepipe/ops/release_notes.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl", "subprocess"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "allow_paid=True" not in mod
    assert os.path.basename(rn.__file__) == "release_notes.py"
