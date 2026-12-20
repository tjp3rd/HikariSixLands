"""Tests for animepipe.ops.hygiene (deterministic repo hygiene auditor)."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from animepipe.ops import hygiene
from animepipe.ops.hygiene import HygieneFinding, HygieneReport, audit_repo_hygiene

REPO_ROOT = Path(__file__).resolve().parents[1]

HOST = "/" + "workspace" + "/"
NOQA = "# no" + "qa"
TYPE_IGNORE = "# type: ign" + "ore"
PRAGMA = "# prag" + "ma: no cover"
RETIRED = "ani" + "mpipe"
PLACEHOLDER_PRIVATE = "caller_private_placeholder"


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def clean_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "animepipe/__init__.py", '"""ShotContract helpers."""\n')
    _write(root, "animepipe/core.py", "import json\nfrom urllib.parse import quote\n")
    _write(root, "docs/INDEX.md", "# Index\n\nKeeper list.\n")
    _write(root, "README.md", "HeroFrame and BeatSheet.\n")
    return root


def test_clean_repo_passes(clean_repo: Path) -> None:
    report = audit_repo_hygiene(clean_repo)
    assert isinstance(report, HygieneReport)
    assert report.passed is True
    assert report.findings == ()
    assert report.root == "repo"
    assert report.files_scanned == 4
    assert set(report.counts_by_kind) == set(hygiene.FINDING_KINDS)
    assert sum(report.counts_by_kind.values()) == 0


@pytest.mark.parametrize(
    "name",
    [".ruff_cache", ".pytest_cache", "build", "dist", "out", "coverage", "target", "pkg.egg-info"],
)
def test_forbidden_directory_is_reported_once(clean_repo: Path, name: str) -> None:
    _write(clean_repo, f"animepipe/{name}/inner/nested.txt", HOST + "x\n")
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path) for f in report.findings] == [
        ("forbidden_dir", f"animepipe/{name}")
    ]
    assert report.passed is False


def test_host_path_leak_detected_with_line_numbers(clean_repo: Path) -> None:
    _write(clean_repo, "runs/receipt.json", '{\n  "out": "' + HOST + 'repo/a.mp4"\n}\n')
    report = audit_repo_hygiene(clean_repo)
    assert report.findings == (
        HygieneFinding("host_path_leak", "runs/receipt.json", 2, "absolute host path"),
    )


def test_retired_terms_are_case_insensitive(clean_repo: Path) -> None:
    _write(clean_repo, "docs/a.md", RETIRED.upper() + "\nok\n" + PLACEHOLDER_PRIVATE.capitalize() + "\n")
    report = audit_repo_hygiene(clean_repo, extra_retired_terms=[PLACEHOLDER_PRIVATE])
    assert [(f.kind, f.line) for f in report.findings] == [
        ("retired_term", 1),
        ("retired_term", 3),
    ]


def test_retired_abbreviation_only_as_whole_word(clean_repo: Path) -> None:
    abbr = "IG" + "S"
    _write(clean_repo, "docs/b.md", "use " + abbr + " here\n" + abbr + "X is fine\n")
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.line) for f in report.findings] == [("retired_term", 1)]


@pytest.mark.parametrize("token", [NOQA, TYPE_IGNORE + "[arg-type]", PRAGMA])
def test_suppression_comments_detected_in_python(clean_repo: Path, token: str) -> None:
    _write(clean_repo, "animepipe/x.py", "x = 1  " + token + "\n")
    _write(clean_repo, "docs/x.md", token + "\n")
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path, f.line) for f in report.findings] == [
        ("suppression_comment", "animepipe/x.py", 1)
    ]


@pytest.mark.parametrize(
    "source, module",
    [
        ("import requests\n", "requests"),
        ("import httpx.client\n", "httpx"),
        ("from aiohttp import web\n", "aiohttp"),
        ("import urllib.request\n", "urllib" + ".request"),
        ("from urllib import request\n", "urllib" + ".request"),
        ("from urllib.request import urlopen\n", "urllib" + ".request"),
    ],
)
def test_http_client_imports_detected(clean_repo: Path, source: str, module: str) -> None:
    _write(clean_repo, "animepipe/net.py", source)
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path, f.line, f.detail) for f in report.findings] == [
        ("http_client_import", "animepipe/net.py", 1, f"HTTP client import '{module}'")
    ]


def test_allowed_stdlib_and_relative_imports_pass(clean_repo: Path) -> None:
    _write(
        clean_repo,
        "animepipe/ok.py",
        "import urllib.parse\nfrom urllib.parse import quote\nfrom . import requests\n"
        "text = 'import requests'\n",
    )
    assert audit_repo_hygiene(clean_repo).passed


def test_http_allowed_paths_exempts_listed_modules(clean_repo: Path) -> None:
    _write(clean_repo, "animepipe/net.py", "import requests\n")
    assert audit_repo_hygiene(clean_repo, http_allowed_paths=["animepipe/net.py"]).passed
    assert audit_repo_hygiene(clean_repo, http_allowed_paths=["animepipe/*.py"]).passed


def test_syntax_error_is_reported(clean_repo: Path) -> None:
    _write(clean_repo, "animepipe/broken.py", "def (:\n")
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path) for f in report.findings] == [("syntax_error", "animepipe/broken.py")]


def test_check_toggles_disable_checks(clean_repo: Path) -> None:
    _write(clean_repo, "animepipe/net.py", "import requests  " + NOQA + "\n")
    _write(clean_repo, "a.txt", HOST + "\n" + RETIRED + "\n")
    (clean_repo / "dist").mkdir()
    assert not audit_repo_hygiene(clean_repo).passed
    report = audit_repo_hygiene(
        clean_repo,
        check_forbidden_dirs=False,
        check_host_paths=False,
        check_retired_terms=False,
        check_suppressions=False,
        check_http_imports=False,
    )
    assert report.passed


def test_skipped_dirs_and_symlinks_are_not_scanned(clean_repo: Path, tmp_path: Path) -> None:
    _write(clean_repo, "venv/lib/x.py", "import requests\n")
    _write(clean_repo, ".git/config", HOST + "\n")
    outside = tmp_path / "outside"
    _write(outside, "leak.txt", HOST + "\n")
    (clean_repo / "link_dir").symlink_to(outside, target_is_directory=True)
    (clean_repo / "link.txt").symlink_to(outside / "leak.txt")
    assert audit_repo_hygiene(clean_repo).passed


def test_exclude_dirs_option(clean_repo: Path) -> None:
    _write(clean_repo, "runs/r.json", HOST + "\n")
    assert not audit_repo_hygiene(clean_repo).passed
    assert audit_repo_hygiene(clean_repo, exclude_dirs=["runs"]).passed


def test_binary_files_are_skipped(clean_repo: Path) -> None:
    (clean_repo / "clip.bin").write_bytes(b"\x00" + HOST.encode() + b"\xff")
    report = audit_repo_hygiene(clean_repo)
    assert report.passed
    assert report.files_scanned == 4


def test_report_is_deterministic_and_portable(clean_repo: Path) -> None:
    _write(clean_repo, "z.txt", HOST + "\n")
    _write(clean_repo, "a/b.txt", RETIRED + "\n")
    _write(clean_repo, "animepipe/n.py", "import httpx\n" + "y = 2  " + NOQA + "\n")
    first = audit_repo_hygiene(clean_repo)
    second = audit_repo_hygiene(str(clean_repo))
    assert first == second
    assert [f.path for f in first.findings] == sorted(f.path for f in first.findings)
    blob = json.dumps(first.to_dict(), sort_keys=True)
    assert HOST not in blob
    assert str(clean_repo) not in blob
    md = first.render_markdown()
    assert "FAIL" in md and HOST not in md
    assert first.counts_by_kind["host_path_leak"] == 1
    assert len(first.findings_of_kind("suppression_comment")) == 1


def test_missing_root_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        audit_repo_hygiene(tmp_path / "missing")


def test_module_does_not_contain_its_own_patterns() -> None:
    for rel in ("animepipe/ops/hygiene.py", "tests/test_hygiene.py"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert HOST not in text
        for term in hygiene.RETIRED_TERMS:
            assert term not in text.lower()
        for lineno, line in enumerate(text.splitlines(), start=1):
            assert not hygiene._SUPPRESSION_RE.search(line), (rel, lineno)


def test_module_imports_no_network_clients() -> None:
    tree = ast.parse((REPO_ROOT / "animepipe/ops/hygiene.py").read_text(encoding="utf-8"))
    assert hygiene._http_imports(tree) == []
    names = {
        (n.module or "") if isinstance(n, ast.ImportFrom) else a.name
        for n in ast.walk(tree)
        if isinstance(n, (ast.Import, ast.ImportFrom))
        for a in (n.names if isinstance(n, ast.Import) else [None])
    }
    assert "socket" not in names


def test_real_package_source_and_docs_are_clean() -> None:
    report = audit_repo_hygiene(REPO_ROOT, exclude_dirs=["runs"])
    animepipe_docs = ("docs/INDEX.md", "docs/how-to/", "docs/reference/", "docs/explanation/", "docs/tutorials/")
    bad = [
        f for f in report.findings
        if f.path.startswith("animepipe/") or f.path.startswith(animepipe_docs)
    ]
    assert bad == [], bad
    assert os.path.isdir(REPO_ROOT / "animepipe")


# --------------------------------------------------------------------------- #
# Review follow-ups: host path, http.client, case-insensitive suppressions, extras
# --------------------------------------------------------------------------- #
HOME_BOX = "/" + "home" + "/" + "box" + "/"


def test_home_box_host_path_leak_detected(clean_repo: Path) -> None:
    _write(clean_repo, "runs/receipt.json", '{\n  "out": "' + HOME_BOX + 'repo/a.mp4"\n}\n')
    report = audit_repo_hygiene(clean_repo)
    assert report.findings == (
        HygieneFinding("host_path_leak", "runs/receipt.json", 2, "absolute host path"),
    )


@pytest.mark.parametrize(
    "source",
    [
        "import " + "http" + ".client\n",
        "from " + "http" + ".client import HTTPSConnection\n",
        "import " + "http" + ".client as hc\n",
    ],
)
def test_http_client_stdlib_import_detected(clean_repo: Path, source: str) -> None:
    _write(clean_repo, "animepipe/net.py", source)
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path, f.line, f.detail) for f in report.findings] == [
        ("http_client_import", "animepipe/net.py", 1, "HTTP client import '" + "http" + ".client'")
    ]


def test_http_plain_import_is_allowed(clean_repo: Path) -> None:
    _write(clean_repo, "animepipe/status.py", "import http\nfrom http import HTTPStatus\n")
    assert audit_repo_hygiene(clean_repo).passed


@pytest.mark.parametrize(
    "token",
    ["# NO" + "QA", "# Type: Ign" + "ore[arg-type]", "# PRAG" + "MA: no cover", "# No" + "qa: E501"],
)
def test_suppression_comments_are_case_insensitive(clean_repo: Path, token: str) -> None:
    _write(clean_repo, "animepipe/x.py", "x = 1  " + token + "\n")
    report = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.path, f.line) for f in report.findings] == [
        ("suppression_comment", "animepipe/x.py", 1)
    ]


def test_extra_retired_terms_option(clean_repo: Path) -> None:
    placeholder = "caller_private_placeholder"
    _write(clean_repo, "docs/a.md", RETIRED + "\nok\n" + placeholder.capitalize() + "\n")
    base = audit_repo_hygiene(clean_repo)
    assert [(f.kind, f.line) for f in base.findings] == [("retired_term", 1)]
    report = audit_repo_hygiene(clean_repo, extra_retired_terms=[placeholder])
    assert [(f.kind, f.line) for f in report.findings] == [("retired_term", 1), ("retired_term", 3)]
    with pytest.raises(ValueError):
        audit_repo_hygiene(clean_repo, extra_retired_terms=placeholder)
