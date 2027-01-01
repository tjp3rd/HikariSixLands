"""Wave 2 integration: W2-A track-driver metadata feeding W2-B lip-sync QC, and
W2-C song assembly feeding the W2-D Filmora bundle builder.

Synthetic placeholder fixtures only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import test_mvm_dialogue_rules as rules
import test_mvm_puppet_track_driver as w2a
import test_mvm_song_assembly as w2c

from animepipe.lipsync.track import load_lipsync_track
from animepipe.post.filmora_bundle import build_filmora_bundle
from animepipe.post.filmora_verify import verify_bundle_dir
from animepipe.post.song_assembly import assemble_song
from animepipe.puppet_2d.renderer import _render_frames
from animepipe.qa import lipsync_qc as qc

EVENTS = [
    {"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "A"},
    {"start_sample": 4000, "end_sample": 8000, "rhubarb_shape": "B"},
    {"start_sample": 8000, "end_sample": 12000, "rhubarb_shape": "D"},
    {"start_sample": 12000, "end_sample": 16000, "rhubarb_shape": "C"},
    {"start_sample": 16000, "end_sample": 20000, "rhubarb_shape": "F"},
    {"start_sample": 20000, "end_sample": 24000, "rhubarb_shape": "X", "rest": True},
]


def _single(tmp_path: Path, cadence: str = "on_1s", **lip: Any) -> tuple[dict, dict, Any]:
    trk_path, trk_sha = w2a._write_track(
        tmp_path / "trk.json", speaker_id="placeholder_a", events=EVENTS
    )
    contract = w2a._base_contract(
        tmp_path,
        lip_sync={"driver": "track", "track_ref": str(trk_path), "track_sha256": trk_sha, **lip},
    )
    contract["cadence"] = cadence
    _, meta = _render_frames(contract, tmp_path)
    return meta, contract, load_lipsync_track(trk_path)


def test_driver_metadata_shape_is_what_qc_reads(tmp_path: Path) -> None:
    meta, _, _ = _single(tmp_path)
    assert meta["mouth_driver"] == "lipsync_track"
    assert "mouth_shape_ids" not in meta
    assert len(meta["speakers"]) == 1
    assert "shapes" in meta["speakers"][0]
    frames = qc.adapt_frame_metadata(meta)
    assert list(frames.shapes) == meta["speakers"][0]["shapes"]
    assert frames.speaker_id == "placeholder_a"
    assert frames.detail_level == meta["mouth_detail_level"]


@pytest.mark.parametrize("cadence", ["on_1s", "on_2s", "on_3s"])
def test_driver_output_passes_exact_qc(tmp_path: Path, cadence: str) -> None:
    meta, _, track = _single(tmp_path, cadence)
    report = qc.run_lipsync_qc(meta, track)
    assert report["exact_match"] is True, report["mismatches"]
    assert report["signed_offset_frames"] == 0
    assert report["calibration_passed"] is True
    assert report["speaker_id"] == "placeholder_a"
    assert report["thresholds_enforced"] is False and report["final_verdict"] is None


def test_driver_offset_samples_reach_qc_when_passed(tmp_path: Path) -> None:
    meta, _, track = _single(tmp_path, offset_samples=4000)
    matched = qc.run_lipsync_qc(meta, track, offset_samples=4000)
    assert matched["exact_match"] is True, matched["mismatches"]
    unshifted = qc.run_lipsync_qc(meta, track)
    assert unshifted["exact_match"] is False


def test_qc_detects_planted_mismatch_in_driver_output(tmp_path: Path) -> None:
    meta, _, track = _single(tmp_path)
    shapes = meta["speakers"][0]["shapes"]
    shapes[4] = "closed" if shapes[4] != "closed" else "open"
    report = qc.run_lipsync_qc(meta, track)
    assert report["exact_match"] is False
    assert [m["frame"] for m in report["mismatches"]] == [4]


def test_extended_driver_output_passes_exact_qc(tmp_path: Path) -> None:
    trk_path, trk_sha = w2a._write_track(
        tmp_path / "trk.json",
        speaker_id="placeholder_a",
        events=[
            {"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "A"},
            {"start_sample": 4000, "end_sample": 8000, "rhubarb_shape": "E"},
            {"start_sample": 8000, "end_sample": 12000, "rhubarb_shape": "F"},
        ],
    )
    outcome, manifest_sha = w2a._make_approved_pack(
        tmp_path, shapes=w2a.EXTENDED_SHAPES, approve=True
    )
    contract = w2a._base_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "detail_level": "extended",
            "track_ref": str(trk_path),
            "track_sha256": trk_sha,
            "mouth_set_manifest": str(outcome.manifest_path),
            "mouth_set_manifest_sha256": manifest_sha,
        },
    )
    _, meta = _render_frames(contract, tmp_path)
    assert meta["mouth_detail_level"] == "extended"
    report = qc.run_lipsync_qc(meta, load_lipsync_track(trk_path))
    assert report["detail_level"] == "extended"
    assert report["exact_match"] is True, report["mismatches"]


def _two_shot(tmp_path: Path, speakers: list[dict]) -> dict:
    contract = rules._two_face_contract(
        tmp_path, lip_sync={"driver": "track", "speakers": speakers}
    )
    _, meta = _render_frames(contract, tmp_path)
    return meta


def test_two_shot_each_speaker_matches_its_own_track(tmp_path: Path) -> None:
    left_p, left_sha = w2a._write_track(
        tmp_path / "left.json",
        speaker_id="placeholder_left",
        events=[{"start_sample": 0, "end_sample": 8000, "rhubarb_shape": "D"}],
    )
    right_p, right_sha = w2a._write_track(
        tmp_path / "right.json",
        speaker_id="placeholder_right",
        events=[{"start_sample": 8000, "end_sample": 16000, "rhubarb_shape": "B"}],
    )
    meta = _two_shot(
        tmp_path,
        [
            {"speaker_id": "placeholder_left", "track_ref": str(left_p),
             "track_sha256": left_sha, "visible": True,
             "mouth_box": {"x": 38, "y": 55, "w": 20, "h": 14}},
            {"speaker_id": "placeholder_right", "track_ref": str(right_p),
             "track_sha256": right_sha, "visible": True,
             "mouth_box": {"x": 80, "y": 55, "w": 20, "h": 14}},
        ],
    )
    assert len(meta["speakers"]) == 2
    with pytest.raises(qc.LipSyncQCError):
        qc.adapt_frame_metadata(meta)
    left = qc.run_lipsync_qc(meta, load_lipsync_track(left_p), speaker_id="placeholder_left")
    right = qc.run_lipsync_qc(meta, load_lipsync_track(right_p), speaker_id="placeholder_right")
    assert left["exact_match"] is True, left["mismatches"]
    assert right["exact_match"] is True, right["mismatches"]
    crossed = qc.run_lipsync_qc(meta, load_lipsync_track(right_p), speaker_id="placeholder_left")
    assert crossed["exact_match"] is False


def test_hidden_or_occluded_speaker_is_rejected_not_scored(tmp_path: Path) -> None:
    off_p, off_sha = w2a._write_track(
        tmp_path / "off.json",
        speaker_id="placeholder_offscreen",
        events=[{"start_sample": 0, "end_sample": 8000, "rhubarb_shape": "D"}],
    )
    meta = _two_shot(
        tmp_path,
        [{"speaker_id": "placeholder_offscreen", "track_ref": str(off_p),
          "track_sha256": off_sha, "visible": False}],
    )
    assert meta["speakers"][0]["visible"] is False
    with pytest.raises(qc.LipSyncQCError, match="not visible or mouth is occluded"):
        qc.run_lipsync_qc(meta, load_lipsync_track(off_p))


def test_unknown_cadence_rejected() -> None:
    doc = {"fps": 24, "mouth_driver": "lipsync_track", "cadence": "twos",
           "mouth_shape_ids": ["closed", "open"]}
    with pytest.raises(qc.LipSyncQCError, match="cadence"):
        qc.adapt_frame_metadata(doc)


# --------------------------------------------------------------------------- #
# W2-C song assembly -> W2-D Filmora bundle
# --------------------------------------------------------------------------- #
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_song_assembly_output_builds_verified_filmora_bundle(tmp_path: Path) -> None:
    song = w2c.Song(tmp_path / "src")
    asm = tmp_path / "asm"
    receipt = assemble_song(song.cuts, song.master, song.sidecar, asm)
    assert receipt["passed"], receipt["errors"]
    cut_list_path = asm / "song_cut_list.json"
    cut_list = json.loads(cut_list_path.read_text(encoding="utf-8"))

    out = tmp_path / "filmora"
    bundle_receipt = build_filmora_bundle(
        output_dir=out, project="placeholder_project", song_cut_list=cut_list_path
    )
    assert bundle_receipt["passed"] is True, bundle_receipt["errors"]
    revision = bundle_receipt["shot_id"].rsplit("_", 1)[1]
    bundle = out / "placeholder_project" / revision
    request = json.loads(
        (out / f"placeholder_project_{revision}.transfer_request.json").read_text(encoding="utf-8")
    )
    verdict = verify_bundle_dir(bundle, request["manifest_sha256"])
    assert verdict["passed"] is True, verdict

    # Both masters travel, byte-identical to the W2-C outputs they came from.
    names = {p.name for p in bundle.rglob("*") if p.is_file()}
    originals = [n for n in names if n.startswith("song_master_original")]
    normalized = [n for n in names if n.startswith("song_master_-14LUFS")]
    assert len(originals) == 1 and len(normalized) == 1, sorted(names)
    by_name = {p.name: p for p in bundle.rglob("*") if p.is_file()}
    master = asm / cut_list["master_audio"]["path"]
    norm = asm / cut_list["normalized_master"]["path"]
    assert _sha(by_name[originals[0]]) == _sha(master) == cut_list["master_audio"]["sha256"]
    assert _sha(by_name[normalized[0]]) == _sha(norm) == cut_list["normalized_master"]["sha256"]
