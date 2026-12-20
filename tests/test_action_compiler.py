"""Offline tests for animepipe.performance.action_compiler."""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.performance import action_compiler as ac
from animepipe.performance.action_compiler import (
    ACTION_PHASES,
    ActionBeat,
    ActionFrame,
    ActionMarker,
    ActionTimeline,
    camera_shake_envelope_json,
    compile_action_timing,
    post_recipe_hints,
)

STRIKE: list[dict[str, Any]] = [
    {"beat_id": "ant", "phase": "anticipation"},
    {"beat_id": "act", "phase": "action"},
    {"beat_id": "smr", "phase": "smear"},
    {"beat_id": "imp", "phase": "impact", "hit_stop_frames": 2, "impact_flash": True},
    {"beat_id": "fol", "phase": "follow_through"},
    {"beat_id": "set", "phase": "settle"},
]


def strike(**impact: Any) -> dict[str, Any]:
    beats = [dict(b) for b in STRIKE]
    beats[3].update(impact)
    return {"shot_id": "shot_x", "action_beats": beats}


def module_source() -> str:
    return Path(ac.__file__).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Shape and defaults
# --------------------------------------------------------------------------- #
def test_public_symbols_exist() -> None:
    for name in ac.__all__:
        assert hasattr(ac, name), name
    assert ac.__all__ == sorted(ac.__all__)


def test_default_strike_layout() -> None:
    tl = compile_action_timing(strike())
    assert isinstance(tl, ActionTimeline)
    assert tl.shot_id == "shot_x"
    assert tl.fps == 24
    # 6 + 6 + 2 + 2 + 6 + 6 source frames, plus 2 hit-stop frames.
    assert tl.source_frames == 28
    assert tl.total_frames == 30
    assert len(tl.frames) == 30
    assert [b.phase for b in tl.beats] == list(ACTION_PHASES)
    assert all(isinstance(b, ActionBeat) for b in tl.beats)
    assert all(isinstance(f, ActionFrame) for f in tl.frames)
    assert all(isinstance(m, ActionMarker) for m in tl.markers)
    assert [f.frame for f in tl.frames] == list(range(30))


def test_default_cadences_per_phase() -> None:
    tl = compile_action_timing(strike())
    got = {b.phase: (b.cadence, b.cadence_step) for b in tl.beats}
    assert got == {
        "anticipation": ("on_3s", 3),
        "action": ("on_2s", 2),
        "smear": ("on_1s", 1),
        "impact": ("on_1s", 1),
        "follow_through": ("on_2s", 2),
        "settle": ("on_3s", 3),
    }


def test_beat_spans_are_contiguous_and_cover_timeline() -> None:
    tl = compile_action_timing(strike())
    assert tl.beats[0].start_frame == 0
    assert tl.beats[-1].end_frame == tl.total_frames
    for prev, nxt in zip(tl.beats, tl.beats[1:]):
        assert prev.end_frame == nxt.start_frame
    for beat in tl.beats:
        owned = [f for f in tl.frames if f.beat_id == beat.beat_id]
        assert [f.frame for f in owned] == list(range(beat.start_frame, beat.end_frame))


# --------------------------------------------------------------------------- #
# Cadence
# --------------------------------------------------------------------------- #
def test_on_2s_holds_every_two_frames() -> None:
    tl = compile_action_timing({"action_beats": [{"phase": "action", "duration_frames": 8}]})
    drawings = [f.drawing_index for f in tl.frames]
    assert drawings == [0, 0, 1, 1, 2, 2, 3, 3]
    assert [f.held for f in tl.frames] == [False, True] * 4


def test_on_3s_holds_every_three_frames() -> None:
    tl = compile_action_timing(
        {"action_beats": [{"phase": "action", "cadence": "on_3s", "duration_frames": 9}]}
    )
    assert [f.drawing_index for f in tl.frames] == [0, 0, 0, 1, 1, 1, 2, 2, 2]
    assert [f.held for f in tl.frames] == [False, True, True] * 3


def test_on_1s_changes_every_frame() -> None:
    tl = compile_action_timing(
        {"action_beats": [{"phase": "action", "cadence": "on_1s", "duration_frames": 4}]}
    )
    assert [f.drawing_index for f in tl.frames] == [0, 1, 2, 3]
    assert not any(f.held for f in tl.frames)


def test_every_beat_starts_on_a_new_drawing() -> None:
    tl = compile_action_timing(strike())
    starts = {b.start_frame for b in tl.beats}
    for f in tl.frames:
        if f.frame in starts:
            assert not f.held


def test_cadence_step_scales_with_fps() -> None:
    tl = compile_action_timing(
        {"action_beats": [{"phase": "action", "duration_frames": 8}]}, fps=48
    )
    assert tl.beats[0].cadence_step == 4
    assert [f.drawing_index for f in tl.frames] == [0] * 4 + [1] * 4


def test_unknown_cadence_rejected() -> None:
    with pytest.raises(ValueError, match="cadence"):
        compile_action_timing({"action_beats": [{"phase": "action", "cadence": "on_4s"}]})


# --------------------------------------------------------------------------- #
# Markers
# --------------------------------------------------------------------------- #
def test_phase_markers_in_order() -> None:
    tl = compile_action_timing(strike())
    phase_markers = [(m.kind, m.frame) for m in tl.markers if m.kind in ACTION_PHASES]
    assert phase_markers == [
        ("anticipation", 0),
        ("action", 6),
        ("smear", 12),
        ("impact", 14),
        ("follow_through", 18),
        ("settle", 24),
    ]


def test_impact_markers() -> None:
    tl = compile_action_timing(strike())
    kinds = {(m.kind, m.frame) for m in tl.markers if m.beat_id == "imp"}
    assert ("impact_frame", 14) in kinds
    assert ("impact_flash", 14) in kinds
    assert ("hit_stop", 15) in kinds
    assert ("hit_stop_end", 16) in kinds
    contacts = [f.frame for f in tl.frames if f.impact_frame]
    assert contacts == [14]
    assert [f.frame for f in tl.frames if f.impact_flash] == [14]


def test_markers_sorted_by_frame() -> None:
    tl = compile_action_timing(strike())
    frames = [m.frame for m in tl.markers]
    assert frames == sorted(frames)
    assert all(m.kind in ac.MARKER_KINDS for m in tl.markers)


def test_no_flash_marker_unless_requested() -> None:
    beats = [dict(b) for b in STRIKE]
    beats[3].pop("impact_flash")
    tl = compile_action_timing({"action_beats": beats})
    assert not any(m.kind == "impact_flash" for m in tl.markers)


def test_phase_aliases() -> None:
    tl = compile_action_timing(
        {
            "action_beats": [
                {"phase": "wind_up"},
                {"action_phase": "impact_frame"},
                {"phase": "follow-through"},
            ]
        }
    )
    assert [b.phase for b in tl.beats] == ["anticipation", "impact", "follow_through"]


def test_missing_phase_defaults_to_action() -> None:
    tl = compile_action_timing({"beats": [{"beat_id": "b1"}, {"beat_id": "b2"}]})
    assert [b.phase for b in tl.beats] == ["action", "action"]


def test_unknown_phase_rejected() -> None:
    with pytest.raises(ValueError, match="phase"):
        compile_action_timing({"action_beats": [{"phase": "spin"}]})


# --------------------------------------------------------------------------- #
# Hit-stop
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("hold", [2, 3])
def test_hit_stop_inserts_held_contact_frames(hold: int) -> None:
    tl = compile_action_timing(strike(hit_stop_frames=hold))
    assert tl.total_frames == tl.source_frames + hold
    held = [f for f in tl.frames if f.hit_stop]
    assert len(held) == hold
    contact = next(f for f in tl.frames if f.impact_frame)
    assert [f.frame for f in held] == list(range(contact.frame + 1, contact.frame + 1 + hold))
    for f in held:
        assert f.held
        assert f.source_frame == contact.source_frame
        assert f.drawing_index == contact.drawing_index
        assert f.beat_id == "imp"
    after = tl.frames[contact.frame + hold + 1]
    assert after.source_frame == contact.source_frame + 1
    assert tl.beats[3].hit_stop_frames == hold


def test_no_hit_stop_by_default() -> None:
    beats = [dict(b) for b in STRIKE]
    beats[3].pop("hit_stop_frames")
    tl = compile_action_timing({"action_beats": beats})
    assert tl.total_frames == tl.source_frames
    assert not any(f.hit_stop for f in tl.frames)


@pytest.mark.parametrize("hold", [0, 1, 4, 2.0, True, "2"])
def test_invalid_hit_stop_rejected(hold: Any) -> None:
    with pytest.raises(ValueError, match="hit_stop_frames"):
        compile_action_timing(strike(hit_stop_frames=hold))


def test_hit_stop_on_non_impact_rejected() -> None:
    with pytest.raises(ValueError, match="impact"):
        compile_action_timing({"action_beats": [{"phase": "action", "hit_stop_frames": 2}]})


def test_source_frames_stay_in_order_across_hit_stop() -> None:
    tl = compile_action_timing(strike(hit_stop_frames=3))
    sources = [f.source_frame for f in tl.frames]
    assert sources == sorted(sources)
    assert set(sources) == set(range(tl.source_frames))


def test_multiple_impacts_accumulate_shift() -> None:
    tl = compile_action_timing(
        {
            "action_beats": [
                {"beat_id": "i1", "phase": "impact", "duration_frames": 2, "hit_stop_frames": 2},
                {"beat_id": "a", "phase": "action", "duration_frames": 4},
                {"beat_id": "i2", "phase": "impact", "duration_frames": 2, "hit_stop_frames": 3},
            ]
        }
    )
    assert tl.source_frames == 8
    assert tl.total_frames == 13
    assert [(b.start_frame, b.end_frame) for b in tl.beats] == [(0, 4), (4, 8), (8, 13)]
    assert [f.frame for f in tl.frames if f.impact_frame] == [0, 8]


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #
def test_accepts_beat_sheet_wrapper_and_sequence() -> None:
    beats = [dict(b) for b in STRIKE]
    a = compile_action_timing({"beat_sheet_id": "s", "beats": beats})
    b = compile_action_timing(
        {"shot_contract": {"shot_id": "shot_w", "route": "PuppetRoute", "duration_s": 2.0},
         "beat_sheet": {"beats": beats}}
    )
    c = compile_action_timing(beats)
    d = compile_action_timing({"shot_id": "shot_c", "duration_s": 2.0, "route": "PuppetRoute",
                               "beat_sheet": {"beats": beats}})
    base = compile_action_timing(strike()).to_dict()
    for tl in (a, c):
        got = tl.to_dict()
        got["shot_id"] = base["shot_id"]
        assert got == base
    assert b.shot_id == "shot_w"
    assert b.source_frames == 48
    assert d.shot_id == "shot_c"
    assert d.source_frames == 48


def test_single_beat_mapping() -> None:
    tl = compile_action_timing({"phase": "smear", "duration_frames": 3})
    assert [b.phase for b in tl.beats] == ["smear"]
    assert tl.total_frames == 3


def test_duration_s_scales_spans_proportionally() -> None:
    src = strike()
    src["duration_s"] = 2.0
    tl = compile_action_timing(src)
    assert tl.source_frames == 48
    lengths = [b.source_end - b.source_start for b in tl.beats]
    assert sum(lengths) == 48
    assert abs(lengths[0] - lengths[1]) <= 1
    assert lengths[2] < lengths[0] and lengths[3] < lengths[0]


def test_duration_frames_and_seconds_weights() -> None:
    tl = compile_action_timing(
        {"action_beats": [{"phase": "action", "duration_s": 0.5},
                          {"phase": "settle", "duration_frames": 6}]}
    )
    assert tl.source_frames == 18
    assert [(b.source_start, b.source_end) for b in tl.beats] == [(0, 12), (12, 18)]


def test_shot_id_from_beats() -> None:
    tl = compile_action_timing([{"phase": "action", "shot_id": "shot_b"}])
    assert tl.shot_id == "shot_b"


@pytest.mark.parametrize("bad", ["text", 5, None, b"x"])
def test_bad_container_type(bad: Any) -> None:
    with pytest.raises(TypeError):
        compile_action_timing(cast(Any, bad))


def test_empty_beat_list_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        compile_action_timing({"action_beats": []})


def test_non_mapping_beat_rejected() -> None:
    with pytest.raises(ValueError, match="object"):
        compile_action_timing({"action_beats": ["x"]})


def test_duplicate_beat_id_rejected() -> None:
    with pytest.raises(ValueError, match="duplicated"):
        compile_action_timing({"action_beats": [{"beat_id": "a"}, {"beat_id": "a"}]})


@pytest.mark.parametrize(
    "beat",
    [
        {"phase": "action", "duration_frames": 0},
        {"phase": "action", "duration_frames": 1.5},
        {"phase": "action", "duration_frames": True},
        {"phase": "action", "duration_s": 0},
        {"phase": "action", "duration_s": -1},
        {"phase": "action", "duration_s": math.nan},
        {"phase": "action", "duration_s": "1"},
        {"phase": 3},
        {"beat_id": ""},
    ],
)
def test_malformed_beats_rejected(beat: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        compile_action_timing({"action_beats": [beat]})


@pytest.mark.parametrize("fps", [0, -24, 23.976, True, "24"])
def test_invalid_fps_rejected(fps: Any) -> None:
    with pytest.raises(ValueError, match="fps"):
        compile_action_timing(strike(), fps=cast(Any, fps))


@pytest.mark.parametrize("duration", [0, -1.0, math.inf])
def test_invalid_duration_s_rejected(duration: float) -> None:
    src = strike()
    src["duration_s"] = duration
    with pytest.raises(ValueError, match="duration_s"):
        compile_action_timing(src)


def test_impact_only_keys_rejected_elsewhere() -> None:
    for key, value in (("impact_flash", True), ("shake_px", 3), ("shake_decay_s", 0.2),
                       ("direction_deg", 90)):
        with pytest.raises(ValueError, match="impact"):
            compile_action_timing({"action_beats": [{"phase": "action", key: value}]})


def test_impact_flash_must_be_bool() -> None:
    with pytest.raises(ValueError, match="impact_flash"):
        compile_action_timing(strike(impact_flash=1))


# --------------------------------------------------------------------------- #
# Camera shake envelope
# --------------------------------------------------------------------------- #
def test_envelope_shape_and_json_roundtrip(tmp_path: Path) -> None:
    tl = compile_action_timing(strike())
    env = tl.camera_shake_envelope
    assert set(env) == {
        "fps", "total_frames", "max_amplitude_px", "peak_amplitude_px",
        "frequency_hz", "impulses", "samples",
    }
    assert len(env["samples"]) == tl.total_frames
    text = camera_shake_envelope_json(tl)
    assert json.loads(text) == env
    out = tmp_path / "shake.json"
    out.write_text(text, encoding="utf-8")
    assert json.loads(out.read_text(encoding="utf-8")) == env
    assert camera_shake_envelope_json(compile_action_timing(strike())) == text


def test_envelope_zero_before_contact_and_peaks_at_contact() -> None:
    tl = compile_action_timing(strike(shake_px=8.0))
    samples = tl.camera_shake_envelope["samples"]
    contact = next(f.frame for f in tl.frames if f.impact_frame)
    assert all(s["amplitude_px"] == 0.0 and s["active_impacts"] == [] for s in samples[:contact])
    assert samples[contact]["dx_px"] == pytest.approx(8.0)
    assert samples[contact]["dy_px"] == pytest.approx(0.0)
    assert tl.camera_shake_envelope["peak_amplitude_px"] == pytest.approx(8.0)
    assert samples[contact]["active_impacts"] == ["imp"]


def test_envelope_decays() -> None:
    tl = compile_action_timing(strike(shake_px=8.0, shake_decay_s=0.25))
    samples = tl.camera_shake_envelope["samples"]
    contact = next(f.frame for f in tl.frames if f.impact_frame)
    tau = 0.25 * 24
    for k in range(0, 5):
        expected = 8.0 * math.exp(-k / tau) * math.cos(2.0 * math.pi * ac.SHAKE_HZ * k / 24)
        assert samples[contact + k]["dx_px"] == pytest.approx(expected, abs=1e-5)
    mags = [abs(samples[contact + k]["dx_px"]) for k in (0, 2, 4)]
    assert mags[0] > mags[1] > mags[2]


def test_envelope_direction() -> None:
    tl = compile_action_timing(strike(shake_px=5.0, direction_deg=90.0))
    contact = next(f.frame for f in tl.frames if f.impact_frame)
    sample = tl.camera_shake_envelope["samples"][contact]
    assert sample["dx_px"] == pytest.approx(0.0, abs=1e-6)
    assert sample["dy_px"] == pytest.approx(5.0)


def test_envelope_clamped_to_max_shake() -> None:
    tl = compile_action_timing(
        {"action_beats": [
            {"beat_id": "i1", "phase": "impact", "duration_frames": 1, "shake_px": 10.0},
            {"beat_id": "i2", "phase": "impact", "duration_frames": 1, "shake_px": 10.0,
             "direction_deg": 180.0},
        ]},
        max_shake_px=12.0,
    )
    env = tl.camera_shake_envelope
    assert env["max_amplitude_px"] == 12.0
    assert all(s["amplitude_px"] <= 12.0 + 1e-9 for s in env["samples"])
    assert env["samples"][1]["amplitude_px"] == pytest.approx(12.0)
    assert env["samples"][1]["active_impacts"] == ["i1", "i2"]


def test_default_max_shake_is_largest_impulse() -> None:
    tl = compile_action_timing(strike(shake_px=7.0))
    assert tl.camera_shake_envelope["max_amplitude_px"] == 7.0


def test_no_impact_means_flat_envelope() -> None:
    tl = compile_action_timing({"action_beats": [{"phase": "action"}]})
    env = tl.camera_shake_envelope
    assert env["impulses"] == []
    assert env["max_amplitude_px"] == 0.0
    assert all(s["amplitude_px"] == 0.0 for s in env["samples"])


def test_zero_shake_impact_is_inactive() -> None:
    tl = compile_action_timing(strike(shake_px=0.0))
    assert all(s["active_impacts"] == [] for s in tl.camera_shake_envelope["samples"])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"default_shake_px": -1.0},
        {"shake_decay_s": 0.0},
        {"shake_decay_s": -0.1},
        {"max_shake_px": -1.0},
        {"default_shake_px": math.nan},
    ],
)
def test_invalid_shake_options_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        compile_action_timing(strike(), **kwargs)


@pytest.mark.parametrize(
    "impact",
    [{"shake_px": -1.0}, {"shake_decay_s": 0.0}, {"direction_deg": math.inf}, {"shake_px": "x"}],
)
def test_invalid_beat_shake_rejected(impact: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        compile_action_timing(strike(**impact))


# --------------------------------------------------------------------------- #
# Serialisation, determinism, hints, hygiene
# --------------------------------------------------------------------------- #
def test_deterministic_repeat_runs() -> None:
    a = compile_action_timing(strike())
    b = compile_action_timing(strike())
    assert a.to_json() == b.to_json()


def test_to_dict_is_json_serialisable_and_detached() -> None:
    tl = compile_action_timing(strike())
    d = tl.to_dict()
    assert json.loads(tl.to_json()) == d
    d["camera_shake_envelope"]["samples"].clear()
    assert tl.camera_shake_envelope["samples"]
    assert set(d) == {"shot_id", "fps", "source_frames", "total_frames", "beats",
                      "markers", "frames", "camera_shake_envelope"}


def test_time_sec_matches_frame_over_fps() -> None:
    tl = compile_action_timing(strike(), fps=30)
    for f in tl.frames:
        assert f.time_sec == pytest.approx(f.frame / 30)
    for m in tl.markers:
        assert m.time_sec == pytest.approx(m.frame / 30)


def test_post_recipe_hints() -> None:
    tl = compile_action_timing(strike(shake_px=6.5))
    hints = post_recipe_hints(tl)
    assert hints["hit_stop"] == {"timestamp_s": pytest.approx(14 / 24), "hold_frames": 2}
    assert hints["impact_flash"] == {"timestamp_s": pytest.approx(14 / 24)}
    assert hints["camera_shake"] == {"max_shake_px": 6.5, "crop_margin_px": 7}


def test_post_recipe_hints_none_without_impact() -> None:
    tl = compile_action_timing({"action_beats": [{"phase": "action"}]})
    assert post_recipe_hints(tl) == {"hit_stop": None, "impact_flash": None, "camera_shake": None}


def test_module_is_stdlib_only_and_offline() -> None:
    tree = ast.parse(module_source())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "json", "math", "collections", "dataclasses", "typing"}


def test_sources_have_no_forbidden_literals() -> None:
    here = Path(__file__).read_text(encoding="utf-8")
    for text in (module_source(), here):
        lowered = text.lower()
        assert "/work" + "space/" not in lowered
        assert "ani" + "mpipe" not in lowered.replace("animepipe", "")
        assert "ig" + "s" not in text.split()
