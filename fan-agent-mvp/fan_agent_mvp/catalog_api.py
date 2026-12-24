"""Read-only headless catalog, card and provenance feeds for fan-core (Phase 1, Slice A1).

Pure standard library. Serves versioned JSON, RSS 2.0 and deterministic ETags
from the same local drop/clearance records the Lean MVP already writes. Two
modes are supported: workspace mode (reads the drafts/ and clearance/ folders
under a validated workspace root, refusing symlinks and escaping paths) and
demo_mode=True (ships fully synthetic, lore-free "Example Studio" samples).
Nothing here writes, posts, spends or touches the network.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from fan_agent_mvp.clearance import ClearanceError, build_provenance_record
from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import (
    ClearanceStatus,
    DraftPack,
    RightsClearanceRecord,
    SchemaError,
    YunaHandoffManifest,
    assert_no_secrets,
)

__all__ = [
    "DEMO_STUDIO",
    "SCHEMA_VERSION",
    "CatalogCardSummary",
    "CatalogDropSummary",
    "CatalogError",
    "ProvenanceRecord",
    "build_cards_v1",
    "build_catalog_v1",
    "build_drop_detail_v1",
    "build_provenance_v1",
    "compute_etag",
    "render_rss_feed",
]

SCHEMA_VERSION = "1.0"
DEMO_STUDIO = "Example Studio"
WORKSPACE_STUDIO = "Local Studio"
BODY_PREVIEW_CHARS = 240
_MAX_JSON_BYTES = 4 * 1024 * 1024
_DROP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_GATE_NAMES = ("gate1_lore", "gate2_rights", "gate3_platform", "gate4_owner")
_INVALID_XML_RE = re.compile("[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_FORBIDDEN_OUTPUT_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a box path", re.compile(r"/(?:home/box|workspace)/")),
    ("a Windows path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\")),
    ("an internal UUID", _UUID_RE),
    ("the retired pipeline name", re.compile("(?<!e)" + "anim" + "pipe", re.IGNORECASE)),
)


class CatalogError(ValueError):
    """Raised when catalog input, paths or output are unsafe or invalid."""


@dataclass(frozen=True)
class CatalogDropSummary:
    drop_id: str
    title: str
    body_preview: str
    status: str
    sha256: str
    cleared: bool
    ai_disclosure: bool
    created_utc: str
    provenance_url: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CatalogCardSummary:
    card_id: str
    name: str
    rarity: str
    set_code: str
    provenance_sha256: str
    offchain_playable: bool
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProvenanceRecord:
    sha256: str
    drop_id: str
    asset_name: str
    verified: bool
    gate_status: str
    receipt_source: str
    verification_status: str = "verified"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

_MAX_SCAN_DEPTH = 64


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise CatalogError(f"{name} must be a boolean, got {type(value).__name__}")
    return value


def _validate_base_url(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise CatalogError(f"{name} must be a non-empty string")
    if any(
        ch.isspace()
        or ord(ch) < 33
        or ord(ch) == 127
        or unicodedata.category(ch) in {"Cc", "Cf"}
        for ch in value
    ):
        raise CatalogError(f"{name} contains whitespace, control, or invisible characters")
    if "\\" in value:
        raise CatalogError(f"{name} must not contain backslashes")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise CatalogError(f"{name} is not a valid URL") from exc
    if parts.netloc.endswith(":"):
        raise CatalogError(f"{name} has an empty port")
    if port is not None and not 1 <= port <= 65535:
        raise CatalogError(f"{name} port is out of range")
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
    ):
        raise CatalogError(f"{name} must be an absolute http(s) URL without credentials")
    if "?" in value or "#" in value or parts.query or parts.fragment:
        raise CatalogError(f"{name} must not contain a query or fragment")
    return value.rstrip("/")


def _validate_drop_id(drop_id: object) -> str:
    if not isinstance(drop_id, str):
        raise CatalogError(f"drop_id must be a string, got {type(drop_id).__name__}")
    if not _DROP_ID_RE.fullmatch(drop_id) or ".." in drop_id:
        raise CatalogError("drop_id must be a single safe path component (no traversal)")
    return drop_id


def _validate_sha256(value: object) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise CatalogError("sha256 must be a 64-character hex digest")
    return value.lower()


def _scan_strings(
    value: Any, label: str, _seen: set[int] | None = None, _depth: int = 0
) -> None:
    if _depth == 0:
        try:
            _scan_strings_inner(value, label, _seen, _depth)
        except RecursionError as exc:
            raise CatalogError(f"{label} is nested too deeply") from exc
        return
    _scan_strings_inner(value, label, _seen, _depth)


def _scan_strings_inner(
    value: Any, label: str, _seen: set[int] | None, _depth: int
) -> None:
    if _depth > _MAX_SCAN_DEPTH:
        raise CatalogError(f"{label} is nested too deeply")
    seen = set() if _seen is None else _seen
    if isinstance(value, str):
        try:
            assert_no_secrets(value, label)
        except SchemaError as exc:
            raise CatalogError(str(exc)) from exc
        for what, pattern in _FORBIDDEN_OUTPUT_RES:
            if pattern.search(value):
                raise CatalogError(f"{label} contains {what}; refused in catalog output")
    elif isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen:
            raise CatalogError(f"{label} contains a circular reference")
        seen.add(obj_id)
        try:
            for key, item in value.items():
                _scan_strings(str(key), label, seen, _depth + 1)
                _scan_strings(item, f"{label}.{key}", seen, _depth + 1)
        finally:
            seen.discard(obj_id)
    elif isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in seen:
            raise CatalogError(f"{label} contains a circular reference")
        seen.add(obj_id)
        try:
            for index, item in enumerate(value):
                _scan_strings(item, f"{label}[{index}]", seen, _depth + 1)
        finally:
            seen.discard(obj_id)


def _canonical(payload: Any) -> str:
    try:
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except RecursionError as exc:
        raise CatalogError("payload is nested too deeply") from exc
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"payload is not JSON-serialisable: {exc}") from exc


def compute_etag(payload: dict[str, Any] | str) -> str:
    """Return a deterministic strong ETag (quoted SHA-256) for a dict or string."""
    if isinstance(payload, str):
        data = payload
    elif isinstance(payload, Mapping):
        data = _canonical({k: v for k, v in payload.items() if k != "etag"})
    else:
        raise CatalogError(f"payload must be a dict or str, got {type(payload).__name__}")
    return '"' + hashlib.sha256(data.encode("utf-8")).hexdigest() + '"'


def _with_etag(payload: dict[str, Any]) -> dict[str, Any]:
    _scan_strings(payload, "catalog output")
    payload["etag"] = compute_etag(payload)
    return payload


# ---------------------------------------------------------------------------
# Safe workspace reads
# ---------------------------------------------------------------------------


def _workspace_root(workspace_root: object) -> Path:
    if not isinstance(workspace_root, (str, Path)):
        raise CatalogError("workspace_root must be a pathlib.Path or str")
    try:
        root = validate_durable_path(Path(workspace_root))
    except ConfigError as exc:
        raise CatalogError(f"workspace_root refused: {exc}") from exc
    if not root.is_dir():
        raise CatalogError("workspace_root is not an existing directory")
    return root


def _safe_child(root: Path, *parts: str) -> Path:
    try:
        checked = validate_durable_path(root.joinpath(*parts))
    except ConfigError as exc:
        raise CatalogError(f"path refused: {exc}") from exc
    if not checked.is_relative_to(root):
        raise CatalogError("path escapes workspace_root")
    return checked


def _load_json(path: Path) -> Any:
    try:
        if path.stat().st_size > _MAX_JSON_BYTES:
            raise CatalogError(f"{path.name} exceeds the catalog size limit")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"cannot read {path.name}: {type(exc).__name__}") from exc


def _list_dir(path: Path) -> list[Path]:
    if not path.exists():
        return []
    if not path.is_dir():
        raise CatalogError(f"{path.name} is not a directory")
    try:
        entries = sorted(path.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        raise CatalogError(f"cannot list {path.name}: {type(exc).__name__}") from exc
    for entry in entries:
        if entry.is_symlink():
            raise CatalogError(f"symlink refused in {path.name}: {entry.name!r}")
    return entries


def _load_clearance(root: Path, drop_id: str) -> RightsClearanceRecord | None:
    path = _safe_child(root, "clearance", f"{drop_id}.json")
    if not path.is_file():
        return None
    try:
        record = RightsClearanceRecord.from_dict(_load_json(path))
        if record.status is ClearanceStatus.CLEARED and record.assets:
            rebuilt = build_provenance_record(
                drop_id, list(record.assets), reviewer=record.reviewer
            )
            if rebuilt.status is not ClearanceStatus.CLEARED:
                return None
    except (SchemaError, ClearanceError, TypeError) as exc:
        raise CatalogError(f"invalid clearance record for {drop_id}: {exc}") from exc
    if record.drop_id != drop_id:
        raise CatalogError(f"clearance record drop_id mismatch for {drop_id}")
    return record


def _load_drafts(root: Path, drop_id: str) -> list[DraftPack]:
    drafts: list[DraftPack] = []
    for entry in _list_dir(_safe_child(root, "drafts", drop_id)):
        if not entry.name.endswith("_draft.json") or not entry.is_file():
            continue
        checked = _safe_child(root, "drafts", drop_id, entry.name)
        try:
            draft = DraftPack.from_dict(_load_json(checked))
        except (SchemaError, TypeError) as exc:
            raise CatalogError(f"invalid draft {entry.name!r}: {exc}") from exc
        if draft.drop_id != drop_id:
            raise CatalogError(f"draft drop_id mismatch in {entry.name!r}")
        drafts.append(draft)
    return drafts


def _load_handoff(root: Path, drop_id: str) -> YunaHandoffManifest | None:
    path = _safe_child(root, "drafts", drop_id, "yuna_handoff.json")
    if not path.is_file():
        return None
    try:
        manifest = YunaHandoffManifest.from_dict(_load_json(path))
    except (SchemaError, TypeError) as exc:
        raise CatalogError(f"invalid Yuna handoff for {drop_id}: {exc}") from exc
    if manifest.drop_id != drop_id:
        raise CatalogError(f"Yuna handoff drop_id mismatch for {drop_id}")
    return manifest


def _four_gate_approved(root: Path, drop_id: str) -> bool:
    """Fail closed: True only when a valid four-gate report fully approves the drop.

    A missing, unreadable, malformed, mismatched or partially approved report
    (including Gate 4 ``pending`` or ``ready_for_leo_publish`` not True) means
    the drop is NOT approved and must never be published.
    """
    try:
        path = _safe_child(root, "clearance", f"{drop_id}_four_gate.json")
    except CatalogError:
        return False
    if path.is_symlink() or not path.is_file():
        return False
    try:
        data = _load_json(path)
    except CatalogError:
        return False
    if not isinstance(data, dict) or data.get("drop_id") != drop_id:
        return False
    if any(data.get(name) != "approved" for name in _GATE_NAMES):
        return False
    if "overall" in data and data.get("overall") != "approved":
        return False
    return not ("ready_for_leo_publish" in data and data.get("ready_for_leo_publish") is not True)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_asset_bytes(root: Path, drop_id: str, asset_path: str, recorded: str) -> str:
    """Re-hash the asset bytes on disk; return a verification status string."""
    rel = PurePosixPath(asset_path.replace("\\", "/"))
    parts = rel.parts
    if (
        not parts
        or rel.is_absolute()
        or ".." in parts
        or ":" in asset_path
        or "\x00" in asset_path
    ):
        return "unsafe_asset_path"
    bases = (
        ("story-watch", "processed", "ingested", f"{drop_id}-batch"),
        ("story-watch", "inbox", drop_id),
        ("drafts", drop_id),
    )
    found = False
    for base in bases:
        try:
            target = _safe_child(root, *base, *parts)
        except CatalogError:
            return "unsafe_asset_path"
        if target.is_symlink():
            return "unsafe_asset_path"
        if not target.exists():
            continue
        if not target.is_file():
            return "asset_missing"
        found = True
        try:
            actual = _hash_file(target)
        except OSError:
            return "asset_unreadable"
        if actual != recorded:
            return "hash_mismatch"
    return "verified" if found else "asset_missing"


def _preview(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= BODY_PREVIEW_CHARS else flat[: BODY_PREVIEW_CHARS - 1] + "\u2026"


@dataclass(frozen=True)
class _Drop:
    summary: CatalogDropSummary
    body: str
    channels: tuple[str, ...]
    provenance: tuple[ProvenanceRecord, ...]


def _candidate_ids(root: Path) -> list[str]:
    ids = {
        p.name
        for p in _list_dir(_safe_child(root, "drafts"))
        if p.is_dir() and _DROP_ID_RE.fullmatch(p.name) and ".." not in p.name
    }
    for entry in _list_dir(_safe_child(root, "clearance")):
        name = entry.name
        if name.endswith(".json") and not name.endswith(("_lore_receipt.json", "_four_gate.json")):
            stem = name[: -len(".json")]
            if entry.is_file() and _DROP_ID_RE.fullmatch(stem) and ".." not in stem:
                ids.add(stem)
    return sorted(ids)


def _workspace_drops(root: Path, base_url: str) -> list[_Drop]:
    drops: list[_Drop] = []
    for drop_id in _candidate_ids(root):
        record = _load_clearance(root, drop_id)
        if record is None or record.status is not ClearanceStatus.CLEARED:
            continue
        drafts = _load_drafts(root, drop_id)
        manifest = _load_handoff(root, drop_id)
        if manifest is None or (not drafts and not manifest.artifacts):
            # Fail closed: only drops whose Gate 1 + Gate 2 pass produced a read-only
            # Yuna handoff are catalogued.
            continue
        # Fail closed: publish only drops whose four-gate report is fully approved
        # (all four gates, including LEO Gate 4).
        if not _four_gate_approved(root, drop_id):
            continue
        gate_status = "approved"
        first = drafts[0] if drafts else None
        # The clearance record is the provenance source of truth; handoff artifacts are
        # derived outputs whose digests differ from the cleared source assets.
        sha = record.assets[0].sha256 if record.assets else ""
        created = (first.created_at_utc if first else "") or (
            manifest.created_at_utc if manifest else record.reviewed_at_utc
        )
        summary = CatalogDropSummary(
            drop_id=drop_id,
            title=first.title if first else drop_id,
            body_preview=_preview(first.body) if first else "",
            status="cleared",
            sha256=sha,
            cleared=True,
            ai_disclosure=record.ai_use_toggle
            or any(a.requires_ai_disclosure for a in record.assets)
            or any(d.ai_disclosure_required for d in drafts),
            created_utc=created,
            provenance_url=f"{base_url}/api/v1/provenance/{sha}" if sha else "",
        )
        provenance = tuple(
            _provenance_for_asset(root, drop_id, a.path, a.sha256, gate_status)
            for a in record.assets
        )
        drops.append(
            _Drop(
                summary,
                first.body if first else "",
                tuple(sorted({d.channel for d in drafts})),
                provenance,
            )
        )
    return drops


def _provenance_for_asset(
    root: Path, drop_id: str, asset_path: str, sha256: str, gate_status: str
) -> ProvenanceRecord:
    status = _verify_asset_bytes(root, drop_id, asset_path, sha256)
    return ProvenanceRecord(
        sha256=sha256,
        drop_id=drop_id,
        asset_name=PurePosixPath(asset_path.replace("\\", "/")).name,
        verified=status == "verified",
        gate_status=gate_status,
        receipt_source=f"clearance/{drop_id}.json",
        verification_status=status,
    )


def _parse_card(row: object) -> CatalogCardSummary:
    if not isinstance(row, dict):
        raise TypeError("card must be an object")
    card = CatalogCardSummary(
        card_id=row["card_id"],
        name=row["name"],
        rarity=row["rarity"],
        set_code=row["set_code"],
        provenance_sha256=_validate_sha256(row["provenance_sha256"]),
        offchain_playable=row.get("offchain_playable", True),
        metadata=row.get("metadata", {}),
    )
    for name in ("card_id", "name", "rarity", "set_code"):
        value = getattr(card, name)
        if not isinstance(value, str) or not value.strip():
            raise TypeError(f"{name} must be a non-empty string")
    _require_bool(card.offchain_playable, "offchain_playable")
    if not isinstance(card.metadata, dict):
        raise TypeError("metadata must be an object")
    return card


def _workspace_cards(root: Path) -> list[CatalogCardSummary]:
    path = _safe_child(root, "catalog", "cards.json")
    if not path.exists():
        return []
    if not path.is_file():
        raise CatalogError("catalog/cards.json is not a regular file")
    data = _load_json(path)
    rows = data.get("cards") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise CatalogError("catalog/cards.json must hold a list of cards")
    cards: list[CatalogCardSummary] = []
    for index, row in enumerate(rows):
        try:
            cards.append(_parse_card(row))
        except (KeyError, TypeError, ValueError) as exc:
            raise CatalogError(f"invalid card at index {index}: {exc}") from exc
    return sorted(cards, key=lambda c: c.card_id)


# ---------------------------------------------------------------------------
# Synthetic "Example Studio" fixtures (lore-free, deterministic)
# ---------------------------------------------------------------------------

_DEMO_DROPS: tuple[tuple[str, str, str, bool], ...] = (
    (
        "example-001",
        "Example Clip: Sunrise Timelapse",
        "A synthetic demo clip of a sunrise over generic hills.",
        False,
    ),
    (
        "example-002",
        "Example GIF: Bouncing Shape",
        "A synthetic demo GIF of a bouncing circle.",
        True,
    ),
    (
        "example-003",
        "Example Thumbnail: Studio Logo Card",
        "A synthetic demo thumbnail with the Example Studio logo card.",
        False,
    ),
)
_DEMO_CARDS: tuple[tuple[str, str, str], ...] = (
    ("example-card-01", "Sample Token A", "common"),
    ("example-card-02", "Sample Token B", "uncommon"),
    ("example-card-03", "Sample Token C", "rare"),
)
_DEMO_CREATED = "2026-01-01T00:00:00Z"


def _demo_sha(seed: str) -> str:
    return hashlib.sha256(f"example-studio:{seed}".encode()).hexdigest()


def _demo_drops(base_url: str) -> list[_Drop]:
    out: list[_Drop] = []
    for drop_id, title, body, ai in _DEMO_DROPS:
        sha = _demo_sha(drop_id)
        summary = CatalogDropSummary(
            drop_id=drop_id,
            title=title,
            body_preview=_preview(body),
            status="cleared",
            sha256=sha,
            cleared=True,
            ai_disclosure=ai,
            created_utc=_DEMO_CREATED,
            provenance_url=f"{base_url}/api/v1/provenance/{sha}",
        )
        record = ProvenanceRecord(sha, drop_id, f"{drop_id}.bin", True, "approved", "demo-fixture")
        out.append(_Drop(summary, body, ("x",), (record,)))
    return out


def _demo_cards() -> list[CatalogCardSummary]:
    return [
        CatalogCardSummary(cid, name, rarity, "EX-DEMO", _demo_sha(cid), True, {"demo": True})
        for cid, name, rarity in _DEMO_CARDS
    ]


def _collect(
    workspace_root: object, demo_mode: object, base_url: object
) -> tuple[str, str, list[_Drop], list[CatalogCardSummary]]:
    demo = _require_bool(demo_mode, "demo_mode")
    base = _validate_base_url(base_url, "base_url")
    if demo:
        return "demo", DEMO_STUDIO, _demo_drops(base), _demo_cards()
    root = _workspace_root(workspace_root)
    return "workspace", WORKSPACE_STUDIO, _workspace_drops(root, base), _workspace_cards(root)


# ---------------------------------------------------------------------------
# Public builders
# ---------------------------------------------------------------------------

_LOCAL_BASE = "http://127.0.0.1:3847"


def build_catalog_v1(
    workspace_root: str | Path,
    *,
    demo_mode: bool = False,
    base_url: str = "http://127.0.0.1:3847",
) -> dict[str, Any]:
    """Build the versioned read-only catalog feed of cleared drops."""
    mode, studio, drops, cards = _collect(workspace_root, demo_mode, base_url)
    return _with_etag(
        {
            "schema_version": SCHEMA_VERSION,
            "mode": mode,
            "studio": studio,
            "drops": [d.summary.to_dict() for d in drops],
            "drops_count": len(drops),
            "cards_count": len(cards),
            "allow_paid": False,
            "auto_post": False,
        }
    )


def build_drop_detail_v1(
    workspace_root: str | Path, drop_id: str, *, demo_mode: bool = False
) -> dict[str, Any] | None:
    """Return one cleared drop in detail, or None when it is not catalogued."""
    safe_id = _validate_drop_id(drop_id)
    mode, studio, drops, _cards = _collect(workspace_root, demo_mode, _LOCAL_BASE)
    for drop in drops:
        if drop.summary.drop_id == safe_id:
            return _with_etag(
                {
                    "schema_version": SCHEMA_VERSION,
                    "mode": mode,
                    "studio": studio,
                    "drop": drop.summary.to_dict(),
                    "body": drop.body,
                    "channels": list(drop.channels),
                    "provenance": [p.to_dict() for p in drop.provenance],
                    "allow_paid": False,
                    "auto_post": False,
                }
            )
    return None


def build_cards_v1(workspace_root: str | Path, *, demo_mode: bool = False) -> dict[str, Any]:
    """Build the generic off-chain-playable card gallery feed."""
    mode, studio, _drops, cards = _collect(workspace_root, demo_mode, _LOCAL_BASE)
    return _with_etag(
        {
            "schema_version": SCHEMA_VERSION,
            "mode": mode,
            "studio": studio,
            "cards": [c.to_dict() for c in cards],
            "cards_count": len(cards),
            "offchain_playable": True,
            "allow_paid": False,
            "auto_post": False,
        }
    )


def build_provenance_v1(
    workspace_root: str | Path, sha256_hex: str, *, demo_mode: bool = False
) -> dict[str, Any] | None:
    """Return the provenance record for a 64-hex SHA-256, or None when unknown."""
    wanted = _validate_sha256(sha256_hex)
    mode, studio, drops, cards = _collect(workspace_root, demo_mode, _LOCAL_BASE)
    found: ProvenanceRecord | None = None
    for drop in drops:
        for record in drop.provenance:
            if record.sha256 == wanted:
                found = record
    if found is None:
        for card in cards:
            if card.provenance_sha256 == wanted:
                source = "demo-fixture" if mode == "demo" else "catalog/cards.json"
                found = ProvenanceRecord(wanted, "", card.card_id, True, "approved", source)
    if found is None:
        return None
    return _with_etag(
        {
            "schema_version": SCHEMA_VERSION,
            "mode": mode,
            "studio": studio,
            "provenance": found.to_dict(),
        }
    )


def _rfc822(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return format_datetime(parsed.astimezone(UTC), usegmt=True)


def render_rss_feed(
    catalog_payload: dict[str, Any], *, site_url: str = "http://127.0.0.1:3847"
) -> str:
    """Render a deterministic RSS 2.0 feed of the catalog drops."""
    site = _validate_base_url(site_url, "site_url")
    if not isinstance(catalog_payload, Mapping):
        raise CatalogError("catalog_payload must be a dict")
    drops = catalog_payload.get("drops", [])
    if not isinstance(drops, list) or not all(isinstance(d, Mapping) for d in drops):
        raise CatalogError("catalog_payload.drops must be a list of objects")
    _scan_strings(dict(catalog_payload), "catalog_payload")
    studio = _INVALID_XML_RE.sub("", str(catalog_payload.get("studio", DEMO_STUDIO)))
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{studio} catalog"
    ET.SubElement(channel, "link").text = site + "/"
    ET.SubElement(channel, "description").text = f"Cleared drops from {studio} (read-only feed)."
    ET.SubElement(channel, "generator").text = "fan-core catalog_api"
    for drop in drops:
        drop_id = _validate_drop_id(drop.get("drop_id", ""))
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = _INVALID_XML_RE.sub("", str(drop.get("title", "")))
        ET.SubElement(item, "link").text = f"{site}/api/v1/drops/{drop_id}"
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = drop_id
        ET.SubElement(item, "description").text = _INVALID_XML_RE.sub(
            "", str(drop.get("body_preview", ""))
        )
        pub = _rfc822(str(drop.get("created_utc", "")))
        if pub:
            ET.SubElement(item, "pubDate").text = pub
    body = ET.tostring(rss, encoding="unicode")
    feed = '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"
    _scan_strings(feed, "rss feed")
    return feed
