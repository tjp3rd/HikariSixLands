"""Build deterministic song sidecar documents.

build_song_sidecar is the only build entry point. It reads its inputs and
returns a document; it never writes files, detects beats or uses the network.
"""

from __future__ import annotations

import functools
import importlib.resources
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from animepipe.contract.validation_gate import Draft202012Validator

from animepipe.lipsync import _json_io as j
from animepipe.lipsync import stem_check as sc
from animepipe.lipsync.pronunciation import LyricSegment, LyricSegments
from animepipe.lipsync.stem_check import (
    SAMPLE_RATE_HZ,
    SongSidecarError,
    WavInfo,
)

_TAG = re.compile(r"\[[^\[\]\r\n]+\]")
_SHAPES = frozenset(("A", "B", "C", "D", "E", "F", "G", "H", "X"))


@functools.lru_cache(maxsize=None)
def _validator(name: str) -> tuple[dict[str, Any], Draft202012Validator]:
    resource = importlib.resources.files("animepipe.contract").joinpath(
        "schemas", f"{name}.schema.json"
    )
    schema = json.loads(resource.read_text(encoding="utf-8"))
    return schema, Draft202012Validator(schema)


def canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    return value


def serialize_song_sidecar(sidecar: Mapping[str, Any]) -> str:
    """Return the canonical JSON text: sorted keys, UTF-8, trailing newline."""
    try:
        return (
            json.dumps(
                canonical(_plain(sidecar, "song_sidecar")),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
        )
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        if isinstance(exc, SongSidecarError):
            raise
        raise SongSidecarError(f"song_sidecar: cannot serialize JSON: {exc}") from exc


def _plain(value: Any, where: str, depth: int = 0) -> Any:
    if depth > 64:
        raise SongSidecarError(f"{where}: JSON nesting is too deep")
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise SongSidecarError(f"{where}: string is not valid Unicode") from exc
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise SongSidecarError(f"{where}: non-finite number {value!r}")
        return value
    if isinstance(value, (list, tuple)):
        return [
            _plain(item, f"{where}[{i}]", depth + 1) for i, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if type(key) is not str:
                raise SongSidecarError(f"{where}: object keys must be strings")
            out[key] = _plain(item, f"{where}.{key}", depth + 1)
        return out
    raise SongSidecarError(f"{where}: value is not valid JSON: {type(value).__name__}")


def _strict_integers(
    root: dict[str, Any], schema: dict[str, Any], value: Any, where: str
) -> None:
    if "$ref" in schema:
        schema = root["$defs"][schema["$ref"].rsplit("/", 1)[-1]]
    if schema.get("type") == "integer" and type(value) is not int:
        raise SongSidecarError(f"{where}: expected an integer, got {value!r}")
    if isinstance(value, dict):
        for key, child in schema.get("properties", {}).items():
            if key in value:
                _strict_integers(root, child, value[key], f"{where}/{key}")
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _strict_integers(root, schema["items"], item, f"{where}/{i}")


def validate_schema(
    name: str,
    doc: Any,
    where: str | None = None,
    error: type[SongSidecarError] = SongSidecarError,
) -> Any:
    label = where or name
    try:
        plain = _plain(doc, label)
    except SongSidecarError as exc:
        raise error(str(exc)) from exc
    schema, validator = _validator(name)
    errors = sorted(
        validator.iter_errors(plain),
        key=lambda e: ([str(p) for p in e.absolute_path], e.message),
    )
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise error(f"schema:{name}: {label}: {loc}: {first.message}")
    try:
        _strict_integers(schema, schema, plain, label)
    except SongSidecarError as exc:
        raise error(str(exc)) from exc
    return plain


def _object(
    value: Any,
    where: str,
    required: Sequence[str],
    optional: Sequence[str] = (),
) -> Mapping[str, Any]:
    try:
        return j.obj(value, where, required, optional)
    except j.LipsyncDataError as exc:
        raise SongSidecarError(str(exc)) from exc


@dataclass(frozen=True)
class LyricBlock:
    tag: str
    lines: tuple[str, ...]


def parse_lyric_sheet(text: str) -> tuple[LyricBlock, ...]:
    """Parse a lyric sheet made of bracketed section tags and lyric lines."""
    if not isinstance(text, str):
        raise SongSidecarError("lyrics: expected text")
    blocks: list[tuple[str, list[str]]] = []
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") or line.endswith("]"):
            if not _TAG.fullmatch(line) or not line[1:-1].strip():
                raise SongSidecarError(
                    f"lyrics line {number}: malformed section tag {line!r}"
                )
            blocks.append((line, []))
        else:
            if not blocks:
                raise SongSidecarError(
                    f"lyrics line {number}: lyric text appears before the first section tag"
                )
            blocks[-1][1].append(line)
    if not blocks:
        raise SongSidecarError("lyrics: no section tags found")
    return tuple(LyricBlock(tag, tuple(lines)) for tag, lines in blocks)


def synthetic_beats(
    bpm: int | float,
    sample_count: int,
    *,
    start_sample: int = 0,
) -> list[int]:
    """Generate beat positions below sample_count from a constant tempo."""
    if type(bpm) not in (int, float) or (type(bpm) is float and not math.isfinite(bpm)):
        raise SongSidecarError(f"bpm: expected a positive finite number, got {bpm!r}")
    if bpm <= 0:
        raise SongSidecarError(f"bpm: expected a positive finite number, got {bpm!r}")
    count = sc.signed_integer(sample_count, "sample_count")
    start = sc.signed_integer(start_sample, "beat_start_sample")
    if count < 1:
        raise SongSidecarError("sample_count: expected a positive integer")
    if not 0 <= start < count:
        raise SongSidecarError(
            f"beat_start_sample: {start} is outside master samples [0, {count})"
        )
    step = Fraction(SAMPLE_RATE_HZ * 60) / Fraction(str(bpm))
    if step < 1:
        raise SongSidecarError(
            f"bpm: {bpm!r} produces beats less than one sample apart"
        )
    beats: list[int] = []
    index = 0
    while True:
        position = start + round(index * step)
        if position >= count:
            break
        beats.append(position)
        index += 1
    return beats


def map_beats(
    beats: Sequence[int | Mapping[str, Any]],
    sample_count: int,
    *,
    beats_per_bar: int = 4,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate beats and derive beat positions within bars, plus bars."""
    if type(beats_per_bar) is not int or beats_per_bar < 1:
        raise SongSidecarError(
            f"beats_per_bar: expected a positive integer, got {beats_per_bar!r}"
        )
    result: list[dict[str, Any]] = []
    previous = -1
    for i, item in enumerate(sc.sequence(beats, "beats")):
        where = f"beats[{i}]"
        if type(item) is int:
            beat: dict[str, Any] = {"start_sample": item}
        elif isinstance(item, Mapping):
            beat = dict(
                _object(
                    item,
                    where,
                    ("start_sample",),
                    ("bar_index", "beat_in_bar", "downbeat"),
                )
            )
        else:
            raise SongSidecarError(
                f"{where}: expected an integer sample or a beat object, got {item!r}"
            )
        start = sc.signed_integer(beat["start_sample"], f"{where}.start_sample")
        if not 0 <= start < sample_count:
            raise SongSidecarError(
                f"{where}: start_sample {start} is outside master samples [0, {sample_count})"
            )
        if start <= previous:
            raise SongSidecarError(
                f"{where}: beats must be strictly increasing; {start} follows {previous}"
            )
        previous = start
        if set(beat) == {"start_sample"}:
            beat.update(
                bar_index=i // beats_per_bar,
                beat_in_bar=i % beats_per_bar + 1,
                downbeat=i % beats_per_bar == 0,
            )
        result.append(beat)
    bars: list[dict[str, Any]] = []
    for i, beat in enumerate(result):
        where = f"beats[{i}]"
        if "downbeat" in beat and type(beat["downbeat"]) is not bool:
            raise SongSidecarError(f"{where}.downbeat: expected a boolean")
        for key, minimum in (("bar_index", 0), ("beat_in_bar", 1)):
            if key in beat and (type(beat[key]) is not int or beat[key] < minimum):
                raise SongSidecarError(
                    f"{where}.{key}: expected an integer >= {minimum}, got {beat[key]!r}"
                )
        if "beat_in_bar" in beat and "downbeat" in beat:
            if beat["downbeat"] != (beat["beat_in_bar"] == 1):
                raise SongSidecarError(
                    f"{where}: downbeat and beat_in_bar contradict each other"
                )
        downbeat = beat.get("downbeat", beat.get("beat_in_bar") == 1)
        if downbeat:
            if "bar_index" not in beat:
                raise SongSidecarError(f"{where}: downbeat requires bar_index")
            bars.append(
                {"bar_index": beat["bar_index"], "start_sample": beat["start_sample"]}
            )
    for previous_bar, bar in zip(bars, bars[1:]):
        if bar["bar_index"] <= previous_bar["bar_index"]:
            raise SongSidecarError(
                f"bars: bar_index must increase; {bar['bar_index']} follows "
                f"{previous_bar['bar_index']}"
            )
    return result, bars


def _range(
    item: Mapping[str, Any],
    total: int | None,
    where: str,
    error: type[SongSidecarError],
    *,
    end_optional: bool = False,
) -> None:
    start = item["start_sample"]
    if start < 0 or (total is not None and start >= total):
        bound = f"[0, {total})" if total is not None else ">= 0"
        raise error(
            f"{where}: start_sample {start} is outside master samples {bound}"
        )
    if end_optional and "end_sample" not in item:
        return
    end = item["end_sample"]
    if end <= start:
        raise error(
            f"{where}: end_sample {end} must be greater than start_sample {start}"
        )
    if total is not None and end > total:
        raise error(f"{where}: end_sample {end} is beyond master length {total}")

def _unique(
    items: Sequence[Mapping[str, Any]],
    key: str,
    where: str,
    error: type[SongSidecarError],
) -> None:
    seen: set[Any] = set()
    for item in items:
        if key not in item:
            continue
        value = item[key]
        if value in seen:
            raise error(f"{where}: duplicate {key} {value!r}")
        seen.add(value)


def validate_song_sidecar(
    sidecar: Any,
    *,
    sample_count: int | None = None,
    require_sample_count: bool = True,
    error: type[SongSidecarError] = SongSidecarError,
) -> dict[str, Any]:
    """Validate a sidecar against the frozen schema and its internal timing rules."""
    doc = validate_schema("song_sidecar", sidecar, "song_sidecar", error)
    master = doc["master_audio"]
    if not master["license_ref"].strip():
        raise error("master_audio.license_ref: expected a non-empty license reference")
    total = sample_count if sample_count is not None else master.get("sample_count")
    if total is None and require_sample_count:
        raise error(
            "master_audio.sample_count: missing; the actual master length is required"
        )
    sections = doc.get("sections", [])
    _unique(sections, "section_id", "sections", error)
    by_id = {section["section_id"]: section for section in sections}
    previous_end = 0
    for i, section in enumerate(sections):
        where = f"sections[{i}] ({section['section_id']})"
        _range(section, total, where, error)
        if section["start_sample"] < previous_end:
            raise error(f"{where}: sections must be ordered and non-overlapping")
        previous_end = section["end_sample"]

    for kind in ("beats", "bars"):
        previous = -1
        for i, item in enumerate(doc.get(kind, [])):
            start = item["start_sample"]
            if start < 0 or (total is not None and start >= total):
                bound = f"[0, {total})" if total is not None else ">= 0"
                raise error(
                    f"{kind}[{i}]: start_sample {start} is outside master samples {bound}"
                )
            if start <= previous:
                raise error(f"{kind}[{i}]: {kind} must be strictly increasing in time")
            previous = start
    _unique(doc.get("bars", []), "bar_index", "bars", error)

    # Repeat builder beat/bar consistency checks so loaded sidecars cannot carry
    # contradictory beat metadata.
    derived_bars: list[tuple[int, int]] = []
    for i, beat in enumerate(doc.get("beats", [])):
        where = f"beats[{i}]"
        if "beat_in_bar" in beat and "downbeat" in beat:
            if beat["downbeat"] != (beat["beat_in_bar"] == 1):
                raise error(
                    f"{where}: downbeat and beat_in_bar contradict each other"
                )
        is_downbeat = beat.get("downbeat", beat.get("beat_in_bar") == 1)
        if is_downbeat:
            if "bar_index" not in beat:
                raise error(f"{where}: downbeat requires bar_index")
            derived_bars.append((beat["bar_index"], beat["start_sample"]))
    for prev_bar, cur_bar in zip(derived_bars, derived_bars[1:]):
        if cur_bar[0] <= prev_bar[0]:
            raise error(
                f"beats: downbeat bar_index must increase; {cur_bar[0]} follows {prev_bar[0]}"
            )
    bars_list = doc.get("bars", [])
    for prev_b, cur_b in zip(bars_list, bars_list[1:]):
        if cur_b["bar_index"] <= prev_b["bar_index"]:
            raise error(
                f"bars: bar_index must increase; {cur_b['bar_index']} follows {prev_b['bar_index']}"
            )
    if derived_bars and bars_list:
        listed = [(b["bar_index"], b["start_sample"]) for b in bars_list]
        if listed != derived_bars:
            raise error("bars: bars list contradicts downbeats in beats")

    for kind, key in (
        ("lines", "line_id"),
        ("cues", "cue_id"),
        ("manual_corrections", "correction_id"),
    ):
        items = doc.get(kind, [])
        _unique(items, key, kind, error)
        for i, item in enumerate(items):
            where = f"{kind}[{i}] ({item[key]})"
            _range(item, total, where, error, end_optional=kind == "cues")
            if "section_id" in item:
                section = by_id.get(item["section_id"])
                if section is None:
                    raise error(f"{where}: unknown section_id {item['section_id']!r}")
                end = item.get("end_sample", item["start_sample"] + 1)
                if (
                    item["start_sample"] < section["start_sample"]
                    or end > section["end_sample"]
                ):
                    raise error(
                        f"{where}: range [{item['start_sample']}, {end}) is outside "
                        f"section {section['section_id']!r} "
                        f"[{section['start_sample']}, {section['end_sample']})"
                    )
                if kind == "lines" and section.get("speaker_ids"):
                    if item["speaker_id"] not in section["speaker_ids"]:
                        raise error(
                            f"{where}: speaker {item['speaker_id']!r} is not listed in "
                            f"section {section['section_id']!r} speaker_ids {section['speaker_ids']!r}"
                        )

    tracks = doc.get("lipsync_tracks", [])
    _unique(tracks, "speaker_id", "lipsync_tracks", error)
    _unique(tracks, "track_id", "lipsync_tracks", error)
    stems = doc.get("stems", [])
    _unique(stems, "stem_id", "stems", error)
    for stem in stems:
        where = f"stem {stem['stem_id']!r}"
        if "license_ref" in stem and not stem["license_ref"].strip():
            raise error(f"{where}.license_ref: expected a non-empty license reference")
        if total is not None and "sample_count" in stem:
            sc.check_stem_bounds(
                total,
                stem["sample_count"],
                stem.get("offset_samples", 0),
                where,
                error=sc.StemCheckError if error is SongSidecarError else error,
            )
    _unique(doc.get("story_clips", []), "clip_id", "story_clips", error)
    return doc

def validate_track(
    track: Any,
    master: WavInfo,
    where: str = "lipsync_track",
    *,
    error: type[SongSidecarError] = SongSidecarError,
) -> dict[str, Any]:
    """Validate a LipSyncTrack against the master clock and master hash."""
    doc = validate_schema("lipsync_track", track, where, error)
    if doc["audio_sha256"] != master.sha256:
        raise error(
            f"{where}: audio hash mismatch: track audio_sha256={doc['audio_sha256']}, "
            f"master sha256={master.sha256}"
        )
    if "audio_sample_count" in doc and doc["audio_sample_count"] != master.sample_count:
        raise error(
            f"{where}: audio_sample_count {doc['audio_sample_count']} does not match "
            f"master length {master.sample_count}"
        )
    previous = 0
    for i, event in enumerate(doc["events"]):
        label = f"{where}.events[{i}]"
        _range(event, master.sample_count, label, error)
        if event["start_sample"] < previous:
            raise error(
                f"{label}: events must be ordered and non-overlapping; "
                f"start_sample {event['start_sample']} is before previous end {previous}"
            )
        previous = event["end_sample"]
        if event["rhubarb_shape"] not in _SHAPES:
            raise error(f"{label}: unknown viseme {event['rhubarb_shape']!r}")
    return doc


def _section_for(
    sections: Sequence[Mapping[str, Any]], start: int, end: int
) -> str | None:
    for i, section in enumerate(sections):
        s_start = sc.signed_integer(
            section.get("start_sample"), f"sections[{i}].start_sample"
        )
        s_end = sc.signed_integer(
            section.get("end_sample"), f"sections[{i}].end_sample"
        )
        if s_start <= start and end <= s_end:
            return section["section_id"]
    return None


def _read_sections(sections: Any) -> tuple[list[dict[str, Any]], Mapping[str, Any]]:
    document: Any = sections
    if isinstance(sections, (str, os.PathLike)):
        path = sc.as_path(sections, "sections")
        document = sc.parse_json_bytes(sc.read_bytes(path, "sections"), "sections")
    if isinstance(document, (list, tuple)):
        metadata: Mapping[str, Any] = {}
        entries = document
    else:
        metadata = _object(
            document,
            "sections",
            ("sections",),
            (
                "schema_version",
                "song_id",
                "sample_rate_hz",
                "total_samples",
                "interval",
                "bpm",
                "beats_per_bar",
                "beat_samples",
            ),
        )
        entries = metadata["sections"]
    result = []
    for i, entry in enumerate(sc.sequence(entries, "sections")):
        data = _object(
            entry,
            f"sections[{i}]",
            ("section_id", "start_sample", "end_sample"),
            ("label", "tag", "speaker_ids"),
        )
        result.append(dict(data))
    return result, metadata


def _check_metadata(metadata: Mapping[str, Any], total: int) -> None:
    if "schema_version" in metadata and metadata["schema_version"] != "1.0":
        raise SongSidecarError(
            f"sections.schema_version: expected '1.0', got {metadata['schema_version']!r}"
        )
    if "sample_rate_hz" in metadata:
        rate = metadata["sample_rate_hz"]
        if type(rate) is not int or rate != SAMPLE_RATE_HZ:
            raise SongSidecarError(
                f"sections.sample_rate_hz: expected {SAMPLE_RATE_HZ}, got {rate!r}"
            )
    if "total_samples" in metadata:
        count = metadata["total_samples"]
        if type(count) is not int or count != total:
            raise SongSidecarError(
                f"sections.total_samples: {count!r} does not match master length {total}"
            )
    if "interval" in metadata and metadata["interval"] != "half_open":
        raise SongSidecarError(
            f"sections.interval: expected 'half_open', got {metadata['interval']!r}"
        )


def _build_lines(
    lines: Any,
    blocks: tuple[LyricBlock, ...] | None,
    sections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if isinstance(lines, LyricSegments):
        lines = lines.segments
    result: list[dict[str, Any]] = []
    for i, item in enumerate(sc.sequence(lines, "lines")):
        where = f"lines[{i}]"
        if isinstance(item, LyricSegment):
            item = {
                "line_id": item.segment_id,
                "speaker_id": item.speaker_id,
                "start_sample": item.start_sample,
                "end_sample": item.end_sample,
                "text": item.text,
                **(
                    {"section_id": item.section_id}
                    if item.section_id is not None
                    else {}
                ),
            }
        data = dict(
            _object(
                item,
                where,
                ("speaker_id", "start_sample", "end_sample"),
                ("line_id", "section_id", "text"),
            )
        )
        data.setdefault("line_id", f"line_{i + 1:03d}")
        start = sc.signed_integer(data["start_sample"], f"{where}.start_sample")
        end = sc.signed_integer(data["end_sample"], f"{where}.end_sample")
        if "section_id" not in data:
            found = _section_for(sections, start, end)
            if found is not None:
                data["section_id"] = found
        result.append(data)

    if blocks is not None:
        expected = [
            (section["section_id"], text)
            for section, block in zip(sections, blocks)
            for text in block.lines
        ]
        if len(result) != len(expected):
            raise SongSidecarError(
                f"lines: got {len(result)} timed lines, lyric sheet has {len(expected)} lines"
            )
        for i, (line, (section_id, text)) in enumerate(zip(result, expected)):
            where = f"lines[{i}]"
            if line.get("text", text) != text:
                raise SongSidecarError(
                    f"{where}: text {line.get('text')!r} does not match lyric sheet {text!r}"
                )
            if line.get("section_id") != section_id:
                raise SongSidecarError(
                    f"{where}: section_id {line.get('section_id')!r} does not match "
                    f"lyric sheet section {section_id!r}"
                )
            line["text"] = text
    return result


def build_song_sidecar(
    master_audio: str | Path,
    *,
    license_ref: str,
    sidecar_id: str | None = None,
    base_dir: str | Path | None = None,
    stems: Sequence[Mapping[str, Any]] = (),
    lyrics: str | Path | None = None,
    sections: str
    | Path
    | Mapping[str, Any]
    | Sequence[Mapping[str, Any]]
    | None = None,
    lipsync_tracks: Sequence[str | Path] = (),
    beat_sheet: str | Path | None = None,
    beats: Sequence[int | Mapping[str, Any]] | None = None,
    bpm: int | float | None = None,
    beats_per_bar: int | None = None,
    beat_start_sample: int = 0,
    lines: Sequence[Mapping[str, Any] | LyricSegment] | LyricSegments | None = None,
    cues: Sequence[Mapping[str, Any]] | None = None,
    lufs_target: int | float | None = None,
    true_peak_target_dbtp: int | float | None = None,
    require_full_length_stems: bool = False,
) -> dict[str, Any]:
    """Build and validate a version-1 song sidecar.

    Relative input paths are relative to the current working directory, as
    usual for Python file paths. Paths stored in the result are relative POSIX
    paths from base_dir, the directory where the sidecar will be saved.
    base_dir defaults to the master audio's directory.

    lyrics is either a pathlib.Path to a UTF-8 lyric sheet with bracketed
    section tags, or a string containing the lyric sheet itself. sections is
    the matching sections document (path, mapping or list).

    Beats come from exactly one of beats or bpm. If neither is given, the
    sections document's beat_samples, or else its bpm, is used when present.
    No beats are detected from audio.

    lines, when given, are timed lyric lines in lyric-sheet order. Untimed
    lyrics still map the sections but do not create invented line timings.
    """
    if not isinstance(license_ref, str) or not license_ref.strip():
        raise SongSidecarError("license_ref: expected a non-empty license reference")
    master_path = sc.absolute(sc.as_path(master_audio, "master_audio"))
    master = sc.inspect_wav(master_path, "master_audio")
    total = master.sample_count
    base = (
        master_path.parent
        if base_dir is None
        else sc.absolute(sc.as_path(base_dir, "base_dir"))
    )
    if type(require_full_length_stems) is not bool:
        raise SongSidecarError("require_full_length_stems: expected a boolean")

    doc: dict[str, Any] = {
        "schema_version": 1,
        "master_audio": {
            "path": sc.store_path(master_path, base, "master_audio"),
            "sha256": master.sha256,
            "sample_rate_hz": master.sample_rate_hz,
            "sample_count": total,
            "channels": master.channels,
            "license_ref": license_ref,
        },
    }

    metadata: Mapping[str, Any] = {}
    section_list: list[dict[str, Any]] = []
    blocks: tuple[LyricBlock, ...] | None = None
    if lyrics is not None and sections is None:
        raise SongSidecarError("lyrics: a lyric sheet requires a sections document")
    if sections is not None:
        entries, metadata = _read_sections(sections)
        _check_metadata(metadata, total)
        if lyrics is not None:
            if isinstance(lyrics, Path):
                text = sc.decode_text(sc.read_bytes(lyrics, "lyrics"), "lyrics")
            elif isinstance(lyrics, str):
                text = lyrics
            else:
                raise SongSidecarError("lyrics: expected a Path or lyric text")
            blocks = parse_lyric_sheet(text)
            if len(blocks) != len(entries):
                raise SongSidecarError(
                    f"lyrics: {len(blocks)} section tags, sections document has "
                    f"{len(entries)} sections"
                )
        for i, entry in enumerate(entries):
            section = {key: value for key, value in entry.items() if key != "tag"}
            if blocks is not None:
                tag = entry.get("tag")
                if tag != blocks[i].tag:
                    raise SongSidecarError(
                        f"sections[{i}]: lyric tag {blocks[i].tag!r} does not match "
                        f"section tag {tag!r}"
                    )
                if "label" not in section:
                    section["label"] = tag[1:-1].strip()
            section_list.append(section)
        doc["sections"] = section_list

    if sidecar_id is None:
        sidecar_id = metadata.get("song_id", master_path.stem)
    doc["sidecar_id"] = sidecar_id

    stem_inputs = sc.sequence(stems, "stems", sc.StemCheckError)
    checked_stems = sc.check_stems(
        master, stem_inputs, require_full_length=require_full_length_stems
    )
    if checked_stems:
        for stem in checked_stems:
            stem["path"] = sc.store_path(
                sc.as_path(stem["path"]), base, f"stem {stem['stem_id']!r}"
            )
        doc["stems"] = sorted(checked_stems, key=lambda item: item["stem_id"])

    if beats is not None and bpm is not None:
        raise SongSidecarError("beats: supply either beats or bpm, not both")
    selected_beats = beats
    selected_bpm = bpm
    if selected_beats is None and selected_bpm is None:
        if "beat_samples" in metadata:
            selected_beats = metadata["beat_samples"]
        elif "bpm" in metadata:
            selected_bpm = metadata["bpm"]
    if beat_start_sample != 0 and selected_bpm is None:
        raise SongSidecarError(
            "beat_start_sample: only valid with synthetic beats from bpm"
        )
    sc.signed_integer(beat_start_sample, "beat_start_sample")
    meter = (
        beats_per_bar if beats_per_bar is not None else metadata.get("beats_per_bar", 4)
    )
    if type(meter) is not int or meter < 1:
        raise SongSidecarError(
            f"beats_per_bar: expected a positive integer, got {meter!r}"
        )
    if selected_bpm is not None:
        selected_beats = synthetic_beats(
            selected_bpm, total, start_sample=beat_start_sample
        )
    if selected_beats is not None:
        doc["beats"], doc["bars"] = map_beats(
            selected_beats, total, beats_per_bar=meter
        )

    track_links: list[dict[str, Any]] = []
    for i, track_input in enumerate(sc.sequence(lipsync_tracks, "lipsync_tracks")):
        where = f"lipsync_tracks[{i}]"
        path = sc.absolute(sc.as_path(track_input, where))
        data = sc.read_bytes(path, where)
        track = validate_track(sc.parse_json_bytes(data, where), master, where)
        track_links.append(
            {
                "speaker_id": track["speaker_id"],
                "track_id": track["track_id"],
                "mode": track["mode"],
                "path": sc.store_path(path, base, where),
                "sha256": sc.sha256_bytes(data),
            }
        )
    if lines is not None:
        doc["lines"] = _build_lines(lines, blocks, section_list)
        for section in section_list:
            declared = section.get("speaker_ids")
            if declared is not None:
                declared = list(
                    sc.sequence(
                        declared, f"section {section['section_id']!r}.speaker_ids"
                    )
                )
            speakers = list(declared or [])
            for line in doc["lines"]:
                if line.get("section_id") != section["section_id"]:
                    continue
                speaker = line["speaker_id"]
                if declared is not None and speaker not in declared:
                    raise SongSidecarError(
                        f"line {line['line_id']!r}: speaker {speaker!r} is not "
                        f"listed in section {section['section_id']!r}"
                    )
                if speaker not in speakers:
                    speakers.append(speaker)
            if speakers:
                section["speaker_ids"] = speakers

    if lipsync_tracks:
        doc["lipsync_tracks"] = sorted(track_links, key=lambda item: item["speaker_id"])

    if cues is not None:
        cue_list = []
        for i, cue in enumerate(sc.sequence(cues, "cues")):
            if not isinstance(cue, Mapping):
                raise SongSidecarError(f"cues[{i}]: expected an object")
            item = dict(cue)
            if "section_id" not in item and type(item.get("start_sample")) is int:
                start = item["start_sample"]
                end = item.get("end_sample", start + 1)
                if type(end) is int:
                    found = _section_for(section_list, start, end)
                    if found is not None:
                        item["section_id"] = found
            cue_list.append(item)
        doc["cues"] = cue_list

    if beat_sheet is not None:
        path = sc.absolute(sc.as_path(beat_sheet, "beat_sheet"))
        data = sc.read_bytes(path, "beat_sheet")
        sheet = validate_schema(
            "beat_sheet", sc.parse_json_bytes(data, "beat_sheet"), "beat_sheet"
        )
        check_beat_sheet_sections(sheet, doc)
        doc["beat_sheet"] = {
            "path": sc.store_path(path, base, "beat_sheet"),
            "sha256": sc.sha256_bytes(data),
            "beat_sheet_id": sheet["beat_sheet_id"],
        }

    if lufs_target is not None:
        doc["lufs_target"] = lufs_target
    if true_peak_target_dbtp is not None:
        doc["true_peak_target_dbtp"] = true_peak_target_dbtp
    return canonical(validate_song_sidecar(doc, sample_count=total))


def check_beat_sheet_sections(
    sheet: Mapping[str, Any],
    sidecar: Mapping[str, Any],
    *,
    error: type[SongSidecarError] = SongSidecarError,
) -> None:
    if "sections" not in sidecar:
        return
    known = {section["section_id"] for section in sidecar["sections"]}
    for i, beat in enumerate(sheet["beats"]):
        if "section_id" in beat and beat["section_id"] not in known:
            raise error(
                f"beat_sheet.beats[{i}]: unknown section_id {beat['section_id']!r}"
            )


def load_song_sidecar(path: str | Path) -> dict[str, Any]:
    """Read and semantically validate a sidecar file even without sample_count."""
    source = sc.as_path(path, "song_sidecar")
    data = sc.parse_json_bytes(sc.read_bytes(source, "song_sidecar"), "song_sidecar")
    has_count = isinstance(data, Mapping) and isinstance(data.get("master_audio"), Mapping) and "sample_count" in data["master_audio"]
    doc = validate_song_sidecar(data, require_sample_count=has_count)
    return canonical(doc)


__all__ = [
    "LyricBlock",
    "SongSidecarError",
    "build_song_sidecar",
    "load_song_sidecar",
    "map_beats",
    "parse_lyric_sheet",
    "serialize_song_sidecar",
    "synthetic_beats",
    "validate_song_sidecar",
]
