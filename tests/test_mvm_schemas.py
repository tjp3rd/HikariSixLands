"""Music Video Maker Wave 0 schemas: LipSyncTrack, song sidecar, mouth_job, mouthset_manifest,
and the optional ShotContract lip_sync block and BeatSheet per-beat section_id hint.

Behavior tests only: documents are validated through the schema files (and, for
ShotContract and BeatSheet, through the ValidationGate). Examples use placeholder ids only.
"""

from __future__ import annotations

import copy
import functools
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from animepipe.contract.migration import LATEST_CONTRACT_VERSION
from animepipe.contract.validation_gate import SCHEMA_DIR, ValidationGate, load_schema

ROOT = Path(__file__).resolve().parents[1]
SYN = ROOT / "tests" / "fixtures" / "synthetic_3shot"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")

NEW_SCHEMAS = ("lipsync_track", "song_sidecar", "mouth_job", "mouthset_manifest")
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
RHUBARB = ("A", "B", "C", "D", "E", "F", "G", "H", "X")
MOUTH_SHAPES = ("closed", "half", "open", *RHUBARB)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(name), format_checker=FormatChecker())


def _errors(name: str, doc: Any) -> list[str]:
    return [e.message for e in _validator(name).iter_errors(doc)]


def _assert_valid(name: str, doc: Any) -> None:
    errs = _errors(name, doc)
    assert errs == [], errs


def _assert_invalid(name: str, doc: Any) -> None:
    assert _errors(name, doc), "expected schema rejection"


def _set(doc: dict, path: tuple, value: Any) -> dict:
    out = copy.deepcopy(doc)
    cur: Any = out
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value
    return out


def _drop(doc: dict, path: tuple) -> dict:
    out = copy.deepcopy(doc)
    cur: Any = out
    for key in path[:-1]:
        cur = cur[key]
    del cur[path[-1]]
    return out


# ------------------------------------------------------------------ examples

def _versioned(factory):
    @functools.wraps(factory)
    def wrapper() -> dict:
        return {"schema_version": 1, **factory()}
    return wrapper


@_versioned
def lipsync_minimal() -> dict:
    return {
        "track_id": "track_placeholder_singer_a",
        "speaker_id": "placeholder_singer_a",
        "mode": "sing",
        "sample_rate_hz": 48000,
        "audio_sha256": SHA_A,
        "aligner_id": "synthetic_aligner",
        "events": [
            {"start_sample": 0, "end_sample": 4800, "rhubarb_shape": "X"},
            {"start_sample": 4800, "end_sample": 9600, "rhubarb_shape": "D"},
        ],
    }


@_versioned
def lipsync_full() -> dict:
    doc = lipsync_minimal()
    doc.update({
        "mode": "dialogue",
        "audio_path": "audio/placeholder_master_48k.wav",
        "audio_sample_count": 480000,
        "aligner_version": "0.0.0-test",
        "language": "en",
    })
    doc["events"] = [
        {"start_sample": 0, "end_sample": 2400, "rhubarb_shape": "X", "rest": True, "confidence": 1.0},
        {"start_sample": 2400, "end_sample": 3600, "phoneme": "p", "rhubarb_shape": "A", "viseme_hint": "MBP"},
        {
            "start_sample": 3600, "end_sample": 24000, "phoneme": "a", "rhubarb_shape": "D",
            "viseme_hint": "AA", "held_vowel": True, "breath": False, "rest": False, "confidence": 0.87,
            "derived_start_frame": 2, "derived_end_frame": 12, "derived_fps": 24,
        },
        {"start_sample": 24000, "end_sample": 26400, "rhubarb_shape": "X", "breath": True},
    ]
    return doc


@_versioned
def sidecar_minimal() -> dict:
    return {
        "sidecar_id": "song_placeholder_001",
        "master_audio": {
            "path": "audio/placeholder_master_48k.wav", "sha256": SHA_A,
            "sample_rate_hz": 48000, "license_ref": "synthetic_test",
        },
    }


@_versioned
def sidecar_full() -> dict:
    return {
        "sidecar_id": "song_placeholder_001",
        "master_audio": {
            "path": "audio/placeholder_master_48k.wav", "sha256": SHA_A, "sample_rate_hz": 48000,
            "sample_count": 9600000, "channels": 2, "license_ref": "synthetic_test",
        },
        "lufs_target": -14,
        "true_peak_target_dbtp": -1.5,
        "sections": [
            {"section_id": "section_01", "label": "opening", "start_sample": 0, "end_sample": 960000,
             "speaker_ids": ["placeholder_singer_a"]},
            {"section_id": "section_02", "start_sample": 960000, "end_sample": 1920000,
             "speaker_ids": ["placeholder_singer_a", "placeholder_singer_b"]},
        ],
        "bars": [{"bar_index": 0, "start_sample": 0}, {"bar_index": 1, "start_sample": 96000}],
        "beats": [
            {"start_sample": 0, "bar_index": 0, "beat_in_bar": 1, "downbeat": True},
            {"start_sample": 24000, "bar_index": 0, "beat_in_bar": 2, "downbeat": False},
        ],
        "cues": [
            {"cue_id": "cue_01", "kind": "lighting", "start_sample": 0, "end_sample": 48000,
             "label": "lights up", "section_id": "section_01"},
            {"cue_id": "cue_02", "kind": "crowd", "start_sample": 960000},
        ],
        "lines": [
            {"line_id": "line_01", "speaker_id": "placeholder_singer_a", "start_sample": 4800,
             "end_sample": 96000, "section_id": "section_01", "text": "placeholder line"},
        ],
        "lipsync_tracks": [
            {"speaker_id": "placeholder_singer_a", "track_id": "track_placeholder_singer_a",
             "path": "lipsync/track_placeholder_singer_a.json", "sha256": SHA_B, "mode": "sing"},
            {"speaker_id": "placeholder_singer_b", "path": "lipsync/track_placeholder_singer_b.json", "sha256": SHA_C},
        ],
        "stems": [
            {"stem_id": "stem_vocal_a", "kind": "vocal", "speaker_id": "placeholder_singer_a",
             "path": "audio/stems/vocal_a.wav", "sha256": SHA_B, "sample_rate_hz": 48000,
             "sample_count": 9600000, "offset_samples": 0, "license_ref": "synthetic_test"},
            {"stem_id": "stem_music", "kind": "music", "path": "audio/stems/music.wav", "sha256": SHA_C,
             "offset_samples": -128},
        ],
        "beat_sheet": {"path": "beat_sheet.json", "sha256": SHA_A, "beat_sheet_id": "synthetic_3shot_v0"},
        "manual_corrections": [
            {"correction_id": "fix_01", "speaker_id": "placeholder_singer_a", "start_sample": 9600,
             "end_sample": 12000, "rhubarb_shape": "B", "note": "placeholder correction"},
        ],
        "story_clips": [
            {"clip_id": "clip_placeholder_01", "path": "story/clip_placeholder_01.mp4", "sha256": SHA_C,
             "source_record_ref": "record_placeholder_01"},
        ],
    }


@_versioned
def mouth_job_minimal() -> dict:
    return {
        "job_id": "mouth_job_001",
        "character_id": "placeholder_singer_a",
        "angle": "front",
        "shapes": ["closed", "half", "open"],
        "backend": "blender_headless",
        "resolution": {"width": 1920, "height": 1080},
        "output_dir": "mouths/placeholder_singer_a/front",
    }


@_versioned
def mouth_job_full() -> dict:
    doc = mouth_job_minimal()
    doc.update({
        "angle": "three_quarter",
        "camera_id": "cam_three_quarter",
        "shapes": ["closed", "half", "open", *RHUBARB],
        "backend": "auto",
        "allow_fallback": True,
        "mic_variant": False,
        "character_ref": {"path": "templates/placeholder_singer_a.blend", "sha256": SHA_A, "kind": "blend"},
        "license_record": {
            "cc4_edition": "placeholder_edition",
            "items": [{"item_id": "item_placeholder_01", "tier": "Standard"}],
            "license_ref": "record_placeholder_01",
        },
        "mapping_file": {"path": "configs/mouth_shape_mapping.json", "sha256": SHA_B},
        "camera": {"camera_id": "cam_three_quarter", "position": [0.0, -2.0, 1.6], "rotation_deg": [90.0, 0.0, 0.0],
                   "lens_mm": 85.0, "orthographic": False},
        "lighting": {"rig_id": "rig_locked_01", "settings_sha256": SHA_C},
        "pose": {"pose_id": "pose_locked_01", "settings_sha256": SHA_A},
        "look": {"tone_steps": 3, "outline_thickness_px": 2.0, "palette_sha256": SHA_B},
        "patch_size": {"width": 256, "height": 192},
    })
    return doc


@_versioned
def manifest_minimal() -> dict:
    return {
        "character_id": "placeholder_singer_a",
        "angle": "front",
        "source": "mouth_set_renderer",
        "backend": "blender_headless",
        "files": [
            {"name": "mouths/placeholder_singer_a/front/mouth_closed.png", "shape": "closed", "sha256": SHA_A,
             "size": {"width": 256, "height": 192}, "alpha": True},
        ],
    }


@_versioned
def manifest_full() -> dict:
    files = []
    for i, shape in enumerate(("closed", "half", "open")):
        files.append({
            "name": f"mouths/placeholder_singer_a/front/mouth_{shape}.png", "shape": shape,
            "sha256": f"{i + 1:x}" * 64, "size": {"width": 256, "height": 192, "bytes": 4096 + i}, "alpha": True,
        })
    for shape in RHUBARB:
        files.append({
            "name": f"mouths/placeholder_singer_a/front/mouth_rhubarb_{shape}.png", "shape": shape,
            "sha256": SHA_B, "size": {"width": 256, "height": 192}, "alpha": True, "mic_variant": False,
        })
    return {
        "manifest_id": "mouthset_placeholder_singer_a_front",
        "character_id": "placeholder_singer_a",
        "angle": "front",
        "camera_id": "cam_front",
        "mic_variant": False,
        "source": "mouth_set_renderer",
        "backend": "blender_headless",
        "backend_requested": "auto",
        "template_sha256": SHA_C,
        "character_sha256": SHA_A,
        "mapping_sha256": SHA_B,
        "license_ref": "record_placeholder_01",
        "anchors": {
            "mouth_center": {"x": 128, "y": 96},
            "mouth_box": {"x": 104, "y": 80, "w": 48, "h": 32},
            "coordinate_space": "patch_px",
            "base_still": {"name": "angles/placeholder_singer_a_front.png", "sha256": SHA_A},
        },
        "approval": {"status": "pending"},
        "files": files,
    }


def lip_sync_full() -> dict:
    return {
        "enabled": True,
        "mode": "sing",
        "driver": "track",
        "start_sample": 96000,
        "offset_samples": -240,
        "speakers": [
            {"speaker_id": "placeholder_singer_a", "track_ref": "lipsync/track_placeholder_singer_a.json",
             "track_sha256": SHA_B, "visible": True, "mouth_target": "mouth_a",
             "mouth_box": [0.5, 0.3, 0.18, 0.10], "offset_samples": 0, "mouth_occluded": False},
            {"speaker_id": "placeholder_singer_b", "track_ref": "lipsync/track_placeholder_singer_b.json",
             "visible": "partial", "mouth_box": {"x": 0.3, "y": 0.3, "w": 0.1, "h": 0.08}},
            {"speaker_id": "placeholder_singer_c", "visible": False},
        ],
        "detail_level": "extended",
        "mouth_set_manifest": "mouths/placeholder_singer_a/front/mouth_set.json",
        "mouth_set_manifest_sha256": SHA_C,
        "mouth_occluded": False,
        "renderer": "mouth_set_track",
        "fallback_renderer": "rest_mouth",
        "audio_ref": "audio/placeholder_master_48k.wav",
        "audio_license_ref": "synthetic_test",
        "text_ref": "lyrics/placeholder_lyrics.txt",
        "song_sidecar_ref": "song/song_placeholder_001.json",
        "song_sidecar_sha256": SHA_A,
    }


def _shot(name: str = "shot_01_dialogue.json") -> dict:
    return _load(SYN / name)


# ------------------------------------------------------------------ schema files

@pytest.mark.parametrize("name", NEW_SCHEMAS)
def test_new_schema_is_draft_2020_12_and_valid(name: str) -> None:
    schema = load_schema(name)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == f"https://animepipe.local/schemas/{name}.schema.json"
    Draft202012Validator.check_schema(schema)
    assert (SCHEMA_DIR / f"{name}.schema.json").is_file()


def _objects(node: Any, loc: str = "<root>", conditional: bool = False):
    """Yield object definitions. Conditional constraints narrow an object that its parent already closes."""
    if isinstance(node, dict):
        if node.get("type") == "object" or ("properties" in node and not conditional):
            yield loc, node
        for key, value in node.items():
            yield from _objects(value, f"{loc}/{key}", conditional or key in ("if", "then", "else"))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _objects(value, f"{loc}/{i}", conditional)


@pytest.mark.parametrize("name", NEW_SCHEMAS)
def test_new_schema_objects_forbid_undeclared_fields(name: str) -> None:
    objs = list(_objects(load_schema(name)))
    assert objs
    for loc, obj in objs:
        assert obj.get("additionalProperties") is False, f"{name}:{loc} allows undeclared fields"


def test_contract_version_not_bumped() -> None:
    assert LATEST_CONTRACT_VERSION == "v1.2"


# ------------------------------------------------------------------ valid examples

@pytest.mark.parametrize(("name", "factory"), [
    ("lipsync_track", lipsync_minimal),
    ("lipsync_track", lipsync_full),
    ("song_sidecar", sidecar_minimal),
    ("song_sidecar", sidecar_full),
    ("mouth_job", mouth_job_minimal),
    ("mouth_job", mouth_job_full),
    ("mouthset_manifest", manifest_minimal),
    ("mouthset_manifest", manifest_full),
])
def test_valid_examples_pass(name: str, factory) -> None:
    _assert_valid(name, factory())


@pytest.mark.parametrize("shape", RHUBARB)
def test_every_rhubarb_shape_accepted_in_track(shape: str) -> None:
    doc = _set(lipsync_minimal(), ("events", 0, "rhubarb_shape"), shape)
    _assert_valid("lipsync_track", doc)


@pytest.mark.parametrize("shape", MOUTH_SHAPES)
def test_every_mouth_shape_accepted_in_job_and_manifest(shape: str) -> None:
    _assert_valid("mouth_job", _set(mouth_job_minimal(), ("shapes",), [shape]))
    _assert_valid("mouthset_manifest", _set(manifest_minimal(), ("files", 0, "shape"), shape))


@pytest.mark.parametrize("backend", ["auto", "blender_headless", "cc4_rlpy"])
def test_mouth_job_backends(backend: str) -> None:
    _assert_valid("mouth_job", _set(mouth_job_minimal(), ("backend",), backend))


@pytest.mark.parametrize("backend", ["blender_headless", "cc4_rlpy"])
def test_manifest_backends(backend: str) -> None:
    _assert_valid("mouthset_manifest", _set(manifest_minimal(), ("backend",), backend))


def test_lipsync_track_accepts_empty_events_and_both_modes() -> None:
    _assert_valid("lipsync_track", _set(lipsync_minimal(), ("events",), []))
    for mode in ("sing", "dialogue"):
        _assert_valid("lipsync_track", _set(lipsync_minimal(), ("mode",), mode))


# ------------------------------------------------------------------ required fields

@pytest.mark.parametrize(("name", "factory", "key"), [
    *[("lipsync_track", lipsync_minimal, k) for k in
      ("track_id", "speaker_id", "mode", "sample_rate_hz", "audio_sha256", "aligner_id", "events")],
    *[("lipsync_track", lipsync_minimal, ("events", 0, k)) for k in ("start_sample", "end_sample", "rhubarb_shape")],
    ("song_sidecar", sidecar_minimal, "sidecar_id"),
    ("song_sidecar", sidecar_minimal, "master_audio"),
    ("song_sidecar", sidecar_minimal, ("master_audio", "path")),
    ("song_sidecar", sidecar_minimal, ("master_audio", "sha256")),
    ("song_sidecar", sidecar_full, ("sections", 0, "section_id")),
    ("song_sidecar", sidecar_full, ("sections", 0, "start_sample")),
    ("song_sidecar", sidecar_full, ("sections", 0, "end_sample")),
    ("song_sidecar", sidecar_full, ("bars", 0, "bar_index")),
    ("song_sidecar", sidecar_full, ("bars", 0, "start_sample")),
    ("song_sidecar", sidecar_full, ("beats", 0, "start_sample")),
    ("song_sidecar", sidecar_full, ("cues", 0, "cue_id")),
    ("song_sidecar", sidecar_full, ("cues", 0, "kind")),
    ("song_sidecar", sidecar_full, ("cues", 0, "start_sample")),
    ("song_sidecar", sidecar_full, ("lines", 0, "line_id")),
    ("song_sidecar", sidecar_full, ("lines", 0, "speaker_id")),
    ("song_sidecar", sidecar_full, ("lines", 0, "start_sample")),
    ("song_sidecar", sidecar_full, ("lines", 0, "end_sample")),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0, "speaker_id")),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0, "path")),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0, "sha256")),
    ("song_sidecar", sidecar_full, ("stems", 0, "stem_id")),
    ("song_sidecar", sidecar_full, ("stems", 0, "kind")),
    ("song_sidecar", sidecar_full, ("stems", 0, "path")),
    ("song_sidecar", sidecar_full, ("stems", 0, "sha256")),
    ("song_sidecar", sidecar_full, ("beat_sheet", "sha256")),
    *[("mouth_job", mouth_job_minimal, k) for k in
      ("job_id", "character_id", "angle", "shapes", "backend", "resolution", "output_dir")],
    ("mouth_job", mouth_job_minimal, ("resolution", "width")),
    ("mouth_job", mouth_job_minimal, ("resolution", "height")),
    ("mouth_job", mouth_job_full, ("character_ref", "sha256")),
    *[("mouthset_manifest", manifest_minimal, k) for k in ("character_id", "angle", "files")],
    ("mouthset_manifest", manifest_full, "backend"),
    ("song_sidecar", sidecar_minimal, ("master_audio", "sample_rate_hz")),
    ("song_sidecar", sidecar_minimal, ("master_audio", "license_ref")),
    ("mouthset_manifest", manifest_full, ("anchors", "coordinate_space")),
    *[("mouthset_manifest", manifest_minimal, ("files", 0, k)) for k in ("name", "shape", "sha256", "size", "alpha")],
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "width")),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "height")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center", "x")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "w")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "h")),
    ("mouthset_manifest", manifest_full, ("approval", "status")),
])
def test_required_field_missing_is_rejected(name: str, factory, key) -> None:
    path = key if isinstance(key, tuple) else (key,)
    _assert_invalid(name, _drop(factory(), path))


# ------------------------------------------------------------------ enums

@pytest.mark.parametrize(("name", "factory", "path", "bad"), [
    ("lipsync_track", lipsync_minimal, ("mode",), "singing"),
    ("lipsync_track", lipsync_minimal, ("mode",), "dialogue "),
    ("lipsync_track", lipsync_minimal, ("events", 0, "rhubarb_shape"), "I"),
    ("lipsync_track", lipsync_minimal, ("events", 0, "rhubarb_shape"), "a"),
    ("lipsync_track", lipsync_minimal, ("events", 0, "rhubarb_shape"), "closed"),
    ("song_sidecar", sidecar_full, ("cues", 0, "kind"), "pyro"),
    ("song_sidecar", sidecar_full, ("stems", 0, "kind"), "guitar"),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0, "mode"), "singing"),
    ("song_sidecar", sidecar_full, ("manual_corrections", 0, "rhubarb_shape"), "Z"),
    ("mouth_job", mouth_job_minimal, ("backend",), "midjourney_edit"),
    ("mouth_job", mouth_job_minimal, ("backend",), "blender"),
    ("mouth_job", mouth_job_minimal, ("angle",), "cam_front"),
    ("mouth_job", mouth_job_minimal, ("angle",), "back"),
    ("mouth_job", mouth_job_minimal, ("shapes", 0), "smile"),
    ("mouth_job", mouth_job_minimal, ("shapes", 0), "a"),
    ("mouth_job", mouth_job_full, ("character_ref", "kind"), "obj"),
    ("mouth_job", mouth_job_full, ("license_record", "items", 0, "tier"), "free"),
    ("mouthset_manifest", manifest_minimal, ("backend",), "auto"),
    ("mouthset_manifest", manifest_minimal, ("backend",), "midjourney_edit"),
    ("mouthset_manifest", manifest_minimal, ("angle",), "side"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "shape"), "wide"),
    ("mouthset_manifest", manifest_full, ("source",), "manual_drawing"),
    ("mouthset_manifest", manifest_full, ("backend_requested",), "other"),
    ("mouthset_manifest", manifest_full, ("anchors", "coordinate_space"), "screen"),
    ("mouthset_manifest", manifest_full, ("approval", "status"), "maybe"),
    ("mouthset_manifest", manifest_full, ("approval", "status"), True),
])
def test_enum_violation_is_rejected(name: str, factory, path: tuple, bad: Any) -> None:
    _assert_invalid(name, _set(factory(), path, bad))


# ------------------------------------------------------------------ types and formats

@pytest.mark.parametrize(("name", "factory", "path", "bad"), [
    # samples are integers; floats, numeric strings and booleans are rejected
    ("lipsync_track", lipsync_minimal, ("events", 0, "start_sample"), 0.5),
    ("lipsync_track", lipsync_minimal, ("events", 0, "start_sample"), "0"),
    ("lipsync_track", lipsync_minimal, ("events", 0, "end_sample"), 4800.25),
    ("lipsync_track", lipsync_minimal, ("events", 0, "end_sample"), True),
    ("lipsync_track", lipsync_minimal, ("events", 0, "start_sample"), -1),
    ("lipsync_track", lipsync_minimal, ("events", 0, "end_sample"), 0),
    ("lipsync_track", lipsync_minimal, ("events", 0, "derived_start_frame"), 1.5),
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), 1.5),
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), -0.1),
    ("lipsync_track", lipsync_minimal, ("events", 0, "held_vowel"), "yes"),
    ("lipsync_track", lipsync_minimal, ("events", 0, "breath"), 1),
    ("lipsync_track", lipsync_minimal, ("events", 0, "rest"), "false"),
    ("lipsync_track", lipsync_minimal, ("events", 0, "phoneme"), ""),
    ("lipsync_track", lipsync_minimal, ("events",), {}),
    ("lipsync_track", lipsync_minimal, ("sample_rate_hz",), 44100),
    ("lipsync_track", lipsync_minimal, ("sample_rate_hz",), 48000.0 - 0.5),
    ("lipsync_track", lipsync_minimal, ("sample_rate_hz",), "48000"),
    ("lipsync_track", lipsync_minimal, ("audio_sha256",), "A" * 64),
    ("lipsync_track", lipsync_minimal, ("audio_sha256",), "a" * 63),
    ("lipsync_track", lipsync_minimal, ("audio_sha256",), "g" * 64),
    ("lipsync_track", lipsync_minimal, ("aligner_id",), ""),
    ("lipsync_track", lipsync_minimal, ("speaker_id",), "placeholder singer a"),
    ("lipsync_track", lipsync_minimal, ("language",), "EN"),
    ("lipsync_track", lipsync_minimal, ("audio_sample_count",), 0),
    ("song_sidecar", sidecar_minimal, ("master_audio", "sha256"), "xyz"),
    ("song_sidecar", sidecar_minimal, ("master_audio", "sample_rate_hz"), 44100),
    ("song_sidecar", sidecar_minimal, ("master_audio", "channels"), 3),
    ("song_sidecar", sidecar_minimal, ("master_audio", "sample_count"), 0),
    ("song_sidecar", sidecar_minimal, ("master_audio",), "audio/master.wav"),
    ("song_sidecar", sidecar_full, ("lufs_target",), 14),
    ("song_sidecar", sidecar_full, ("lufs_target",), -80),
    ("song_sidecar", sidecar_full, ("lufs_target",), "-14"),
    ("song_sidecar", sidecar_full, ("true_peak_target_dbtp",), 0.5),
    ("song_sidecar", sidecar_full, ("sections", 0, "start_sample"), 1.5),
    ("song_sidecar", sidecar_full, ("sections", 0, "end_sample"), 0),
    ("song_sidecar", sidecar_full, ("sections", 0, "speaker_ids"), ["placeholder_singer_a", "placeholder_singer_a"]),
    ("song_sidecar", sidecar_full, ("bars", 0, "bar_index"), -1),
    ("song_sidecar", sidecar_full, ("beats", 0, "beat_in_bar"), 0),
    ("song_sidecar", sidecar_full, ("beats", 0, "downbeat"), "true"),
    ("song_sidecar", sidecar_full, ("stems", 0, "offset_samples"), 0.5),
    ("song_sidecar", sidecar_full, ("stems", 0, "sample_count"), 0),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0, "sha256"), "B" * 64),
    ("song_sidecar", sidecar_full, ("beat_sheet", "sha256"), "short"),
    ("mouth_job", mouth_job_minimal, ("shapes",), []),
    ("mouth_job", mouth_job_minimal, ("shapes",), ["open", "open"]),
    ("mouth_job", mouth_job_minimal, ("shapes",), "open"),
    ("mouth_job", mouth_job_minimal, ("resolution", "width"), 0),
    ("mouth_job", mouth_job_minimal, ("resolution", "height"), 1080.5),
    ("mouth_job", mouth_job_minimal, ("output_dir",), ""),
    ("mouth_job", mouth_job_minimal, ("character_id",), ""),
    ("mouth_job", mouth_job_full, ("camera", "position"), [0, 1]),
    ("mouth_job", mouth_job_full, ("camera", "lens_mm"), 0),
    ("mouth_job", mouth_job_full, ("look", "tone_steps"), 0),
    ("mouth_job", mouth_job_full, ("patch_size", "width"), -1),
    ("mouth_job", mouth_job_full, ("character_ref", "sha256"), "nope"),
    ("mouth_job", mouth_job_full, ("allow_fallback",), "yes"),
    ("mouthset_manifest", manifest_minimal, ("files",), []),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "alpha"), "true"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "alpha"), 1),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "sha256"), "A" * 64),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "width"), 0),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "height"), 12.5),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size"), [256, 192]),
    ("mouthset_manifest", manifest_full, ("files", 0, "size", "bytes"), 0),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), "/abs/mouth_closed.png"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), "../mouth_closed.png"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), "mouths/../../mouth_closed.png"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), "mouths\\mouth_closed.png"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), "C:/mouth_closed.png"),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "name"), ""),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "w"), 0),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "h"), -3),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center", "x"), "128"),
    ("mouthset_manifest", manifest_full, ("template_sha256",), "c" * 65),
    ("mouthset_manifest", manifest_full, ("license_ref",), ""),
])
def test_type_or_format_violation_is_rejected(name: str, factory, path: tuple, bad: Any) -> None:
    _assert_invalid(name, _set(factory(), path, bad))


def test_manifest_accepts_relative_names_with_dots_in_them() -> None:
    _assert_valid("mouthset_manifest", _set(manifest_minimal(), ("files", 0, "name"), "mouths/v1.2/mouth..closed.png"))


# ------------------------------------------------------------------ undeclared fields

@pytest.mark.parametrize(("name", "factory", "path"), [
    ("lipsync_track", lipsync_full, ()),
    ("lipsync_track", lipsync_full, ("events", 1)),
    ("song_sidecar", sidecar_full, ()),
    ("song_sidecar", sidecar_full, ("master_audio",)),
    ("song_sidecar", sidecar_full, ("sections", 0)),
    ("song_sidecar", sidecar_full, ("bars", 0)),
    ("song_sidecar", sidecar_full, ("beats", 0)),
    ("song_sidecar", sidecar_full, ("cues", 0)),
    ("song_sidecar", sidecar_full, ("lines", 0)),
    ("song_sidecar", sidecar_full, ("lipsync_tracks", 0)),
    ("song_sidecar", sidecar_full, ("stems", 0)),
    ("song_sidecar", sidecar_full, ("beat_sheet",)),
    ("song_sidecar", sidecar_full, ("manual_corrections", 0)),
    ("song_sidecar", sidecar_full, ("story_clips", 0)),
    ("mouth_job", mouth_job_full, ()),
    ("mouth_job", mouth_job_full, ("character_ref",)),
    ("mouth_job", mouth_job_full, ("license_record",)),
    ("mouth_job", mouth_job_full, ("license_record", "items", 0)),
    ("mouth_job", mouth_job_full, ("mapping_file",)),
    ("mouth_job", mouth_job_full, ("camera",)),
    ("mouth_job", mouth_job_full, ("lighting",)),
    ("mouth_job", mouth_job_full, ("pose",)),
    ("mouth_job", mouth_job_full, ("look",)),
    ("mouth_job", mouth_job_full, ("resolution",)),
    ("mouth_job", mouth_job_full, ("patch_size",)),
    ("mouthset_manifest", manifest_full, ()),
    ("mouthset_manifest", manifest_full, ("files", 0)),
    ("mouthset_manifest", manifest_full, ("files", 0, "size")),
    ("mouthset_manifest", manifest_full, ("anchors",)),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box")),
    ("mouthset_manifest", manifest_full, ("anchors", "base_still")),
    ("mouthset_manifest", manifest_full, ("approval",)),
])
def test_undeclared_field_is_rejected(name: str, factory, path: tuple) -> None:
    doc = factory()
    cur: Any = doc
    for key in path:
        cur = cur[key]
    cur["undeclared_extra_field"] = 1
    _assert_invalid(name, doc)


def test_frames_are_not_accepted_as_event_time_authority() -> None:
    for key in ("start_frame", "end_frame", "start_s", "end_s", "start_time"):
        doc = lipsync_minimal()
        doc["events"][0][key] = 0
        _assert_invalid("lipsync_track", doc)


# ------------------------------------------------------------------ existing fixtures unchanged

@pytest.mark.parametrize("name", SHOT_FILES)
def test_existing_shot_fixtures_validate_unchanged(name: str) -> None:
    shot = _shot(name)
    assert "lip_sync" not in shot
    before = copy.deepcopy(shot)
    result = ValidationGate().validate_shot_contract(shot)
    assert result.passed, result.errors
    assert shot == before
    _assert_valid("shot_contract", shot)


def test_existing_beat_sheet_fixture_validates_unchanged() -> None:
    beats = _load(SYN / "beat_sheet.json")
    shots = [_shot(n) for n in SHOT_FILES]
    result = ValidationGate().validate_beat_sheet(beats, shots)
    assert result.passed, result.errors


def test_shot_without_lip_sync_result_is_identical_with_or_without_schema_addition() -> None:
    """Removing the declared lip_sync property (the pre-change schema) gives the same verdict."""
    old_schema = load_schema("shot_contract")
    assert "lip_sync" in old_schema["properties"]
    del old_schema["properties"]["lip_sync"]
    old = Draft202012Validator(old_schema)
    new = _validator("shot_contract")
    for name in SHOT_FILES:
        shot = _shot(name)
        assert list(old.iter_errors(shot)) == list(new.iter_errors(shot)) == []
    undeclared = _shot()
    undeclared["lip_sync_typo"] = {}
    assert not old.is_valid(undeclared) and not new.is_valid(undeclared)


# ------------------------------------------------------------------ ShotContract lip_sync

def test_shot_lip_sync_minimal_and_full_pass_gate() -> None:
    for block in ({}, {"track_ref": "lipsync/track_placeholder_singer_a.json"}, lip_sync_full()):
        shot = _shot()
        shot["lip_sync"] = block
        result = ValidationGate().validate_shot_contract(shot)
        assert result.passed, result.errors


def test_shot_lip_sync_is_optional_in_schema() -> None:
    assert "lip_sync" not in load_schema("shot_contract")["required"]
    assert load_schema("shot_contract")["properties"]["lip_sync"].get("required", []) == []


@pytest.mark.parametrize("visible", [True, False, "partial"])
def test_shot_speaker_visible_accepts_true_false_partial(visible: Any) -> None:
    shot = _shot()
    shot["lip_sync"] = {"speakers": [{"speaker_id": "placeholder_singer_a", "visible": visible}]}
    assert ValidationGate().validate_shot_contract(shot).passed


@pytest.mark.parametrize("visible", ["true", "false", "yes", "hidden", 1, 0, None, "Partial"])
def test_shot_speaker_visible_rejects_other_values(visible: Any) -> None:
    shot = _shot()
    shot["lip_sync"] = {"speakers": [{"speaker_id": "placeholder_singer_a", "visible": visible}]}
    result = ValidationGate().validate_shot_contract(shot)
    assert not result.passed
    assert any("lip_sync" in e for e in result.errors), result.errors


@pytest.mark.parametrize(("path", "bad"), [
    (("driver",), "wav_envelope"),
    (("driver",), "seeded_prng"),
    (("driver",), "rhubarb"),
    (("mode",), "singing"),
    (("detail_level",), "3"),
    (("renderer",), "ladder"),
    (("fallback_renderer",), "kling_lip_sync"),
    (("enabled",), "true"),
    (("start_sample",), -1),
    (("start_sample",), 1.5),
    (("start_sample",), "0"),
    (("offset_samples",), 0.5),
    (("offset_samples",), "10"),
    (("track_ref",), ""),
    (("track_sha256",), "B" * 64),
    (("song_sidecar_sha256",), "short"),
    (("mouth_occluded",), "no"),
    (("speakers",), {"speaker_id": "placeholder_singer_a"}),
    (("speakers", 0, "speaker_id"), "bad id"),
    (("speakers", 0, "offset_samples"), 2.5),
    (("speakers", 0, "mouth_box"), [0.5, 0.3]),
    (("speakers", 1, "mouth_box"), {"x": 0.1, "depth": 0.2}),
])
def test_shot_lip_sync_bad_values_rejected(path: tuple, bad: Any) -> None:
    shot = _shot()
    shot["lip_sync"] = _set(lip_sync_full(), path, bad)
    result = ValidationGate().validate_shot_contract(shot)
    assert not result.passed
    assert any(e.startswith("schema:shot_contract: lip_sync") for e in result.errors), result.errors


def test_shot_lip_sync_negative_and_positive_offsets_allowed() -> None:
    for offset in (-4800, 0, 4800):
        shot = _shot()
        shot["lip_sync"] = {
            "driver": "track", "track_ref": "lipsync/track_placeholder_singer_a.json", "offset_samples": offset,
        }
        assert ValidationGate().validate_shot_contract(shot).passed


@pytest.mark.parametrize("driver", ["envelope", "track"])
def test_shot_lip_sync_driver_choices(driver: str) -> None:
    shot = _shot()
    shot["lip_sync"] = {"driver": driver}
    if driver == "track":
        shot["lip_sync"]["track_ref"] = "lipsync/track_placeholder_singer_a.json"
    assert ValidationGate().validate_shot_contract(shot).passed


@pytest.mark.parametrize("path", [(), ("speakers", 0)])
def test_shot_lip_sync_undeclared_field_rejected(path: tuple) -> None:
    block = lip_sync_full()
    cur: Any = block
    for key in path:
        cur = cur[key]
    cur["undeclared_extra_field"] = 1
    shot = _shot()
    shot["lip_sync"] = block
    result = ValidationGate().validate_shot_contract(shot)
    assert not result.passed
    assert any("Additional properties are not allowed" in e for e in result.errors), result.errors


def test_shot_speaker_requires_speaker_id() -> None:
    shot = _shot()
    shot["lip_sync"] = {"speakers": [{"visible": True}]}
    assert not ValidationGate().validate_shot_contract(shot).passed


@pytest.mark.parametrize("block", ["track", [], 3, None])
def test_shot_lip_sync_must_be_object(block: Any) -> None:
    shot = _shot()
    shot["lip_sync"] = block
    assert not ValidationGate().validate_shot_contract(shot).passed


# ------------------------------------------------------------------ BeatSheet section_id hint

def _beats_with_sections() -> dict:
    beats = _load(SYN / "beat_sheet.json")
    for i, beat in enumerate(beats["beats"]):
        beat["section_id"] = f"section_{i + 1:02d}"
    return beats


def test_beat_sheet_section_id_hint_passes_gate() -> None:
    shots = [_shot(n) for n in SHOT_FILES]
    result = ValidationGate().validate_beat_sheet(_beats_with_sections(), shots)
    assert result.passed, result.errors


def test_beat_sheet_section_id_is_optional() -> None:
    beats_schema = load_schema("beat_sheet")
    item = beats_schema["properties"]["beats"]["items"]
    assert "section_id" in item["properties"]
    assert "section_id" not in item["required"]
    assert "section_id" not in beats_schema["required"]


@pytest.mark.parametrize("bad", ["", "section 01", 1, None, True, "-section"])
def test_beat_sheet_section_id_bad_values_rejected(bad: Any) -> None:
    beats = _beats_with_sections()
    beats["beats"][0]["section_id"] = bad
    shots = [_shot(n) for n in SHOT_FILES]
    assert not ValidationGate().validate_beat_sheet(beats, shots).passed


def test_beat_sheet_still_rejects_other_undeclared_beat_and_root_fields() -> None:
    shots = [_shot(n) for n in SHOT_FILES]
    beats = _load(SYN / "beat_sheet.json")
    beats["beats"][0]["singer"] = "placeholder_singer_a"
    assert not ValidationGate().validate_beat_sheet(beats, shots).passed
    beats = _load(SYN / "beat_sheet.json")
    beats["sections"] = []
    assert not ValidationGate().validate_beat_sheet(beats, shots).passed
    beats = _load(SYN / "beat_sheet.json")
    beats["section_id"] = "section_01"
    assert not ValidationGate().validate_beat_sheet(beats, shots).passed


# ------------------------------------------------------------------ review fixes

TRACK = "lipsync/track_placeholder_singer_a.json"
DOCUMENT_FACTORIES = [
    ("lipsync_track", lipsync_full),
    ("song_sidecar", sidecar_full),
    ("mouth_job", mouth_job_full),
    ("mouthset_manifest", manifest_full),
]


def _gate(block: dict, budget: dict | None = None, name: str = "shot_01_dialogue.json"):
    shot = _shot(name)
    shot["lip_sync"] = block
    if budget is not None:
        shot["budget"] = budget
    return shot, ValidationGate().validate_shot_contract(shot)


@pytest.mark.parametrize("renderer", ["mouth_set_track", "none"])
def test_free_renderers_pass_default_budget(renderer: str) -> None:
    _, result = _gate({"renderer": renderer}, budget={})
    assert result.passed, result.errors


@pytest.mark.parametrize("fallback", ["mouth_set_track", "rest_mouth", "none"])
def test_fallback_renderers(fallback: str) -> None:
    _, result = _gate({"renderer": "mouth_set_track", "fallback_renderer": fallback})
    assert result.passed, result.errors


@pytest.mark.parametrize("third_party", ["musetalk", "latentsync", "wav2lip", "puppet_track"])
def test_unlisted_renderers_rejected(third_party: str) -> None:
    for key in ("renderer", "fallback_renderer"):
        shot, result = _gate({key: third_party})
        assert not _validator("shot_contract").is_valid(shot)
        assert not result.passed


@pytest.mark.parametrize(("location", "old", "value"), [
    ("lip_sync", "render_route", "mouth_set_track"),
    ("lip_sync", "fallback_route", "rest_mouth"),
    ("manifest", "source_route", "mouth_set_renderer"),
])
def test_old_overloaded_route_fields_rejected(location: str, old: str, value: Any) -> None:
    if location == "manifest":
        _assert_invalid("mouthset_manifest", _set(manifest_minimal(), (old,), value))
    else:
        shot, result = _gate({old: value})
        assert not _validator("shot_contract").is_valid(shot)
        assert not result.passed


@pytest.mark.parametrize("budget", [
    {},
    {"allow_paid": False, "max_cost_usd": 1.0, "estimated_cost_usd": 0.1},
    {"allow_paid": True, "max_cost_usd": 0.1, "estimated_cost_usd": 0.2},
])
def test_kling_lip_sync_rejected_by_existing_budget_gate(budget: dict) -> None:
    shot, result = _gate({"renderer": "kling_lip_sync"}, budget=budget)
    _assert_valid("shot_contract", shot)
    assert not result.passed
    assert any(e.startswith("budget_gate:") for e in result.errors), result.errors


@pytest.mark.parametrize("budget", [
    {"allow_paid": True, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0},
    {"allow_paid": True, "max_cost_usd": float("nan"), "estimated_cost_usd": 0.1},
    {"allow_paid": True, "max_cost_usd": 1.0, "estimated_cost_usd": float("nan")},
    {"allow_paid": True, "max_cost_usd": float("inf"), "estimated_cost_usd": 0.1},
])
def test_kling_lip_sync_needs_finite_positive_spend_ceiling(budget: dict) -> None:
    _, result = _gate({"renderer": "kling_lip_sync"}, budget=budget)
    assert not result.passed
    assert any("kling_lip_sync" in e and e.startswith("budget_gate:") for e in result.errors), result.errors


@pytest.mark.parametrize("name", SHOT_FILES)
def test_kling_lip_sync_passes_when_existing_budget_gate_passes(name: str) -> None:
    budget = {"allow_paid": True, "max_cost_usd": 0.2, "estimated_cost_usd": 0.2}
    _, result = _gate({"renderer": "kling_lip_sync"}, budget=budget, name=name)
    assert result.passed, result.errors


def test_beat_sheet_propagates_kling_lip_sync_budget_rejection() -> None:
    shots = [_shot(n) for n in SHOT_FILES]
    shots[0]["lip_sync"] = {"renderer": "kling_lip_sync"}
    shots[0]["budget"] = {}
    result = ValidationGate().validate_beat_sheet(_load(SYN / "beat_sheet.json"), shots)
    assert not result.passed
    assert any("budget_gate:" in e for e in result.errors), result.errors


@pytest.mark.parametrize(("name", "factory"), DOCUMENT_FACTORIES)
def test_schema_version_is_required(name: str, factory) -> None:
    from animepipe.lipsync import _json_io

    doc = factory()
    _assert_valid(name, doc)
    _assert_invalid(name, _drop(doc, ("schema_version",)))
    required = [k for k in load_schema(name)["required"] if k != "schema_version"]
    optional = [k for k in load_schema(name)["properties"] if k not in required and k != "schema_version"]
    assert _json_io.document(doc, name, required, optional) == doc


@pytest.mark.parametrize(("name", "factory"), DOCUMENT_FACTORIES)
@pytest.mark.parametrize("bad", [0, 2, "1", True, None])
def test_schema_version_rejects_other_values(name: str, factory, bad: Any) -> None:
    _assert_invalid(name, _set(factory(), ("schema_version",), bad))


@pytest.mark.parametrize("bad", [1, 44100, 48001, 96000])
def test_stem_sample_rate_is_pinned_to_master_clock(bad: int) -> None:
    _assert_valid("song_sidecar", _set(sidecar_full(), ("stems", 0, "sample_rate_hz"), 48000))
    _assert_invalid("song_sidecar", _set(sidecar_full(), ("stems", 0, "sample_rate_hz"), bad))


@pytest.mark.parametrize("license_ref", [None, ""])
@pytest.mark.parametrize("enabled", [True, None])
def test_enabled_lip_sync_audio_requires_license(license_ref: str | None, enabled: bool | None) -> None:
    block: dict[str, Any] = {"audio_ref": "audio/placeholder_master_48k.wav"}
    if enabled is not None:
        block["enabled"] = enabled
    if license_ref is not None:
        block["audio_license_ref"] = license_ref
    shot, result = _gate(block)
    assert not result.passed
    if license_ref is None:
        _assert_valid("shot_contract", shot)
        assert any("lip_sync.audio_license_ref" in e for e in result.errors), result.errors


def test_lip_sync_audio_license_whitespace_rejected_semantically() -> None:
    shot, result = _gate({"enabled": True, "audio_ref": "audio/a.wav", "audio_license_ref": "   "})
    _assert_valid("shot_contract", shot)
    assert not result.passed
    assert any("lip_sync.audio_license_ref" in e for e in result.errors), result.errors


@pytest.mark.parametrize("block", [
    {"enabled": True, "audio_ref": "audio/a.wav", "audio_license_ref": "synthetic_test"},
    {"enabled": False, "audio_ref": "audio/a.wav"},
    {"enabled": True},
    {},
])
def test_lip_sync_license_not_required_or_satisfied(block: dict) -> None:
    _, result = _gate(block)
    assert result.passed, result.errors


def test_manifest_backend_depends_on_source() -> None:
    rendered = _set(manifest_minimal(), ("source",), "mouth_set_renderer")
    _assert_valid("mouthset_manifest", rendered)
    _assert_invalid("mouthset_manifest", _drop(rendered, ("backend",)))

    edited = _set(manifest_minimal(), ("source",), "midjourney_edit")
    _assert_invalid("mouthset_manifest", edited)
    _assert_valid("mouthset_manifest", _drop(edited, ("backend",)))
    manual = _drop(edited, ("backend",))
    _assert_invalid("mouthset_manifest", _set(manual, ("backend_requested",), "auto"))


def test_manifest_requires_source() -> None:
    _assert_invalid("mouthset_manifest", _drop(manifest_minimal(), ("source",)))


def _normalized_manifest() -> dict:
    return _set(manifest_full(), ("anchors",), {
        "coordinate_space": "base_still_normalized",
        "mouth_center": {"x": 0.5, "y": 0.5},
        "mouth_box": {"x": 0.4, "y": 0.4, "w": 0.2, "h": 0.2},
    })


@pytest.mark.parametrize(("part", "key"), [
    ("mouth_center", "x"), ("mouth_center", "y"),
    ("mouth_box", "x"), ("mouth_box", "y"), ("mouth_box", "w"), ("mouth_box", "h"),
])
def test_normalized_anchors_are_bounded(part: str, key: str) -> None:
    doc = _normalized_manifest()
    low = 0.001 if key in ("w", "h") else 0
    for good in (low, 1):
        _assert_valid("mouthset_manifest", _set(doc, ("anchors", part, key), good))
    for bad in (-0.001, 1.001):
        _assert_invalid("mouthset_manifest", _set(doc, ("anchors", part, key), bad))
    if key in ("w", "h"):
        _assert_invalid("mouthset_manifest", _set(doc, ("anchors", part, key), 0))


@pytest.mark.parametrize("space", ["patch_px", "base_still_px"])
def test_pixel_anchors_are_not_limited_to_normalized_range(space: str) -> None:
    _assert_valid("mouthset_manifest", _set(manifest_full(), ("anchors", "coordinate_space"), space))


@pytest.mark.parametrize(("old", "new"), [("width", "w"), ("height", "h")])
def test_manifest_mouth_box_uses_puppet_dimension_names(old: str, new: str) -> None:
    doc = manifest_full()
    box = doc["anchors"]["mouth_box"]
    box[old] = box.pop(new)
    _assert_invalid("mouthset_manifest", doc)
    shot, result = _gate({"speakers": [{
        "speaker_id": "placeholder_singer_a",
        "mouth_box": manifest_full()["anchors"]["mouth_box"],
    }]})
    assert result.passed, result.errors


@pytest.mark.parametrize("block", [
    {"driver": "track", "track_ref": TRACK},
    {"driver": "track", "track_ref": TRACK, "speakers": [{"speaker_id": "placeholder_singer_a"}]},
    {"driver": "track", "speakers": [{"speaker_id": "placeholder_singer_a", "track_ref": TRACK}]},
    {"driver": "track", "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK, "visible": True},
        {"speaker_id": "placeholder_singer_b", "track_ref": TRACK, "visible": "partial"},
        {"speaker_id": "placeholder_singer_c", "visible": False},
    ]},
    {"driver": "envelope", "speakers": [{"speaker_id": "placeholder_singer_a"}]},
    {"enabled": False},
    {"enabled": False, "renderer": "none"},
    {"enabled": False, "fallback_renderer": "none"},
    {"enabled": False, "renderer": "none", "fallback_renderer": "none"},
])
def test_lip_sync_consistent_combinations_accepted(block: dict) -> None:
    shot, result = _gate(block)
    _assert_valid("shot_contract", shot)
    assert result.passed, result.errors


@pytest.mark.parametrize("block", [
    {"driver": "track"},
    {"driver": "track", "speakers": []},
    {"driver": "track", "speakers": [{"speaker_id": "placeholder_singer_a", "visible": False}]},
    {"driver": "track", "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK},
        {"speaker_id": "placeholder_singer_b", "visible": True},
    ]},
    {"driver": "track", "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK},
        {"speaker_id": "placeholder_singer_b", "visible": "partial"},
    ]},
    {"driver": "track", "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK},
        {"speaker_id": "placeholder_singer_b"},
    ]},
    {"driver": "track", "track_ref": TRACK, "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK},
    ]},
    {"track_ref": TRACK, "speakers": [
        {"speaker_id": "placeholder_singer_a", "track_ref": TRACK, "visible": False},
    ]},
    {"enabled": False, "renderer": "mouth_set_track"},
    {"enabled": False, "renderer": "kling_lip_sync"},
    {"enabled": False, "fallback_renderer": "rest_mouth"},
    {"enabled": False, "fallback_renderer": "mouth_set_track"},
    {"enabled": False, "renderer": "none", "fallback_renderer": "rest_mouth"},
], ids=lambda b: json.dumps(b, sort_keys=True))
def test_lip_sync_contradictions_rejected(block: dict) -> None:
    shot, result = _gate(block)
    _assert_invalid("shot_contract", shot)
    assert not result.passed
    assert any(e.startswith("schema:shot_contract: lip_sync") for e in result.errors), result.errors


PATTERN_FIELDS = [
    ("lipsync_track", lipsync_full, ("track_id",)),
    ("lipsync_track", lipsync_full, ("speaker_id",)),
    ("lipsync_track", lipsync_full, ("audio_sha256",)),
    ("lipsync_track", lipsync_full, ("language",)),
    ("song_sidecar", sidecar_full, ("sidecar_id",)),
    ("song_sidecar", sidecar_full, ("master_audio", "sha256")),
    ("song_sidecar", sidecar_full, ("sections", 0, "speaker_ids", 0)),
    ("mouth_job", mouth_job_full, ("job_id",)),
    ("mouth_job", mouth_job_full, ("character_id",)),
    ("mouth_job", mouth_job_full, ("camera_id",)),
    ("mouth_job", mouth_job_full, ("character_ref", "sha256")),
    ("mouthset_manifest", manifest_full, ("manifest_id",)),
    ("mouthset_manifest", manifest_full, ("character_id",)),
    ("mouthset_manifest", manifest_full, ("template_sha256",)),
    ("mouthset_manifest", manifest_full, ("files", 0, "name")),
    ("mouthset_manifest", manifest_full, ("files", 0, "sha256")),
    ("mouthset_manifest", manifest_full, ("anchors", "base_still", "name")),
]


def _get(doc: Any, path: tuple) -> Any:
    for key in path:
        doc = doc[key]
    return doc


@pytest.mark.parametrize("suffix", ["\n", "\r\n"])
@pytest.mark.parametrize(("name", "factory", "path"), PATTERN_FIELDS)
def test_new_document_patterns_reject_trailing_newline(name: str, factory, path: tuple, suffix: str) -> None:
    doc = factory()
    value = _get(doc, path)
    _assert_valid(name, doc)
    _assert_invalid(name, _set(doc, path, value + suffix))


@pytest.mark.parametrize("path", [
    ("mouth_set_manifest_sha256",),
    ("song_sidecar_sha256",),
    ("speakers", 0, "speaker_id"),
    ("speakers", 0, "track_sha256"),
    ("speakers", 0, "mouth_target"),
])
def test_shot_lip_sync_patterns_reject_trailing_newline(path: tuple) -> None:
    block = lip_sync_full()
    _assert_valid("shot_contract", {**_shot(), "lip_sync": block})
    bad = _set(block, path, _get(block, path) + "\n")
    _, result = _gate(bad)
    assert not result.passed
    assert any(e.startswith("schema:shot_contract: lip_sync") for e in result.errors), result.errors


def test_shot_single_track_hash_rejects_trailing_newline() -> None:
    _, good = _gate({"track_ref": TRACK, "track_sha256": SHA_A})
    assert good.passed, good.errors
    _, bad = _gate({"track_ref": TRACK, "track_sha256": SHA_A + "\n"})
    assert not bad.passed


def test_beat_sheet_section_id_rejects_trailing_newline() -> None:
    beats = _beats_with_sections()
    beats["beats"][0]["section_id"] += "\n"
    _assert_invalid("beat_sheet", beats)
    result = ValidationGate().validate_beat_sheet(beats, [_shot(n) for n in SHOT_FILES])
    assert not result.passed


@pytest.mark.parametrize(("name", "factory", "path", "value"), [
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), 0),
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), 1),
    ("lipsync_track", lipsync_minimal, ("events", 0, "start_sample"), 0),
    ("lipsync_track", lipsync_minimal, ("events", 0, "end_sample"), 1),
    ("song_sidecar", sidecar_full, ("lufs_target",), -70),
    ("song_sidecar", sidecar_full, ("lufs_target",), 0),
    ("song_sidecar", sidecar_full, ("sections", 0, "start_sample"), 0),
    ("song_sidecar", sidecar_full, ("sections", 0, "end_sample"), 1),
    ("song_sidecar", sidecar_full, ("lines", 0, "start_sample"), 0),
    ("song_sidecar", sidecar_full, ("lines", 0, "end_sample"), 1),
])
def test_inclusive_boundaries_accepted(name: str, factory, path: tuple, value: Any) -> None:
    _assert_valid(name, _set(factory(), path, value))


@pytest.mark.parametrize(("name", "factory", "path", "value"), [
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), -0.0001),
    ("lipsync_track", lipsync_minimal, ("events", 0, "confidence"), 1.0001),
    ("song_sidecar", sidecar_full, ("lufs_target",), -70.0001),
    ("song_sidecar", sidecar_full, ("lufs_target",), 0.0001),
])
def test_values_just_outside_boundaries_rejected(name: str, factory, path: tuple, value: Any) -> None:
    _assert_invalid(name, _set(factory(), path, value))


def test_shot_lip_sync_start_sample_zero_accepted() -> None:
    _, result = _gate({"start_sample": 0})
    assert result.passed, result.errors


DOCUMENT_PATHS = [
    ("lipsync_track", ("properties", "audio_path")),
    *[("song_sidecar", ("$defs", d, "properties", "path"))
      for d in ("master_audio", "track_link", "stem", "beat_sheet_link", "story_clip")],
    ("mouth_job", ("properties", "output_dir")),
    ("mouth_job", ("$defs", "file_ref", "properties", "path")),
    ("mouth_job", ("$defs", "character_ref", "properties", "path")),
    ("mouthset_manifest", ("$defs", "rel_path")),
    *[("shot_contract", ("properties", "lip_sync", "properties", k))
      for k in ("track_ref", "mouth_set_manifest", "audio_ref", "text_ref", "song_sidecar_ref")],
    ("shot_contract", ("properties", "lip_sync", "properties", "speakers", "items", "properties", "track_ref")),
]


@pytest.mark.parametrize(("name", "path"), DOCUMENT_PATHS)
def test_relative_path_fields_document_their_base(name: str, path: tuple) -> None:
    description = _get(load_schema(name), path)["description"]
    assert "relative paths resolve against the directory containing this document" in description.lower()
