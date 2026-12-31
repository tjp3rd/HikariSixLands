"""Verify a half-open sample range of a song sidecar and the files it references."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from animepipe.lipsync import stem_check as sc
from animepipe.lipsync.song_sidecar import (
    canonical,
    check_beat_sheet_sections,
    validate_schema,
    validate_song_sidecar,
    validate_track,
)
from animepipe.lipsync.stem_check import SliceCheckError, SongSidecarError


def _match_hash(where: str, expected: str, actual: str) -> None:
    if expected != actual:
        raise SliceCheckError(
            f"{where}: hash mismatch: recorded sha256={expected}, current sha256={actual}"
        )


def _overlaps(item: Mapping[str, Any], start: int, end: int) -> bool:
    if "end_sample" not in item:
        return start <= item["start_sample"] < end
    return item["start_sample"] < end and item["end_sample"] > start


def _point(item: Mapping[str, Any], start: int, end: int) -> bool:
    return start <= item["start_sample"] < end


def check_slice(
    sidecar: Mapping[str, Any] | str | Path,
    start_sample: int,
    end_sample: int,
    *,
    base_dir: str | Path | None = None,
    speaker_ids: Sequence[str] | None = None,
    expected_track_hashes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Check [start_sample, end_sample) and return the verified overlapping data.

    If sidecar is a file path, base_dir defaults to that file's directory.
    An in-memory sidecar requires base_dir. Every referenced file is verified,
    including all stems, tracks, the BeatSheet and story clips. Events keep
    their original absolute sample positions, even when they cross a boundary.

    speaker_ids limits the returned tracks. expected_track_hashes optionally
    maps speaker ids to hashes recorded elsewhere, such as a ShotContract.
    """
    start = sc.signed_integer(start_sample, "start_sample", SliceCheckError)
    end = sc.signed_integer(end_sample, "end_sample", SliceCheckError)
    if start < 0 or end <= start:
        raise SliceCheckError(
            f"slice [{start}, {end}): expected 0 <= start_sample < end_sample"
        )

    if isinstance(sidecar, (str, os.PathLike)):
        source = sc.as_path(sidecar, "song_sidecar", SliceCheckError)
        raw = sc.parse_json_bytes(
            sc.read_bytes(source, "song_sidecar", error=SliceCheckError),
            "song_sidecar",
            SliceCheckError,
        )
        base = (
            sc.absolute(source).parent
            if base_dir is None
            else sc.absolute(sc.as_path(base_dir, "base_dir", SliceCheckError))
        )
    elif isinstance(sidecar, Mapping):
        raw = sidecar
        if base_dir is None:
            raise SliceCheckError(
                "base_dir: required when checking an in-memory song sidecar"
            )
        base = sc.absolute(sc.as_path(base_dir, "base_dir", SliceCheckError))
    else:
        raise SliceCheckError("song_sidecar: expected a mapping or a file path")

    doc = validate_schema("song_sidecar", raw, "song_sidecar", SliceCheckError)
    recorded_master = doc["master_audio"]
    master_path = sc.resolve_path(
        recorded_master["path"], base, "master_audio.path", SliceCheckError
    )
    _match_hash(
        "master_audio",
        recorded_master["sha256"],
        sc.hash_file(master_path, "master_audio", SliceCheckError),
    )
    master = sc.inspect_wav(master_path, "master_audio", error=SliceCheckError)
    _match_hash("master_audio", recorded_master["sha256"], master.sha256)
    for key, actual in (
        ("sample_rate_hz", master.sample_rate_hz),
        ("sample_count", master.sample_count),
        ("channels", master.channels),
    ):
        if key in recorded_master and recorded_master[key] != actual:
            raise SliceCheckError(
                f"master_audio: {key} mismatch: recorded {recorded_master[key]!r}, "
                f"file has {actual!r}"
            )
    if end > master.sample_count:
        raise SliceCheckError(
            f"slice [{start}, {end}): out of range for master length {master.sample_count}"
        )

    doc = validate_song_sidecar(
        doc, sample_count=master.sample_count, error=SliceCheckError
    )

    links = doc.get("lipsync_tracks", [])
    known_speakers = {link["speaker_id"] for link in links}
    selected = known_speakers
    if speaker_ids is not None:
        requested = sc.sequence(speaker_ids, "speaker_ids", SliceCheckError)
        for speaker in requested:
            if not isinstance(speaker, str) or speaker not in known_speakers:
                raise SliceCheckError(
                    f"speaker_ids: no LipSyncTrack for speaker {speaker!r} in the sidecar"
                )
        selected = set(requested)

    expected: Mapping[str, str] = {}
    if expected_track_hashes is not None:
        if not isinstance(expected_track_hashes, Mapping):
            raise SliceCheckError(
                "expected_track_hashes: expected a mapping of speaker id to sha256"
            )
        expected = expected_track_hashes
        for speaker in expected:
            if speaker not in known_speakers:
                raise SliceCheckError(
                    f"expected_track_hashes: no LipSyncTrack for speaker {speaker!r}"
                )

    tracks: list[dict[str, Any]] = []
    for link in links:
        speaker = link["speaker_id"]
        where = f"lipsync_track {speaker!r}"
        path = sc.resolve_path(link["path"], base, f"{where}.path", SliceCheckError)
        data = sc.read_bytes(path, where, error=SliceCheckError)
        _match_hash(where, link["sha256"], sc.sha256_bytes(data))
        if speaker in expected:
            _match_hash(where, expected[speaker], link["sha256"])
        track = validate_track(
            sc.parse_json_bytes(data, where, SliceCheckError),
            master,
            where,
            error=SliceCheckError,
        )
        for key in ("speaker_id", "track_id", "mode"):
            if key in link and link[key] != track[key]:
                raise SliceCheckError(
                    f"{where}: {key} mismatch: sidecar has {link[key]!r}, "
                    f"track has {track[key]!r}"
                )
        if speaker in selected:
            tracks.append(
                {
                    "speaker_id": speaker,
                    "track_id": track["track_id"],
                    "mode": track["mode"],
                    "sha256": link["sha256"],
                    "events": [
                        event
                        for event in track["events"]
                        if _overlaps(event, start, end)
                    ],
                }
            )

    stems: list[dict[str, Any]] = []
    for stem in doc.get("stems", []):
        where = f"stem {stem['stem_id']!r}"
        path = sc.resolve_path(stem["path"], base, f"{where}.path", SliceCheckError)
        _match_hash(where, stem["sha256"], sc.hash_file(path, where, SliceCheckError))
        try:
            checked = sc.check_stem(master, stem, base_dir=base)
        except SongSidecarError as exc:
            raise SliceCheckError(str(exc)) from exc
        _match_hash(where, stem["sha256"], checked["sha256"])
        offset = stem.get("offset_samples", 0)
        stem_end = offset + checked["sample_count"]
        if offset < end and stem_end > start:
            stems.append(checked)

    result: dict[str, Any] = {
        "sidecar_id": doc["sidecar_id"],
        "sample_rate_hz": master.sample_rate_hz,
        "start_sample": start,
        "end_sample": end,
        "sample_count": end - start,
        "master_audio": doc["master_audio"],
        "sections": [
            item for item in doc.get("sections", []) if _overlaps(item, start, end)
        ],
        "bars": [item for item in doc.get("bars", []) if _point(item, start, end)],
        "beats": [item for item in doc.get("beats", []) if _point(item, start, end)],
        "lines": [item for item in doc.get("lines", []) if _overlaps(item, start, end)],
        "cues": [item for item in doc.get("cues", []) if _overlaps(item, start, end)],
        "manual_corrections": [
            item
            for item in doc.get("manual_corrections", [])
            if _overlaps(item, start, end)
        ],
        "lipsync_tracks": tracks,
        "stems": stems,
    }

    if "beat_sheet" in doc:
        link = doc["beat_sheet"]
        if "path" not in link:
            raise SliceCheckError(
                "beat_sheet: path is missing; cannot verify the recorded hash"
            )
        path = sc.resolve_path(link["path"], base, "beat_sheet.path", SliceCheckError)
        data = sc.read_bytes(path, "beat_sheet", error=SliceCheckError)
        _match_hash("beat_sheet", link["sha256"], sc.sha256_bytes(data))
        sheet = validate_schema(
            "beat_sheet",
            sc.parse_json_bytes(data, "beat_sheet", SliceCheckError),
            "beat_sheet",
            SliceCheckError,
        )
        if "beat_sheet_id" in link and link["beat_sheet_id"] != sheet["beat_sheet_id"]:
            raise SliceCheckError(
                f"beat_sheet: beat_sheet_id mismatch: sidecar has {link['beat_sheet_id']!r}, "
                f"file has {sheet['beat_sheet_id']!r}"
            )
        check_beat_sheet_sections(sheet, doc, error=SliceCheckError)
        result["beat_sheet"] = link

    for clip in doc.get("story_clips", []):
        where = f"story_clip {clip['clip_id']!r}"
        path = sc.resolve_path(clip["path"], base, f"{where}.path", SliceCheckError)
        _match_hash(where, clip["sha256"], sc.hash_file(path, where, SliceCheckError))

    return canonical(result)


__all__ = ["SliceCheckError", "check_slice"]
