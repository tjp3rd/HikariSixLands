"""W2-B lip-sync QC: exact PuppetRoute shape comparison, signed offset, calibration, clocks."""

from __future__ import annotations

import json
from fractions import Fraction

import pytest

from animepipe.lipsync.track import build_lipsync_track
from animepipe.qa import lipsync_qc as qc

SPEAKER = "placeholder_singer_a"
SPF = 2000  # 48 kHz / 24 fps

# (shape, frames) runs; varied lengths so no shift repeats the sequence.
RUNS = [
    ("X", 4), ("B", 3), ("D", 5), ("A", 2), ("C", 4), ("X", 3), ("F", 6), ("D", 2),
    ("B", 5), ("H", 3), ("X", 2), ("D", 4), ("A", 3), ("C", 2), ("B", 6), ("X", 5),
    ("D", 3), ("F", 2), ("B", 4), ("X", 6),
]
PUPPET = {"A": "closed", "X": "closed", "D": "open"}


def make_track(runs=RUNS, start_sample=0):
    events = []
    s = start_sample
    for shape, frames in runs:
        events.append({"start_sample": s, "end_sample": s + frames * SPF, "rhubarb_shape": shape})
        s += frames * SPF
    return build_lipsync_track(
        track_id="track_placeholder_a",
        speaker_id=SPEAKER,
        mode="sing",
        audio_sha256="0" * 64,
        aligner_id="timing_sheet",
        events=events,
        audio_sample_count=s + 10 * SPF,
    ), s // SPF


TRACK, N = make_track()


def basic(shapes_track=TRACK, n=N, **kw):
    return list(qc.expected_shapes(shapes_track, n, 24, **kw))


def meta(shapes, fps=24, detail="basic_3", **extra):
    doc = {
        "mode": "dialogue",
        "cadence": "on_1s",
        "frame_count": len(shapes),
        "fps": fps,
        "mouth_driver": "lipsync_track",
        "mouth_detail_level": detail,
        "mouth_shape_ids": list(shapes),
    }
    doc.update(extra)
    return doc


def test_expected_shapes_follow_start_sample_time_authority():
    shapes = basic()
    assert shapes[:4] == ["closed"] * 4
    assert shapes[4:7] == ["half"] * 3
    assert shapes[7:12] == ["open"] * 5
    assert shapes[12:14] == ["closed"] * 2


def test_exact_match_when_render_follows_track():
    report = qc.run_lipsync_qc(meta(basic()), TRACK)
    assert report["exact_match"] is True
    assert report["mismatch_count"] == 0
    assert report["signed_offset_frames"] == 0
    assert report["offset_direction"] == "in_sync"
    assert "shape_mismatch" not in report["flags"]
    assert "audio_early" not in report["flags"]


def test_exact_shape_mismatch_detected():
    shapes = basic()
    shapes[9] = "closed"  # frame 9 should be open
    report = qc.run_lipsync_qc(meta(shapes), TRACK)
    assert report["exact_match"] is False
    assert report["mismatches"] == [{"frame": 9, "rendered": "closed", "expected": "open"}]
    assert "shape_mismatch" in report["flags"]


def test_extended_detail_compares_rhubarb_ids_exactly():
    shapes = list(qc.expected_shapes(TRACK, N, 24, detail_level="extended"))
    assert shapes[4] == "B"
    ok = qc.run_lipsync_qc(meta(shapes, detail="extended"), TRACK)
    assert ok["exact_match"] is True
    shapes[5] = "C"  # both B and C map to "half" in basic_3, but extended must see it
    bad = qc.run_lipsync_qc(meta(shapes, detail="extended"), TRACK)
    assert bad["mismatches"] == [{"frame": 5, "rendered": "C", "expected": "B"}]


@pytest.mark.parametrize("planted", [-3, -2, -1, 1, 2, 3])
def test_planted_offsets_measured_with_correct_sign(planted):
    expected = basic()
    rendered = qc.plant_offset(expected, planted, "closed")
    report = qc.run_lipsync_qc(meta(rendered), TRACK)
    assert report["signed_offset_frames"] == planted
    assert report["offset_direction"] == ("audio_early" if planted > 0 else "audio_late")
    assert report["signed_offset_ms"] == pytest.approx(planted * 1000 / 24, abs=1e-3)


def test_positive_offset_means_mouth_shows_earlier_track_shape_later():
    expected = basic()
    delayed = qc.plant_offset(expected, 2, "closed")
    # At frame i the delayed mouth shows what the track called for at i-2.
    assert delayed[9] == expected[7]


@pytest.mark.parametrize("planted", [1, 2, 3])
def test_audio_early_flagged_from_about_one_frame(planted):
    rendered = qc.plant_offset(basic(), planted, "closed")
    report = qc.run_lipsync_qc(meta(rendered), TRACK)
    assert "audio_early" in report["flags"]


@pytest.mark.parametrize("planted", [-3, -2, -1, 0])
def test_audio_late_or_in_sync_not_flagged_audio_early(planted):
    rendered = qc.plant_offset(basic(), planted, "closed")
    report = qc.run_lipsync_qc(meta(rendered), TRACK)
    assert "audio_early" not in report["flags"]


def test_audio_late_reference_only_beyond_125_ms():
    late3 = qc.run_lipsync_qc(meta(qc.plant_offset(basic(), -3, "closed")), TRACK)
    late2 = qc.run_lipsync_qc(meta(qc.plant_offset(basic(), -2, "closed")), TRACK)
    late4 = qc.run_lipsync_qc(meta(qc.plant_offset(basic(), -4, "closed")), TRACK)
    # 3 frames at 24 fps = 125 ms, which is not beyond the -125 ms reference.
    assert "audio_late_beyond_reference" not in late3["flags"]
    assert "audio_late_beyond_reference" in late4["flags"]
    assert "audio_late_beyond_reference" not in late2["flags"]


def test_calibration_runs_planted_offsets_and_recovers_them():
    report = qc.run_lipsync_qc(meta(basic()), TRACK)
    planted = [c["planted_offset_frames"] for c in report["calibration"]]
    assert planted == [-3, -2, -1, 1, 2, 3]
    assert all(c["measured_offset_frames"] == c["planted_offset_frames"] for c in report["calibration"])
    assert report["calibration_passed"] is True


def test_thresholds_reported_not_enforced():
    rendered = qc.plant_offset(basic(), 2, "closed")
    report = qc.run_lipsync_qc(meta(rendered), TRACK)
    assert report["thresholds_enforced"] is False
    assert report["final_verdict"] is None
    assert "passed" not in report
    assert report["thresholds"]["audio_early_flag_frames"] == 1
    assert report["thresholds"]["audio_early_flag_ms"] == pytest.approx(41.667, abs=1e-3)
    assert "pending_leo_approval" in report["thresholds"]["status"]
    assert "positive signed offset = audio early" in report["sign_convention"]


def test_clock_24_ok_2000_samples_per_frame():
    clocks = qc.check_clocks(render_fps=24, audio_sample_rate_hz=48000)
    assert clocks["clock_ok"] is True
    assert clocks["samples_per_frame"] == 2000


@pytest.mark.parametrize("fps", [23.976, "24000/1001", Fraction(24000, 1001)])
def test_clock_detects_23_976_vs_24(fps):
    clocks = qc.check_clocks(render_fps=fps)
    assert clocks["clock_ok"] is False
    assert clocks["mismatches"][0]["kind"] == "fps_23_976_vs_24"
    kinds = [m["kind"] for m in clocks["mismatches"]]
    assert "samples_per_frame_mismatch" in kinds


def test_clock_detects_sample_rate_mismatch():
    clocks = qc.check_clocks(render_fps=24, audio_sample_rate_hz=44100)
    assert clocks["clock_ok"] is False
    assert {"kind": "sample_rate_mismatch", "source": "audio", "sample_rate_hz": 44100,
            "expected_sample_rate_hz": 48000} in clocks["mismatches"]


def test_report_flags_clock_mismatch_from_metadata():
    report = qc.run_lipsync_qc(meta(basic(), fps=23.976), TRACK)
    assert "clock_mismatch" in report["flags"]
    report2 = qc.run_lipsync_qc(meta(basic(), sample_rate_hz=44100), TRACK)
    assert "clock_mismatch" in report2["flags"]


def test_duration_mismatch_beyond_one_frame():
    ok = qc.check_clocks(render_fps=24, frame_count=24, audio_sample_count=48000 + 2000)
    bad = qc.check_clocks(render_fps=24, frame_count=24, audio_sample_count=48000 + 2001)
    assert ok["clock_ok"] is True
    assert [m["kind"] for m in bad["mismatches"]] == ["duration_mismatch"]


def test_output_is_deterministic():
    a = qc.report_json(qc.run_lipsync_qc(meta(qc.plant_offset(basic(), 1, "closed")), TRACK))
    b = qc.report_json(qc.run_lipsync_qc(meta(qc.plant_offset(basic(), 1, "closed")), TRACK))
    assert a == b
    assert json.loads(a)["signed_offset_frames"] == 1


def test_adapter_rejects_non_track_driver_and_bad_shapes():
    doc = meta(basic())
    doc["mouth_driver"] = "wav_envelope"
    with pytest.raises(qc.LipSyncQCError):
        qc.adapt_frame_metadata(doc)
    bad = meta(basic())
    bad["mouth_shape_ids"][0] = "D"
    with pytest.raises(qc.LipSyncQCError):
        qc.adapt_frame_metadata(bad)
    short = meta(basic())
    short["frame_count"] += 1
    with pytest.raises(qc.LipSyncQCError):
        qc.adapt_frame_metadata(short)


def test_adapter_two_speaker_metadata():
    a = basic()
    doc = {
        "fps": 24,
        "mouth_driver": "lipsync_track",
        "speakers": [
            {"speaker_id": SPEAKER, "mouth_shape_ids": a},
            {"speaker_id": "placeholder_singer_b", "mouth_shape_ids": ["closed"] * len(a)},
        ],
    }
    frames = qc.adapt_frame_metadata(doc, speaker_id=SPEAKER)
    assert list(frames.shapes) == a
    assert frames.detail_level == "basic_3"
    with pytest.raises(qc.LipSyncQCError):
        qc.adapt_frame_metadata(doc)


def test_shot_start_sample_and_offset_samples():
    track, n = make_track(start_sample=48000)
    # The shot starts at master sample 48000 (frame 24 of the master).
    shapes = list(qc.expected_shapes(track, n - 24, 24, shot_start_sample=48000))
    assert shapes == basic()
    unshifted = list(qc.expected_shapes(track, n - 24, 24))
    assert unshifted != basic()
    # Positive offset_samples: the track starts later, so the mouth at a shot
    # sample shows an earlier track position.
    shifted = list(qc.expected_shapes(TRACK, N, 24, offset_samples=2 * SPF))
    assert shifted[9] == basic()[7]
