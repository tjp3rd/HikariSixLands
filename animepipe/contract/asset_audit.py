"""AssetPack auditor: hash drift, image uniformity, alpha, turnarounds, and licenses.

Audits a real AssetPack directory (see animepipe.contract.asset_pack: a folder with a compiled
sheet.json mapping slot names to pack-relative image paths) plus an optional manifest.json that
records SHA-256 hashes, per-file license tags, and a pack-level license_ref.

Every path that appears in a finding or report is POSIX-relative to the pack directory, so reports
are portable and never contain absolute workspace paths.

Severities:
- "error": blocks the pack (report passed is False when any error exists).
- "warning": informational; does not fail the audit (e.g. a missing hash manifest).

Deterministic and offline: standard library + Pillow only; $0.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, UnidentifiedImageError

from animepipe.contract.asset_pack import IMAGE_EXTENSIONS, SHEET_FILENAME, SLOT_CATEGORIES

MANIFEST_FILENAME = "manifest.json"
DEFAULT_REQUIRED_TURNAROUNDS: tuple[str, ...] = ("front", "side", "back")
DEFAULT_ALLOWED_LICENSES: tuple[str, ...] = (
    "CC0",
    "CC-BY-4.0",
    "MIT",
    "Apache-2.0",
    "proprietary-owned",
    "commercial-cleared",
)
# Categories whose images are expected to be transparent cut-outs (backgrounds usually sit in props).
SPRITE_CATEGORIES: tuple[str, ...] = ("angles", "expressions", "deltas")
# Categories that must share one aspect ratio (error); props/deltas mixes (e.g. props + backgrounds) only warn.
UNIFORM_CATEGORIES: tuple[str, ...] = ("angles", "expressions")

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_NONCOMMERCIAL_RE = re.compile(r"(^|[^a-z])nc([^a-z]|$)|non[\s_-]*commercial")
_UNKNOWN_LICENSES = frozenset({"", "unknown", "unspecified", "none", "n/a", "na", "tbd", "unclear"})
_ABS_PATH_RE = re.compile(r"(?<![\w.:/-])/(?:workspace|home|tmp|root|Users|mnt|var)/[^\s'\"]*")

__all__ = [
    "AssetAuditReport",
    "AuditFinding",
    "DEFAULT_ALLOWED_LICENSES",
    "DEFAULT_REQUIRED_TURNAROUNDS",
    "MANIFEST_FILENAME",
    "audit_asset_pack",
]


@dataclass(frozen=True)
class AuditFinding:
    severity: str  # "error" | "warning"
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"severity": self.severity, "code": self.code, "path": self.path, "message": self.message}


@dataclass
class AssetAuditReport:
    pack_id: str
    passed: bool
    checked_files: int
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def errors(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.severity == "warning"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "passed": self.passed,
            "checked_files": self.checked_files,
            "findings": [f.to_dict() for f in self.findings],
        }


def _scrub(text: str, root: Path) -> str:
    """Remove absolute locations: the pack root becomes '.', other absolute dirs become '<abs>/'."""
    out = str(text)
    for r in sorted({str(root), str(root.resolve())}, key=len, reverse=True):
        if r and r != "/":
            out = out.replace(r + "/", "").replace(r, ".")
    return _ABS_PATH_RE.sub(lambda m: "<abs>/" + m.group(0).rsplit("/", 1)[-1], out)


class _Audit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.findings: list[AuditFinding] = []

    def error(self, code: str, path: str, message: str) -> None:
        self.findings.append(AuditFinding("error", code, _scrub(path, self.root), _scrub(message, self.root)))

    def warn(self, code: str, path: str, message: str) -> None:
        self.findings.append(AuditFinding("warning", code, _scrub(path, self.root), _scrub(message, self.root)))


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(root: Path, rel: str) -> Path | None:
    """Resolve a pack-relative path; None if it is absolute or escapes the pack directory."""
    p = Path(rel)
    if p.is_absolute():
        return None
    try:
        (root / p).resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return root / p


def _norm_license(value: str) -> str:
    return re.sub(r"[\s_]+", "-", value.strip().lower())


def _has_alpha(img: Image.Image) -> bool:
    if "A" in img.getbands():
        return True
    return "transparency" in img.info


def _view_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}


def _matches_view(name: str, rel: str, view: str) -> bool:
    wanted = _view_tokens(view)
    if not wanted:
        return False
    tokens = _view_tokens(name) | _view_tokens(Path(rel).stem)
    norm_view = re.sub(r"[^a-z0-9]+", "_", view.lower()).strip("_")
    if norm_view in ("three_quarter", "three_quarters", "3_4"):
        joined = "".join(sorted(tokens))
        return ({"three", "quarter"} <= tokens) or ({"3", "4"} <= tokens) or "threequarter" in joined
    return wanted <= tokens


def _manifest_files(doc: dict[str, Any]) -> tuple[dict[str, dict[str, Any]] | None, bool]:
    """Normalise the manifest file table to {relative_path: entry}. Second value: table malformed."""
    raw: Any = None
    present = False
    for key in ("files", "sha256", "hashes"):
        if key in doc:
            raw = doc[key]
            present = True
            break
    if not present:
        return None, False
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for rel, value in raw.items():
            if isinstance(value, str):
                out[str(rel)] = {"sha256": value}
            elif isinstance(value, dict):
                out[str(rel)] = dict(value)
            else:
                out[str(rel)] = {"sha256": value}
        return out, False
    if isinstance(raw, list):
        bad = False
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                out[item["path"]] = {k: v for k, v in item.items() if k != "path"}
            else:
                bad = True
        return out, bad
    return None, True


def _check_license(audit: _Audit, value: Any, where: str, path: str, allowed: dict[str, str]) -> None:
    if value is None or (isinstance(value, str) and not value.strip()):
        audit.error("LICENSE_MISSING", path, f"{where} has no license tag")
        return
    if not isinstance(value, str):
        audit.error("LICENSE_INVALID", path, f"{where} license tag must be a string, got {type(value).__name__}")
        return
    norm = _norm_license(value)
    if norm in _UNKNOWN_LICENSES:
        audit.error("LICENSE_UNKNOWN", path, f"{where} license {value!r} is unknown or unspecified")
        return
    if _NONCOMMERCIAL_RE.search(norm):
        audit.error("LICENSE_NON_COMMERCIAL", path, f"{where} license {value!r} is non-commercial (NC) and not cleared")
        return
    if norm not in allowed:
        audit.error(
            "LICENSE_NOT_ALLOWED",
            path,
            f"{where} license {value!r} is not in the commercial-safe allowlist ({', '.join(allowed.values())})",
        )


def audit_asset_pack(
    pack_path: str | Path,
    *,
    required_turnarounds: Iterable[str] = DEFAULT_REQUIRED_TURNAROUNDS,
    allowed_licenses: Iterable[str] = DEFAULT_ALLOWED_LICENSES,
) -> AssetAuditReport:
    """Audit an AssetPack directory (or its sheet.json / manifest.json) and return a portable report."""
    given = Path(pack_path)
    root = given.parent if given.is_file() and given.name in (SHEET_FILENAME, MANIFEST_FILENAME) else given
    audit = _Audit(root)
    allowed = {_norm_license(a): a for a in allowed_licenses}
    required = tuple(required_turnarounds)

    if not root.is_dir():
        audit.error("PACK_NOT_FOUND", ".", "AssetPack directory not found")
        return AssetAuditReport(pack_id=root.name or ".", passed=False, checked_files=0, findings=audit.findings)

    # ------------------------------------------------------------------ sheet.json
    sheet: dict[str, Any] | None = None
    sheet_path = root / SHEET_FILENAME
    if not sheet_path.is_file():
        audit.error("SHEET_MISSING", SHEET_FILENAME, "AssetPack sheet.json not found (run compile_sheet first)")
    else:
        doc, err = _read_json(sheet_path)
        if err is not None:
            audit.error("SHEET_INVALID", SHEET_FILENAME, f"sheet.json could not be read: {err}")
        elif not isinstance(doc, dict):
            audit.error("SHEET_INVALID", SHEET_FILENAME, "sheet.json root must be a JSON object")
        else:
            sheet = doc
            for cat in SLOT_CATEGORIES:
                if cat in sheet and not isinstance(sheet[cat], dict):
                    audit.error("SHEET_INVALID", SHEET_FILENAME, f"sheet.json {cat!r} must be an object of slot -> path")

    # ------------------------------------------------------------------ manifest.json
    manifest: dict[str, Any] | None = None
    manifest_path = root / MANIFEST_FILENAME
    if manifest_path.is_file():
        doc, err = _read_json(manifest_path)
        if err is not None:
            audit.error("MANIFEST_INVALID", MANIFEST_FILENAME, f"manifest.json could not be read: {err}")
        elif not isinstance(doc, dict):
            audit.error("MANIFEST_INVALID", MANIFEST_FILENAME, "manifest.json root must be a JSON object")
        else:
            manifest = doc
    else:
        audit.warn("MANIFEST_MISSING", MANIFEST_FILENAME, "no manifest.json; SHA-256 drift cannot be verified")

    pack_id = root.name
    for src in (sheet, manifest):
        if src and isinstance(src.get("pack_id"), str) and src["pack_id"]:
            pack_id = src["pack_id"]
            break

    # ------------------------------------------------------------------ collect slot files from sheet
    slots: list[tuple[str, str, str]] = []  # (category, slot name, relative path)
    if sheet is not None:
        for cat in SLOT_CATEGORIES:
            mapping = sheet.get(cat)
            if not isinstance(mapping, dict):
                continue
            for name, rel in sorted(mapping.items(), key=lambda kv: str(kv[0])):
                if not isinstance(rel, str) or not rel:
                    audit.error("SHEET_INVALID", SHEET_FILENAME, f"sheet.json {cat}/{name} path must be a non-empty string")
                    continue
                slots.append((cat, str(name), rel))

    # ------------------------------------------------------------------ hash manifest drift
    manifest_entries: dict[str, dict[str, Any]] | None = None
    if manifest is not None:
        manifest_entries, malformed = _manifest_files(manifest)
        if malformed:
            audit.error("MANIFEST_INVALID", MANIFEST_FILENAME, "manifest.json file table has an unexpected shape")
        if manifest_entries is None:
            if not malformed:
                audit.warn("MANIFEST_NO_HASHES", MANIFEST_FILENAME, "manifest.json has no file hash table; SHA-256 drift not verified")
        else:
            for rel in sorted(manifest_entries):
                entry = manifest_entries[rel]
                target = _inside(root, rel)
                if target is None:
                    audit.error("PATH_NOT_PORTABLE", MANIFEST_FILENAME, f"manifest entry {rel!r} is absolute or escapes the pack")
                    continue
                recorded = entry.get("sha256", entry.get("hash"))
                if not target.is_file():
                    audit.error("FILE_MISSING", rel, "file listed in manifest.json is missing on disk")
                    continue
                if recorded is None:
                    audit.warn("HASH_MISSING", rel, "manifest entry has no sha256; drift not verified for this file")
                    continue
                if not isinstance(recorded, str) or not _SHA256_RE.match(recorded.strip()):
                    audit.error("HASH_INVALID", rel, "manifest sha256 must be a 64-character hex digest")
                    continue
                actual = _sha256(target)
                if actual != recorded.strip().lower():
                    audit.error(
                        "HASH_DRIFT",
                        rel,
                        f"SHA-256 drift: manifest {recorded.strip().lower()[:12]}..., on disk {actual[:12]}...",
                    )
            tracked = set(manifest_entries)
            for cat, name, rel in slots:
                if rel not in tracked and _inside(root, rel) is not None:
                    audit.warn("UNTRACKED_FILE", rel, f"{cat}/{name} is in sheet.json but not tracked in manifest.json")

    # ------------------------------------------------------------------ images
    checked = 0
    info: dict[str, dict[str, Any]] = {}  # rel -> {size, alpha, category, label}
    seen: set[str] = set()
    for cat, name, rel in slots:
        label = f"{cat}/{name}"
        target = _inside(root, rel)
        if target is None:
            audit.error("PATH_NOT_PORTABLE", SHEET_FILENAME, f"{label} path {rel!r} is absolute or escapes the pack")
            continue
        if not target.is_file():
            if not (manifest_entries and rel in manifest_entries):
                audit.error("FILE_MISSING", rel, f"{label} file is missing on disk")
            continue
        if rel in seen:
            continue
        seen.add(rel)
        if target.suffix.lower() not in IMAGE_EXTENSIONS:
            audit.warn("UNSUPPORTED_EXTENSION", rel, f"{label} is not a recognised image type")
            continue
        try:
            with Image.open(target) as img:
                img.load()
                size = img.size
                alpha = _has_alpha(img)
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            audit.error("UNREADABLE_IMAGE", rel, f"{label} could not be decoded: {type(exc).__name__}")
            continue
        checked += 1
        info[rel] = {"size": size, "alpha": alpha, "category": cat, "label": label}

    # Resolution / aspect-ratio uniformity and alpha consistency, per category.
    for cat in SLOT_CATEGORIES:
        members = sorted(rel for rel, d in info.items() if d["category"] == cat)
        if len(members) < 2:
            if len(members) == 1 and cat in SPRITE_CATEGORIES and not info[members[0]]["alpha"]:
                audit.warn("ALPHA_MISSING", members[0], f"{info[members[0]]['label']} has no alpha channel (expected transparent sprite cut-out)")
            continue
        ref = members[0]
        ref_size = info[ref]["size"]
        ref_aspect = Fraction(*ref_size)
        for rel in members[1:]:
            size = info[rel]["size"]
            if Fraction(*size) != ref_aspect and cat not in UNIFORM_CATEGORIES:
                audit.warn(
                    "ASPECT_RATIO_MISMATCH",
                    rel,
                    f"{cat}: aspect {size[0]}x{size[1]} differs from {ref} ({ref_size[0]}x{ref_size[1]})",
                )
            elif Fraction(*size) != ref_aspect:
                audit.error(
                    "ASPECT_RATIO_MISMATCH",
                    rel,
                    f"{cat}: aspect {size[0]}x{size[1]} differs from {ref} ({ref_size[0]}x{ref_size[1]})",
                )
            elif size != ref_size:
                audit.warn(
                    "RESOLUTION_MISMATCH",
                    rel,
                    f"{cat}: resolution {size[0]}x{size[1]} differs from {ref} ({ref_size[0]}x{ref_size[1]})",
                )
        without = [rel for rel in members if not info[rel]["alpha"]]
        with_alpha = [rel for rel in members if info[rel]["alpha"]]
        if without and with_alpha:
            audit.warn(
                "ALPHA_INCONSISTENT",
                without[0],
                f"{cat}: mixed alpha presence ({len(without)} of {len(members)} without an alpha channel)",
            )
        elif without and cat in SPRITE_CATEGORIES:
            for rel in without:
                audit.warn("ALPHA_MISSING", rel, f"{info[rel]['label']} has no alpha channel (expected transparent sprite cut-out)")

    # ------------------------------------------------------------------ turnarounds
    angle_slots = [(name, rel) for cat, name, rel in slots if cat == "angles"]
    sheet_label = SHEET_FILENAME if sheet is not None else "."
    for view in required:
        found = False
        for name, rel in angle_slots:
            target = _inside(root, rel)
            if _matches_view(name, rel, view) and target is not None and target.is_file():
                found = True
                break
        if not found:
            audit.error("TURNAROUND_MISSING", sheet_label, f"required turnaround view {view!r} is missing from angles")

    # ------------------------------------------------------------------ licenses
    license_seen = False
    for src, srcname in ((manifest, MANIFEST_FILENAME), (sheet, SHEET_FILENAME)):
        if not src:
            continue
        for key in ("license_ref", "license"):
            if key in src:
                license_seen = True
                _check_license(audit, src[key], f"{srcname} {key}", srcname, allowed)
    per_file_licensed: set[str] = set()
    if manifest_entries:
        for rel in sorted(manifest_entries):
            entry = manifest_entries[rel]
            for key in ("license_ref", "license"):
                if key in entry:
                    per_file_licensed.add(rel)
                    _check_license(audit, entry[key], f"manifest entry {key}", rel, allowed)
    if per_file_licensed and not license_seen:
        for cat, name, rel in slots:
            if rel not in per_file_licensed:
                audit.error("LICENSE_MISSING", rel, f"{cat}/{name} has no license tag")
    if not license_seen and not per_file_licensed:
        audit.error(
            "LICENSE_MISSING",
            MANIFEST_FILENAME if manifest is not None else ".",
            "AssetPack has no license_ref or license tag",
        )

    order = {"error": 0, "warning": 1}
    findings = sorted(audit.findings, key=lambda f: (order.get(f.severity, 2), f.code, f.path, f.message))
    passed = not any(f.severity == "error" for f in findings)
    return AssetAuditReport(pack_id=_scrub(pack_id, root), passed=passed, checked_files=checked, findings=findings)
