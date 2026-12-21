"""Packaging, version and README checks for the 30Tics Fan Agent Lean MVP (Slice 21)."""

from __future__ import annotations

import ast
import importlib
import os
import pkgutil
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import fan_agent_mvp

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
README = ROOT / "README.md"

OLD_PIPELINE_NAME_RE = re.compile(r"(?<!e)anim" + r"pipe", re.IGNORECASE)

# Banned scope terms are assembled so this file carries no literal hits.
BANNED_TERMS: dict[str, re.Pattern[str]] = {
    "workflow automation tool": re.compile(r"\bn" + r"8n\b", re.IGNORECASE),
    "grant": re.compile(r"\bgrants?\b", re.IGNORECASE),
    "partner": re.compile(r"\bpartners?(?:hip)?s?\b", re.IGNORECASE),
    "Kling.ai": re.compile(r"kling\s*\.\s*ai", re.IGNORECASE),
    "Fairground.tv": re.compile(r"fairgrounds?\s*\.\s*tv", re.IGNORECASE),
    "Solana Foundation": re.compile(r"solana[\s_\-]+foundation", re.IGNORECASE),
}

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "PEM private key": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    "API key prefix": re.compile(
        r"(?<![A-Za-z0-9])(?:sk-|xai-|ghp_|github_pat_|xox[baprs]-|AKIA)[A-Za-z0-9_\-]{8,}"
    ),
    "EVM private key": re.compile(r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{64}(?![0-9A-Za-z])"),
    "base58 keypair": re.compile(
        r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{87,88}(?![1-9A-HJ-NP-Za-km-z])"
    ),
}


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def _readme() -> str:
    return README.read_bytes().decode("utf-8")


# -- pyproject --------------------------------------------------------------


def test_pyproject_metadata() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "fan-agent-mvp"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.11"
    assert "30Tics" in project["description"]


def test_pyproject_declares_pillow_and_no_optional_deps() -> None:
    data = _pyproject()
    assert data["project"]["dependencies"] == ["Pillow>=10.0.0"]
    assert "optional-dependencies" not in data["project"]


def test_every_non_stdlib_import_is_declared_in_pyproject() -> None:
    import_to_dist = {"pil": "pillow"}
    raw_deps = _pyproject()["project"]["dependencies"]
    declared = {
        re.split(r"[<>=!~\s\[]", dep, maxsplit=1)[0].strip().lower()
        for dep in raw_deps
    }
    pkg_dir = ROOT / "fan_agent_mvp"
    undeclared: list[str] = []
    for py_file in sorted(pkg_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                tops = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                tops = [node.module.split(".")[0]]
            else:
                continue
            for top in tops:
                if top in sys.stdlib_module_names or top == "fan_agent_mvp":
                    continue
                dist = import_to_dist.get(top.lower(), top.lower())
                if dist not in declared:
                    undeclared.append(f"{py_file.name}: {top}")
    assert undeclared == []


def test_pyproject_console_entrypoint() -> None:
    assert _pyproject()["project"]["scripts"] == {"fan-agent-mvp": "fan_agent_mvp.cli:main"}


# -- package ----------------------------------------------------------------


def test_package_version() -> None:
    assert fan_agent_mvp.__version__ == "0.1.0"
    assert fan_agent_mvp.__version__ == _pyproject()["project"]["version"]


def test_package_public_exports_are_clean() -> None:
    assert fan_agent_mvp.__all__ == ["__version__"]
    assert all(hasattr(fan_agent_mvp, name) for name in fan_agent_mvp.__all__)


def test_every_package_module_imports() -> None:
    # ``__main__`` is an executable entry point (it calls ``SystemExit(main())``),
    # so it is exercised as a subprocess rather than imported.
    names = sorted(
        m.name for m in pkgutil.iter_modules(fan_agent_mvp.__path__) if m.name != "__main__"
    )
    required = {"cli", "config", "kiosk_server", "bot_surfaces", "solana_tipping", "process_once"}
    assert required <= set(
        names
    )
    for name in names:
        importlib.import_module(f"fan_agent_mvp.{name}")


# -- README -----------------------------------------------------------------


def test_readme_exists_and_is_non_empty_utf8() -> None:
    assert README.is_file()
    text = _readme()
    assert text.strip()
    assert not text.startswith("\ufeff")
    assert text.lstrip().startswith("# ")


def test_readme_references_animepipe() -> None:
    assert "animepipe" in _readme()


def test_readme_never_uses_old_pipeline_name() -> None:
    assert OLD_PIPELINE_NAME_RE.search(_readme()) is None


@pytest.mark.parametrize("label", sorted(BANNED_TERMS))
def test_readme_has_no_banned_scope_terms(label: str) -> None:
    assert BANNED_TERMS[label].search(_readme()) is None, f"README.md contains {label}"


@pytest.mark.parametrize("label", sorted(SECRET_PATTERNS))
def test_readme_has_no_secrets(label: str) -> None:
    assert SECRET_PATTERNS[label].search(_readme()) is None, f"README.md contains {label}"


def test_readme_passes_schema_secret_guard() -> None:
    schemas = importlib.import_module("fan_agent_mvp.schemas")
    schemas.assert_no_secrets(_readme(), "README.md")


def test_readme_covers_required_topics() -> None:
    flat = re.sub(r"\s+", " ", _readme())
    for needle in (
        "fan-agent-mvp process-once",
        "fan-agent-mvp kiosk-serve",
        "4-gate",
        "Elowen",
        "Tashika",
        "Mamori",
        "LEO",
        "127.0.0.1:3847",
        "/mcp-manifest.json",
        "hidden by default",
        "403",
        "allow_paid=False",
        "auto_post=False",
    ):
        assert needle in flat, f"README.md missing {needle!r}"


# -- cross-slice filename unification ---------------------------------------


def test_mcp_manifest_filename_is_unified() -> None:
    bot_surfaces = importlib.import_module("fan_agent_mvp.bot_surfaces")
    kiosk = importlib.import_module("fan_agent_mvp.kiosk_server")
    assert bot_surfaces.SURFACE_FILENAMES["mcp_manifest"] == "mcp-manifest.json"
    assert kiosk.STATIC_SURFACES["/mcp-manifest.json"][0] == "mcp-manifest.json"
    assert "/mcp-manifest.json" in bot_surfaces.build_llms_txt()
    assert "mcp_manifest.json" not in bot_surfaces.SURFACE_FILENAMES.values()



def test_cli_entrypoint_is_importable_and_callable() -> None:
    cli = importlib.import_module("fan_agent_mvp.cli")
    assert callable(cli.main)


def test_python_dash_m_help_exits_zero() -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "fan_agent_mvp", "--help"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "process-once" in proc.stdout
    assert "kiosk-serve" in proc.stdout
    caches = list((ROOT / "fan_agent_mvp").rglob("__pycache__"))
    assert caches == []
