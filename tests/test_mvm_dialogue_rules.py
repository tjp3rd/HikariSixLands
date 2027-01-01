"""W2-A dialogue rules tests (PLAN-v3 §4.6): two-shots, off-screen rest, <2 s lines, 15 s split-join."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from animepipe.lipsync.track import build_lipsync_track, sha256_file
from animepipe.mouthset import post
from animepipe.puppet_2d.renderer import _render_frames, render_puppet_shot
from animepipe.puppet_2d.track_driver import (
    SplitSegment,
    TrackDriverError,
    check_split_join_mouths,
)


def _write_rgba(path: Path, arr: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(post.encode_png(arr))
    return path


def _write_track(
    path: Path, *, speaker_id: str, events: list[dict[str, Any]], sample_count: int = 96000
) -> tuple[Path, str]:
    track = build_lipsync_track(
        track_id=f"trk_{speaker_id}",
        speaker_id=speaker_id,
        mode="dialogue",
        audio_sha256="b" * 64,
        aligner_id="timing_sheet",
        audio_sample_count=sample_count,
        events=events,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(track.to_dict(), indent=2), encoding="utf-8")
    return path, sha256_file(path)


def _two_face_contract(tmp_path: Path, lip_sync: dict[str, Any], *, duration_s: float = 0.5) -> dict[str, Any]:
    bg = np.full((120, 160, 4), 220, dtype=np.uint8)
    fg = np.zeros((100, 140, 4), dtype=np.uint8)
    fg[10:90, 10:65, :3] = (210, 180, 160)
    fg[10:90, 10:65, 3] = 255
    fg[10:90, 75:130, :3] = (190, 175, 165)
    fg[10:90, 75:130, 3] = 255
    bg_p = _write_rgba(tmp_path / "bg.png", bg)
    fg_p = _write_rgba(tmp_path / "fg.png", fg)
    return {
        "shot_id": "shot_dialogue_rules",
        "fps": 24,
        "duration_s": duration_s,
        "resolution": {"width": 160, "height": 120},
        "cadence": "on_1s",
        "seed": 3,
        "puppet": {
            "mode": "dialogue",
            "background_path": str(bg_p),
            "foreground_path": str(fg_p),
            "mouth_box": {"x": 38, "y": 55, "w": 20, "h": 14},
        },
        "lip_sync": lip_sync,
    }


def test_two_shot_drives_two_faces_from_separate_tracks(tmp_path: Path) -> None:
    # At 24 fps, 1 frame = 2000 samples.
    # Left speaker talks frames 0-3 (D=open), silent frames 4-11.
    # Right speaker silent frames 0-3, talks frames 4-7 (D=open).
    left_p, left_sha = _write_track(
        tmp_path / "left.json",
        speaker_id="placeholder_left",
        events=[{"start_sample": 0, "end_sample": 8000, "rhubarb_shape": "D"}],
    )
    right_p, right_sha = _write_track(
        tmp_path / "right.json",
        speaker_id="placeholder_right",
        events=[{"start_sample": 8000, "end_sample": 16000, "rhubarb_shape": "D"}],
    )
    contract = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "speakers": [
                {
                    "speaker_id": "placeholder_left",
                    "track_ref": str(left_p),
                    "track_sha256": left_sha,
                    "visible": True,
                    "mouth_box": {"x": 38, "y": 55, "w": 20, "h": 14},
                },
                {
                    "speaker_id": "placeholder_right",
                    "track_ref": str(right_p),
                    "track_sha256": right_sha,
                    "visible": True,
                    "mouth_box": {"x": 102, "y": 55, "w": 20, "h": 14},
                },
            ],
        },
    )
    frames, meta = _render_frames(contract, tmp_path)
    assert meta["mouth_driver"] == "lipsync_track"
    assert meta["speakers"][0]["shapes"][:8] == ["open"] * 4 + ["closed"] * 4
    assert meta["speakers"][1]["shapes"][:8] == ["closed"] * 4 + ["open"] * 4
    # Left mouth region differs between frame 0 (open) and frame 5 (closed)
    assert not np.array_equal(frames[0][:, :80], frames[5][:, :80])
    # Right mouth region differs between frame 0 (closed) and frame 5 (open)
    assert not np.array_equal(frames[0][:, 80:], frames[5][:, 80:])


def test_visible_false_keeps_rest_mouths(tmp_path: Path) -> None:
    off_p, off_sha = _write_track(
        tmp_path / "off.json",
        speaker_id="placeholder_offscreen",
        events=[{"start_sample": 0, "end_sample": 8000, "rhubarb_shape": "D"}],
    )
    on_p, on_sha = _write_track(
        tmp_path / "on.json",
        speaker_id="placeholder_onscreen",
        events=[
            {"start_sample": 0, "end_sample": 8000, "rhubarb_shape": "D"},
            {"start_sample": 8000, "end_sample": 16000, "rhubarb_shape": "B"},
        ],
    )
    # Single speaker with visible: false -> all rest mouths
    single = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "speakers": [
                {
                    "speaker_id": "placeholder_offscreen",
                    "track_ref": str(off_p),
                    "track_sha256": off_sha,
                    "visible": False,
                }
            ],
        },
    )
    _, meta_single = _render_frames(single, tmp_path)
    assert meta_single["speakers"][0]["shapes"] == ["closed"] * 12

    # Off-screen speaker active frames 0-3 -> visible face keeps rest mouth on frames 0-3,
    # then resumes its own track (half) on frames 4-7.
    combo = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "speakers": [
                {
                    "speaker_id": "placeholder_offscreen",
                    "track_ref": str(off_p),
                    "track_sha256": off_sha,
                    "visible": False,
                },
                {
                    "speaker_id": "placeholder_onscreen",
                    "track_ref": str(on_p),
                    "track_sha256": on_sha,
                    "visible": "partial",
                    "mouth_box": {"x": 38, "y": 55, "w": 20, "h": 14},
                },
            ],
        },
    )
    _, meta_combo = _render_frames(combo, tmp_path)
    assert meta_combo["speakers"][0]["shapes"] == ["closed"] * 12
    assert meta_combo["speakers"][1]["shapes"][:8] == ["closed"] * 4 + ["half"] * 4


@pytest.mark.parametrize("bad_visible", ["false", "true", 0, 1, "yes"])
def test_visible_checked_by_type_and_value(tmp_path: Path, bad_visible: Any) -> None:
    trk_p, trk_sha = _write_track(
        tmp_path / "trk.json",
        speaker_id="placeholder_a",
        events=[{"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "D"}],
    )
    contract = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "speakers": [
                {
                    "speaker_id": "placeholder_a",
                    "track_ref": str(trk_p),
                    "track_sha256": trk_sha,
                    "visible": bad_visible,
                }
            ],
        },
    )
    with pytest.raises(TrackDriverError, match="visible"):
        _render_frames(contract, tmp_path)


def test_line_under_2s_renders_on_puppet_route(tmp_path: Path) -> None:
    trk_p, trk_sha = _write_track(
        tmp_path / "short.json",
        speaker_id="placeholder_short",
        events=[
            {"start_sample": 0, "end_sample": 12000, "rhubarb_shape": "D"},
            {"start_sample": 12000, "end_sample": 24000, "rhubarb_shape": "B"},
        ],
        sample_count=36000,
    )
    contract = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "track_ref": str(trk_p),
            "track_sha256": trk_sha,
        },
        duration_s=0.75,
    )
    receipt = render_puppet_shot(contract, tmp_path / "out", base_dir=tmp_path)
    assert receipt["passed"] is True
    assert receipt["cost_usd"] == 0.0
    assert Path(receipt["output_paths"][0]).is_file()


def test_offset_samples_sign_and_mutual_exclusion(tmp_path: Path) -> None:
    trk_p, trk_sha = _write_track(
        tmp_path / "off_sign.json",
        speaker_id="placeholder_a",
        events=[{"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "D"}],
    )
    # Positive offset_samples = +4000 -> track starts 2 frames (4000 samples) after shot start
    contract = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "track_ref": str(trk_p),
            "track_sha256": trk_sha,
            "offset_samples": 4000,
        },
    )
    _, meta = _render_frames(contract, tmp_path)
    assert meta["speakers"][0]["shapes"][:6] == ["closed", "closed", "open", "open", "closed", "closed"]

    # Mutually exclusive top-level track_ref and speakers[].track_ref fails closed
    bad = _two_face_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "track_ref": str(trk_p),
            "speakers": [{"speaker_id": "placeholder_a", "track_ref": str(trk_p)}],
        },
    )
    with pytest.raises(TrackDriverError, match="mutually exclusive"):
        _render_frames(bad, tmp_path)


def test_15s_split_join_mouth_check() -> None:
    # 1. Clean 15s + 10s split with continuous mouth shape across join -> PASS
    seg1 = SplitSegment(
        shot_id="part_1",
        duration_s=15.0,
        fps=24,
        start_sample=0,
        end_sample=720000,
        speaker_shapes={"placeholder_a": ["closed", "half", "open"]},
    )
    seg2 = SplitSegment(
        shot_id="part_2",
        duration_s=10.0,
        fps=24,
        start_sample=720000,
        end_sample=1200000,
        speaker_shapes={"placeholder_a": ["open", "half", "closed"]},
    )
    ok = check_split_join_mouths([seg1, seg2])
    assert ok["passed"] is True
    assert ok["violations"] == []

    # 2. Segment over 15 s fails cap
    too_long = SplitSegment(
        shot_id="too_long",
        duration_s=15.5,
        fps=24,
        start_sample=0,
        end_sample=744000,
        speaker_shapes={"placeholder_a": ["closed"]},
    )
    res_long = check_split_join_mouths([too_long])
    assert res_long["passed"] is False
    assert res_long["violations"][0]["kind"] == "segment_duration_exceeds_cap"

    # 3. Unexplained mouth-shape jump across split join fails
    seg2_jump = SplitSegment(
        shot_id="part_2_jump",
        duration_s=10.0,
        fps=24,
        start_sample=720000,
        end_sample=1200000,
        speaker_shapes={"placeholder_a": ["closed", "half"]},
    )
    res_jump = check_split_join_mouths([seg1, seg2_jump])
    assert res_jump["passed"] is False
    assert any(v["kind"] == "mouth_shape_jump" for v in res_jump["violations"])

    # 4. Expected track transition at the exact join boundary passes
    trk = build_lipsync_track(
        track_id="trk_join",
        speaker_id="placeholder_a",
        mode="dialogue",
        audio_sha256="c" * 64,
        aligner_id="timing_sheet",
        audio_sample_count=1200000,
        events=[
            {"start_sample": 0, "end_sample": 720000, "rhubarb_shape": "D"},
            {"start_sample": 720000, "end_sample": 1200000, "rhubarb_shape": "X", "rest": True},
        ],
    )
    res_expected = check_split_join_mouths(
        [seg1, seg2_jump], expected_tracks={"placeholder_a": trk}, use_extended=False
    )
    assert res_expected["passed"] is True
