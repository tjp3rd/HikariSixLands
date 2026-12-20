"""qa/delivery_audit: release-folder readiness auditor (local only, read-only).

audit_delivery_package(package_dir, expected_spec=None) inspects a release folder and
returns a DeliveryAuditReport made of DeliveryCheck rows. It never writes, moves, or
deletes anything, and it performs no network access.

Checks, in report order:
  1. package_dir      - the folder exists and is a directory.
  2. stray_files      - no stray temp/cache entries (__pycache__, .pytest_cache,
                        .ruff_cache, .mypy_cache, .DS_Store, Thumbs.db, *.tmp, *.pyc,
                        *.pyo, *.part, *~).
  3. checksums        - SHA256SUMS at the package root parses, every listed file exists
                        and matches its SHA-256, and every deliverable file is listed.
  4. media_present    - at least one video or audio file exists.
  5. media_spec       - each media file is readable by ffprobe (explicit timeout) and
                        matches the optional expected spec.
  6. provenance       - optional provenance ledger JSON: valid, entries cleared, and
                        (when it lists file hashes) consistent with the files on disk.

expected_spec (all keys optional; unknown keys fail the audit as a spec error):
  width, height, fps (float, tolerance 0.01), video_codec, pix_fmt,
  audio_codec, sample_rate_hz, channels, min_duration_s, max_duration_s,
  require_audio (bool), require_video (bool),
  require_checksums (bool, default True), require_provenance (bool, default False),
  provenance_file (relative path, default "provenance.json"),
  cleared_values (list of strings, default ["cleared", "approved"]),
  checksum_ignore (list of relative POSIX paths or fnmatch patterns excluded from the
  "every file listed" rule; SHA256SUMS and the provenance file are always excluded).

Every path in the report is a POSIX path relative to package_dir ("." for the package
root), so reports are portable across machines.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

__all__ = ["DeliveryCheck", "DeliveryAuditReport", "audit_delivery_package"]

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_WARN = "warn"
STATUS_SKIP = "skip"

CHECKSUM_FILE = "SHA256SUMS"
DEFAULT_PROVENANCE_FILE = "provenance.json"
DEFAULT_CLEARED_VALUES: tuple[str, ...] = ("cleared", "approved")
PROBE_TIMEOUT_S = 60
FPS_TOLERANCE = 0.01

VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"})
AUDIO_SUFFIXES = frozenset({".wav", ".flac", ".aac", ".mp3", ".m4a", ".ogg", ".opus"})

STRAY_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
STRAY_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
STRAY_FILE_PATTERNS: tuple[str, ...] = ("*.tmp", "*.pyc", "*.pyo", "*.part", "*~")

_SPEC_KEYS = frozenset({
    "width",
    "height",
    "fps",
    "video_codec",
    "pix_fmt",
    "audio_codec",
    "sample_rate_hz",
    "channels",
    "min_duration_s",
    "max_duration_s",
    "require_audio",
    "require_video",
    "require_checksums",
    "require_provenance",
    "provenance_file",
    "cleared_values",
    "checksum_ignore",
})

_HASH_CHUNK = 1 << 20


@dataclass(frozen=True)
class DeliveryCheck:
    """One audit row: a named check, its status, a portable relative path, and detail."""

    name: str
    status: str
    path: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "name": str(self.name),
            "status": str(self.status),
            "path": str(self.path),
            "detail": str(self.detail),
        }


@dataclass
class DeliveryAuditReport:
    """Result of audit_delivery_package. passed is True only when no check failed."""

    package: str
    passed: bool
    checks: list[DeliveryCheck] = field(default_factory=list)
    media_files: list[str] = field(default_factory=list)
    stray_files: list[str] = field(default_factory=list)

    @property
    def failures(self) -> list[DeliveryCheck]:
        """Return the failing checks, in report order."""
        return [c for c in self.checks if c.status == STATUS_FAIL]

    @property
    def warnings(self) -> list[DeliveryCheck]:
        """Return the warning checks, in report order."""
        return [c for c in self.checks if c.status == STATUS_WARN]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "package": str(self.package),
            "passed": bool(self.passed),
            "failure_count": len(self.failures),
            "warning_count": len(self.warnings),
            "media_files": list(self.media_files),
            "stray_files": list(self.stray_files),
            "checks": [c.to_dict() for c in self.checks],
        }


# --------------------------------------------------------------------------- helpers


def _rel(path: Path, root: Path) -> str:
    rel = path.relative_to(root).as_posix()
    return rel if rel else "."


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_stray(path: Path, is_dir: bool) -> bool:
    name = path.name
    if is_dir:
        return name in STRAY_DIR_NAMES
    if name in STRAY_FILE_NAMES:
        return True
    return any(fnmatch.fnmatchcase(name, pat) for pat in STRAY_FILE_PATTERNS)


def _walk(root: Path) -> tuple[list[Path], list[Path]]:
    """Return (files, stray entries) under root, sorted; stray dirs are not descended."""
    files: list[Path] = []
    stray: list[Path] = []

    def visit(folder: Path) -> None:
        for child in sorted(folder.iterdir(), key=lambda p: p.name):
            if child.is_symlink():
                if _is_stray(child, False):
                    stray.append(child)
                else:
                    files.append(child)
                continue
            if child.is_dir():
                if _is_stray(child, True):
                    stray.append(child)
                else:
                    visit(child)
            elif child.is_file():
                if _is_stray(child, False):
                    stray.append(child)
                else:
                    files.append(child)

    visit(root)
    return files, stray


def _safe_rel_target(root: Path, rel: str) -> Path | None:
    """Resolve a manifest-relative path, or None if it escapes root or is absolute."""
    if not rel or "\\" in rel:
        return None
    pure = PurePosixPath(rel)
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        return None
    target = root.joinpath(*pure.parts)
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return target


def _is_hex_sha256(value: str) -> bool:
    return len(value) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in value)


# --------------------------------------------------------------------------- spec


class _SpecError(ValueError):
    pass


def _normalize_spec(expected_spec: Mapping[str, Any] | None) -> dict[str, Any]:
    if expected_spec is None:
        spec: dict[str, Any] = {}
    elif isinstance(expected_spec, Mapping):
        spec = dict(expected_spec)
    else:
        raise _SpecError("expected_spec must be a mapping or None")
    unknown = sorted(str(k) for k in spec if k not in _SPEC_KEYS)
    if unknown:
        raise _SpecError("unknown expected_spec keys: " + ", ".join(unknown))
    for key in ("width", "height", "sample_rate_hz", "channels"):
        if key in spec and (isinstance(spec[key], bool) or not isinstance(spec[key], int) or spec[key] <= 0):
            raise _SpecError(f"{key} must be a positive integer")
    for key in ("fps", "min_duration_s", "max_duration_s"):
        if key in spec:
            value = spec[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise _SpecError(f"{key} must be a positive finite number")
    for key in ("video_codec", "pix_fmt", "audio_codec", "provenance_file"):
        if key in spec and (not isinstance(spec[key], str) or not spec[key].strip()):
            raise _SpecError(f"{key} must be a non-empty string")
    for key in ("require_audio", "require_video", "require_checksums", "require_provenance"):
        if key in spec and not isinstance(spec[key], bool):
            raise _SpecError(f"{key} must be a boolean")
    for key in ("cleared_values", "checksum_ignore"):
        if key in spec:
            value = spec[key]
            if isinstance(value, str) or not isinstance(value, (list, tuple)):
                raise _SpecError(f"{key} must be a list of strings")
            if not all(isinstance(v, str) and v for v in value):
                raise _SpecError(f"{key} must contain only non-empty strings")
    if "min_duration_s" in spec and "max_duration_s" in spec and spec["min_duration_s"] > spec["max_duration_s"]:
        raise _SpecError("min_duration_s must not exceed max_duration_s")
    return spec


# --------------------------------------------------------------------------- checks


def _check_checksums(
    root: Path, files: list[Path], spec: Mapping[str, Any], provenance_rel: str
) -> list[DeliveryCheck]:
    checks: list[DeliveryCheck] = []
    manifest = root / CHECKSUM_FILE
    required = bool(spec.get("require_checksums", True))
    if not manifest.is_file():
        status = STATUS_FAIL if required else STATUS_SKIP
        return [DeliveryCheck("checksums", status, CHECKSUM_FILE, f"{CHECKSUM_FILE} not found")]
    try:
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [DeliveryCheck("checksums", STATUS_FAIL, CHECKSUM_FILE, f"cannot read {CHECKSUM_FILE}: {type(exc).__name__}")]

    listed: dict[str, str] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not _is_hex_sha256(parts[0]):
            checks.append(DeliveryCheck("checksums", STATUS_FAIL, CHECKSUM_FILE, f"line {lineno}: malformed entry"))
            continue
        name = parts[1]
        if name[:1] in (" ", "*"):
            name = name[1:]
        target = _safe_rel_target(root, name)
        if target is None:
            checks.append(DeliveryCheck("checksums", STATUS_FAIL, CHECKSUM_FILE, f"line {lineno}: unsafe path {name!r}"))
            continue
        rel = PurePosixPath(name).as_posix()
        if rel in listed:
            checks.append(DeliveryCheck("checksums", STATUS_FAIL, rel, f"line {lineno}: duplicate entry"))
            continue
        listed[rel] = parts[0].lower()
        if target.is_symlink() or not target.is_file():
            checks.append(DeliveryCheck("checksums", STATUS_FAIL, rel, "listed file is missing"))
            continue
        actual = _sha256_file(target)
        if actual != listed[rel]:
            checks.append(DeliveryCheck("checksums", STATUS_FAIL, rel, "sha256 mismatch"))
        else:
            checks.append(DeliveryCheck("checksums", STATUS_PASS, rel, "sha256 matches"))

    ignore = [str(p) for p in spec.get("checksum_ignore", ())]
    for path in files:
        rel = _rel(path, root)
        if rel in (CHECKSUM_FILE, provenance_rel) or rel in listed:
            continue
        if any(rel == pat or fnmatch.fnmatchcase(rel, pat) for pat in ignore):
            continue
        checks.append(DeliveryCheck("checksums", STATUS_FAIL, rel, f"file is not listed in {CHECKSUM_FILE}"))
    if not listed and not any(c.status == STATUS_FAIL for c in checks):
        checks.append(DeliveryCheck("checksums", STATUS_FAIL, CHECKSUM_FILE, f"{CHECKSUM_FILE} lists no files"))
    return checks


def _probe(path: Path) -> tuple[dict[str, Any] | None, str]:
    if shutil.which("ffprobe") is None:
        return None, "ffprobe not found on PATH"
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=PROBE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return None, f"ffprobe timed out after {PROBE_TIMEOUT_S} s"
    except OSError as exc:
        return None, f"ffprobe could not run: {type(exc).__name__}"
    if proc.returncode != 0:
        return None, "ffprobe could not read the file"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, "ffprobe returned invalid JSON"
    if not isinstance(data, dict):
        return None, "ffprobe returned unexpected data"
    return data, ""


def _fps(stream: Mapping[str, Any]) -> float | None:
    for key in ("avg_frame_rate", "r_frame_rate"):
        value = stream.get(key)
        if isinstance(value, str) and value not in ("", "0/0"):
            try:
                frac = Fraction(value)
            except (ValueError, ZeroDivisionError):
                continue
            if frac > 0:
                return float(frac)
    return None


def _duration(data: Mapping[str, Any], streams: list[Mapping[str, Any]]) -> float | None:
    fmt = data.get("format")
    candidates: list[Any] = []
    if isinstance(fmt, Mapping):
        candidates.append(fmt.get("duration"))
    candidates.extend(s.get("duration") for s in streams)
    for value in candidates:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    return None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _check_media_file(path: Path, rel: str, spec: Mapping[str, Any]) -> list[DeliveryCheck]:
    data, error = _probe(path)
    if data is None:
        return [DeliveryCheck("media_spec", STATUS_FAIL, rel, error)]
    raw_streams = data.get("streams")
    streams = [s for s in raw_streams if isinstance(s, Mapping)] if isinstance(raw_streams, list) else []
    video = [s for s in streams if s.get("codec_type") == "video" and not _is_cover_art(s)]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    suffix = path.suffix.lower()
    problems: list[str] = []
    facts: list[str] = []

    if suffix in VIDEO_SUFFIXES or (suffix not in AUDIO_SUFFIXES and video):
        if not video:
            problems.append("no video stream")
        else:
            v = video[0]
            width, height = _int_or_none(v.get("width")), _int_or_none(v.get("height"))
            fps = _fps(v)
            facts.append(f"video {v.get('codec_name')} {width}x{height} {v.get('pix_fmt')}")
            if fps is not None:
                facts.append(f"{round(fps, 3)} fps")
            if "width" in spec and width != spec["width"]:
                problems.append(f"width {width} != {spec['width']}")
            if "height" in spec and height != spec["height"]:
                problems.append(f"height {height} != {spec['height']}")
            if "fps" in spec and (fps is None or abs(fps - float(spec["fps"])) > FPS_TOLERANCE):
                problems.append(f"fps {None if fps is None else round(fps, 3)} != {spec['fps']}")
            if "video_codec" in spec and str(v.get("codec_name")) != spec["video_codec"]:
                problems.append(f"video codec {v.get('codec_name')} != {spec['video_codec']}")
            if "pix_fmt" in spec and str(v.get("pix_fmt")) != spec["pix_fmt"]:
                problems.append(f"pix_fmt {v.get('pix_fmt')} != {spec['pix_fmt']}")
        if spec.get("require_audio", False) and not audio:
            problems.append("required audio stream missing")
    else:
        if spec.get("require_video", False):
            problems.append("required video stream missing")
        if not audio:
            problems.append("no audio stream")

    if audio:
        a = audio[0]
        rate = _int_or_none(a.get("sample_rate"))
        channels = _int_or_none(a.get("channels"))
        facts.append(f"audio {a.get('codec_name')} {rate} Hz {channels} ch")
        if "audio_codec" in spec and str(a.get("codec_name")) != spec["audio_codec"]:
            problems.append(f"audio codec {a.get('codec_name')} != {spec['audio_codec']}")
        if "sample_rate_hz" in spec and rate != spec["sample_rate_hz"]:
            problems.append(f"sample rate {rate} != {spec['sample_rate_hz']}")
        if "channels" in spec and channels != spec["channels"]:
            problems.append(f"channels {channels} != {spec['channels']}")

    if "min_duration_s" in spec or "max_duration_s" in spec:
        duration = _duration(data, streams)
        if duration is None:
            problems.append("duration unavailable")
        else:
            facts.append(f"{round(duration, 3)} s")
            if "min_duration_s" in spec and duration < float(spec["min_duration_s"]) - 1e-6:
                problems.append(f"duration {round(duration, 3)} s < {spec['min_duration_s']} s")
            if "max_duration_s" in spec and duration > float(spec["max_duration_s"]) + 1e-6:
                problems.append(f"duration {round(duration, 3)} s > {spec['max_duration_s']} s")

    summary = ", ".join(facts) if facts else "no streams"
    if problems:
        return [DeliveryCheck("media_spec", STATUS_FAIL, rel, "; ".join(problems) + f" ({summary})")]
    return [DeliveryCheck("media_spec", STATUS_PASS, rel, summary)]


def _is_cover_art(stream: Mapping[str, Any]) -> bool:
    disp = stream.get("disposition")
    return isinstance(disp, Mapping) and bool(disp.get("attached_pic"))


def _entry_path(entry: Mapping[str, Any]) -> str | None:
    for key in ("path", "file", "asset", "relative_path"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _entry_cleared(entry: Mapping[str, Any], cleared: set[str]) -> bool | None:
    if isinstance(entry.get("cleared"), bool):
        return bool(entry["cleared"])
    for key in ("clearance", "clearance_status", "status"):
        value = entry.get(key)
        if isinstance(value, str):
            return value.strip().lower() in cleared
    return None


def _resolve_nested_provenance_target(
    root: Path, ledger_dir: Path, rel: str, recorded_sha: Any
) -> tuple[Path | None, str]:
    """Resolve a provenance entry path relative to ledger_dir or nested subfolders under root."""
    if ledger_dir != root:
        try:
            ledger_rel = ledger_dir.relative_to(root).as_posix()
        except ValueError:
            ledger_rel = ""
        if ledger_rel:
            candidate_rel = f"{ledger_rel}/{rel}"
            candidate = _safe_rel_target(root, candidate_rel)
            if candidate is not None and candidate.is_file():
                return candidate, PurePosixPath(candidate_rel).as_posix()

    suffix = f"/{rel}"
    files, _ = _walk(root)
    matches: list[tuple[Path, str]] = []
    for p in files:
        if p.is_symlink() or not p.is_file():
            continue
        p_rel = _rel(p, root)
        if p_rel.endswith(suffix):
            matches.append((p, p_rel))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1 and isinstance(recorded_sha, str) and _is_hex_sha256(recorded_sha):
        want = recorded_sha.lower()
        exact = [(p, r) for p, r in matches if _sha256_file(p) == want]
        if len(exact) == 1:
            return exact[0]
    return None, rel


def _check_provenance(root: Path, spec: Mapping[str, Any], provenance_rel: str) -> list[DeliveryCheck]:
    required = bool(spec.get("require_provenance", False))
    ledger_path = _safe_rel_target(root, provenance_rel)
    if ledger_path is None:
        return [DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, "provenance_file must be a safe relative path")]
    if not ledger_path.is_file():
        status = STATUS_FAIL if required else STATUS_SKIP
        return [DeliveryCheck("provenance", status, provenance_rel, "provenance ledger not found")]
    try:
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, f"provenance ledger unreadable: {type(exc).__name__}")]

    if isinstance(data, list):
        entries: Any = data
        ledger_ready: Any = None
    elif isinstance(data, dict):
        entries = data.get("entries", data.get("assets"))
        ledger_ready = data.get("clearance_ready")
    else:
        entries = None
        ledger_ready = None
    if not isinstance(entries, list):
        return [DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, "provenance ledger has no entries list")]

    cleared_raw = spec.get("cleared_values", DEFAULT_CLEARED_VALUES)
    cleared = {str(v).strip().lower() for v in cleared_raw}
    checks: list[DeliveryCheck] = []
    if ledger_ready is False:
        checks.append(DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, "ledger marks clearance_ready=false"))
    if not entries:
        checks.append(DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, "provenance ledger has no entries"))
    for index, entry in enumerate(entries):
        label = f"entry {index}"
        if not isinstance(entry, Mapping):
            checks.append(DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, f"{label}: not an object"))
            continue
        raw_path = _entry_path(entry)
        rel = provenance_rel
        target: Path | None = None
        if raw_path is not None:
            target = _safe_rel_target(root, raw_path)
            if target is None:
                checks.append(DeliveryCheck("provenance", STATUS_FAIL, provenance_rel, f"{label}: unsafe path {raw_path!r}"))
                continue
            rel = PurePosixPath(raw_path).as_posix()
            if not target.is_file():
                resolved_target, resolved_rel = _resolve_nested_provenance_target(
                    root, ledger_path.parent, rel, entry.get("sha256")
                )
                if resolved_target is not None:
                    target = resolved_target
                    rel = resolved_rel
            label = rel
        is_cleared = _entry_cleared(entry, cleared)
        if is_cleared is None:
            checks.append(DeliveryCheck("provenance", STATUS_FAIL, rel, f"{label}: no clearance recorded"))
        elif not is_cleared:
            checks.append(DeliveryCheck("provenance", STATUS_FAIL, rel, f"{label}: not cleared"))
        else:
            detail = f"{label}: cleared"
            if target is not None and not target.is_file():
                checks.append(DeliveryCheck("provenance", STATUS_FAIL, rel, f"{label}: referenced file is missing"))
                continue
            recorded = entry.get("sha256")
            if target is not None and isinstance(recorded, str) and _is_hex_sha256(recorded):
                if _sha256_file(target) != recorded.lower():
                    checks.append(DeliveryCheck("provenance", STATUS_FAIL, rel, f"{label}: sha256 differs from ledger"))
                    continue
            checks.append(DeliveryCheck("provenance", STATUS_PASS, rel, detail))
    return checks


# --------------------------------------------------------------------------- entry point


def audit_delivery_package(
    package_dir: str | Path, expected_spec: Mapping[str, Any] | None = None
) -> DeliveryAuditReport:
    """Audit a release folder for delivery readiness and return a DeliveryAuditReport.

    Raises TypeError if package_dir is not a str or Path. A missing folder, an invalid
    expected_spec, or any failed check sets passed=False and records a failing check.
    """
    if not isinstance(package_dir, (str, Path)):
        raise TypeError("package_dir must be a str or pathlib.Path")
    root = Path(package_dir)
    report = DeliveryAuditReport(package=root.name or ".", passed=False)

    try:
        spec = _normalize_spec(expected_spec)
    except _SpecError as exc:
        report.checks.append(DeliveryCheck("expected_spec", STATUS_FAIL, ".", str(exc)))
        return report
    report.checks.append(DeliveryCheck("expected_spec", STATUS_PASS, ".", "expected spec accepted"))

    if not root.is_dir():
        report.checks.append(DeliveryCheck("package_dir", STATUS_FAIL, ".", "package folder not found"))
        return report
    report.checks.append(DeliveryCheck("package_dir", STATUS_PASS, ".", "package folder found"))

    files, stray = _walk(root)
    report.stray_files = [_rel(p, root) for p in stray]
    if stray:
        for p in stray:
            report.checks.append(DeliveryCheck("stray_files", STATUS_FAIL, _rel(p, root), "stray temp/cache entry"))
    else:
        report.checks.append(DeliveryCheck("stray_files", STATUS_PASS, ".", "no stray temp/cache entries"))

    provenance_rel = str(spec.get("provenance_file", DEFAULT_PROVENANCE_FILE))
    prov_target = _safe_rel_target(root, provenance_rel)
    if prov_target is not None:
        provenance_rel = PurePosixPath(provenance_rel).as_posix()
    report.checks.extend(_check_checksums(root, files, spec, provenance_rel))

    media = [
        p for p in files
        if not p.is_symlink() and p.suffix.lower() in (VIDEO_SUFFIXES | AUDIO_SUFFIXES)
    ]
    report.media_files = [_rel(p, root) for p in media]
    if media:
        report.checks.append(DeliveryCheck("media_present", STATUS_PASS, ".", f"{len(media)} media file(s) found"))
        for p in media:
            report.checks.extend(_check_media_file(p, _rel(p, root), spec))
    else:
        report.checks.append(DeliveryCheck("media_present", STATUS_FAIL, ".", "no video or audio files found"))

    report.checks.extend(_check_provenance(root, spec, provenance_rel))

    report.passed = not any(c.status == STATUS_FAIL for c in report.checks)
    return report
