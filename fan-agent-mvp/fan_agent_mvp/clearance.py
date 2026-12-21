"""Fail-closed Mamori rights-clearance (Gate 2) for the 30Tics Fan Agent Lean MVP.

Pure standard library. Builds a per-drop provenance record that defaults to
``pending``, applies the hard-coded Mamori provider rules, writes a JSON +
1-page Markdown clearance bundle, and verifies 100% file parity between
``SHA256SUMS`` and the provenance record. Nothing here posts, spends or
uploads anything.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import (
    ClearanceStatus,
    RightsAssetEntry,
    RightsClearanceRecord,
    SchemaError,
)

__all__ = [
    "AI_DISCLOSURE_MUSIC_PROVIDERS",
    "BLOCKED_VOICE_PROVIDERS",
    "CLEARED_PACK_PREFIX",
    "HELD_MUSIC_PROVIDERS",
    "ClearanceError",
    "build_provenance_record",
    "render_clearance_sheet",
    "verify_provenance_parity",
    "write_clearance_bundle",
]

# Mamori hard-coded provider rules (case-insensitive substring match on provider or notes).
BLOCKED_VOICE_PROVIDERS: tuple[str, ...] = ("fish.audio", "fish audio", "fish_audio")
HELD_MUSIC_PROVIDERS: tuple[str, ...] = ("fantasy+", "fantasy plus")
AI_DISCLOSURE_MUSIC_PROVIDERS: tuple[str, ...] = ("suno",)
CLEARED_PACK_PREFIX = "CLEARED-PACK:"

_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_SAFE_DROP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_CHECKSUM_CONTROL_NAMES = frozenset({"sha256sums"})


class ClearanceError(ValueError):
    """Raised when a clearance record or bundle cannot be built or written safely."""


# ---------------------------------------------------------------------------
# Provider rules
# ---------------------------------------------------------------------------


def _mentions(asset: RightsAssetEntry, needles: tuple[str, ...]) -> bool:
    haystacks = (asset.provider.casefold(), asset.notes.casefold())
    return any(needle.casefold() in hay for needle in needles for hay in haystacks)


def _apply_mamori_rules(asset: RightsAssetEntry) -> tuple[RightsAssetEntry, bool]:
    """Return the asset after Mamori rules and fail-closed defaults, plus a Suno flag."""
    clearance = asset.clearance
    social = asset.social_cleared
    disclosure = asset.requires_ai_disclosure
    suno_hit = False

    if asset.asset_kind == "voice" and _mentions(asset, BLOCKED_VOICE_PROVIDERS):
        clearance = ClearanceStatus.BLOCKED
        social = False

    if (
        asset.asset_kind == "music"
        and _mentions(asset, HELD_MUSIC_PROVIDERS)
        and not asset.license_ref.startswith(CLEARED_PACK_PREFIX)
        and clearance != ClearanceStatus.BLOCKED
    ):
        clearance = ClearanceStatus.HELD
        social = False

    if asset.asset_kind == "music" and _mentions(asset, AI_DISCLOSURE_MUSIC_PROVIDERS):
        disclosure = True
        suno_hit = True

    # Fail closed: a CLEARED asset needs both a provider and a license reference.
    if clearance == ClearanceStatus.CLEARED and (
        not asset.provider.strip() or not asset.license_ref.strip()
    ):
        clearance = ClearanceStatus.PENDING
        social = False

    # Only a CLEARED asset may be marked socially cleared.
    if clearance != ClearanceStatus.CLEARED:
        social = False

    updated = replace(
        asset,
        clearance=clearance,
        social_cleared=social,
        requires_ai_disclosure=disclosure,
    )
    return updated, suno_hit


def _overall_status(assets: tuple[RightsAssetEntry, ...]) -> ClearanceStatus:
    if not assets:
        return ClearanceStatus.PENDING
    if any(a.clearance == ClearanceStatus.BLOCKED for a in assets):
        return ClearanceStatus.BLOCKED
    if any(a.clearance == ClearanceStatus.HELD for a in assets):
        return ClearanceStatus.HELD
    if any(a.clearance != ClearanceStatus.CLEARED or not a.social_cleared for a in assets):
        return ClearanceStatus.PENDING
    return ClearanceStatus.CLEARED


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_provenance_record(
    drop_id: str,
    assets: list[RightsAssetEntry],
    *,
    reviewer: str = "Mamori",
    notes: str = "",
) -> RightsClearanceRecord:
    """Build a fail-closed ``RightsClearanceRecord`` for one drop.

    Mamori provider rules are applied automatically. The overall status is
    ``CLEARED`` only when there is at least one asset and every asset is
    ``CLEARED`` with ``social_cleared=True``; otherwise it is ``BLOCKED`` if any
    asset is blocked, ``HELD`` if any asset is held, else ``PENDING``.
    """
    if not isinstance(drop_id, str) or not drop_id.strip():
        raise ClearanceError("drop_id must be a non-empty string")
    if isinstance(assets, (str, bytes)) or not isinstance(assets, (list, tuple)):
        raise ClearanceError("assets must be a list of RightsAssetEntry objects")

    processed: list[RightsAssetEntry] = []
    ai_toggle = False
    for index, asset in enumerate(assets):
        if not isinstance(asset, RightsAssetEntry):
            raise ClearanceError(f"assets[{index}] must be a RightsAssetEntry")
        updated, suno_hit = _apply_mamori_rules(asset)
        ai_toggle = ai_toggle or suno_hit or updated.requires_ai_disclosure
        processed.append(updated)

    final_assets = tuple(processed)
    try:
        return RightsClearanceRecord(
            drop_id=drop_id,
            reviewer=reviewer,
            status=_overall_status(final_assets),
            assets=final_assets,
            ai_use_toggle=ai_toggle,
            notes=notes,
            reviewed_at_utc=_utc_now_iso(),
        )
    except SchemaError as exc:
        raise ClearanceError(str(exc)) from exc


def _effective_record(record: RightsClearanceRecord) -> RightsClearanceRecord:
    """Re-apply the rules to a (possibly hand-built) record and fail closed."""
    rebuilt = build_provenance_record(
        record.drop_id, list(record.assets), reviewer=record.reviewer, notes=record.notes
    )
    status = rebuilt.status
    if record.status != ClearanceStatus.CLEARED and status == ClearanceStatus.CLEARED:
        # A reviewer who has not marked the drop cleared keeps it uncleared.
        status = record.status
    return replace(
        rebuilt,
        status=status,
        ai_use_toggle=rebuilt.ai_use_toggle or record.ai_use_toggle,
        reviewed_at_utc=record.reviewed_at_utc or rebuilt.reviewed_at_utc,
    )


# ---------------------------------------------------------------------------
# Bundle writing
# ---------------------------------------------------------------------------


def _md_cell(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text if text else "-"


def _yes_no(flag: bool) -> str:
    return "YES" if flag else "NO"


def render_clearance_sheet(record: RightsClearanceRecord) -> str:
    """Render the 1-page Mamori pre-upload clearance Markdown sheet."""
    verdict = record.status.value.upper()
    upload_ok = record.status == ClearanceStatus.CLEARED
    lines = [
        f"# Mamori Pre-Upload Clearance Sheet: {record.drop_id}",
        "",
        f"- Drop ID: `{record.drop_id}`",
        f"- Reviewer: {record.reviewer}",
        f"- Reviewed at (UTC): {record.reviewed_at_utc or '-'}",
        f"- Assets listed: {len(record.assets)}",
        f"- AI use disclosure toggle: {_yes_no(record.ai_use_toggle)}",
        f"- **Overall verdict: {verdict}**",
        f"- Upload allowed: {_yes_no(upload_ok)} (fail-closed; requires overall CLEARED)",
        "",
        "| # | Path | Kind | Provider | Model / Version | License ref | Clearance "
        "| Social cleared | AI disclosure |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for index, asset in enumerate(record.assets, start=1):
        model = " / ".join(p for p in (asset.model.strip(), asset.model_version.strip()) if p)
        lines.append(
            "| "
            + " | ".join(
                (
                    str(index),
                    _md_cell(asset.path),
                    _md_cell(asset.asset_kind),
                    _md_cell(asset.provider),
                    _md_cell(model),
                    _md_cell(asset.license_ref),
                    asset.clearance.value.upper(),
                    _yes_no(asset.social_cleared),
                    _yes_no(asset.requires_ai_disclosure),
                )
            )
            + " |"
        )
    if not record.assets:
        lines.append("| - | (no assets listed) | - | - | - | - | PENDING | NO | NO |")
    lines.extend(["", f"**Overall verdict: {verdict}**", ""])
    if record.notes.strip():
        lines.extend([f"Notes: {record.notes.strip()}", ""])
    return "\n".join(lines)


def _validate_drop_id_filename(drop_id: str) -> None:
    if _SAFE_DROP_ID_RE.fullmatch(drop_id) is None or ".." in drop_id:
        raise ClearanceError(
            "drop_id must be a safe file name (letters, digits, '.', '_', '-'; no '..')"
        )


def write_clearance_bundle(record: RightsClearanceRecord, output_dir: Path) -> tuple[Path, Path]:
    """Write ``<drop_id>.json`` and ``<drop_id>.md`` into ``output_dir``.

    The record is re-checked against the Mamori rules first so a hand-built
    record can never be written as CLEARED when its assets do not support it.
    Returns ``(json_path, md_path)``.
    """
    if not isinstance(record, RightsClearanceRecord):
        raise ClearanceError("record must be a RightsClearanceRecord")
    _validate_drop_id_filename(record.drop_id)
    try:
        target_dir = validate_durable_path(Path(output_dir))
    except (ConfigError, TypeError) as exc:
        raise ClearanceError(f"output_dir refused: {exc}") from exc
    if target_dir.exists() and not target_dir.is_dir():
        raise ClearanceError(f"output_dir is not a directory: {str(target_dir)!r}")

    safe_record = _effective_record(record)
    json_path = target_dir / f"{record.drop_id}.json"
    md_path = target_dir / f"{record.drop_id}.md"
    for path in (json_path, md_path):
        if path.is_symlink():
            raise ClearanceError(f"refusing to write through a symlink: {path.name}")

    payload = safe_record.to_dict()
    target_dir.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_clearance_sheet(safe_record), encoding="utf-8")
    return json_path, md_path


# ---------------------------------------------------------------------------
# SHA256SUMS parity
# ---------------------------------------------------------------------------


def _normalize_rel(path: str) -> str:
    text = path.strip().replace("\\", "/")
    parts = [p for p in PurePosixPath(text).parts if p != "."]
    return "/".join(parts)


def _parse_sha256sums(text: str) -> tuple[dict[str, str], list[str]]:
    listed: dict[str, str] = {}
    errors: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or _SHA256_RE.fullmatch(parts[0]) is None:
            errors.append(f"SHA256SUMS line {lineno}: malformed entry")
            continue
        name = parts[1]
        if name[:1] in (" ", "*"):
            name = name[1:]
        rel = _normalize_rel(name)
        if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
            errors.append(f"SHA256SUMS line {lineno}: unsafe path {name!r}")
            continue
        if PurePosixPath(rel).name.casefold() in _CHECKSUM_CONTROL_NAMES:
            continue
        if rel in listed:
            errors.append(f"SHA256SUMS line {lineno}: duplicate entry {rel!r}")
            continue
        listed[rel] = parts[0].lower()
    return listed, errors


def _asset_matches(asset_path: str, sums_rel: str) -> bool:
    asset_norm = _normalize_rel(asset_path)
    return asset_norm == sums_rel or asset_norm.endswith("/" + sums_rel)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_provenance_parity(
    record: RightsClearanceRecord, sha256sums_path: Path
) -> tuple[bool, list[str]]:
    """Verify 100% file parity between ``SHA256SUMS`` and ``record.assets``.

    Fails if any file in SHA256SUMS is missing from the record, any record asset
    is missing from SHA256SUMS, any recorded or on-disk SHA-256 differs, or any
    asset (after Mamori rules) is not CLEARED with social_cleared=True.
    Returns ``(passed, errors)``.
    """
    if not isinstance(record, RightsClearanceRecord):
        return False, ["record must be a RightsClearanceRecord"]

    sums_path = Path(sha256sums_path)
    if sums_path.is_symlink() or not sums_path.is_file():
        return False, [f"SHA256SUMS not found: {sums_path.name}"]
    try:
        text = sums_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return False, [f"SHA256SUMS unreadable: {type(exc).__name__}"]

    errors: list[str] = []
    listed, parse_errors = _parse_sha256sums(text)
    errors.extend(parse_errors)
    if not listed and not parse_errors:
        errors.append("SHA256SUMS lists no files")

    root = sums_path.parent
    effective = _effective_record(record)
    assets = list(effective.assets)
    matched_assets: set[int] = set()

    for rel, expected in listed.items():
        candidates = [i for i, a in enumerate(assets) if _asset_matches(a.path, rel)]
        if not candidates:
            errors.append(f"{rel}: listed in SHA256SUMS but missing from provenance record")
            continue
        if len(candidates) > 1:
            errors.append(f"{rel}: matches more than one provenance asset")
        matched_assets.update(candidates)
        for i in candidates:
            if assets[i].sha256 != expected:
                errors.append(f"{rel}: sha256 in provenance differs from SHA256SUMS")
        try:
            root_resolved = root.resolve(strict=True)
        except OSError:
            errors.append(f"{rel}: clearance root directory is unreadable")
            continue
        cur = root
        has_symlink = root.is_symlink()
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                has_symlink = True
                break
        target = root / rel
        if has_symlink:
            errors.append(f"{rel}: symlink in path refused")
            continue
        if not target.is_file():
            errors.append(f"{rel}: listed file is missing on disk")
            continue
        try:
            target_resolved = target.resolve(strict=True)
        except OSError:
            errors.append(f"{rel}: listed file could not be resolved")
            continue
        if not target_resolved.is_relative_to(root_resolved):
            errors.append(f"{rel}: path escapes SHA256SUMS root directory")
            continue
        if _sha256_file(target_resolved) != expected:
            errors.append(f"{rel}: on-disk sha256 differs from SHA256SUMS")

    for i, asset in enumerate(assets):
        if i not in matched_assets:
            errors.append(f"{asset.path}: in provenance record but not listed in SHA256SUMS")
        if asset.clearance != ClearanceStatus.CLEARED or not asset.social_cleared:
            errors.append(
                f"{asset.path}: not cleared for social use "
                f"(clearance={asset.clearance.value}, social_cleared={asset.social_cleared})"
            )

    if effective.status != ClearanceStatus.CLEARED:
        errors.append(f"overall clearance is {effective.status.value}, not cleared")

    unique = list(dict.fromkeys(errors))
    return (not unique), unique
