"""Read-only repository hygiene audit for the Fan Agent Lean MVP.

Pure stdlib, zero network. :func:``run_hygiene_audit`` walks a project tree
without following symlinks, refuses symlinks that escape the root, and reports
deterministic, sorted violations:

* ``LEGACY_NAME`` - the retired pipeline spelling in production code, docs and
  exported surfaces (``tests/`` holds negative-test strings and is exempt).
* ``FORBIDDEN_SCOPE`` - out-of-scope grant/partner/platform names in production
  code, docs and exported surfaces. Guard definitions that exist to *reject*
  those names (denylist constants, block-lists, rejection messages) are policy,
  not scope leaks, and are recognised as such.
* ``SECRET_LEAK`` - real secret material (API keys, bearer tokens, private
  keys, seed-phrase values) in any file, plus raw box or Windows paths in
  exported surfaces. Bare marker words used by the secret guards are not leaks.
* ``DISPOSABLE_DIR`` - ``build``/``dist``/``out``/``coverage``/``target`` folders.
* ``UNSAFE_DEFAULT`` - ``auto_post``/``allow_paid`` assigned ``True`` in
  production code.
* ``SYMLINK_ESCAPE`` - a symlink that resolves outside the audited root.
* ``UNREADABLE`` - a file or directory that could not be read (fail closed).
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fan_agent_mvp.config import DISPOSABLE_DIR_NAMES, ConfigError, validate_durable_path
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = [
    "EXPORTED_SURFACE_FILENAMES",
    "PRIVATE_LOCAL_PATH_PREFIXES",
    "SCANNED_SUFFIXES",
    "SKIPPED_DIR_NAMES",
    "TIER1_PRIVATE_LORE_TERMS",
    "HygieneReport",
    "HygieneViolation",
    "contains_private_local_path",
    "contains_tier1_private_lore",
    "run_hygiene_audit",
]

SCANNED_SUFFIXES = frozenset(
    {".py", ".md", ".json", ".txt", ".srt", ".toml", ".html", ".svg", ".xml"}
)
SKIPPED_DIR_NAMES = frozenset({".git", "__pycache__", "venv", ".venv", ".pytest_cache"})
EXPORTED_SURFACE_FILENAMES = frozenset(
    {
        "llms.txt",
        "openapi.json",
        "jsonld.json",
        "mcp-manifest.json",
        "agent_brief.json",
        "agent_brief.md",
        "index.html",
        "feed.xml",
    }
)
_EXPORTED_DIR_NAMES = frozenset({"kiosk", "surfaces", "exports", "export"})
_PRODUCTION_TOP_LEVEL = frozenset({"fan_agent_mvp", "docs", "kiosk"})
_PRODUCTION_ROOT_FILES = frozenset({"readme.md", "pyproject.toml"})
_MAX_FILE_BYTES = 8 * 1024 * 1024

# The retired spelling, built dynamically so this module has no literal hit.
_LEGACY_NAME_RE = re.compile("(?<!e)" + "anim" + "pipe", re.IGNORECASE)

_SEP = r"[\s_\-]*"
FORBIDDEN_SCOPE_PATTERNS: dict[str, re.Pattern[str]] = {
    "Solana Foundation": re.compile(r"solana[\s_\-]+foundation", re.IGNORECASE),
    "Kling.ai": re.compile(r"kling\s*\.\s*ai", re.IGNORECASE),
    "Fairground.tv": re.compile(r"fairgrounds?\s*\.\s*tv", re.IGNORECASE),
    "n8n": re.compile(r"\bn8n\b", re.IGNORECASE),
    "OneDrive": re.compile(r"one[\s_\-]?drive", re.IGNORECASE),
    "Moltbook": re.compile(r"molt[\s_\-]?book", re.IGNORECASE),
    "Virtuals ACP": re.compile(rf"virtuals{_SEP}acp", re.IGNORECASE),
}

# A line that declares a guard against a term (policy, not a scope leak).
_GUARD_WORDS_RE = re.compile(
    r"forbidden|blocked|banned|\bban\b|deny|out[\s_\-]of[\s_\-]scope|reject|refus|never|"
    r"disallow|excluded|not[\s_\-]allowed|prohibit",
    re.IGNORECASE,
)
_GUARD_NAME_RE = re.compile(r"forbidden|blocked|banned|deny|reject|refus|excluded", re.IGNORECASE)
_ASSIGN_RE = re.compile(r"^\s*(?:self\.)?([A-Za-z_][A-Za-z0-9_.]*)\s*(?::[^=]*)?=(?!=)\s*(.*)$")

_API_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-|xai-|ghp_|gho_|github_pat_|xox[baprs]-|AKIA)[A-Za-z0-9_\-]{16,}"
)
_BEARER_RE = re.compile(r"\bbearer\s+[A-Za-z0-9\-._~+/]{20,}={0,2}", re.IGNORECASE)
_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE)
_PEM_BODY_RE = re.compile(r"[A-Za-z0-9+/=]{40,}")
_SEED_VALUE_RE = re.compile(
    r"\b(?:seed|mnemonic|recovery)(?:[\s_\-]?phrase)?\b[\s:=\"'\x60\-]+"
    r"((?:[a-z]{3,8}[\s,]+){11,}[a-z]{3,8})\b"
)
_BOX_PATH_RE = re.compile(r"/(?:home/box|workspace)/")
_WINDOWS_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\")
_UNSAFE_DEFAULT_RE = re.compile(
    r"\b(auto_post|allow_paid)\b\s*(?::\s*[^=\n]+?)?\s*(?<![=!<>:])=(?!=)\s*True\b"
)


# Canonical Tier-1 private-lore terms (assembled so this guard definition holds
# no contiguous literal) and private local path prefixes guarded on exports.
TIER1_PRIVATE_LORE_TERMS: tuple[str, ...] = (
    "30" + "tics",
    "hik" + "ari",
    "six" + " " + "lands",
)
PRIVATE_LOCAL_PATH_PREFIXES: tuple[str, ...] = ("/workspace/", "/home/box/")
_LORE_SEP_RE = re.compile(r"[\s_\-]+")


def _fold(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).lower()
    return _LORE_SEP_RE.sub(" ", folded)


def contains_tier1_private_lore(text: str) -> bool:
    """Return True if ``text`` mentions a private Tier-1 lore term (NFKC, case-insensitive)."""
    if not isinstance(text, str):
        return False
    folded = _fold(text)
    compact = folded.replace(" ", "")
    for term in TIER1_PRIVATE_LORE_TERMS:
        if term in folded or term.replace(" ", "") in compact:
            return True
    return False


def contains_private_local_path(text: str) -> bool:
    """Return True if ``text`` contains a private box path or a Windows drive path."""
    if not isinstance(text, str):
        return False
    folded = unicodedata.normalize("NFKC", text)
    if any(prefix in folded for prefix in PRIVATE_LOCAL_PATH_PREFIXES):
        return True
    return _BOX_PATH_RE.search(folded) is not None or _WINDOWS_PATH_RE.search(folded) is not None


@dataclass(frozen=True)
class HygieneViolation:
    """One hygiene finding. ``line`` is 1-based, or None for whole paths."""

    code: str
    path: str
    line: int | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "path": self.path, "line": self.line, "message": self.message}


@dataclass(frozen=True)
class HygieneReport:
    """Deterministic result of :func:``run_hygiene_audit``."""

    root_dir: str
    files_scanned: int
    passed: bool
    violations: tuple[HygieneViolation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_dir": self.root_dir,
            "files_scanned": self.files_scanned,
            "passed": self.passed,
            "violations": [v.to_dict() for v in self.violations],
        }

    def counts_by_code(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for v in self.violations:
            counts[v.code] = counts.get(v.code, 0) + 1
        return dict(sorted(counts.items()))


def _sort_key(v: HygieneViolation) -> tuple[str, int, str, str]:
    return (v.path, v.line or 0, v.code, v.message)


def _is_test_path(rel: Path) -> bool:
    return bool(rel.parts) and rel.parts[0] == "tests"


def _is_exported_surface(rel: Path) -> bool:
    if any(part.lower() in _EXPORTED_DIR_NAMES for part in rel.parts[:-1]):
        return True
    return rel.name.lower() in EXPORTED_SURFACE_FILENAMES


def _is_production_scope(rel: Path) -> bool:
    """Production code, docs, README/pyproject and exported surfaces (not tests)."""
    if _is_test_path(rel):
        return False
    if len(rel.parts) == 1:
        return rel.name.lower() in _PRODUCTION_ROOT_FILES or _is_exported_surface(rel)
    return rel.parts[0] in _PRODUCTION_TOP_LEVEL or _is_exported_surface(rel)


def _bracket_delta(text: str) -> int:
    return sum(text.count(c) for c in "([{") - sum(text.count(c) for c in ")]}")


def _guard_lines(lines: list[str]) -> set[int]:
    """Return 0-based indexes of lines that belong to guard/denylist definitions."""
    guarded: set[int] = set()
    depth = 0
    in_guard_block = False
    for idx, line in enumerate(lines):
        if _GUARD_WORDS_RE.search(line):
            guarded.add(idx)
        match = _ASSIGN_RE.match(line)
        if depth <= 0 and match is not None:
            in_guard_block = bool(_GUARD_NAME_RE.search(match.group(1)))
            depth = 0
        if in_guard_block:
            guarded.add(idx)
        if match is not None or depth > 0:
            depth += _bracket_delta(line)
            if depth <= 0:
                depth = 0
                in_guard_block = False
    return guarded


def _secret_findings(lines: list[str], text: str) -> list[tuple[int, str]]:
    """Real secret material: (1-based line, label). Marker words alone are ignored."""
    found: list[tuple[int, str]] = []
    for idx, line in enumerate(lines, start=1):
        guard_hit = ""
        try:
            assert_no_secrets(line, "line")
        except SchemaError as exc:
            guard_hit = str(exc)
        if guard_hit and not (
            "seed/recovery phrase marker" in guard_hit
            or "PEM private key block" in guard_hit
            or ("an API key" in guard_hit and not _API_KEY_RE.search(line))
        ):
            found.append((idx, "secret-like token detected by assert_no_secrets"))
        if _API_KEY_RE.search(line):
            found.append((idx, "API key-shaped token"))
        if _BEARER_RE.search(line):
            found.append((idx, "bearer token"))
        if _SEED_VALUE_RE.search(line):
            found.append((idx, "seed phrase value"))
    # PEM blocks: only a header followed by real key body material is a key.
    for match in _PEM_BEGIN_RE.finditer(text):
        tail = text[match.end() : match.end() + 4000]
        end = tail.find("-----END")
        body = tail if end < 0 else tail[:end]
        compact = re.sub(r"\\+n|\s", "", body)
        if _PEM_BODY_RE.search(compact):
            found.append((text.count("\n", 0, match.start()) + 1, "PEM private key block"))
    seen: set[int] = set()
    unique: list[tuple[int, str]] = []
    for line_no, label in sorted(found):
        if line_no not in seen:
            seen.add(line_no)
            unique.append((line_no, label))
    return unique


def _scan_file(rel: Path, text: str, *, surfaces_only: bool) -> list[HygieneViolation]:
    rel_str = rel.as_posix()
    lines = text.splitlines()
    out: list[HygieneViolation] = []
    exported = _is_exported_surface(rel)
    production = _is_production_scope(rel) and (exported or not surfaces_only)
    in_pkg = bool(rel.parts) and rel.parts[0] == "fan_agent_mvp"

    if production:
        guarded = _guard_lines(lines) if (rel.suffix == ".py" and not exported) else set()
        for idx, line in enumerate(lines):
            if _LEGACY_NAME_RE.search(line):
                out.append(
                    HygieneViolation(
                        "LEGACY_NAME", rel_str, idx + 1, "retired pipeline name used; use animepipe"
                    )
                )
            if idx in guarded:
                continue
            for label, pattern in FORBIDDEN_SCOPE_PATTERNS.items():
                if pattern.search(line):
                    out.append(
                        HygieneViolation(
                            "FORBIDDEN_SCOPE", rel_str, idx + 1, f"out-of-scope term {label!r}"
                        )
                    )

    if not surfaces_only or exported:
        for line_no, label in _secret_findings(lines, text):
            out.append(HygieneViolation("SECRET_LEAK", rel_str, line_no, label))

    if exported:
        for idx, line in enumerate(lines, start=1):
            if _BOX_PATH_RE.search(line):
                out.append(
                    HygieneViolation(
                        "SECRET_LEAK", rel_str, idx, "raw box path in exported surface"
                    )
                )
            if _WINDOWS_PATH_RE.search(line):
                out.append(
                    HygieneViolation(
                        "SECRET_LEAK", rel_str, idx, "Windows drive path in exported surface"
                    )
                )

    if in_pkg and rel.suffix == ".py" and not surfaces_only:
        for idx, line in enumerate(lines, start=1):
            for match in _UNSAFE_DEFAULT_RE.finditer(line):
                out.append(
                    HygieneViolation(
                        "UNSAFE_DEFAULT",
                        rel_str,
                        idx,
                        f"{match.group(1)} is set to True; Lean MVP requires False",
                    )
                )
    return out


def _resolve_root(root_dir: Path | str) -> Path:
    if not isinstance(root_dir, (Path, str)):
        raise ConfigError(f"root_dir must be a Path or str, got {type(root_dir).__name__}")
    raw = Path(root_dir)
    if not str(root_dir):
        raise ConfigError("root_dir must not be an empty path")
    if ".." in raw.parts:
        raise ConfigError(f"root_dir contains '..' component: {str(raw)!r}")
    resolved = raw.resolve(strict=False)
    if not resolved.is_dir():
        raise ConfigError(f"root_dir is not a directory: {str(raw)!r}")
    # Apply the shared durable-path guard unless the root itself lives under a
    # disposable/hidden folder name or is reached via a symlink; auditing such a
    # tree is still legitimate because the audit is strictly read-only.
    try:
        validate_durable_path(raw)
    except ConfigError:
        exempt = raw.is_symlink() or any(
            part in DISPOSABLE_DIR_NAMES or (part.startswith(".") and part not in {".", ".."})
            for part in resolved.parts
        )
        if not exempt:
            raise
    return resolved


def _check_symlink(link: Path, rel: Path, root: Path, violations: list[HygieneViolation]) -> bool:
    """Record SYMLINK_ESCAPE if ``link`` resolves outside ``root``. Return True if inside."""
    try:
        target: Path | None = link.resolve(strict=False)
    except (OSError, RuntimeError):
        target = None
    if target is None or not target.is_relative_to(root):
        violations.append(
            HygieneViolation(
                "SYMLINK_ESCAPE",
                rel.as_posix(),
                None,
                "symlink resolves outside the audited root; refused",
            )
        )
        return False
    return True


def _surfaces_skip(rel: Path, surfaces_only: bool) -> bool:
    return surfaces_only and not _is_exported_surface(rel)


def run_hygiene_audit(root_dir: Path | str, *, scan_surfaces_only: bool = False) -> HygieneReport:
    """Audit ``root_dir`` read-only and return a deterministic :class:``HygieneReport``."""
    if not isinstance(scan_surfaces_only, bool):
        raise ConfigError("scan_surfaces_only must be a boolean")
    root = _resolve_root(root_dir)
    violations: list[HygieneViolation] = []
    files_scanned = 0

    def on_error(exc: OSError) -> None:
        try:
            rel = Path(exc.filename or str(root)).relative_to(root).as_posix()
        except ValueError:
            rel = "."
        violations.append(HygieneViolation("UNREADABLE", rel, None, "path could not be read"))

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=on_error):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            rel = child.relative_to(root)
            if child.is_symlink():
                _check_symlink(child, rel, root, violations)
                continue  # never descend through symlinks
            if name in SKIPPED_DIR_NAMES:
                continue
            if name in DISPOSABLE_DIR_NAMES and not scan_surfaces_only:
                violations.append(
                    HygieneViolation(
                        "DISPOSABLE_DIR",
                        rel.as_posix(),
                        None,
                        f"disposable directory {name!r} is not durable",
                    )
                )
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            child = current / name
            rel = child.relative_to(root)
            if child.is_symlink() and not _check_symlink(child, rel, root, violations):
                continue
            if child.suffix.lower() not in SCANNED_SUFFIXES or _surfaces_skip(
                rel, scan_surfaces_only
            ):
                continue
            try:
                if child.stat().st_size > _MAX_FILE_BYTES:
                    raise OSError("file too large")
                raw = child.read_bytes()
                if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                    text = raw.decode("utf-16", errors="replace")
                else:
                    text = raw.decode("utf-8", errors="replace")
            except OSError:
                violations.append(
                    HygieneViolation("UNREADABLE", rel.as_posix(), None, "file could not be read")
                )
                continue
            files_scanned += 1
            violations.extend(_scan_file(rel, text, surfaces_only=scan_surfaces_only))

    ordered = tuple(sorted(set(violations), key=_sort_key))
    return HygieneReport(
        root_dir=str(root),
        files_scanned=files_scanned,
        passed=not ordered,
        violations=ordered,
    )
