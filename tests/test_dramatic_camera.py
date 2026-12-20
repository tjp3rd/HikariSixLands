"""Tests for the dramatic camera blocking compiler."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from animepipe.puppet_2d import dramatic_camera as dc
from animepipe.puppet_2d.camera_curves import CameraCurve

MODULE_PATH = Path(dc.__file__)
TEST_PATH = Path(__file__)


def shot(**kw):
    base = {"shot_id": "shot_001", "duration_s": 4.0, "fps": 24, "screen_direction": "L_to_R"}
    base.update(kw)
    return base


def test_public_symbols_exported():
    for name in dc.__all__:
        assert hasattr(dc, name)


def test_presets_present():
    assert set(dc.DRAMATIC_PRESETS) == {"dialogue", "tension", "reveal"}
    for name, preset in dc.DRAMATIC_PRESETS.items():
        assert preset.name == name
        assert preset.to_dict()["camera_curve"]["mode"] in {"slow_push", "slow_pull", "static"}
    with pytest.raises(dc.DramaticCameraError):
        dc.get_preset("combat")


@pytest.mark.parametrize("preset", ["dialogue", "tension", "reveal"])
def test_camera_curve_block_rebuilds_camera_curve(preset):
    track = dc.compile_dramatic_camera(shot(), preset)
    block = track.to_dict()["camera_curve"]
    rebuilt = CameraCurve(**block)
    assert rebuilt == track.to_camera_curve()


@pytest.mark.parametrize("preset", ["dialogue", "tension", "reveal"])
def test_frame_crops_match_camera_curves(preset):
    track = dc.compile_dramatic_camera(
        shot(resolution={"width": 1280, "height": 720}), preset
    )
    frames = track.frames()
    assert len(frames) == 96
    for f in frames:
        expected = track.camera_curve.crop_box(1280, 720, f["frame"], 96)
        assert tuple(f["crop_box"]) == expected
        left, top, right, bottom = f["crop_box"]
        assert 0 <= left < right <= 1280
        assert 0 <= top < bottom <= 720


def test_dialogue_is_slow_push_level_without_focus():
    d = dc.compile_dramatic_camera(shot(), "dialogue").to_dict()
    assert d["camera_curve"]["mode"] == "slow_push"
    assert d["camera_curve"]["zoom"] == 1.04
    assert all(f["roll_deg"] == 0.0 for f in d["frames"])
    assert all("focus" not in f for f in d["frames"])
    assert d["rack_focus"] is None
    zooms = [f["zoom"] for f in d["frames"]]
    assert zooms[0] == 1.0 and zooms[-1] == pytest.approx(1.04)
    assert zooms == sorted(zooms)


def test_default_preset_is_dialogue():
    assert dc.compile_dramatic_camera(shot()).preset == "dialogue"


def test_preset_from_shot_fields():
    assert dc.compile_dramatic_camera(shot(dramatic_preset="tension")).preset == "tension"
    assert (
        dc.compile_dramatic_camera(shot(camera_move={"dramatic_preset": "reveal"})).preset
        == "reveal"
    )
    assert dc.compile_dramatic_camera(shot(dramatic_preset="reveal"), "tension").preset == "tension"


def test_tension_dutch_ramp_monotonic():
    d = dc.compile_dramatic_camera(shot(), "tension").to_dict()
    rolls = [f["roll_deg"] for f in d["frames"]]
    assert rolls[0] == 0.0
    assert rolls[-1] == pytest.approx(6.0)
    assert rolls == sorted(rolls)
    assert d["dutch_angle"] == {"start_deg": 0.0, "end_deg": 6.0, "easing": "ease_in_out"}


def test_reveal_rack_focus_cue():
    d = dc.compile_dramatic_camera(shot(), "reveal").to_dict()
    cue = d["rack_focus"]
    assert cue["focus_from"] == "foreground" and cue["focus_to"] == "background"
    assert 0 <= cue["start_frame"] < cue["end_frame"] <= d["total_frames"] - 1
    prog = [f["focus"]["progress"] for f in d["frames"]]
    assert all(p == 0.0 for p in prog[: cue["start_frame"] + 1])
    assert all(p == 1.0 for p in prog[cue["end_frame"] :])
    assert prog == sorted(prog)
    assert all(f["roll_deg"] == 0.0 for f in d["frames"])


def test_single_frame_shot():
    d = dc.compile_dramatic_camera(shot(duration_s=0.01, fps=1), "reveal").to_dict()
    assert d["total_frames"] == 1
    assert len(d["frames"]) == 1


def test_camera_move_overrides_curve():
    d = dc.compile_dramatic_camera(
        shot(camera_move={"type": "slow_pull", "zoom_end": 1.2, "easing": "linear"}), "dialogue"
    ).to_dict()
    assert d["camera_curve"] == {
        "mode": "slow_pull",
        "easing": "linear",
        "zoom": 1.2,
        "pan_x": 0.0,
        "pan_y": 0.0,
    }
    assert d["frames"][0]["zoom"] == pytest.approx(1.2)
    assert d["frames"][-1]["zoom"] == pytest.approx(1.0)


def test_overrides_apply_and_validate():
    d = dc.compile_dramatic_camera(
        shot(), "dialogue", overrides={"dutch_end_deg": -4.0, "rack_focus": True}
    ).to_dict()
    assert d["frames"][-1]["roll_deg"] == pytest.approx(-4.0)
    assert d["rack_focus"] is not None
    for bad in (
        {"unknown": 1},
        {"dutch_end_deg": 20.0},
        {"zoom": 0.5},
        {"mode": "spin"},
        {"rack_focus": "yes"},
        {"rack_focus": True, "focus_to": "foreground"},
        {"rack_focus": True, "rack_start": 0.8, "rack_end": 0.2},
        {"dutch_easing": "bounce"},
    ):
        with pytest.raises(dc.DramaticCameraError):
            dc.compile_dramatic_camera(shot(), "dialogue", overrides=bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"duration_s": 0},
        {"duration_s": -1},
        {"duration_s": float("nan")},
        {"duration_s": "4"},
        {"fps": 0},
        {"fps": 240},
        {"fps": 23.5},
        {"screen_direction": "up"},
        {"resolution": [1920, 1080]},
        {"resolution": {"width": 0, "height": 10}},
        {"camera_move": "push"},
        {"shot_id": 5},
    ],
)
def test_invalid_shot_fields_rejected(bad):
    s = shot()
    if "duration_s" not in bad:
        pass
    s.update(bad)
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_camera(s)


def test_missing_duration_rejected():
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_camera({"shot_id": "x"})


def test_non_mapping_shot_rejected():
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_camera(["not", "a", "mapping"])


# ---------------------------------------------------------------- line of action
def test_line_of_action_same_side_ok():
    r = dc.check_line_of_action("L_to_R", "L_to_R", "cut")
    assert r["passed"] and not r["crossed"]


@pytest.mark.parametrize("transition", ["cut", None])
def test_line_of_action_flip_rejected(transition):
    with pytest.raises(dc.LineOfActionViolation, match="axis_180"):
        dc.check_line_of_action("R_to_L", "L_to_R", transition)


@pytest.mark.parametrize("transition", ["whip_pan", "camera_cross"])
def test_line_of_action_bridge_transition_allows_flip(transition):
    r = dc.check_line_of_action("R_to_L", "L_to_R", transition)
    assert r["crossed"] and r["bridge"] == transition


def test_line_of_action_neutral_rules():
    assert not dc.check_line_of_action("neutral", "L_to_R")["crossed"]
    assert not dc.check_line_of_action("R_to_L", "neutral")["crossed"]
    assert dc.check_line_of_action("R_to_L", "L_to_R", bridged=True)["bridge"] == "neutral"
    assert not dc.check_line_of_action("R_to_L")["crossed"]


def test_line_of_action_invalid_inputs():
    with pytest.raises(dc.DramaticCameraError):
        dc.check_line_of_action("sideways")
    with pytest.raises(dc.DramaticCameraError):
        dc.check_line_of_action("L_to_R", "sideways")
    with pytest.raises(dc.DramaticCameraError):
        dc.check_line_of_action("L_to_R", transition=3)
    with pytest.raises(dc.DramaticCameraError):
        dc.check_line_of_action("L_to_R", bridged="yes")


def test_compile_applies_guard():
    with pytest.raises(dc.LineOfActionViolation):
        dc.compile_dramatic_camera(
            shot(screen_direction="R_to_L", transition="cut"),
            previous_screen_direction="L_to_R",
        )
    ok = dc.compile_dramatic_camera(
        shot(screen_direction="R_to_L", transition="cut"),
        previous_screen_direction="L_to_R",
        bridged=True,
    )
    assert ok.line_of_action["bridge"] == "neutral"


def test_sequence_guard_tracks_state():
    shots = [
        shot(shot_id="a", screen_direction="L_to_R", transition="cut"),
        shot(shot_id="b", screen_direction="L_to_R", transition="cut"),
        shot(shot_id="c", screen_direction="neutral", transition="cut"),
        shot(shot_id="d", screen_direction="R_to_L", transition="cut"),
        shot(shot_id="e", screen_direction="L_to_R", transition="camera_cross"),
    ]
    tracks = dc.compile_dramatic_sequence(shots, ["dialogue", "tension", None, "reveal", None])
    assert [t.shot_id for t in tracks] == ["a", "b", "c", "d", "e"]
    assert tracks[3].line_of_action["bridge"] == "neutral"
    assert tracks[4].line_of_action["bridge"] == "camera_cross"


def test_sequence_flip_rejected_with_index():
    shots = [
        shot(shot_id="a", screen_direction="L_to_R"),
        shot(shot_id="b", screen_direction="R_to_L", transition="cut"),
    ]
    with pytest.raises(dc.LineOfActionViolation, match=r"shots\[1\]"):
        dc.compile_dramatic_sequence(shots)


def test_sequence_input_validation():
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_sequence("abc")
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_sequence([shot()], ["dialogue", "tension"])
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_sequence([shot()], "dialogue")
    with pytest.raises(dc.DramaticCameraError):
        dc.compile_dramatic_sequence([5])
    assert dc.compile_dramatic_sequence([]) == []


# ---------------------------------------------------------------- determinism / hygiene
def test_deterministic_json_roundtrip(tmp_path):
    shots = [shot(shot_id="a"), shot(shot_id="b", screen_direction="neutral")]
    first = [t.to_dict() for t in dc.compile_dramatic_sequence(shots, ["tension", "reveal"])]
    second = [t.to_dict() for t in dc.compile_dramatic_sequence(shots, ["tension", "reveal"])]
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text(json.dumps(first, sort_keys=True), encoding="utf-8")
    b.write_text(json.dumps(second, sort_keys=True), encoding="utf-8")
    assert a.read_bytes() == b.read_bytes()
    assert json.loads(a.read_text(encoding="utf-8"))[0]["schema"] == "dramatic_camera_track"


def test_sources_follow_hygiene_rules():
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        for token in ("# no" + "qa", "# type: " + "ignore", "# prag" + "ma"):
            assert token not in text
        assert "/work" + "space/" not in text
        for banned in ("ani" + "mpipe", "I" + "GS"):
            assert banned not in text
    module_text = MODULE_PATH.read_text(encoding="utf-8")
    for net in ("requests", "urllib", "http.client", "socket", "aiohttp", "httpx"):
        assert f"import {net}" not in module_text
