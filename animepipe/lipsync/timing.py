"""LipSyncTiming core: choose an adapter, gate coverage, write track and receipt.

Policy lives here, not in adapters (CONTRACTS.md section 7). A requested
adapter whose ``registry_component_id`` is not None must be cleared, recorded,
pinned and enabled in the component registry and must report itself available;
otherwise the core falls back to the default built-in file adapter for the mode
(``timing_sheet`` for ``sing``, ``rhubarb_file`` for ``dialogue``) and records
the reason. Built-in file adapters (``registry_component_id`` None) are never
replaced silently: if one is unavailable the run stops.

The run writes a LipSyncTrack and a ``lipsync_timing`` receipt. The receipt has
no wall-clock field, so identical inputs give byte-identical outputs. Dialogue
mode needs no song sidecar: it times the shot's own audio.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters._wav import audio_length_48k_path
from animepipe.lipsync.adapters.base import TimingAdapter, TimingRequest, TimingResult
from animepipe.lipsync.adapters.rhubarb_file import RhubarbFileAdapter
from animepipe.lipsync.adapters.timing_sheet import TimingSheetAdapter
from animepipe.lipsync.component_registry import (
    ComponentRegistry,
    ComponentRegistryError,
    load_component_registry,
)
from animepipe.lipsync.coverage_gate import check_coverage, load_base_dictionary
from animepipe.lipsync.pronunciation import (
    Dictionary,
    load_lyric_segments,
    load_pronunciation_overrides,
)
from animepipe.lipsync.segments import map_segments
from animepipe.lipsync.track import (
    LANGUAGE,
    MODES,
    SAMPLE_RATE_HZ,
    LipSyncTrack,
    LipSyncTrackError,
    build_lipsync_track,
    check_event_sequence,
    sha256_file,
    validate_event,
    write_bytes_atomic,
    sha256_bytes,
    write_lipsync_track,
)

RECEIPT_STAGE = "lipsync_timing"
DEFAULT_ADAPTER_BY_MODE = {"sing": "timing_sheet", "dialogue": "rhubarb_file"}


def builtin_adapters() -> dict[str, TimingAdapter]:
    return {
        "timing_sheet": TimingSheetAdapter(),
        "rhubarb_file": RhubarbFileAdapter(),
    }


@dataclass(frozen=True)
class TimingRun:
    track: LipSyncTrack
    receipt: dict[str, Any]
    track_path: Path | None = None
    receipt_path: Path | None = None
    track_sha256: str | None = None
    receipt_sha256: str | None = None


def _registry_reason(
    component_id: str, registry: ComponentRegistry | str | Path | None
) -> str | None:
    try:
        reg = (
            registry
            if isinstance(registry, ComponentRegistry)
            else load_component_registry(registry)
        )
        reg.require(component_id)
    except ComponentRegistryError as exc:
        return str(exc)
    return None


def select_adapter(
    requested: str | TimingAdapter | None,
    mode: str,
    adapters: dict[str, TimingAdapter] | None = None,
    registry: ComponentRegistry | str | Path | None = None,
) -> tuple[TimingAdapter, str, str | None]:
    """Return (adapter, requested_id, fallback_reason)."""
    table = dict(builtin_adapters())
    if adapters:
        table.update(adapters)
    default_id = DEFAULT_ADAPTER_BY_MODE[mode]
    if requested is None:
        requested_id = default_id
        adapter = table[default_id]
    elif isinstance(requested, str):
        if requested not in table:
            raise LipSyncTrackError(
                f"adapter: unknown timing adapter {requested!r}; known: "
                + ", ".join(sorted(table))
            )
        requested_id = requested
        adapter = table[requested]
    else:
        adapter = requested
        requested_id = str(getattr(adapter, "aligner_id", ""))
        if not requested_id:
            raise LipSyncTrackError("adapter: timing adapter has no aligner_id")
    for attr in ("aligner_id", "registry_component_id", "status", "align"):
        if not hasattr(adapter, attr):
            raise LipSyncTrackError(f"adapter {requested_id!r}: missing {attr}")

    component_id = adapter.registry_component_id
    reason: str | None = None
    if component_id is not None:
        reason = _registry_reason(component_id, registry)
    status = adapter.status()
    if reason is None and not status.available:
        reason = status.reason or f"adapter {requested_id!r} reported unavailable"
    if reason is None:
        return adapter, requested_id, None
    if component_id is None:
        raise LipSyncTrackError(
            f"adapter {requested_id!r} is unavailable: {reason}"
        )
    fallback = table[default_id]
    if fallback.registry_component_id is not None:
        raise LipSyncTrackError(
            f"default adapter {default_id!r} must be a built-in file adapter"
        )
    fb_status = fallback.status()
    if not fb_status.available:
        raise LipSyncTrackError(
            f"adapter {requested_id!r} is unavailable ({reason}) and the default "
            f"adapter {default_id!r} is unavailable: {fb_status.reason}"
        )
    return fallback, requested_id, f"adapter {requested_id!r} not used: {reason}"


def run_timing(
    *,
    audio_path: str | Path,
    speaker_id: str,
    mode: str,
    track_id: str,
    source_path: str | Path | None,
    adapter: str | TimingAdapter | None = None,
    adapters: dict[str, TimingAdapter] | None = None,
    registry: ComponentRegistry | str | Path | None = None,
    segments_path: str | Path | None = None,
    overrides_path: str | Path | None = None,
    dictionary: Dictionary | str | Path | None = None,
    segments_offset_samples: int = 0,
    text: str = "",
    language: str = LANGUAGE,
    work_dir: str | Path | None = None,
    track_path: str | Path | None = None,
    receipt_path: str | Path | None = None,
) -> TimingRun:
    """Build one speaker's LipSyncTrack and its lipsync_timing receipt."""
    if language != LANGUAGE:
        raise LipSyncTrackError(
            f"language: lip sync timing is pinned to 'en', got {language!r}"
        )
    if mode not in MODES:
        raise LipSyncTrackError(f"mode: expected 'sing' or 'dialogue', got {mode!r}")
    if type(segments_offset_samples) is not int:
        raise LipSyncTrackError(
            f"segments_offset_samples: expected an integer, got {segments_offset_samples!r}"
        )
    if segments_path is None and segments_offset_samples != 0:
        raise LipSyncTrackError(
            "segments_offset_samples: nonzero offset requires segments_path"
        )
    audio = Path(audio_path)

    # Refuse output paths that would overwrite an input or each other.
    input_paths: list[tuple[str, Path]] = [("audio_path", audio.resolve())]
    for label, candidate in (
        ("source_path", source_path),
        ("segments_path", segments_path),
        ("overrides_path", overrides_path),
        ("dictionary", dictionary if isinstance(dictionary, (str, Path)) else None),
    ):
        if candidate is not None:
            input_paths.append((label, Path(candidate).resolve()))
    resolved_track = Path(track_path).resolve() if track_path is not None else None
    resolved_receipt = Path(receipt_path).resolve() if receipt_path is not None else None
    if resolved_track is not None and resolved_receipt is not None and resolved_track == resolved_receipt:
        raise LipSyncTrackError("track_path and receipt_path must not point to the same file")
    for out_label, out_resolved in (("track_path", resolved_track), ("receipt_path", resolved_receipt)):
        if out_resolved is None:
            continue
        for in_label, in_resolved in input_paths:
            if out_resolved == in_resolved:
                raise LipSyncTrackError(
                    f"{out_label} must not overwrite input {in_label}"
                )

    audio_sha, real_audio_samples = audio_length_48k_path(audio)

    inputs: dict[str, str | None] = {
        "audio": audio_sha,
        "source": sha256_file(source_path) if source_path is not None else None,
        "segments": None,
        "overrides": None,
        "dictionary": None,
    }
    segments = None
    overrides = None
    try:
        if segments_path is not None:
            inputs["segments"] = sha256_file(segments_path)
            segments = load_lyric_segments(segments_path)
        if overrides_path is not None:
            inputs["overrides"] = sha256_file(overrides_path)
            overrides = load_pronunciation_overrides(overrides_path)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
    if isinstance(dictionary, (str, Path)):
        inputs["dictionary"] = sha256_file(dictionary)
        base = load_base_dictionary(dictionary)
    else:
        base = dictionary
    if overrides is not None and segments is None:
        raise LipSyncTrackError(
            "overrides_path: pronunciation overrides need a lyric segments file"
        )

    coverage: dict[str, Any] = {"checked": False, "words": 0}
    mapped = ()
    if segments is not None:
        check_coverage(segments, overrides, base, speaker_id=speaker_id)
        mapped = map_segments(
            segments,
            overrides,
            base,
            offset_samples=segments_offset_samples,
            audio_sample_count=real_audio_samples,
            speaker_id=speaker_id,
        )
        coverage = {
            "checked": True,
            "words": sum(len(m.words) for m in mapped),
            "segments": len(mapped),
        }

    chosen, requested_id, fallback_reason = select_adapter(
        adapter, mode, adapters, registry
    )
    work = Path(work_dir) if work_dir is not None else audio.parent
    # Note: TimingRequest (animepipe.lipsync.adapters.base) is a frozen contract
    # and carries no dictionary field; run_timing enforces dictionary coverage
    # up front, and external aligners receive any custom dictionary via their
    # own constructor (dictionary_path).
    #
    # When segments_offset_samples is nonzero, write a temporary once-shifted
    # segments file in work_dir so external aligners (HubertFA/MFA) align the
    # shifted master spans exactly once without modifying frozen TimingRequest
    # and without double-shifting output events.
    if segments is not None and segments_offset_samples != 0:
        shifted_raw = j.read_json(segments_path)
        shifted_list = []
        for raw_seg in shifted_raw["segments"]:
            s_start = raw_seg["start_sample"] + segments_offset_samples
            s_end = raw_seg["end_sample"] + segments_offset_samples
            if raw_seg.get("speaker_id") == speaker_id or (
                0 <= s_start < s_end <= real_audio_samples
            ):
                updated = dict(raw_seg)
                updated["start_sample"] = s_start
                updated["end_sample"] = s_end
                shifted_list.append(updated)
        shifted_doc = dict(shifted_raw)
        shifted_doc["total_samples"] = real_audio_samples
        shifted_doc["segments"] = shifted_list
        with tempfile.TemporaryDirectory(prefix="mvm-shifted-seg-", dir=work) as seg_tmp:
            shifted_path = Path(seg_tmp) / "lyric_segments.shifted.json"
            shifted_path.write_text(j.dump_json(shifted_doc), encoding="utf-8")
            request = TimingRequest(
                audio_path=audio,
                audio_sha256=audio_sha,
                speaker_id=speaker_id,
                mode=mode,
                text=text,
                work_dir=work,
                language=LANGUAGE,
                segments_path=shifted_path,
                overrides_path=Path(overrides_path) if overrides_path is not None else None,
                source_path=Path(source_path) if source_path is not None else None,
            )
            result = chosen.align(request)
    else:
        request = TimingRequest(
            audio_path=audio,
            audio_sha256=audio_sha,
            speaker_id=speaker_id,
            mode=mode,
            text=text,
            work_dir=work,
            language=LANGUAGE,
            segments_path=Path(segments_path) if segments_path is not None else None,
            overrides_path=Path(overrides_path) if overrides_path is not None else None,
            source_path=Path(source_path) if source_path is not None else None,
        )
        result = chosen.align(request)
    if not isinstance(result, TimingResult):
        raise LipSyncTrackError(
            f"adapter {chosen.aligner_id!r}: align() must return a TimingResult"
        )
    if result.aligner_id != chosen.aligner_id:
        raise LipSyncTrackError(
            f"adapter {chosen.aligner_id!r}: returned mismatched aligner_id {result.aligner_id!r}"
        )
    length = result.receipt.get("audio_sample_count") if isinstance(result.receipt, dict) else None
    if type(length) is not int or length < 1:
        raise LipSyncTrackError(
            f"adapter {chosen.aligner_id!r}: receipt must include positive integer audio_sample_count, got {length!r}"
        )
    events = tuple(
        validate_event(dict(e) if isinstance(e, dict) else e, f"events[{i}]")
        for i, e in enumerate(result.events)
    )
    check_event_sequence(events, length)

    fields: dict[str, Any] = {
        "track_id": track_id,
        "speaker_id": speaker_id,
        "mode": mode,
        "audio_sha256": audio_sha,
        "aligner_id": result.aligner_id,
        "language": LANGUAGE,
        "events": events,
    }
    if isinstance(length, int):
        fields["audio_sample_count"] = length
    if result.aligner_version:
        fields["aligner_version"] = result.aligner_version
    track = build_lipsync_track(**fields)
    track_bytes = track.to_json().encode("utf-8")
    output_sha = sha256_bytes(track_bytes)

    receipt: dict[str, Any] = {
        "stage": RECEIPT_STAGE,
        "schema_version": 1,
        "track_id": track_id,
        "speaker_id": speaker_id,
        "mode": mode,
        "language": LANGUAGE,
        "sample_rate_hz": SAMPLE_RATE_HZ,
        "adapter_requested": requested_id,
        "adapter_used": chosen.aligner_id,
        "registry_component_id": chosen.registry_component_id,
        "fallback": fallback_reason is not None,
        "fallback_reason": fallback_reason,
        "coverage_gate": coverage,
        "segments_offset_samples": segments_offset_samples if segments is not None else 0,
        "input_sha256": inputs,
        "output_sha256": output_sha,
        "event_count": len(events),
        "deterministic": True,
        "passed": True,
    }
    if isinstance(length, int):
        receipt["audio_sample_count"] = length

    written_track = None
    receipt_sha = None
    if track_path is not None:
        written_track = write_lipsync_track(track, track_path)
        if written_track != output_sha:
            raise LipSyncTrackError("written track hash differs from the receipt")
    if receipt_path is not None:
        receipt_sha = write_bytes_atomic(
            receipt_path, j.dump_json(receipt).encode("utf-8")
        )
    return TimingRun(
        track=track,
        receipt=receipt,
        track_path=Path(track_path) if track_path is not None else None,
        receipt_path=Path(receipt_path) if receipt_path is not None else None,
        track_sha256=output_sha,
        receipt_sha256=receipt_sha,
    )


__all__ = [
    "DEFAULT_ADAPTER_BY_MODE",
    "RECEIPT_STAGE",
    "TimingRun",
    "builtin_adapters",
    "run_timing",
    "select_adapter",
]
