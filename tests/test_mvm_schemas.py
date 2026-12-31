"""Music Video Maker Wave 0 schemas: LipSyncTrack, song sidecar, mouth_job, mouthset_manifest,
and the optional ShotContract lip_sync block and BeatSheet per-beat section_id hint.

Behavior tests only: documents are validated through the schema files (and, for
ShotContract and BeatSheet, through the ValidationGate). Examples use placeholder ids only.
"""

from __future__ import annotations

import copy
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


def sidecar_minimal() -> dict:
    return {"sidecar_id": "song_placeholder_001", "master_audio": {"path": "audio/placeholder_master_48k.wav", "sha256": SHA_A}}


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


def manifest_minimal() -> dict:
    return {
        "character_id": "placeholder_singer_a",
        "angle": "front",
        "backend": "blender_headless",
        "files": [
            {"name": "mouths/placeholder_singer_a/front/mouth_closed.png", "shape": "closed", "sha256": SHA_A,
             "size": {"width": 256, "height": 192}, "alpha": True},
        ],
    }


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
        "source_route": "mouth_set_renderer",
        "backend": "blender_headless",
        "backend_requested": "auto",
        "template_sha256": SHA_C,
        "character_sha256": SHA_A,
        "mapping_sha256": SHA_B,
        "license_ref": "record_placeholder_01",
        "anchors": {
            "mouth_center": {"x": 128, "y": 96},
            "mouth_box": {"x": 104, "y": 80, "width": 48, "height": 32},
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
        "track_ref": "lipsync/track_placeholder_singer_a.json",
        "track_sha256": SHA_B,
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
        "render_route": "puppet_track",
        "fallback_route": "rest_mouth",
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


def _objects(node: Any, loc: str = "<root>"):
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            yield loc, node
        for key, value in node.items():
            yield from _objects(value, f"{loc}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _objects(value, f"{loc}/{i}")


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
    *[("mouthset_manifest", manifest_minimal, k) for k in ("character_id", "angle", "backend", "files")],
    *[("mouthset_manifest", manifest_minimal, ("files", 0, k)) for k in ("name", "shape", "sha256", "size", "alpha")],
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "width")),
    ("mouthset_manifest", manifest_minimal, ("files", 0, "size", "height")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_center", "x")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "width")),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "height")),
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
    ("mouthset_manifest", manifest_full, ("source_route",), "manual_drawing"),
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
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "width"), 0),
    ("mouthset_manifest", manifest_full, ("anchors", "mouth_box", "height"), -3),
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
    (("render_route",), "ladder"),
    (("fallback_route",), "kling_lip_sync"),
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
        shot["lip_sync"] = {"driver": "track", "offset_samples": offset}
        assert ValidationGate().validate_shot_contract(shot).passed


@pytest.mark.parametrize("driver", ["envelope", "track"])
def test_shot_lip_sync_driver_choices(driver: str) -> None:
    shot = _shot()
    shot["lip_sync"] = {"driver": driver}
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
