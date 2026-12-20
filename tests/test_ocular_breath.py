"""Tests for animepipe.puppet_2d.ocular_breath (blink, eye-head saccade, breath curves).

All inputs are synthetic; everything runs offline and deterministically.
"""

from __future__ import annotations

import dataclasses
import json
import math
import random

import pytest

from animepipe.puppet_2d import ocular_breath as ob


def _blink_runs(curve: list[float]) -> list[tuple[int, int]]:
    """Return (start, end) index ranges of consecutive frames with closure > 0."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, v in enumerate(curve):
        if v > 0.0 and start is None:
            start = i
        elif v == 0.0 and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(curve)))
    return runs


# --------------------------------------------------------------------------- #
# Blink curve
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cadence", ob.BLINK_CADENCES)
def test_blink_curve_length_range_and_determinism(cadence: str) -> None:
    a = ob.generate_blink_curve(720, 24, seed=7, cadence=cadence)
    b = ob.generate_blink_curve(720, 24, seed=7, cadence=cadence)
    assert len(a) == 720
    assert a == b
    assert all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in a)
    assert a[0] == 0.0  # never blinks on the very first frame
    assert max(a) == pytest.approx(1.0, abs=0.05) or max(a) > 0.9


def test_blink_curve_independent_of_global_random_state() -> None:
    random.seed(1)
    a = ob.generate_blink_curve(600, seed=3)
    random.seed(999)
    [random.random() for _ in range(10)]
    b = ob.generate_blink_curve(600, seed=3)
    assert a == b


def test_blink_curve_seed_changes_schedule() -> None:
    curves = {tuple(ob.generate_blink_curve(1440, seed=s)) for s in range(6)}
    assert len(curves) > 1


def test_blink_cadence_changes_frequency() -> None:
    def count(cadence: str) -> int:
        total = 0
        for seed in range(10):
            total += len(_blink_runs(ob.generate_blink_curve(24 * 120, seed=seed, cadence=cadence)))
        return total

    tense, calm, alert = count("tense"), count("calm"), count("alert")
    assert tense > calm > alert


def test_blink_envelope_close_hold_open_at_high_fps() -> None:
    fps = 240
    curve = ob.generate_blink_curve(fps * 20, fps=fps, seed=2, cadence="calm")
    runs = _blink_runs(curve)
    assert runs
    start, end = runs[0]
    seg = curve[start:end]
    peak = max(seg)
    assert peak == pytest.approx(1.0)
    first_peak = seg.index(peak)
    last_peak = len(seg) - 1 - seg[::-1].index(peak)
    closing = seg[: first_peak + 1]
    opening = seg[last_peak:]
    assert all(x <= y for x, y in zip(closing, closing[1:]))
    assert all(x >= y for x, y in zip(opening, opening[1:]))
    # Held closed for a short plateau.
    assert last_peak - first_peak + 1 >= 2
    # Closing is faster than opening.
    assert first_peak < len(opening) - 1
    duration_s = (end - start) / fps
    assert 0.15 <= duration_s <= 0.35


def test_blink_curve_zero_frames() -> None:
    assert ob.generate_blink_curve(0) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"total_frames": -1},
        {"total_frames": 10.0},
        {"total_frames": True},
        {"total_frames": 10, "fps": 0},
        {"total_frames": 10, "fps": -24},
        {"total_frames": 10, "fps": math.nan},
        {"total_frames": 10, "seed": 1.5},
        {"total_frames": 10, "cadence": "sleepy"},
        {"total_frames": 10, "cadence": None},
    ],
)
def test_blink_curve_rejects_invalid_inputs(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        ob.generate_blink_curve(**kwargs)


# --------------------------------------------------------------------------- #
# Eye-head saccade
# --------------------------------------------------------------------------- #
def test_saccade_no_targets_is_zero() -> None:
    for targets in (None, []):
        s = ob.generate_eye_head_saccade(targets, 48)
        assert s.total_frames == 48
        assert s.gaze_deg == s.head_deg == s.eye_deg == (0.0,) * 48


def test_saccade_eyes_lead_head_and_vor_stabilises_gaze() -> None:
    fps = 240
    onset = 24
    s = ob.generate_eye_head_saccade([(onset, 40.0)], fps * 2, fps=fps)
    gaze, head, eye = s.gaze_deg, s.head_deg, s.eye_deg
    assert all(g == 0.0 and h == 0.0 for g, h in zip(gaze[:onset], head[:onset]))
    first_eye = next(i for i in range(onset, len(eye)) if abs(eye[i]) > 1e-9)
    first_head = next(i for i in range(onset, len(head)) if abs(head[i]) > 1e-9)
    assert first_eye < first_head
    lead_s = (first_head - first_eye) / fps
    assert ob.EYE_LEAD_MIN_S - 1.0 / fps <= lead_s <= ob.EYE_LEAD_MAX_S + 1.0 / fps
    # gaze = head + eye on every frame
    for g, h, e in zip(gaze, head, eye):
        assert g == pytest.approx(h + e, abs=1e-12)
    # Gaze reaches the target and stays there.
    assert gaze[-1] == pytest.approx(40.0)
    arrived = next(i for i in range(onset, len(gaze)) if gaze[i] >= 40.0 - 1e-9)
    assert all(g == pytest.approx(40.0) for g in gaze[arrived:])
    # After arrival the head keeps turning while the eye counter-rotates (VOR).
    assert head[-1] > head[arrived]
    assert eye[-1] < eye[arrived]
    assert all(x <= y + 1e-12 for x, y in zip(head[arrived:], head[arrived + 1 :]))
    # Head contributes part of a large shift, leaving the eye offset toward it.
    assert 0.0 < head[-1] < 40.0


def test_saccade_lead_grows_with_amplitude() -> None:
    fps = 480

    def lead_frames(target: float) -> int:
        s = ob.generate_eye_head_saccade([(10, target)], fps, fps=fps)
        fe = next(i for i in range(10, fps) if abs(s.eye_deg[i]) > 1e-12)
        fh = next(i for i in range(10, fps) if abs(s.head_deg[i]) > 1e-12)
        return fh - fe

    small, large = lead_frames(5.0), lead_frames(60.0)
    assert small < large
    assert small / fps == pytest.approx(ob.EYE_LEAD_MIN_S, abs=2.0 / fps)
    assert large / fps == pytest.approx(ob.EYE_LEAD_MAX_S, abs=2.0 / fps)


def test_saccade_leftward_target_is_mirrored() -> None:
    right = ob.generate_eye_head_saccade([(12, 30.0)], 96)
    left = ob.generate_eye_head_saccade([(12, -30.0)], 96)
    for a, b in zip(right.eye_deg, left.eye_deg):
        assert a == pytest.approx(-b)
    for a, b in zip(right.head_deg, left.head_deg):
        assert a == pytest.approx(-b)


def test_saccade_sequence_and_target_formats() -> None:
    pairs = ob.generate_eye_head_saccade([(10, 20.0), (40, -10.0)], 96)
    dicts = ob.generate_eye_head_saccade(
        [{"frame": 40, "target_deg": -10.0}, {"time_s": 10 / 24, "gaze_deg": 20.0}], 96
    )
    assert pairs == dicts
    assert pairs.gaze_deg[-1] == pytest.approx(-10.0)
    # Unsorted input is ordered by frame; deterministic.
    assert pairs == ob.generate_eye_head_saccade([(40, -10.0), (10, 20.0)], 96)
    # Later entry at the same frame wins.
    dup = ob.generate_eye_head_saccade([(10, 5.0), (10, 25.0)], 96)
    assert dup.gaze_deg[-1] == pytest.approx(25.0)


def test_saccade_zero_frames() -> None:
    s = ob.generate_eye_head_saccade([], 0)
    assert s.gaze_deg == ()


@pytest.mark.parametrize(
    "targets,total",
    [
        ([(200, 10.0)], 48),
        ([(-1, 10.0)], 48),
        ([(1.5, 10.0)], 48),
        ([(1, math.inf)], 48),
        ([(1,)], 48),
        ([{"frame": 1}], 48),
        ([{"target_deg": 3.0}], 48),
        (["bad"], 48),
        ("bad", 48),
        ([], -1),
    ],
)
def test_saccade_rejects_invalid_inputs(targets: object, total: int) -> None:
    with pytest.raises(ValueError):
        ob.generate_eye_head_saccade(targets, total)


def test_saccade_to_dict_json_roundtrip() -> None:
    s = ob.generate_eye_head_saccade([(5, 15.0)], 30)
    d = s.to_dict()
    assert json.loads(json.dumps(d)) == d
    assert d["gaze_deg"] == list(s.gaze_deg)


# --------------------------------------------------------------------------- #
# Breath curve
# --------------------------------------------------------------------------- #
def test_breath_curve_range_determinism_and_cycle() -> None:
    a = ob.generate_breath_curve(480)
    assert a == ob.generate_breath_curve(480)
    assert len(a) == 480
    assert all(0.0 <= v <= 1.0 for v in a)
    assert a[0] == pytest.approx(0.0)
    assert max(a) == pytest.approx(1.0, abs=0.01)
    # Period at 14 bpm: 60/14 s ~ 4.286 s ~ 102.9 frames; peaks repeat.
    peaks = [i for i in range(1, len(a) - 1) if a[i] >= a[i - 1] and a[i] > a[i + 1]]
    assert len(peaks) >= 3
    gaps = [b - a_ for a_, b in zip(peaks, peaks[1:])]
    assert all(abs(g - 24 * 60 / 14) <= 1.5 for g in gaps)


def test_breath_bpm_changes_period() -> None:
    slow = ob.generate_breath_curve(24 * 30, bpm=8.0)
    fast = ob.generate_breath_curve(24 * 30, bpm=24.0)

    def peaks(c: list[float]) -> int:
        return sum(1 for i in range(1, len(c) - 1) if c[i] >= c[i - 1] and c[i] > c[i + 1])

    assert peaks(fast) > peaks(slow)


def test_breath_ma_window_dampens_smoothly() -> None:
    plain = ob.generate_breath_curve(480)
    start, end = 150, 260
    damped = ob.generate_breath_curve(480, ma_windows=[(start, end)])
    assert damped == ob.generate_breath_curve(480, ma_windows=[{"start_frame": start, "end_frame": end}])
    ramp = int(round(0.40 * 24))
    # Far from the window the curve is unchanged.
    assert damped[: start - ramp - 1] == plain[: start - ramp - 1]
    assert damped[end + ramp + 1 :] == plain[end + ramp + 1 :]
    # Inside the window the deviation from the mid level shrinks by MA_DAMPING.
    for i in range(start, end):
        assert damped[i] - 0.5 == pytest.approx((plain[i] - 0.5) * ob.MA_DAMPING, abs=1e-12)
    # Still faintly alive (not frozen) and continuous across edges.
    inside = damped[start:end]
    assert max(inside) - min(inside) > 0.0
    steps = [abs(b - a) for a, b in zip(damped, damped[1:])]
    plain_steps = [abs(b - a) for a, b in zip(plain, plain[1:])]
    # No jump: every frame-to-frame step stays small, and the ramp adds only a
    # modest slope on top of the undamped breath.
    assert max(steps) < 0.08
    assert max(steps) <= max(plain_steps) + 0.04


def test_breath_empty_or_out_of_range_ma_windows_are_ignored() -> None:
    plain = ob.generate_breath_curve(120)
    assert ob.generate_breath_curve(120, ma_windows=[]) == plain
    assert ob.generate_breath_curve(120, ma_windows=[(30, 30)]) == plain
    assert ob.generate_breath_curve(120, ma_windows=[(500, 600)]) == plain


def test_breath_zero_frames() -> None:
    assert ob.generate_breath_curve(0) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"total_frames": -1},
        {"total_frames": 10, "fps": 0},
        {"total_frames": 10, "bpm": 0},
        {"total_frames": 10, "bpm": -14},
        {"total_frames": 10, "bpm": "fast"},
        {"total_frames": 10, "ma_windows": [(5, 2)]},
        {"total_frames": 10, "ma_windows": [(-1, 2)]},
        {"total_frames": 10, "ma_windows": [(1,)]},
        {"total_frames": 10, "ma_windows": [{"start_frame": 1}]},
        {"total_frames": 10, "ma_windows": "1-2"},
    ],
)
def test_breath_rejects_invalid_inputs(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        ob.generate_breath_curve(**kwargs)


# --------------------------------------------------------------------------- #
# Combined track
# --------------------------------------------------------------------------- #
def test_track_matches_individual_curves_and_serialises() -> None:
    track = ob.build_ocular_breath_track(
        240, seed=4, cadence="tense", bpm=16.0, ma_windows=[(50, 90)], gaze_targets=[(20, 25.0)]
    )
    assert isinstance(track, ob.OcularBreathTrack)
    assert list(track.blink) == ob.generate_blink_curve(240, seed=4, cadence="tense")
    assert list(track.breath) == ob.generate_breath_curve(240, bpm=16.0, ma_windows=[(50, 90)])
    sac = ob.generate_eye_head_saccade([(20, 25.0)], 240)
    assert track.eye_deg == sac.eye_deg and track.head_deg == sac.head_deg
    for seq in (track.blink, track.breath, track.gaze_deg, track.head_deg, track.eye_deg):
        assert len(seq) == 240
    d = track.to_dict()
    assert json.loads(json.dumps(d)) == d
    assert d["cadence"] == "tense" and d["seed"] == 4
    assert track == ob.build_ocular_breath_track(
        240, seed=4, cadence="tense", bpm=16.0, ma_windows=[(50, 90)], gaze_targets=[(20, 25.0)]
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(track, "seed", 1)


def test_track_defaults() -> None:
    track = ob.build_ocular_breath_track(48)
    assert track.cadence == "calm" and track.bpm == 14.0 and track.seed == 0
    assert track.gaze_deg == (0.0,) * 48
