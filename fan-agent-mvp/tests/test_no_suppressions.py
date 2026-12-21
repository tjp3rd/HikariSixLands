"""Gate test enforcing zero inline lint, type or coverage suppressions."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Build patterns dynamically so this gate file never matches itself.
_NOQA_RE = re.compile(r"#\s*no" + r"qa\b", re.IGNORECASE)
_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ig" + r"nore\b", re.IGNORECASE)
_PRAGMA_RE = re.compile(r"#\s*prag" + r"ma:\s*no\s+cover\b", re.IGNORECASE)


def test_zero_inline_suppressions_across_package_and_tests() -> None:
    hits: list[str] = []
    for folder in (ROOT / "fan_agent_mvp", ROOT / "tests"):
        for py_file in sorted(folder.rglob("*.py")):
            rel = py_file.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(
                py_file.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if _NOQA_RE.search(line):
                    hits.append(f"{rel}:{lineno}: inline lint suppression")
                if _TYPE_IGNORE_RE.search(line):
                    hits.append(f"{rel}:{lineno}: inline type suppression")
                if _PRAGMA_RE.search(line):
                    hits.append(f"{rel}:{lineno}: inline coverage suppression")
    assert hits == []
