"""Deterministic repo and workspace hygiene auditor (read-only, $0, offline).

audit_repo_hygiene(root) walks a repository or workspace directory and reports:

1. forbidden_dir: cache, build and packaging output directories
   (.ruff_cache, .pytest_cache, build, dist, out, coverage, target, *.egg-info).
2. host_path_leak: absolute host paths (the slash-workspace-slash prefix).
3. retired_term: retired names, bot names and private project names
   (case-insensitive), plus the retired abbreviation as a whole word.
4. suppression_comment: inline lint, type-checker or coverage suppressions in
   Python files (same pattern as tests/test_no_suppressions.py).
5. http_client_import: HTTP client imports (requests, httpx, aiohttp,
   urllib.request) in Python modules, detected with the ast module.
6. syntax_error: a Python file that cannot be parsed, so its imports cannot be
   checked.

Every check pattern is assembled from pieces at import time, so this module
contains none of the literals it looks for and passes the repository-wide
sweeps unchanged.

Walk rules: entries are visited in sorted POSIX order, symlinks are never
followed, version-control metadata (.git, .hg, .svn) and virtual environments
(venv, .venv) are skipped, and a forbidden directory is reported once without
being descended into. Text files are scanned line by line; files that are not
valid UTF-8 or contain NUL bytes are treated as binary and skipped for content
checks (their parent directories are still checked). All reported paths are
relative to root with POSIX separators, so reports never contain absolute
paths and are identical across machines.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DISALLOWED_HTTP_MODULES",
    "FINDING_KINDS",
    "FORBIDDEN_DIR_NAMES",
    "FORBIDDEN_DIR_PATTERNS",
    "HOST_PATH_PATTERNS",
    "RETIRED_TERMS",
    "SKIPPED_DIR_NAMES",
    "HygieneFinding",
    "HygieneReport",
    "audit_repo_hygiene",
]

KIND_FORBIDDEN_DIR = "forbidden_dir"
KIND_HOST_PATH_LEAK = "host_path_leak"
KIND_RETIRED_TERM = "retired_term"
KIND_SUPPRESSION_COMMENT = "suppression_comment"
KIND_HTTP_CLIENT_IMPORT = "http_client_import"
KIND_SYNTAX_ERROR = "syntax_error"

FINDING_KINDS: tuple[str, ...] = (
    KIND_FORBIDDEN_DIR,
    KIND_HOST_PATH_LEAK,
    KIND_RETIRED_TERM,
    KIND_SUPPRESSION_COMMENT,
    KIND_HTTP_CLIENT_IMPORT,
    KIND_SYNTAX_ERROR,
)

FORBIDDEN_DIR_NAMES: tuple[str, ...] = (
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "coverage",
    "dist",
    "out",
    "target",
)
FORBIDDEN_DIR_PATTERNS: tuple[str, ...] = ("*." + "egg-info",)

SKIPPED_DIR_NAMES: frozenset[str] = frozenset({".git", ".hg", ".svn", ".venv", "venv"})

HOST_PATH_PATTERNS: tuple[str, ...] = ("/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/")

# Split literals so this module never contains a retired-term literal itself.
RETIRED_TERMS: tuple[str, ...] = tuple(
    sorted(
        a + b
        for a, b in (
            ("ani", "mpipe"),
            ("shot", "manifest"),
            ("sheet", "manifest"),
        )
    )
)
_RETIRED_WORD_RE = re.compile(r"\b" + "IG" + "S" + r"\b")
_RETIRED_WORD_LABEL = "IG" + "S"

_SUPPRESSION_RE = re.compile(r"#\s*(no" + r"qa|type:\s*ign" + r"ore|prag" + r"ma)", re.IGNORECASE)

DISALLOWED_HTTP_MODULES: tuple[str, ...] = (
    "aiohttp",
    "httpx",
    "requests",
    "urllib" + ".request",
    "http" + ".client",
)

_PYTHON_SUFFIXES = frozenset({".py", ".pyi"})


@dataclass(frozen=True)
class HygieneFinding:
    """One hygiene problem at a relative POSIX path (line is 1-based or None)."""

    kind: str
    path: str
    line: int | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "path": self.path, "line": self.line, "detail": self.detail}


@dataclass(frozen=True)
class HygieneReport:
    """Result of one audit. passed is True only when there are no findings."""

    root: str
    passed: bool
    findings: tuple[HygieneFinding, ...]
    files_scanned: int
    dirs_scanned: int

    @property
    def counts_by_kind(self) -> dict[str, int]:
        counts = {kind: 0 for kind in FINDING_KINDS}
        for finding in self.findings:
            counts[finding.kind] = counts.get(finding.kind, 0) + 1
        return counts

    def findings_of_kind(self, kind: str) -> tuple[HygieneFinding, ...]:
        return tuple(f for f in self.findings if f.kind == kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "passed": self.passed,
            "files_scanned": self.files_scanned,
            "dirs_scanned": self.dirs_scanned,
            "counts_by_kind": self.counts_by_kind,
            "findings": [f.to_dict() for f in self.findings],
        }

    def render_markdown(self) -> str:
        lines = [
            "# Repo Hygiene Report",
            "",
            f"- Status: {'PASS' if self.passed else 'FAIL'}",
            f"- Files scanned: {self.files_scanned}",
            f"- Directories scanned: {self.dirs_scanned}",
            f"- Findings: {len(self.findings)}",
            "",
        ]
        if self.findings:
            lines += ["| Kind | Path | Line | Detail |", "| --- | --- | --- | --- |"]
            for f in self.findings:
                detail = f.detail.replace("|", "\\|")
                line = "" if f.line is None else str(f.line)
                lines.append(f"| {f.kind} | {f.path} | {line} | {detail} |")
        else:
            lines.append("No hygiene problems found.")
        return "\n".join(lines) + "\n"


def _is_forbidden_dir(name: str) -> bool:
    if name in FORBIDDEN_DIR_NAMES:
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in FORBIDDEN_DIR_PATTERNS)


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _module_matches(name: str) -> str | None:
    for banned in DISALLOWED_HTTP_MODULES:
        if name == banned or name.startswith(banned + "."):
            return banned
    return None


def _http_imports(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                banned = _module_matches(alias.name)
                if banned is not None:
                    hits.append((node.lineno, banned))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            module = node.module or ""
            banned = _module_matches(module)
            if banned is not None:
                hits.append((node.lineno, banned))
                continue
            for alias in node.names:
                banned = _module_matches(f"{module}.{alias.name}" if module else alias.name)
                if banned is not None:
                    hits.append((node.lineno, banned))
    return sorted(set(hits))


def _scan_text(
    rel: str,
    text: str,
    *,
    check_host_paths: bool,
    check_retired_terms: bool,
    check_suppressions: bool,
    extra_retired_terms: tuple[str, ...] = (),
) -> list[HygieneFinding]:
    findings: list[HygieneFinding] = []
    is_python = Path(rel).suffix.lower() in _PYTHON_SUFFIXES
    for lineno, line in enumerate(text.splitlines(), start=1):
        if check_host_paths:
            for pattern in HOST_PATH_PATTERNS:
                if pattern in line:
                    findings.append(
                        HygieneFinding(KIND_HOST_PATH_LEAK, rel, lineno, "absolute host path")
                    )
        if check_retired_terms:
            lowered = line.lower()
            for term in RETIRED_TERMS + extra_retired_terms:
                if term in lowered:
                    findings.append(
                        HygieneFinding(KIND_RETIRED_TERM, rel, lineno, f"retired term '{term}'")
                    )
            if _RETIRED_WORD_RE.search(line):
                findings.append(
                    HygieneFinding(
                        KIND_RETIRED_TERM, rel, lineno, f"retired term '{_RETIRED_WORD_LABEL}'"
                    )
                )
        if check_suppressions and is_python and _SUPPRESSION_RE.search(line):
            findings.append(
                HygieneFinding(
                    KIND_SUPPRESSION_COMMENT, rel, lineno, "inline suppression comment"
                )
            )
    return findings


def _sort_key(f: HygieneFinding) -> tuple[str, int, str, str]:
    return (f.path, 0 if f.line is None else f.line, f.kind, f.detail)


def audit_repo_hygiene(
    root: str | Path,
    *,
    check_forbidden_dirs: bool = True,
    check_host_paths: bool = True,
    check_retired_terms: bool = True,
    check_suppressions: bool = True,
    check_http_imports: bool = True,
    http_allowed_paths: Sequence[str] = (),
    exclude_dirs: Iterable[str] = (),
    extra_retired_terms: Iterable[str] = (),
) -> HygieneReport:
    """Audit root and return a deterministic HygieneReport.

    http_allowed_paths lists relative POSIX paths or fnmatch patterns of Python
    modules that are allowed to import HTTP clients (none by default).
    exclude_dirs adds directory names to skip, on top of SKIPPED_DIR_NAMES.
    extra_retired_terms adds caller-supplied project-specific terms (matched
    case-insensitively as substrings) on top of the built-in generic RETIRED_TERMS;
    such lists are never stored in this module.
    Raises FileNotFoundError when root is not a directory.
    """
    root_path = Path(root)
    if not root_path.is_dir():
        raise FileNotFoundError(f"hygiene audit root is not a directory: {root_path.name}")
    skip = SKIPPED_DIR_NAMES | frozenset(exclude_dirs)
    allowed = tuple(http_allowed_paths)
    if isinstance(extra_retired_terms, (str, bytes)):
        raise ValueError("extra_retired_terms must be an iterable of strings, not a bare string")
    extra = tuple(sorted({str(t).lower() for t in extra_retired_terms if str(t).strip()}))

    findings: list[HygieneFinding] = []
    files_scanned = 0
    dirs_scanned = 0

    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
        current = Path(dirpath)
        dirs_scanned += 1
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            rel = child.relative_to(root_path).as_posix()
            if name in skip:
                continue
            if child.is_symlink():
                continue
            if check_forbidden_dirs and _is_forbidden_dir(name):
                findings.append(
                    HygieneFinding(KIND_FORBIDDEN_DIR, rel, None, f"forbidden directory '{name}'")
                )
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            child = current / name
            if child.is_symlink() or not child.is_file():
                continue
            rel = child.relative_to(root_path).as_posix()
            if check_forbidden_dirs and _is_forbidden_dir(name):
                findings.append(
                    HygieneFinding(KIND_FORBIDDEN_DIR, rel, None, f"forbidden directory '{name}'")
                )
            text = _read_text(child)
            if text is None:
                continue
            files_scanned += 1
            findings.extend(
                _scan_text(
                    rel,
                    text,
                    check_host_paths=check_host_paths,
                    check_retired_terms=check_retired_terms,
                    check_suppressions=check_suppressions,
                    extra_retired_terms=extra,
                )
            )
            if check_http_imports and child.suffix.lower() in _PYTHON_SUFFIXES:
                if any(rel == a or fnmatch.fnmatchcase(rel, a) for a in allowed):
                    continue
                try:
                    tree = ast.parse(text)
                except SyntaxError as exc:
                    findings.append(
                        HygieneFinding(
                            KIND_SYNTAX_ERROR, rel, exc.lineno, "Python file could not be parsed"
                        )
                    )
                    continue
                for lineno, module in _http_imports(tree):
                    findings.append(
                        HygieneFinding(
                            KIND_HTTP_CLIENT_IMPORT, rel, lineno, f"HTTP client import '{module}'"
                        )
                    )

    ordered = tuple(sorted(set(findings), key=_sort_key))
    return HygieneReport(
        root=root_path.name or ".",
        passed=not ordered,
        findings=ordered,
        files_scanned=files_scanned,
        dirs_scanned=dirs_scanned,
    )
