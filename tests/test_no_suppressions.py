"""Guardrail: no lint or type-checker suppressions in animepipe/ or tests/.

Every reviewed fix is locked by a real test or lint rule, never silenced with an
inline suppression comment.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Split literals so this file itself never contains a suppression token.
SUPPRESSION_RE = re.compile(r"#\s*(no" + r"qa|type:\s*ign" + r"ore|prag" + r"ma)")


def _python_files() -> list[Path]:
    files: list[Path] = []
    for base in ("animepipe", "tests"):
        files.extend(p for p in (ROOT / base).rglob("*.py") if "__pycache__" not in p.parts)
    return sorted(files)


def test_scan_covers_source_and_tests() -> None:
    rels = {p.relative_to(ROOT).as_posix() for p in _python_files()}
    assert "animepipe/cli.py" in rels
    assert "tests/test_no_suppressions.py" in rels


def test_no_inline_suppressions_in_source_or_tests() -> None:
    hits: list[str] = []
    for path in _python_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if SUPPRESSION_RE.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{lineno}")
    assert hits == [], f"inline suppressions found: {hits}"


def test_suppression_pattern_matches_each_token() -> None:
    for token in ("# no" + "qa", "# type: ign" + "ore[arg-type]", "# prag" + "ma: no cover"):
        assert SUPPRESSION_RE.search("x = 1  " + token)
