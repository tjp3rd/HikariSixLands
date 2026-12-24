"""Tests for the read-only hygiene audit (Slice 19)."""

from __future__ import annotations

import dataclasses
import json
import socket
from pathlib import Path

import pytest

from fan_agent_mvp.config import ConfigError
from fan_agent_mvp.hygiene import HygieneReport, HygieneViolation, run_hygiene_audit

REPO_ROOT = Path(__file__).resolve().parents[1]

# Banned strings are built dynamically so this test file has no literal hits.
LEGACY = "anim" + "pipe"
KLING = "kling" + ".ai"
FAIRGROUND = "fairground" + ".tv"
SOLANA_F = "Solana" + " Foundation"
N8N = "n" + "8n"
ONEDRIVE = "One" + "Drive"
MOLTBOOK = "Molt" + "book"
VIRTUALS = "Virtuals" + " ACP"
FAKE_API_KEY = "sk-" + "Q7w8E9r0T1y2U3i4O5p6"
FAKE_GHP = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
FAKE_BEARER = "Bearer " + "abcDEF1234567890abcDEF1234"
FAKE_SEED = "seed phrase: " + " ".join(["apple", "river", "stone", "cloud"] * 3)
FAKE_PEM = (
    "-----BEGIN " + "PRIVATE KEY-----\n"
    + "\n".join(["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" + "BKcwggSjAgEAAoIBAQD"] * 3)
    + "\n-----END PRIVATE KEY-----\n"
)


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "fan_agent_mvp").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "tests").mkdir()
    (root / "fan_agent_mvp" / "app.py").write_text(
        "auto_post = False\nallow_paid: bool = False\nNAME = 'animepipe'\n", encoding="utf-8"
    )
    (root / "docs" / "GUIDE.md").write_text("# Guide\n\nanimepipe pipeline.\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", "utf-8")
    (root / "pyproject.toml").write_text("[project]\nname = 'fan-agent-mvp'\n", encoding="utf-8")
    return root


def codes(report: HygieneReport) -> set[str]:
    return {v.code for v in report.violations}


# ---------------------------------------------------------------------------
# Real repository
# ---------------------------------------------------------------------------


def test_real_repo_passes_cleanly() -> None:
    report = run_hygiene_audit(REPO_ROOT)
    assert report.violations == (), [v.to_dict() for v in report.violations]
    assert report.passed is True
    assert report.files_scanned > 10
    assert report.root_dir == str(REPO_ROOT.resolve())


def test_real_repo_accepts_str_path_and_is_deterministic() -> None:
    a = run_hygiene_audit(str(REPO_ROOT))
    b = run_hygiene_audit(REPO_ROOT)
    assert a == b
    json.dumps(a.to_dict(), sort_keys=True)


def test_real_repo_surfaces_only_passes() -> None:
    report = run_hygiene_audit(REPO_ROOT, scan_surfaces_only=True)
    assert report.passed is True


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


def test_dataclasses_are_frozen_and_serialisable() -> None:
    v = HygieneViolation("LEGACY_NAME", "a.py", 3, "m")
    with pytest.raises(dataclasses.FrozenInstanceError):
        v.code = "X"
    r = HygieneReport("root", 1, False, (v,))
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.passed = True
    assert r.to_dict() == {
        "root_dir": "root",
        "files_scanned": 1,
        "passed": False,
        "violations": [{"code": "LEGACY_NAME", "path": "a.py", "line": 3, "message": "m"}],
    }
    assert r.counts_by_code() == {"LEGACY_NAME": 1}


def test_clean_fixture_passes(tmp_path: Path) -> None:
    report = run_hygiene_audit(make_repo(tmp_path))
    assert report.passed is True
    assert report.files_scanned == 4


# ---------------------------------------------------------------------------
# Each violation type
# ---------------------------------------------------------------------------


def test_legacy_name_in_production_and_docs(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "app.py").write_text(f"X = 1\nY = '{LEGACY}'\n", encoding="utf-8")
    (root / "docs" / "GUIDE.md").write_text(f"uses {LEGACY.upper()}\n", encoding="utf-8")
    (root / "README.md").write_text(f"{LEGACY}\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    hits = [(v.path, v.line) for v in report.violations if v.code == "LEGACY_NAME"]
    assert hits == [("README.md", 1), ("docs/GUIDE.md", 1), ("fan_agent_mvp/app.py", 2)]
    assert report.passed is False


def test_canonical_name_is_not_legacy(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "GUIDE.md").write_text("animepipe AnimePipe\n", encoding="utf-8")
    assert "LEGACY_NAME" not in codes(run_hygiene_audit(root))


def test_legacy_name_in_tests_dir_is_exempt(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "tests" / "test_app.py").write_text(f"OLD = '{LEGACY}'\n", encoding="utf-8")
    assert run_hygiene_audit(root).passed is True


@pytest.mark.parametrize(
    "term", [KLING, FAIRGROUND, SOLANA_F, N8N, ONEDRIVE, MOLTBOOK, VIRTUALS, "virtuals_acp"]
)
def test_forbidden_scope_terms_caught(tmp_path: Path, term: str) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "GUIDE.md").write_text(f"Sponsored by {term}.\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    assert "FORBIDDEN_SCOPE" in codes(report)
    assert report.passed is False


def test_forbidden_scope_in_production_code_and_surfaces(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "app.py").write_text(f"PARTNER = '{KLING}'\n", encoding="utf-8")
    kiosk = root / "kiosk"
    kiosk.mkdir()
    (kiosk / "llms.txt").write_text(f"built with {N8N}\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    paths = {v.path for v in report.violations if v.code == "FORBIDDEN_SCOPE"}
    assert paths == {"fan_agent_mvp/app.py", "kiosk/llms.txt"}


def test_forbidden_scope_in_tests_dir_is_exempt(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "tests" / "test_app.py").write_text(f"BAD = '{KLING} {N8N}'\n", encoding="utf-8")
    assert run_hygiene_audit(root).passed is True


def test_guard_definitions_are_not_scope_leaks(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "guards.py").write_text(
        "# Terms that must never appear.\n"
        "_FORBIDDEN_TERMS = (\n"
        f"    '{N8N}',\n"
        f"    '{ONEDRIVE.lower()}',\n"
        ")\n"
        f"BLOCKED_VENUES = frozenset({{'{MOLTBOOK.lower()}', 'virtuals_acp'}})\n"
        f"REASONS = {{'virtuals_acp': \"venue is blocked ({VIRTUALS} deferred)\"}}\n",
        encoding="utf-8",
    )
    assert run_hygiene_audit(root).passed is True


def test_guard_block_ends_and_later_leak_is_caught(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "guards.py").write_text(
        f"_FORBIDDEN_TERMS = (\n    '{N8N}',\n)\nSPONSOR = '{N8N} automation'\n",
        encoding="utf-8",
    )
    report = run_hygiene_audit(root)
    assert [(v.code, v.line) for v in report.violations] == [("FORBIDDEN_SCOPE", 4)]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("key.txt", FAKE_API_KEY),
        ("ghp.md", FAKE_GHP),
        ("bearer.json", FAKE_BEARER),
        ("seed.txt", FAKE_SEED),
        ("pem.txt", FAKE_PEM),
    ],
)
def test_secret_leak_caught_everywhere_including_tests(
    tmp_path: Path, name: str, content: str
) -> None:
    for folder in ("fan_agent_mvp", "tests", "docs"):
        root = make_repo(tmp_path / folder)
        (root / folder / name).write_text(content + "\n", encoding="utf-8")
        report = run_hygiene_audit(root)
        assert "SECRET_LEAK" in codes(report), (folder, name)
        assert report.passed is False
        # Messages never echo the secret itself.
        assert all(content.strip() not in v.message for v in report.violations)


def test_secret_marker_words_alone_are_not_leaks(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "GUIDE.md").write_text(
        "Never handles private keys or seed phrases.\nRun kiosk-serve.\n"
        "-----BEGIN " + "PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    assert "SECRET_LEAK" not in codes(run_hygiene_audit(root))


def test_box_and_windows_paths_flagged_only_in_exported_surfaces(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    box = "/home/" + "box/secret.txt"
    win = "C:" + "\\drops\\clip.mp4"
    (root / "fan_agent_mvp" / "paths.py").write_text(f"A = '{box}'\nB = '{win}'\n", "utf-8")
    assert "SECRET_LEAK" not in codes(run_hygiene_audit(root))
    kiosk = root / "kiosk"
    kiosk.mkdir()
    (kiosk / "agent_brief.md").write_text(f"{box}\n{win}\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    leaks = [(v.path, v.line) for v in report.violations if v.code == "SECRET_LEAK"]
    assert leaks == [("kiosk/agent_brief.md", 1), ("kiosk/agent_brief.md", 2)]


@pytest.mark.parametrize("folder", ["build", "dist", "out", "coverage", "target"])
def test_disposable_dir_flagged(tmp_path: Path, folder: str) -> None:
    root = make_repo(tmp_path)
    (root / "drafts" / folder).mkdir(parents=True)
    report = run_hygiene_audit(root)
    assert [(v.code, v.path, v.line) for v in report.violations] == [
        ("DISPOSABLE_DIR", f"drafts/{folder}", None)
    ]


@pytest.mark.parametrize(
    "line",
    [
        "auto_post = True",
        "allow_paid=True",
        "auto_post: bool = True",
        "self.allow_paid = True",
    ],
)
def test_unsafe_default_flagged(tmp_path: Path, line: str) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "app.py").write_text(f"x = 1\n{line}\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    assert [(v.code, v.line) for v in report.violations] == [("UNSAFE_DEFAULT", 2)]


@pytest.mark.parametrize(
    "line",
    ["auto_post = False", "if auto_post == True:", "if allow_paid is True:", "xauto_post = True"],
)
def test_safe_or_non_assignment_defaults_not_flagged(tmp_path: Path, line: str) -> None:
    root = make_repo(tmp_path)
    (root / "fan_agent_mvp" / "app.py").write_text(f"{line}\n", encoding="utf-8")
    assert "UNSAFE_DEFAULT" not in codes(run_hygiene_audit(root))


def test_unsafe_default_only_in_production_package(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "tests" / "test_app.py").write_text("auto_post = True\n", encoding="utf-8")
    assert "UNSAFE_DEFAULT" not in codes(run_hygiene_audit(root))


# ---------------------------------------------------------------------------
# Symlinks, skipped dirs, ordering, surfaces-only, inputs
# ---------------------------------------------------------------------------


def test_escaping_file_symlink_refused(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text(f"{LEGACY}\n", encoding="utf-8")
    (root / "docs" / "link.md").symlink_to(outside)
    report = run_hygiene_audit(root)
    assert [(v.code, v.path) for v in report.violations] == [("SYMLINK_ESCAPE", "docs/link.md")]
    assert report.passed is False


def test_escaping_dir_symlink_refused_and_not_descended(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "leak.md").write_text(f"{KLING}\n", encoding="utf-8")
    (root / "linked").symlink_to(outside, target_is_directory=True)
    report = run_hygiene_audit(root)
    assert [(v.code, v.path) for v in report.violations] == [("SYMLINK_ESCAPE", "linked")]


def test_inside_symlink_is_allowed_and_not_followed(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "alias.md").symlink_to(root / "docs" / "GUIDE.md")
    (root / "docs_alias").symlink_to(root / "docs", target_is_directory=True)
    assert run_hygiene_audit(root).passed is True


def test_broken_symlink_refused(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "dangling.md").symlink_to(tmp_path / "missing.md")
    assert "SYMLINK_ESCAPE" in codes(run_hygiene_audit(root))


def test_skipped_dirs_are_not_scanned(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    for skipped in (".git", "__pycache__", "venv", ".pytest_cache"):
        d = root / "fan_agent_mvp" / skipped
        d.mkdir()
        (d / "junk.py").write_text(f"{LEGACY} {KLING}\nauto_post = True\n{FAKE_API_KEY}\n", "utf-8")
        (d / "build").mkdir()
    report = run_hygiene_audit(root)
    assert report.passed is True
    assert report.files_scanned == 4


def test_non_text_suffixes_ignored(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "image.png").write_bytes(b"\x89PNG" + LEGACY.encode())
    report = run_hygiene_audit(root)
    assert report.passed is True
    assert report.files_scanned == 4


def test_violations_sorted_deterministically(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "b.md").write_text(f"{LEGACY}\n{KLING}\n", encoding="utf-8")
    (root / "docs" / "a.md").write_text(f"x\n{FAIRGROUND}\n", encoding="utf-8")
    (root / "out").mkdir()
    report = run_hygiene_audit(root)
    keys = [(v.path, v.line or 0, v.code) for v in report.violations]
    assert keys == sorted(keys)
    assert keys[0][0] == "docs/a.md"
    assert run_hygiene_audit(root).violations == report.violations


def test_scan_surfaces_only_limits_scope(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs" / "GUIDE.md").write_text(f"{LEGACY}\n", encoding="utf-8")
    kiosk = root / "kiosk"
    kiosk.mkdir()
    (kiosk / "llms.txt").write_text(f"{LEGACY}\n", encoding="utf-8")
    full = run_hygiene_audit(root)
    assert {v.path for v in full.violations} == {"docs/GUIDE.md", "kiosk/llms.txt"}
    only = run_hygiene_audit(root, scan_surfaces_only=True)
    assert {v.path for v in only.violations} == {"kiosk/llms.txt"}
    assert only.files_scanned == 1


@pytest.mark.parametrize("bad", ["", "does-not-exist-xyz"])
def test_invalid_root_rejected(tmp_path: Path, bad: str) -> None:
    target = bad if bad == "" else str(tmp_path / bad)
    with pytest.raises(ConfigError):
        run_hygiene_audit(target)


def test_dotdot_root_rejected(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    with pytest.raises(ConfigError):
        run_hygiene_audit(str(root / "docs" / ".."))


def test_non_bool_surfaces_flag_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        run_hygiene_audit(make_repo(tmp_path), scan_surfaces_only="yes")


def test_audit_is_read_only_and_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_repo(tmp_path)

    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    before = sorted((p.relative_to(root).as_posix(), p.stat().st_mtime_ns) for p in root.rglob("*"))
    run_hygiene_audit(root)
    after = sorted((p.relative_to(root).as_posix(), p.stat().st_mtime_ns) for p in root.rglob("*"))
    assert before == after


def test_hygiene_module_is_stdlib_only() -> None:
    import ast

    import fan_agent_mvp.hygiene as hygiene

    tree = ast.parse(Path(hygiene.__file__).read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= {
        "__future__",
        "os",
        "re",
        "unicodedata",
        "dataclasses",
        "pathlib",
        "typing",
        "fan_agent_mvp",
    }
    assert not mods & {"socket", "urllib", "http", "requests", "subprocess"}


def test_hygiene_decodes_utf16_bom_and_catches_leaks(tmp_path: Path) -> None:
    pkg = tmp_path / "fan_agent_mvp"
    pkg.mkdir()
    utf16_file = pkg / "note.md"
    utf16_file.write_bytes(f"Uses {LEGACY} pipeline\n".encode("utf-16"))
    report = run_hygiene_audit(tmp_path)
    assert report.passed is False
    assert any(
        v.code == "LEGACY_NAME" and v.path == "fan_agent_mvp/note.md"
        for v in report.violations
    )


def test_hygiene_flags_workspace_path_in_exported_surface(tmp_path: Path) -> None:
    kiosk = tmp_path / "kiosk"
    kiosk.mkdir()
    leaked = "/" + "workspace" + "/secret/file.txt"
    (kiosk / "llms.txt").write_text(f"Path: {leaked}\n", encoding="utf-8")
    report = run_hygiene_audit(tmp_path, scan_surfaces_only=True)
    assert report.passed is False
    assert any(
        v.code == "SECRET_LEAK" and v.path == "kiosk/llms.txt"
        for v in report.violations
    )
