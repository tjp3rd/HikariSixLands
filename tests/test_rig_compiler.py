"""Offline tests for animepipe.performance.rig_compiler."""

from __future__ import annotations

import json
import math
from pathlib import Path

from typing import Any, cast
import pytest

from animepipe.performance.registry import get_recipe, list_recipes, load_facs_data
from animepipe.performance.rig_compiler import (
    DEFAULT_BEAT_DURATION_S,
    HEAD_MAX_DEG,
    CompiledRigTrack,
    RigKeyframe,
    compile_performance_to_rig,
)

ROUTED = {"AU43", "AU45", "AU51", "AU52", "AU53", "AU54", "AU61", "AU62", "AU63", "AU64"}


def sheet(*beats: dict, sheet_id: str = "sheet_a") -> dict:
    out = []
    for i, beat in enumerate(beats):
        b = {"beat_id": f"b{i + 1}", "shot_id": "shot_a"}
        b.update(beat)
        out.append(b)
    return {"beat_sheet_id": sheet_id, "beats": out}


def wrapped(duration_s: float, *beats: dict) -> dict:
    return {
        "shot_contract": {
            "shot_id": "shot_a",
            "route": "PuppetRoute",
            "duration_s": duration_s,
        },
        "beat_sheet": sheet(*beats),
    }


def channels(kf: RigKeyframe) -> tuple:
    return (
        tuple(sorted(kf.au_weights.items())),
        tuple(kf.eye_gaze_xy),
        kf.blink_weight,
        kf.head_yaw_deg,
        kf.head_pitch_deg,
    )


def pose_channels(kf: RigKeyframe) -> tuple:
    """Channels other than blink (blink may be scheduled independently)."""
    return (
        tuple(sorted(kf.au_weights.items())),
        tuple(kf.eye_gaze_xy),
        kf.head_yaw_deg,
        kf.head_pitch_deg,
    )


def letter_weight(letter: str) -> float:
    lo, hi = load_facs_data()["facs_intensity_scale"][letter]["weight_range"]
    return (lo + hi) / 2.0


# --------------------------------------------------------------------------- #
# Structure and timing
# --------------------------------------------------------------------------- #
def test_returns_track_with_one_keyframe_per_frame() -> None:
    track = compile_performance_to_rig(sheet({"performance_recipe": "wonder"}))
    assert isinstance(track, CompiledRigTrack)
    assert track.fps == 24
    assert track.total_frames == round(DEFAULT_BEAT_DURATION_S * 24)
    assert len(track.keyframes) == track.total_frames
    assert [kf.frame for kf in track.keyframes] == list(range(track.total_frames))
    assert all(isinstance(kf, RigKeyframe) for kf in track.keyframes)
    assert track.shot_id == "shot_a"


def test_time_sec_is_frame_over_fps() -> None:
    track = compile_performance_to_rig(sheet({"performance_recipe": "hope"}), fps=30)
    assert track.fps == 30
    for kf in track.keyframes:
        assert kf.time_sec == pytest.approx(kf.frame / 30)


def test_contract_duration_sets_total_frames() -> None:
    track = compile_performance_to_rig(wrapped(5.0, {"performance_recipe": "resolve"}))
    assert track.total_frames == 120
    assert track.shot_id == "shot_a"


def test_bare_contract_without_beats_gives_neutral_track() -> None:
    contract = {"shot_id": "shot_b", "route": "PuppetRoute", "duration_s": 1.0}
    track = compile_performance_to_rig(contract)
    assert track.shot_id == "shot_b"
    assert track.total_frames == 24
    for kf in track.keyframes:
        assert kf.au_weights == {}
        assert tuple(kf.eye_gaze_xy) == (0.0, 0.0)
        assert kf.head_yaw_deg == 0.0 and kf.head_pitch_deg == 0.0
        assert kf.ma_hold is False


def test_beat_durations_split_timeline_proportionally() -> None:
    track = compile_performance_to_rig(
        sheet(
            {"performance_recipe": "hope", "duration_s": 1.0},
            {"performance_recipe": "grief", "duration_s": 3.0},
        )
    )
    assert track.total_frames == 96
    # Last frame of the first beat still holds hope; grief is reached by the end.
    assert track.keyframes[23].au_weights["AU12"] == pytest.approx(letter_weight("B"))
    assert "AU4" not in track.keyframes[23].au_weights
    assert track.keyframes[-1].au_weights["AU4"] == pytest.approx(letter_weight("C"))


def test_duration_frames_supported() -> None:
    track = compile_performance_to_rig(
        sheet(
            {"performance_recipe": "hope", "duration_frames": 12},
            {"performance_recipe": "shock", "duration_frames": 36},
        )
    )
    assert track.total_frames == 48


# --------------------------------------------------------------------------- #
# FACS AUs and clamping
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("recipe_id", list_recipes())
def test_every_recipe_reaches_its_target_weights(recipe_id: str) -> None:
    track = compile_performance_to_rig(
        wrapped(3.0, {"performance_recipe": recipe_id})
    )
    last = track.keyframes[-1]
    recipe = get_recipe(recipe_id)
    for item in recipe["facs_aus"]:
        code, w = item["au"], letter_weight(item["intensity"])
        if code in ROUTED:
            assert code not in last.au_weights
        else:
            assert last.au_weights[code] == pytest.approx(w)
    known = set(load_facs_data()["facs_action_units"])
    for kf in track.keyframes:
        assert set(kf.au_weights) <= known


@pytest.mark.parametrize("recipe_id", list_recipes())
def test_all_weights_clamped_for_every_recipe(recipe_id: str) -> None:
    track = compile_performance_to_rig(
        sheet({"performance_recipe": recipe_id}, {"performance_recipe": "shock"}),
        seed=3,
    )
    for kf in track.keyframes:
        for w in kf.au_weights.values():
            assert 0.0 <= w <= 1.0
        assert 0.0 <= kf.blink_weight <= 1.0
        assert all(-1.0 <= g <= 1.0 for g in kf.eye_gaze_xy)
        assert abs(kf.head_yaw_deg) <= HEAD_MAX_DEG
        assert abs(kf.head_pitch_deg) <= HEAD_MAX_DEG


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1.7, 1.0), (-0.4, 0.0), (5, 1.0), (0.42, 0.42), (0.0, 0.0)],
)
def test_numeric_au_overrides_are_clamped(value: float, expected: float) -> None:
    track = compile_performance_to_rig(sheet({"facs_aus": {"AU12": value}}))
    got = track.keyframes[-1].au_weights.get("AU12", 0.0)
    assert got == pytest.approx(expected)
    for kf in track.keyframes:
        assert all(0.0 <= w <= 1.0 for w in kf.au_weights.values())


def test_letter_au_override_and_list_forms() -> None:
    a = compile_performance_to_rig(sheet({"facs_aus": {"AU4": "E"}}))
    b = compile_performance_to_rig(sheet({"facs_aus": [{"au": "AU4", "intensity": "E"}]}))
    c = compile_performance_to_rig(sheet({"facs_aus": ["AU4"]}))
    assert a.keyframes[-1].au_weights["AU4"] == pytest.approx(letter_weight("E"))
    assert b.keyframes[-1].au_weights == a.keyframes[-1].au_weights
    assert c.keyframes[-1].au_weights["AU4"] == pytest.approx(letter_weight("C"))


def test_gaze_and_blink_overrides_clamped() -> None:
    track = compile_performance_to_rig(
        sheet({"eye_gaze_xy": [3.0, -2.0], "blink_weight": 4.0})
    )
    last = track.keyframes[-1]
    assert tuple(last.eye_gaze_xy) == (1.0, -1.0)
    assert last.blink_weight == 1.0


def test_unknown_override_au_rejected() -> None:
    with pytest.raises(ValueError, match="unknown AU"):
        compile_performance_to_rig(sheet({"facs_aus": {"AU999": 0.5}}))


def test_unknown_recipe_rejected() -> None:
    with pytest.raises(ValueError, match="unknown performance_recipe"):
        compile_performance_to_rig(sheet({"performance_recipe": "not_a_recipe"}))


# --------------------------------------------------------------------------- #
# Easing
# --------------------------------------------------------------------------- #
def test_first_beat_eases_in_from_neutral_and_is_monotonic() -> None:
    track = compile_performance_to_rig(wrapped(3.0, {"performance_recipe": "quiet_anger"}))
    series = [kf.au_weights.get("AU4", 0.0) for kf in track.keyframes]
    assert series[0] < series[1]
    assert all(b >= a - 1e-12 for a, b in zip(series, series[1:]))
    assert series[-1] == pytest.approx(letter_weight("D"))
    # on_2s cadence: 6-frame window at 24 fps, then a hold.
    assert series[5] == pytest.approx(letter_weight("D"))
    assert series[4] < series[5]


def test_transition_between_beats_is_smooth_without_jumps() -> None:
    track = compile_performance_to_rig(
        wrapped(
            6.0,
            {"performance_recipe": "triumph"},
            {"performance_recipe": "grief"},
        )
    )
    series = [kf.au_weights.get("AU12", 0.0) for kf in track.keyframes]
    steps = [abs(b - a) for a, b in zip(series, series[1:])]
    assert max(steps) < 0.5 * letter_weight("D")
    assert series[-1] == 0.0
    assert track.keyframes[71].au_weights["AU12"] == pytest.approx(letter_weight("D"))


def test_cadence_controls_transition_length() -> None:
    fast = compile_performance_to_rig(wrapped(3.0, {"performance_recipe": "shock"}))
    slow = compile_performance_to_rig(wrapped(3.0, {"performance_recipe": "awe"}))
    target_fast = letter_weight("D")
    target_slow = letter_weight("C")

    def settle(track: CompiledRigTrack, code: str, target: float) -> int:
        for kf in track.keyframes:
            if kf.au_weights.get(code, 0.0) >= target - 1e-12:
                return kf.frame
        raise AssertionError("never settled")

    assert settle(fast, "AU1", target_fast) < settle(slow, "AU1", target_slow)


# --------------------------------------------------------------------------- #
# Ma holds
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "flag",
    [
        {"ma_hold": True},
        {"pause_beat": True},
        {"include_ma": True},
        {"beat_type": "pause"},
        {"kind": "ma_hold"},
        {"beat_type": "ma"},
    ],
)
def test_ma_hold_is_perfectly_flat(flag: dict) -> None:
    beats = [
        {"performance_recipe": "wonder"},
        dict({"performance_recipe": "grief"}, **flag),
        {"performance_recipe": "triumph"},
    ]
    track = compile_performance_to_rig(wrapped(9.0, *beats), seed=11)
    ma = [kf for kf in track.keyframes if kf.ma_hold]
    assert len(ma) == 72
    assert [kf.frame for kf in ma] == list(range(72, 144))
    assert len({channels(kf) for kf in ma}) == 1
    assert ma[0].au_weights["AU4"] == pytest.approx(letter_weight("C"))
    assert all(kf.blink_weight == ma[0].blink_weight for kf in ma)
    assert not any(kf.ma_hold for kf in track.keyframes[:72])
    assert not any(kf.ma_hold for kf in track.keyframes[144:])


def test_ma_without_pose_holds_previous_pose() -> None:
    track = compile_performance_to_rig(
        wrapped(
            6.0,
            {"performance_recipe": "resolve"},
            {"ma_hold": True},
            {"performance_recipe": "resolve"},
        )
    )
    before = track.keyframes[47]
    held = track.keyframes[48:96]
    assert all(kf.ma_hold for kf in held)
    assert all(pose_channels(kf) == pose_channels(before) for kf in held)


def test_first_beat_ma_holds_its_target_from_frame_zero() -> None:
    track = compile_performance_to_rig(
        wrapped(2.0, {"performance_recipe": "stunned_silence", "ma_hold": True})
    )
    assert all(kf.ma_hold for kf in track.keyframes)
    assert len({channels(kf) for kf in track.keyframes}) == 1
    assert track.keyframes[0].au_weights["AU5"] == pytest.approx(letter_weight("C"))


def test_no_blink_scheduled_inside_ma() -> None:
    track = compile_performance_to_rig(
        wrapped(
            12.0,
            {"performance_recipe": "hope"},
            {"ma_hold": True},
            {"performance_recipe": "hope"},
        ),
        seed=5,
    )
    ma = [kf for kf in track.keyframes if kf.ma_hold]
    assert ma and all(kf.blink_weight == 0.0 for kf in ma)


# --------------------------------------------------------------------------- #
# Gaze, head and blink tracks
# --------------------------------------------------------------------------- #
def test_gaze_from_gaze_au_codes() -> None:
    up = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "wonder"}))
    left = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "yearning"}))
    down = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "remorse"}))
    assert tuple(up.keyframes[-1].eye_gaze_xy) == pytest.approx((0.0, letter_weight("B")))
    assert tuple(left.keyframes[-1].eye_gaze_xy) == pytest.approx((-letter_weight("B"), 0.0))
    assert tuple(down.keyframes[-1].eye_gaze_xy) == pytest.approx((0.0, -letter_weight("B")))


def test_gaze_from_pattern_when_recipe_has_no_gaze_code() -> None:
    down = compile_performance_to_rig(
        wrapped(2.0, {"performance_recipe": "quiet_devastation"})
    )
    side = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "hesitation"}))
    lock = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "resolve"}))
    assert down.keyframes[-1].eye_gaze_xy[1] < 0.0
    assert down.keyframes[-1].eye_gaze_xy[0] == 0.0
    assert side.keyframes[-1].eye_gaze_xy[0] < 0.0
    assert tuple(lock.keyframes[-1].eye_gaze_xy) == (0.0, 0.0)


def test_gaze_moves_smoothly_between_beats() -> None:
    track = compile_performance_to_rig(
        wrapped(4.0, {"performance_recipe": "wonder"}, {"performance_recipe": "remorse"})
    )
    ys = [kf.eye_gaze_xy[1] for kf in track.keyframes]
    assert ys[47] > 0.0 > ys[-1]
    assert max(abs(b - a) for a, b in zip(ys, ys[1:])) < 0.3


def test_head_pitch_from_head_codes() -> None:
    up = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "triumph"}))
    down = compile_performance_to_rig(wrapped(2.0, {"performance_recipe": "grief"}))
    assert up.keyframes[-1].head_pitch_deg == pytest.approx(HEAD_MAX_DEG * letter_weight("B"))
    assert down.keyframes[-1].head_pitch_deg == pytest.approx(-HEAD_MAX_DEG * letter_weight("B"))


def test_head_yaw_override_codes() -> None:
    right = compile_performance_to_rig(sheet({"facs_aus": {"AU52": 1.0}}))
    left = compile_performance_to_rig(sheet({"facs_aus": {"AU51": "E"}}))
    assert right.keyframes[-1].head_yaw_deg == pytest.approx(HEAD_MAX_DEG)
    assert left.keyframes[-1].head_yaw_deg == pytest.approx(-HEAD_MAX_DEG * letter_weight("E"))


def test_recipe_closed_eyes_set_blink_weight() -> None:
    track = compile_performance_to_rig(
        wrapped(3.0, {"performance_recipe": "quiet_devastation"})
    )
    assert track.keyframes[-1].blink_weight == pytest.approx(letter_weight("C"))
    # Closed-eye pose: no extra scheduled blink pushes beyond the pose closure... 
    assert all(kf.blink_weight <= 1.0 for kf in track.keyframes)


def test_blink_track_has_scheduled_blinks_that_open_and_close() -> None:
    track = compile_performance_to_rig(
        wrapped(3.0, {"performance_recipe": "resolve"}), seed=0
    )
    blinks = [kf.blink_weight for kf in track.keyframes]
    assert max(blinks) > 0.8
    assert blinks[-1] == 0.0
    peak = blinks.index(max(blinks))
    assert blinks[peak - 1] < blinks[peak] or blinks[peak + 1] < blinks[peak]
    # Opens again after the blink.
    assert any(b == 0.0 for b in blinks[peak:])


def test_long_track_gets_idle_blinks() -> None:
    track = compile_performance_to_rig(
        wrapped(15.0, {"performance_recipe": "resolve"}), seed=2
    )
    blinks = [kf.blink_weight for kf in track.keyframes]
    groups = 0
    inside = False
    for b in blinks:
        if b > 0.0 and not inside:
            groups += 1
        inside = b > 0.0
    assert groups >= 2


def test_blink_weight_never_below_pose_closure() -> None:
    track = compile_performance_to_rig(
        wrapped(4.0, {"performance_recipe": "serene_trust"}), seed=1
    )
    closed = letter_weight("B")
    assert track.keyframes[-1].blink_weight >= closed - 1e-12


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
def test_repeat_calls_are_identical() -> None:
    src = wrapped(
        10.0,
        {"performance_recipe": "fear"},
        {"performance_recipe": "grief", "ma_hold": True},
        {"performance_recipe": "relief"},
    )
    a = compile_performance_to_rig(src, seed=7).to_dict()
    b = compile_performance_to_rig(src, seed=7).to_dict()
    assert a == b
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_input_is_not_mutated() -> None:
    src = wrapped(4.0, {"performance_recipe": "hope"}, {"ma_hold": True})
    before = json.dumps(src, sort_keys=True)
    compile_performance_to_rig(src)
    assert json.dumps(src, sort_keys=True) == before


def test_seed_only_affects_idle_blink_placement() -> None:
    src = wrapped(15.0, {"performance_recipe": "resolve"})
    tracks = {s: compile_performance_to_rig(src, seed=s) for s in range(6)}
    base = tracks[0]
    for s, tr in tracks.items():
        assert [pose_channels(k) for k in tr.keyframes] == [
            pose_channels(k) for k in base.keyframes
        ]
        assert compile_performance_to_rig(src, seed=s).to_dict() == tr.to_dict()
    blink_sets = {tuple(k.blink_weight for k in tr.keyframes) for tr in tracks.values()}
    assert len(blink_sets) >= 2


# --------------------------------------------------------------------------- #
# JSON serialisation
# --------------------------------------------------------------------------- #
def test_to_dict_is_json_serialisable_and_round_trips() -> None:
    track = compile_performance_to_rig(
        wrapped(
            6.0,
            {"performance_recipe": "awe"},
            {"performance_recipe": "remorse", "beat_type": "ma_hold"},
        )
    )
    data = track.to_dict()
    text = json.dumps(data, allow_nan=False)
    back = json.loads(text)
    assert back == data
    assert set(data) == {"shot_id", "fps", "total_frames", "keyframes"}
    assert len(data["keyframes"]) == track.total_frames
    kf = data["keyframes"][0]
    assert set(kf) == {
        "frame",
        "time_sec",
        "au_weights",
        "eye_gaze_xy",
        "blink_weight",
        "head_yaw_deg",
        "head_pitch_deg",
        "ma_hold",
    }
    assert isinstance(kf["eye_gaze_xy"], list) and len(kf["eye_gaze_xy"]) == 2
    assert isinstance(kf["ma_hold"], bool)
    assert any(k["ma_hold"] for k in data["keyframes"])


def test_to_dict_orders_au_keys_numerically_and_is_finite() -> None:
    track = compile_performance_to_rig(
        wrapped(2.0, {"facs_aus": {"AU25": 0.5, "AU4": 0.5, "AU12": 0.5, "AU1": 0.5}})
    )
    keys = list(track.to_dict()["keyframes"][-1]["au_weights"])
    assert keys == ["AU1", "AU4", "AU12", "AU25"]
    for kf in track.to_dict()["keyframes"]:
        for v in [kf["blink_weight"], kf["head_yaw_deg"], kf["head_pitch_deg"], *kf["eye_gaze_xy"]]:
            assert math.isfinite(v)


def test_to_dict_returns_independent_copies() -> None:
    track = compile_performance_to_rig(sheet({"performance_recipe": "hope"}))
    data = track.to_dict()
    data["keyframes"][-1]["au_weights"]["AU12"] = 99.0
    assert track.to_dict()["keyframes"][-1]["au_weights"]["AU12"] != 99.0


# --------------------------------------------------------------------------- #
# Input validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", [0, -1, 24.0, True, "24"])
def test_invalid_fps_rejected(bad: object) -> None:
    with pytest.raises(ValueError, match="fps"):
        compile_performance_to_rig(sheet({"performance_recipe": "hope"}), fps=cast(Any, bad))


@pytest.mark.parametrize("bad", [1.5, True, "0", None])
def test_invalid_seed_rejected(bad: object) -> None:
    with pytest.raises(ValueError, match="seed"):
        compile_performance_to_rig(sheet({"performance_recipe": "hope"}), seed=cast(Any, bad))


@pytest.mark.parametrize("bad", [None, [], "wonder", 3])
def test_non_mapping_input_rejected(bad: object) -> None:
    with pytest.raises(TypeError):
        compile_performance_to_rig(cast(Any, bad))


def test_empty_beats_rejected() -> None:
    with pytest.raises(ValueError, match="no beats"):
        compile_performance_to_rig({"beat_sheet_id": "x", "beats": []})


def test_non_positive_duration_rejected() -> None:
    with pytest.raises(ValueError, match="duration_s"):
        compile_performance_to_rig(wrapped(0.0, {"performance_recipe": "hope"}))


def test_single_frame_timeline() -> None:
    track = compile_performance_to_rig(
        wrapped(0.01, {"performance_recipe": "hope"}), fps=24
    )
    assert track.total_frames == 1
    assert len(track.keyframes) == 1


def test_source_has_no_banned_terms() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/performance/rig_compiler.py", "tests/test_rig_compiler.py"):
        text = (root / rel).read_text(encoding="utf-8")
        for term in ("anim" + "pipe ", "Shot" + "Manifest", "Sheet" + "Manifest"):
            assert term not in text
        assert ("I" + "GS") not in text.replace("RIGS", "")
        assert ("/work" + "space") not in text
