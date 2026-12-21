"""End-to-end single-pass pipeline runner for the 30Tics Fan Agent Lean MVP.

Pure standard library (+ local ffmpeg/ffprobe via media_processor).
Strictly local, $0, draft-only, fail-closed, and idempotent across repeated runs:

1. Enforce allow_paid is False and auto_post is False.
2. Validate and create durable workspace directories.
3. Scan config.inbox_dir read-only via inbox.py (SHA-256 deduplicated).
4. For each new drop: media processing -> Mamori clearance -> Lore gate
   (Elowen -> Tashika) -> draft-only queue -> Four-Gate orchestrator ->
   conditional read-only Yuna handoff -> append-only telemetry event.
5. Optionally export Bot + Human Demo Kiosk surfaces into config.kiosk_dir.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fan_agent_mvp.bot_surfaces import BotSurfaceError, export_bot_surfaces
from fan_agent_mvp.clearance import (
    ClearanceError,
    build_provenance_record,
    verify_provenance_parity,
    write_clearance_bundle,
)
from fan_agent_mvp.config import ConfigError, FanAgentConfig, validate_durable_path
from fan_agent_mvp.draft_queue import DraftQueueError, create_yuna_draft, enqueue_draft
from fan_agent_mvp.four_gate import FourGateReport, evaluate_four_gates
from fan_agent_mvp.human_surfaces import HumanSurfaceError, export_human_surfaces
from fan_agent_mvp.inbox import (
    ALLOWED_MEDIA_EXTENSIONS,
    BATCH_MANIFEST_NAME,
    DEDUP_INDEX_NAME,
    SHA256SUMS_NAME,
    InboxError,
    compute_sha256,
    ingest_drop_batch,
    verify_sha256sums,
)
from fan_agent_mvp.lore_gate import (
    LoreGateError,
    create_pending_lore_receipt,
    evaluate_lore_gate,
    save_lore_receipt,
)
from fan_agent_mvp.media_processor import (
    MediaError,
    cut_hook_clip,
    cut_preview_gif,
    export_small_preview_sheet,
    export_thumbnail,
    probe_media,
    scan_c2pa_atoms,
)
from fan_agent_mvp.schemas import (
    AudioMode,
    ClearanceStatus,
    DraftPack,
    GateDecision,
    LoreGateReceipt,
    MediaArtifact,
    RightsAssetEntry,
    RightsClearanceRecord,
    SchemaError,
    TelemetryEvent,
)
from fan_agent_mvp.telemetry import TelemetryError, append_event
from fan_agent_mvp.yuna_bridge import (
    YunaBoundaryError,
    build_yuna_handoff,
    write_yuna_handoff,
)

__all__ = [
    "ProcessOnceError",
    "ProcessOnceResult",
    "run_process_once",
]

_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov"})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_METADATA_FILENAMES = ("drop.json", "metadata.json")
_RESERVED_INBOX_FILES = frozenset({DEDUP_INDEX_NAME, SHA256SUMS_NAME, BATCH_MANIFEST_NAME})
_METADATA_DEDUP_NAME = "metadata_dedup_index.json"
_ASSETS_SUMS_NAME = "ASSETS_SHA256SUMS"
_EVENTS_LOG_NAME = "events.jsonl"
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ProcessOnceError(RuntimeError):
    """Raised when run_process_once cannot run safely or fails closed."""


@dataclass(frozen=True)
class ProcessOnceResult:
    """Immutable summary returned by run_process_once."""

    workspace_root: str
    ingested_count: int
    skipped_duplicates: int
    processed_drops: tuple[str, ...]
    blocked_drops: tuple[str, ...]
    ready_for_owner_approval: tuple[str, ...]
    surfaces_exported: dict[str, str]
    events_logged: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_root": self.workspace_root,
            "ingested_count": self.ingested_count,
            "skipped_duplicates": self.skipped_duplicates,
            "processed_drops": list(self.processed_drops),
            "blocked_drops": list(self.blocked_drops),
            "ready_for_owner_approval": list(self.ready_for_owner_approval),
            "surfaces_exported": dict(self.surfaces_exported),
            "events_logged": self.events_logged,
        }


@dataclass(frozen=True)
class _DropCandidate:
    drop_id: str
    source_dir: Path
    metadata: dict[str, Any]
    metadata_file: Path | None
    has_media: bool


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_id(raw: str, fallback: str = "drop") -> str:
    cleaned = _SAFE_ID_RE.sub("-", raw.strip()).strip(".-_")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"{fallback}-{cleaned}" if cleaned else fallback
    return cleaned[:128]


def _ensure_durable_dir(path: Path | None, label: str) -> Path:
    if path is None:
        raise ProcessOnceError(f"{label} is not configured")
    try:
        safe = validate_durable_path(path)
    except ConfigError as exc:
        raise ProcessOnceError(f"{label} failed durable path check: {exc}") from exc
    try:
        safe.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProcessOnceError(f"cannot create {label} directory: {exc.strerror}") from exc
    return safe


def _enforce_config_guards(config: FanAgentConfig) -> None:
    if not isinstance(config, FanAgentConfig):
        raise ProcessOnceError("config must be a FanAgentConfig")
    if config.allow_paid is not False:
        raise ProcessOnceError("Paid spend is disabled in Lean MVP ($0 rule)")
    if config.auto_post is not False:
        raise ProcessOnceError("Auto-posting is permanently disabled; draft-only mode required")


def _read_json_dict(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _find_dir_metadata(directory: Path) -> tuple[dict[str, Any], Path | None]:
    for name in _METADATA_FILENAMES:
        candidate = directory / name
        if candidate.is_file() and not candidate.is_symlink():
            return _read_json_dict(candidate), candidate
    return {}, None


def _dir_has_media(directory: Path) -> bool:
    for entry in directory.iterdir():
        if (
            entry.is_file()
            and not entry.is_symlink()
            and entry.suffix.lower() in ALLOWED_MEDIA_EXTENSIONS
        ):
            return True
    return False


def _discover_drops(inbox_dir: Path) -> list[_DropCandidate]:
    """Scan inbox_dir read-only and return deterministic drop candidates."""
    candidates: list[_DropCandidate] = []
    loose_media: list[Path] = []
    loose_json_drops: list[Path] = []

    for entry in sorted(inbox_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or entry.name.startswith("."):
            continue
        if entry.is_dir():
            has_media = _dir_has_media(entry)
            meta, meta_file = _find_dir_metadata(entry)
            if not has_media and meta_file is None:
                continue
            raw_drop_id = meta.get("drop_id")
            if not isinstance(raw_drop_id, str) or not raw_drop_id.strip():
                batch_manifest = _read_json_dict(entry / BATCH_MANIFEST_NAME)
                bm_id = batch_manifest.get("drop_id")
                raw_drop_id = bm_id if isinstance(bm_id, str) and bm_id.strip() else entry.name
            candidates.append(
                _DropCandidate(
                    drop_id=_sanitize_id(raw_drop_id),
                    source_dir=entry,
                    metadata=meta,
                    metadata_file=meta_file,
                    has_media=has_media,
                )
            )
        elif entry.is_file():
            if entry.suffix.lower() in ALLOWED_MEDIA_EXTENSIONS:
                loose_media.append(entry)
            elif entry.suffix.lower() == ".json" and entry.name not in _RESERVED_INBOX_FILES:
                loose_json_drops.append(entry)

    if loose_media:
        meta, meta_file = _find_dir_metadata(inbox_dir)
        raw_drop_id = meta.get("drop_id")
        if not isinstance(raw_drop_id, str) or not raw_drop_id.strip():
            raw_drop_id = loose_media[0].stem if len(loose_media) == 1 else "inbox-batch"
        candidates.append(
            _DropCandidate(
                drop_id=_sanitize_id(raw_drop_id),
                source_dir=inbox_dir,
                metadata=meta,
                metadata_file=meta_file,
                has_media=True,
            )
        )
    else:
        for json_file in loose_json_drops:
            meta = _read_json_dict(json_file)
            if not meta:
                continue
            raw_drop_id = meta.get("drop_id")
            if not isinstance(raw_drop_id, str) or not raw_drop_id.strip():
                raw_drop_id = json_file.stem
            candidates.append(
                _DropCandidate(
                    drop_id=_sanitize_id(raw_drop_id),
                    source_dir=inbox_dir,
                    metadata=meta,
                    metadata_file=json_file,
                    has_media=False,
                )
            )

    return candidates


def _load_metadata_dedup(path: Path) -> dict[str, dict[str, str]]:
    if path.is_symlink() or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries", {})
        if isinstance(entries, dict):
            return {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return {}


def _save_metadata_dedup(path: Path, entries: dict[str, dict[str, str]]) -> None:
    payload = json.dumps({"version": 1, "entries": entries}, indent=2, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")


def _write_assets_sha256sums(batch_dir: Path, filenames: list[str]) -> Path:
    target = validate_durable_path(batch_dir / _ASSETS_SUMS_NAME)
    lines: list[str] = []
    for name in sorted(set(filenames)):
        file_path = batch_dir / name
        if file_path.is_file() and not file_path.is_symlink():
            lines.append(f"{compute_sha256(file_path)}  {name}\n")
    target.write_text("".join(lines), encoding="utf-8")
    return target


def _parse_audio_mode(metadata: dict[str, Any]) -> AudioMode:
    raw = metadata.get("audio_mode")
    if isinstance(raw, str) and raw.strip():
        try:
            return AudioMode(raw.strip())
        except ValueError:
            return AudioMode.SILENT
    return AudioMode.SILENT


def _process_media_files(
    batch_dir: Path,
    filenames: list[str],
    drop_out_dir: Path,
    audio_mode: AudioMode,
) -> tuple[list[MediaArtifact], list[str]]:
    """Run local media_processor on ingested media files; never crash the whole batch."""
    artifacts: list[MediaArtifact] = []
    errors: list[str] = []

    for name in sorted(filenames):
        src = batch_dir / name
        suffix = src.suffix.lower()
        stem = _sanitize_id(src.stem, fallback="asset")
        try:
            if scan_c2pa_atoms(src):
                raise MediaError(f"C2PA/JUMBF provenance marker detected in {name!r}")

            if suffix in _VIDEO_EXTENSIONS:
                if audio_mode is AudioMode.BLOCKED_VOICE:
                    # Delegate to cut_hook_clip so the canonical BLOCKED_VOICE check triggers.
                    cut_hook_clip(
                        src,
                        drop_out_dir / f"{stem}_hook.mp4",
                        audio_mode=AudioMode.BLOCKED_VOICE,
                    )
                info = probe_media(src)
                duration = float(info.get("duration_sec", 0.0))
                clip_dur = min(6.0, max(1.0, duration if duration > 0 else 1.0))
                gif_dur = min(4.0, max(0.5, duration if duration > 0 else 1.0))
                thumb_ts = min(0.5, max(0.0, duration / 2.0))

                clip = cut_hook_clip(
                    src,
                    drop_out_dir / f"{stem}_hook.mp4",
                    start_sec=0.0,
                    duration_sec=clip_dur,
                    audio_mode=audio_mode,
                )
                gif = cut_preview_gif(
                    src,
                    drop_out_dir / f"{stem}_preview.gif",
                    start_sec=0.0,
                    duration_sec=gif_dur,
                )
                thumb = export_thumbnail(
                    src,
                    drop_out_dir / f"{stem}_thumb.jpg",
                    timestamp_sec=thumb_ts,
                )
                export_small_preview_sheet(
                    Path(thumb.output_path),
                    drop_out_dir / f"{stem}_preview_sheet.png",
                )
                artifacts.extend([clip, gif, thumb])
            elif suffix in _IMAGE_EXTENSIONS:
                thumb = export_thumbnail(
                    src,
                    drop_out_dir / f"{stem}_thumb.jpg",
                    timestamp_sec=0.0,
                )
                export_small_preview_sheet(
                    Path(thumb.output_path),
                    drop_out_dir / f"{stem}_preview_sheet.png",
                )
                artifacts.append(thumb)
        except MediaError as exc:
            errors.append(f"{name}: {exc}")

    return artifacts, errors


def _asset_kind_for_filename(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in _VIDEO_EXTENSIONS:
        return "video"
    if suffix in _IMAGE_EXTENSIONS:
        return "still"
    return "still"


def _build_rights_assets(
    batch_dir: Path,
    file_entries: list[dict[str, Any]],
    metadata: dict[str, Any],
) -> list[RightsAssetEntry]:
    """Construct RightsAssetEntry list from metadata overrides or fail-closed defaults."""
    declared = metadata.get("assets")
    entries: list[RightsAssetEntry] = []

    if isinstance(declared, list) and declared:
        by_name = {str(f.get("path", "")): str(f.get("sha256", "")) for f in file_entries}
        for item in declared:
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            rel_path = str(item_copy.get("path", "")).strip()
            if rel_path and not item_copy.get("sha256"):
                if rel_path in by_name:
                    item_copy["sha256"] = by_name[rel_path]
                elif (batch_dir / rel_path).is_file():
                    item_copy["sha256"] = compute_sha256(batch_dir / rel_path)
            if not item_copy.get("sha256"):
                item_copy["sha256"] = "0" * 64
            item_copy.setdefault("asset_kind", _asset_kind_for_filename(rel_path or "asset.png"))
            item_copy.setdefault("provider", "unknown")
            item_copy.setdefault("model", "unknown")
            item_copy.setdefault("model_version", "unknown")
            item_copy.setdefault("license_ref", "pending-mamori-review")
            entries.append(RightsAssetEntry.from_dict(item_copy))
        return entries

    for fentry in file_entries:
        rel_path = str(fentry.get("path", ""))
        digest = str(fentry.get("sha256", ""))
        if not rel_path or not digest:
            continue
        entries.append(
            RightsAssetEntry(
                path=rel_path,
                sha256=digest,
                asset_kind=_asset_kind_for_filename(rel_path),
                provider="unknown",
                model="unknown",
                model_version="unknown",
                license_ref="pending-mamori-review",
                clearance=ClearanceStatus.PENDING,
                social_cleared=False,
                requires_ai_disclosure=False,
                notes="Auto-generated pending Mamori provenance review.",
            )
        )
    return entries


def _build_lore_receipt(
    drop_id: str, metadata: dict[str, Any], caption_text: str
) -> LoreGateReceipt:
    raw_receipt = metadata.get("lore_receipt")
    if isinstance(raw_receipt, dict):
        payload = dict(raw_receipt)
        payload["drop_id"] = drop_id
        try:
            return LoreGateReceipt.from_dict(payload)
        except SchemaError:
            pass
    return create_pending_lore_receipt(drop_id, caption_text=caption_text)


def _log_event(
    log_path: Path,
    *,
    drop_id: str,
    event_type: str,
    status: str,
    details: dict[str, Any],
) -> None:
    event = TelemetryEvent(
        timestamp_utc=_utc_now_iso(),
        drop_id=drop_id,
        event_type=event_type,
        status=status,
        details=details,
    )
    append_event(log_path, event)


def _default_draft_copy(drop_id: str, metadata: dict[str, Any]) -> tuple[str, str, str]:
    channel_raw = metadata.get("channel")
    channel = channel_raw.strip() if isinstance(channel_raw, str) and channel_raw.strip() else "x"

    title_raw = metadata.get("title")
    if isinstance(title_raw, str) and title_raw.strip():
        title = title_raw.strip()
    else:
        title = f"30Tics draft review: {drop_id}"

    body_raw = metadata.get("body") or metadata.get("caption")
    if isinstance(body_raw, str) and body_raw.strip():
        body = body_raw.strip()
    else:
        body = (
            f"Draft preview queued for {drop_id} from the 30Tics team. "
            "Pending Mamori clearance, Elowen and Tashika lore check, and LEO approval."
        )
    return channel, title, body


def run_process_once(
    config: FanAgentConfig,
    *,
    export_surfaces: bool = True,
    kiosk_url: str | None = None,
) -> ProcessOnceResult:
    """Run one deterministic, local-only, fail-closed pass over config.inbox_dir."""
    _enforce_config_guards(config)

    workspace_root = _ensure_durable_dir(config.workspace_root, "workspace_root")
    inbox_dir = _ensure_durable_dir(config.inbox_dir, "inbox_dir")
    processed_dir = _ensure_durable_dir(config.processed_dir, "processed_dir")
    drafts_dir = _ensure_durable_dir(config.drafts_dir, "drafts_dir")
    clearance_dir = _ensure_durable_dir(config.clearance_dir, "clearance_dir")
    logs_dir = _ensure_durable_dir(config.logs_dir, "logs_dir")
    kiosk_dir = _ensure_durable_dir(config.kiosk_dir, "kiosk_dir")

    ingested_root = _ensure_durable_dir(processed_dir / "ingested", "ingested_dir")
    events_log_path = validate_durable_path(logs_dir / _EVENTS_LOG_NAME)
    metadata_dedup_path = validate_durable_path(ingested_root / _METADATA_DEDUP_NAME)
    metadata_dedup = _load_metadata_dedup(metadata_dedup_path)

    # Internal config pointing inbox_dir at processed_dir/ingested so config.inbox_dir
    # remains strictly read-only when scanned via inbox.ingest_drop_batch.
    ingest_config = replace(config, inbox_dir=ingested_root)

    ingested_count = 0
    skipped_duplicates = 0
    processed_drops: list[str] = []
    blocked_drops: list[str] = []
    ready_for_owner_approval: list[str] = []
    events_logged = 0

    candidates = _discover_drops(inbox_dir)

    for candidate in candidates:
        drop_id = candidate.drop_id
        batch_id = f"{drop_id}-batch"
        batch_dir = validate_durable_path(ingested_root / batch_id)
        file_entries: list[dict[str, Any]] = []
        new_filenames: list[str] = []
        sha256sums_ok = False
        sha256sums_path = batch_dir / SHA256SUMS_NAME
        assets_sums_path = batch_dir / _ASSETS_SUMS_NAME

        if candidate.has_media:
            try:
                batch = ingest_drop_batch(
                    candidate.source_dir,
                    ingest_config,
                    drop_id=drop_id,
                    batch_id=batch_id,
                    source_origin="local_fixture",
                )
            except InboxError as exc:
                blocked_drops.append(drop_id)
                _log_event(
                    events_log_path,
                    drop_id=drop_id,
                    event_type="inbox_ingest",
                    status="blocked",
                    details={"error": str(exc)},
                )
                events_logged += 1
                continue

            skipped_duplicates += batch.dedup_skipped
            manifest_data = _read_json_dict(batch_dir / BATCH_MANIFEST_NAME)
            pulled = manifest_data.get("new_files_this_pull", [])
            new_filenames = [str(p) for p in pulled] if isinstance(pulled, list) else []
            if not new_filenames:
                # Every media file in this drop was already ingested; idempotent skip.
                continue

            ingested_count += len(new_filenames)
            file_entries = [dict(f) for f in batch.files]
            sums_ok, _sums_errs = verify_sha256sums(sha256sums_path)
            assets_sums_path = _write_assets_sha256sums(
                batch_dir, [str(f["path"]) for f in file_entries if f.get("path")]
            )
            sha256sums_ok = sums_ok
        else:
            if candidate.metadata_file is None:
                continue
            meta_digest = compute_sha256(candidate.metadata_file)
            if meta_digest in metadata_dedup:
                skipped_duplicates += 1
                continue
            metadata_dedup[meta_digest] = {"drop_id": drop_id, "batch_id": batch_id}
            _save_metadata_dedup(metadata_dedup_path, metadata_dedup)
            ingested_count += 1
            batch_dir.mkdir(parents=True, exist_ok=True)
            sha256sums_path.write_text("", encoding="utf-8")
            assets_sums_path.write_text("", encoding="utf-8")
            sha256sums_ok = False

        # Step 1: Media processing (catch MediaError without crashing the whole batch).
        drop_out_dir = _ensure_durable_dir(processed_dir / drop_id, f"processed/{drop_id}")
        audio_mode = _parse_audio_mode(candidate.metadata)
        artifacts: list[MediaArtifact] = []
        media_errors: list[str] = []
        if candidate.has_media:
            artifacts, media_errors = _process_media_files(
                batch_dir, new_filenames, drop_out_dir, audio_mode
            )
            for err in media_errors:
                _log_event(
                    events_log_path,
                    drop_id=drop_id,
                    event_type="media_processing",
                    status="blocked",
                    details={"error": err},
                )
                events_logged += 1

        # Step 2: Mamori clearance (fail-closed pending; auto-block Fish.audio; auto-hold Fantasy+).
        clearance_error: str | None = None
        rights_record: RightsClearanceRecord
        clearance_md_path = clearance_dir / f"{drop_id}.md"
        try:
            asset_entries = _build_rights_assets(batch_dir, file_entries, candidate.metadata)
            reviewer = str(candidate.metadata.get("reviewer") or "Mamori")
            notes = str(candidate.metadata.get("clearance_notes") or "")
            rights_record = build_provenance_record(
                drop_id, asset_entries, reviewer=reviewer, notes=notes
            )
            _clearance_json_path, clearance_md_path = write_clearance_bundle(
                rights_record, clearance_dir
            )
        except (ClearanceError, SchemaError) as exc:
            clearance_error = str(exc)
            rights_record = build_provenance_record(
                drop_id, [], reviewer="Mamori", notes=f"Clearance error: {exc}"
            )
            _clearance_json_path, clearance_md_path = write_clearance_bundle(
                rights_record, clearance_dir
            )

        parity_ok = False
        if sha256sums_ok and assets_sums_path.is_file():
            parity_ok, _parity_errors = verify_provenance_parity(rights_record, assets_sums_path)

        # Step 3: Lore gate (Elowen -> Tashika).
        channel, title, body = _default_draft_copy(drop_id, candidate.metadata)
        caption_for_lore = f"{title}\n{body}"
        lore_receipt = _build_lore_receipt(drop_id, candidate.metadata, caption_for_lore)
        try:
            save_lore_receipt(lore_receipt, clearance_dir / f"{drop_id}_lore_receipt.json")
            lore_decision, _lore_reasons = evaluate_lore_gate(
                lore_receipt, caption_text=caption_for_lore
            )
        except LoreGateError as exc:
            lore_decision = GateDecision.BLOCKED
            _log_event(
                events_log_path,
                drop_id=drop_id,
                event_type="lore_gate",
                status="blocked",
                details={"error": str(exc)},
            )
            events_logged += 1

        # Step 4: Draft-only queue (auto_post=False, "the 30Tics team").
        ai_disclosure = rights_record.ai_use_toggle or any(
            asset.requires_ai_disclosure for asset in rights_record.assets
        )
        draft_error: str | None = None
        draft: DraftPack | None = None
        try:
            draft = create_yuna_draft(
                drop_id=drop_id,
                channel=channel,
                title=title,
                body=body,
                artifact_ids=[a.artifact_id for a in artifacts],
                ai_disclosure_required=ai_disclosure,
            )
            enqueue_draft(draft, drafts_dir)
        except DraftQueueError as exc:
            draft_error = str(exc)
            _log_event(
                events_log_path,
                drop_id=drop_id,
                event_type="draft_queue",
                status="blocked",
                details={"error": draft_error},
            )
            events_logged += 1

        # Step 5: Four-Gate orchestrator (leo_approved is always False in automated runs).
        report: FourGateReport | None = None
        if draft is not None:
            report = evaluate_four_gates(
                drop_id=drop_id,
                lore_receipt=lore_receipt,
                rights_record=rights_record,
                draft=draft,
                artifacts=tuple(artifacts),
                leo_approved=False,
                sha256sums_verified=parity_ok,
                allow_paid=config.allow_paid,
            )
            report_path = validate_durable_path(clearance_dir / f"{drop_id}_four_gate.json")
            report_path.write_text(
                json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        # Step 6: Conditional read-only Yuna handoff ONLY when clearance + lore pass.
        is_blocked = (
            bool(media_errors)
            or clearance_error is not None
            or draft_error is not None
            or rights_record.status in (ClearanceStatus.BLOCKED, ClearanceStatus.HELD)
            or lore_decision is GateDecision.BLOCKED
            or (report is not None and report.overall is GateDecision.BLOCKED)
        )

        yuna_exported = False
        if (
            not is_blocked
            and rights_record.status is ClearanceStatus.CLEARED
            and lore_decision is GateDecision.APPROVED
            and report is not None
            and report.gate3_platform is not GateDecision.BLOCKED
        ):
            try:
                manifest = build_yuna_handoff(
                    config,
                    drop_id=drop_id,
                    batch_id=batch_id,
                    artifacts=artifacts,
                    sha256sums_path=sha256sums_path,
                    clearance_sheet_path=clearance_md_path,
                    logs_path=events_log_path,
                )
                write_yuna_handoff(manifest, drafts_dir / drop_id / "yuna_handoff.json")
                yuna_exported = True
            except YunaBoundaryError as exc:
                is_blocked = True
                _log_event(
                    events_log_path,
                    drop_id=drop_id,
                    event_type="yuna_handoff",
                    status="blocked",
                    details={"error": str(exc)},
                )
                events_logged += 1

        is_ready = (
            not is_blocked
            and report is not None
            and report.gate1_lore is GateDecision.APPROVED
            and report.gate2_rights is GateDecision.APPROVED
            and report.gate3_platform is GateDecision.APPROVED
        )

        if is_blocked:
            blocked_drops.append(drop_id)
            drop_status = "blocked"
        else:
            processed_drops.append(drop_id)
            if is_ready:
                ready_for_owner_approval.append(drop_id)
                drop_status = "ready_for_owner_approval"
            else:
                drop_status = "pending"

        # Step 7: Append telemetry event for this drop.
        try:
            _log_event(
                events_log_path,
                drop_id=drop_id,
                event_type="drop_processed",
                status=drop_status,
                details={
                    "artifact_count": len(artifacts),
                    "clearance_status": rights_record.status.value,
                    "lore_decision": lore_decision.value,
                    "overall_gate": report.overall.value if report is not None else "blocked",
                    "yuna_handoff_exported": yuna_exported,
                },
            )
            events_logged += 1
        except (TelemetryError, SchemaError) as exc:
            raise ProcessOnceError(f"telemetry logging failed: {exc}") from exc

    surfaces_exported: dict[str, str] = {}
    if export_surfaces:
        effective_url = (
            kiosk_url if kiosk_url is not None else f"http://{config.kiosk_host}:{config.kiosk_port}"
        )
        try:
            bot_files = export_bot_surfaces(kiosk_dir, server_url=effective_url)
            human_files = export_human_surfaces(kiosk_dir, kiosk_url=effective_url)
        except (BotSurfaceError, HumanSurfaceError) as exc:
            raise ProcessOnceError(f"surface export failed: {exc}") from exc
        for path in (*bot_files.values(), *human_files.values()):
            surfaces_exported[path.name] = str(path)

    return ProcessOnceResult(
        workspace_root=str(workspace_root),
        ingested_count=ingested_count,
        skipped_duplicates=skipped_duplicates,
        processed_drops=tuple(processed_drops),
        blocked_drops=tuple(blocked_drops),
        ready_for_owner_approval=tuple(ready_for_owner_approval),
        surfaces_exported=surfaces_exported,
        events_logged=events_logged,
    )
