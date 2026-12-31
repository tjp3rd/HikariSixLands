"""Wave 1 integration checks: one shared mapping format and one phoneme map."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import animepipe.lipsync as lipsync
import animepipe.lipsync.adapters as adapters
import animepipe.mouthset as mouthset
import animepipe.mouthset.backends as backends
from animepipe.lipsync.adapters import hubertfa
from animepipe.lipsync.pronunciation import ARPABET
from animepipe.lipsync.track import ARPABET_TO_RHUBARB, phoneme_to_rhubarb
from animepipe.mouthset import mapping as mapping_mod
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends import cc4_rlpy


def _shared_doc() -> dict:
    doc = mapping_mod.load_mapping().to_dict()
    doc["cameras"] = {"front": "cam_front", "profile": "cam_profile"}
    doc["mic_object"] = "mic_placeholder"
    return doc


def _write(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def test_mapping_loaded_by_shared_layer_is_consumed_by_blender(tmp_path: Path) -> None:
    path = _write(tmp_path / "mapping.json", _shared_doc())
    loaded = mapping_mod.load_mapping(path)
    job = bh.validate_mapping(json.loads(path.read_text(encoding="utf-8")))
    for shape in mapping_mod.SHAPES:
        expected = loaded.backend_values(shape, "blender_headless").get("shape_keys", {})
        assert job["shapes"][shape]["blender_headless"]["shape_keys"] == expected, shape
    assert job["cameras"] == {"front": "cam_front", "profile": "cam_profile"}
    assert job["mic_object"] == "mic_placeholder"


def test_blender_backend_loads_shared_mapping_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "mapping.json", _shared_doc())
    loaded = mapping_mod.load_mapping(path)
    backend = bh.BlenderHeadlessBackend()
    request = mouthset.MouthSetRequest(
        job_id="job_placeholder_1",
        character_id="placeholder_singer_a",
        character_ref=tmp_path / "template.blend",
        character_sha256="0" * 64,
        angle="front",
        shapes=("closed", "A"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        mapping_file=path,
        license_record={"items": []},
    )
    job_mapping, sha, reason = backend._load_mapping(request)
    assert reason == "mapping loaded"
    assert sha == loaded.sha256
    assert job_mapping is not None
    assert job_mapping["shapes"]["A"]["blender_headless"]["shape_keys"] == loaded.backend_values("A", "blender_headless")["shape_keys"]
    assert job_mapping["cameras"] == {"front": "cam_front", "profile": "cam_profile"}
    assert job_mapping["mic_object"] == "mic_placeholder"


def test_blender_rejects_its_old_flat_mapping_format(tmp_path: Path) -> None:
    flat = {"schema_version": 1, "shapes": {"open": {"mouth_open": 1.0}}}
    with pytest.raises(bh.BlenderBackendError):
        bh.validate_mapping(flat)


def test_mapping_loaded_by_shared_layer_is_consumed_by_cc4(tmp_path: Path) -> None:
    path = _write(tmp_path / "mapping.json", _shared_doc())
    loaded = mapping_mod.load_mapping(path)
    plugin = cc4_rlpy._p
    parsed = plugin.parse_mapping(json.loads(path.read_text(encoding="utf-8")), list(mapping_mod.SHAPES))
    for shape in mapping_mod.SHAPES:
        sliders = loaded.backend_values(shape, "cc4_rlpy").get("sliders", {})
        assert parsed[shape]["expressions"] == sliders, shape


def test_aligners_use_the_shared_phoneme_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not hasattr(hubertfa, "_ARPABET_TO_RHUBARB")
    for phone in ARPABET:
        expected = phoneme_to_rhubarb(phone)
        assert hubertfa._phone_event(phone, 0, 1)["rhubarb_shape"] == expected, phone
        ipa = hubertfa._ARPABET_TO_MFA[phone]
        assert hubertfa._phone_event(ipa, 0, 1, mfa=True)["rhubarb_shape"] == expected, ipa
    # visemes_and_sync.json names OW as an example phoneme of F (puckered lips).
    assert hubertfa._phone_event("ow", 0, 1)["rhubarb_shape"] == "F"
    assert ARPABET_TO_RHUBARB["ow"] == "F"
    # Prove single source of truth: patching track.ARPABET_TO_RHUBARB changes both HubertFA and MFA.
    monkeypatch.setitem(ARPABET_TO_RHUBARB, "ow", "E")
    assert hubertfa._phone_event("ow", 0, 1)["rhubarb_shape"] == "E"
    assert hubertfa._phone_event(hubertfa._ARPABET_TO_MFA["ow"], 0, 1, mfa=True)["rhubarb_shape"] == "E"
    assert hubertfa._phone_event("əw", 0, 1, mfa=True)["rhubarb_shape"] == "E"


def test_shared_package_exports() -> None:
    for name in (
        "LipSyncTrack", "LipSyncTrackError", "load_lipsync_track", "write_lipsync_track",
        "phoneme_to_rhubarb", "run_timing", "TimingRun", "check_coverage", "CoverageError",
        "map_segments", "build_song_sidecar", "serialize_song_sidecar", "load_song_sidecar",
        "check_stems", "check_slice", "SongSidecarError", "StemCheckError", "SliceCheckError",
    ):
        assert name in lipsync.__all__ and hasattr(lipsync, name), name
    for name in ("TimingSheetAdapter", "RhubarbFileAdapter", "HubertFAAdapter", "MFAAdapter", "AlignerError"):
        assert name in adapters.__all__ and hasattr(adapters, name), name
    for name in (
        "render_mouth_set", "RenderOptions", "MouthSetOutcome", "MouthSetError",
        "MouthSetRenderError", "MouthSetPending", "load_mapping", "BlenderHeadlessBackend",
        "BlenderBackendError", "CC4RLPyBackend", "CC4AwaitingRun", "CC4Error",
    ):
        assert name in mouthset.__all__ and hasattr(mouthset, name), name
    for name in ("BlenderHeadlessBackend", "BlenderBackendError", "CC4RLPyBackend", "CC4AwaitingRun", "CC4Error"):
        assert name in backends.__all__ and hasattr(backends, name), name
