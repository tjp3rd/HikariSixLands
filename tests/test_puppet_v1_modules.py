"""Tests for PuppetRoute v1 modules: camera curves, Rhubarb lip-sync import and rig layers.

Covers animepipe.puppet_2d.camera_curves, animepipe.puppet_2d.lip_sync and
animepipe.puppet_2d.rig_layers. All inputs are synthetic (flat-colour PIL images,
numpy arrays and cue files written under tmp_path); everything runs offline.
"""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.performance import viseme_to_puppet
from animepipe.puppet_2d import camera_curves, lip_sync, rig_layers
from animepipe.puppet_2d.camera_curves import (
    CAMERA_EASINGS,
    CAMERA_MODES,
    CameraCurve,
    compute_frame_crop,
    ease_progress,
)
from animepipe.puppet_2d.lip_sync import (
    REST_VISEME,
    RHUBARB_VISEMES,
    MouthCue,
    cues_to_frame_shapes,
    load_rhubarb_cues,
)
from animepipe.puppet_2d.rig_layers import RigNode, compose_rig_frame

# --------------------------------------------------------------------------- #
# Camera curves
# --------------------------------------------------------------------------- #


def test_camera_constants_and_public_exports() -> None:
    assert CAMERA_MODES == ("static", "slow_push", "slow_pull", "pan", "ken_burns")
    assert CAMERA_EASINGS == ("linear", "ease_in", "ease_out", "ease_in_out")
    assert set(camera_curves.__all__) == {
        "CAMERA_EASINGS",
        "CAMERA_MODES",
        "CameraCurve",
        "compute_frame_crop",
        "ease_progress",
    }


@pytest.mark.parametrize(
    ("easing", "expected"),
    [
        ("linear", (0.0, 0.25, 0.5, 0.75, 1.0)),
        ("ease_in", (0.0, 0.0625, 0.25, 0.5625, 1.0)),
        ("ease_out", (0.0, 0.4375, 0.75, 0.9375, 1.0)),
        ("ease_in_out", (0.0, 0.15625, 0.5, 0.84375, 1.0)),
    ],
)
def test_ease_progress_known_values(easing: str, expected: tuple[float, ...]) -> None:
    got = [ease_progress(p, easing) for p in (0.0, 0.25, 0.5, 0.75, 1.0)]
    assert got == pytest.approx(expected)
    assert all(isinstance(v, float) for v in got)


def test_ease_progress_default_is_ease_in_out_and_clamps() -> None:
    assert ease_progress(0.25) == pytest.approx(ease_progress(0.25, "ease_in_out"))
    for easing in CAMERA_EASINGS:
        assert ease_progress(-3.0, easing) == 0.0
        assert ease_progress(4.0, easing) == 1.0
        samples = [ease_progress(p / 20.0, easing) for p in range(21)]
        assert samples == sorted(samples)


def test_ease_progress_accepts_numpy_scalars() -> None:
    assert ease_progress(np.float32(0.5), "linear") == pytest.approx(0.5)
    assert ease_progress(np.int64(1), "linear") == 1.0


@pytest.mark.parametrize(
    ("progress", "easing"),
    [
        (math.nan, "linear"),
        (math.inf, "linear"),
        (True, "linear"),
        ("0.5", "linear"),
        (0.5, "bounce"),
        (0.5, None),
    ],
)
def test_ease_progress_rejects_invalid_input(progress: object, easing: object) -> None:
    with pytest.raises(ValueError):
        ease_progress(progress, easing)


def test_camera_curve_defaults_and_frozen() -> None:
    curve = CameraCurve("static")
    assert (curve.easing, curve.zoom, curve.pan_x, curve.pan_y) == ("ease_in_out", 1.08, 0.0, 0.0)
    assert dataclasses.is_dataclass(curve)
    with pytest.raises(dataclasses.FrozenInstanceError):
        curve.zoom = 2.0
    assert CameraCurve("pan", zoom=np.float64(2.0)).zoom == 2.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "zoom"},
        {"mode": None},
        {"mode": "pan", "easing": "bounce"},
        {"mode": "pan", "zoom": 0.5},
        {"mode": "pan", "zoom": True},
        {"mode": "pan", "zoom": math.nan},
        {"mode": "pan", "zoom": math.inf},
        {"mode": "pan", "pan_x": math.inf},
        {"mode": "pan", "pan_y": "1"},
        {"mode": "pan", "pan_x": False},
    ],
)
def test_camera_curve_rejects_invalid_construction(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        CameraCurve(**kwargs)


def test_camera_curve_evaluate_endpoints_and_single_frame() -> None:
    curve = CameraCurve("slow_push", easing="linear")
    assert curve.evaluate(0, 5) == 0.0
    assert curve.evaluate(2, 5) == pytest.approx(0.5)
    assert curve.evaluate(4, 5) == 1.0
    assert curve.evaluate(0, 1) == 0.0
    assert curve.evaluate(np.int64(1), np.int64(3)) == pytest.approx(0.5)
    eased = CameraCurve("slow_push", easing="ease_in")
    assert eased.evaluate(1, 3) == pytest.approx(0.25)


@pytest.mark.parametrize(
    ("frame_idx", "total_frames"),
    [(0, 0), (5, 5), (-1, 5), (True, 5), (1.0, 5), (0, 1.0), (0, -2)],
)
def test_camera_curve_evaluate_rejects_bad_indices(frame_idx: object, total_frames: object) -> None:
    with pytest.raises(ValueError):
        CameraCurve("static").evaluate(frame_idx, total_frames)


@pytest.mark.parametrize(("width", "height"), [(0, 5), (5, 0), (-1, 5), (5.0, 5), (5, True)])
def test_crop_box_rejects_bad_sizes(width: object, height: object) -> None:
    with pytest.raises(ValueError):
        CameraCurve("static").crop_box(width, height, 0, 1)


def test_static_crop_is_centered_and_constant() -> None:
    curve = CameraCurve("static", zoom=2.0)
    boxes = [curve.crop_box(100, 50, i, 5) for i in range(5)]
    assert boxes == [(25, 12, 75, 37)] * 5
    assert CameraCurve("static", zoom=1.0).crop_box(100, 50, 3, 5) == (0, 0, 100, 50)
    # Odd dimensions round the extent and keep the window inside the image.
    left, top, right, bottom = CameraCurve("static", zoom=2.0).crop_box(101, 51, 0, 1)
    assert (right - left, bottom - top) == (round(101 / 2), round(51 / 2))
    assert 0 <= left < right <= 101 and 0 <= top < bottom <= 51


def test_extreme_zoom_still_yields_at_least_one_pixel() -> None:
    assert CameraCurve("static", zoom=1e9).crop_box(10, 10, 0, 1) == (4, 4, 5, 5)
    assert CameraCurve("static", zoom=1e9).crop_box(1, 1, 0, 1) == (0, 0, 1, 1)


def test_slow_push_and_pull_are_centered_and_mirrored() -> None:
    push = CameraCurve("slow_push", easing="linear", zoom=2.0)
    pull = CameraCurve("slow_pull", easing="linear", zoom=2.0)
    push_boxes = [push.crop_box(100, 100, i, 5) for i in range(5)]
    pull_boxes = [pull.crop_box(100, 100, i, 5) for i in range(5)]
    assert push_boxes[0] == (0, 0, 100, 100)
    assert push_boxes[-1] == (25, 25, 75, 75)
    assert pull_boxes == list(reversed(push_boxes))
    widths = [r - left for left, _, r, _ in push_boxes]
    assert widths == sorted(widths, reverse=True)
    for left, top, right, bottom in push_boxes:
        assert abs(left - (100 - right)) <= 1 and abs(top - (100 - bottom)) <= 1


def test_pan_default_direction_is_left_to_right_at_constant_zoom() -> None:
    curve = CameraCurve("pan", easing="linear", zoom=2.0)
    boxes = [curve.crop_box(100, 100, i, 3) for i in range(3)]
    assert boxes == [(0, 25, 50, 75), (25, 25, 75, 75), (50, 25, 100, 75)]
    assert {(r - left, b - top) for left, top, r, b in boxes} == {(50, 50)}


def test_pan_direction_follows_signs_and_relative_magnitudes() -> None:
    right_to_left = CameraCurve("pan", easing="linear", zoom=2.0, pan_x=-3.0)
    assert [right_to_left.crop_box(100, 100, i, 3) for i in range(3)] == [
        (50, 25, 100, 75),
        (25, 25, 75, 75),
        (0, 25, 50, 75),
    ]
    down = CameraCurve("pan", easing="linear", zoom=2.0, pan_y=1.0)
    assert [down.crop_box(100, 100, i, 3)[1] for i in range(3)] == [0, 25, 50]
    up_right = CameraCurve("pan", easing="linear", zoom=2.0, pan_x=1.0, pan_y=-0.5)
    boxes = [up_right.crop_box(100, 100, i, 3) for i in range(3)]
    assert boxes[0] == (0, 38, 50, 88)
    assert boxes[-1] == (50, 12, 100, 62)


def test_pan_at_zoom_one_has_no_slack_and_ignores_direction() -> None:
    curve = CameraCurve("pan", zoom=1.0, pan_x=-1.0, pan_y=1.0)
    assert [curve.crop_box(40, 30, i, 4) for i in range(4)] == [(0, 0, 40, 30)] * 4


def test_pan_modes_ignore_pan_for_non_pan_modes() -> None:
    plain = CameraCurve("slow_push", zoom=1.5)
    with_pan = CameraCurve("slow_push", zoom=1.5, pan_x=-1.0, pan_y=1.0)
    assert [plain.crop_box(80, 60, i, 6) for i in range(6)] == [
        with_pan.crop_box(80, 60, i, 6) for i in range(6)
    ]


def test_ken_burns_zooms_in_while_panning() -> None:
    curve = CameraCurve("ken_burns", easing="linear", zoom=2.0)
    boxes = [curve.crop_box(100, 100, i, 5) for i in range(5)]
    assert boxes[0] == (0, 0, 100, 100)
    assert boxes[-1] == (50, 25, 100, 75)
    widths = [r - left for left, _, r, _ in boxes]
    assert widths == sorted(widths, reverse=True)
    lefts = [left for left, _, _, _ in boxes]
    assert lefts == sorted(lefts)


@pytest.mark.parametrize("mode", CAMERA_MODES)
@pytest.mark.parametrize("easing", CAMERA_EASINGS)
def test_all_crops_stay_within_source_bounds(mode: str, easing: str) -> None:
    curve = CameraCurve(mode, easing=easing, zoom=1.5, pan_x=-0.7, pan_y=0.3)
    for width, height in ((37, 23), (1, 1), (1920, 1080), (5, 400)):
        for i in range(24):
            box = curve.crop_box(width, height, i, 24)
            assert len(box) == 4
            assert all(isinstance(v, int) for v in box)
            left, top, right, bottom = box
            assert 0 <= left < right <= width
            assert 0 <= top < bottom <= height


def test_camera_curves_are_deterministic() -> None:
    a = CameraCurve("ken_burns", zoom=1.3, pan_y=-1.0)
    b = CameraCurve("ken_burns", zoom=1.3, pan_y=-1.0)
    assert [a.crop_box(320, 180, i, 30) for i in range(30)] == [
        b.crop_box(320, 180, i, 30) for i in range(30)
    ]


def test_compute_frame_crop_matches_default_camera_curve() -> None:
    for mode in CAMERA_MODES:
        for i in range(7):
            assert compute_frame_crop(100, 50, i, 7, mode) == CameraCurve(mode).crop_box(
                100, 50, i, 7
            )
    assert compute_frame_crop(100, 50, 1, 7, "pan", easing="linear", zoom=2.0) == CameraCurve(
        "pan", easing="linear", zoom=2.0
    ).crop_box(100, 50, 1, 7)
    with pytest.raises(ValueError):
        compute_frame_crop(100, 50, 0, 7, "nope")


# --------------------------------------------------------------------------- #
# Lip sync (Rhubarb cue import)
# --------------------------------------------------------------------------- #


def _write_json_cues(path: Path, cues: list[dict[str, object]]) -> Path:
    path.write_text(json.dumps({"mouthCues": cues}), encoding="utf-8")
    return path


def test_lip_sync_constants_and_exports() -> None:
    assert RHUBARB_VISEMES == ("A", "B", "C", "D", "E", "F", "G", "H", "X")
    assert REST_VISEME == "X"
    assert set(lip_sync.__all__) == {
        "REST_VISEME",
        "RHUBARB_VISEMES",
        "MouthCue",
        "cues_to_frame_shapes",
        "load_rhubarb_cues",
    }


def test_mouth_cue_is_frozen() -> None:
    cue = MouthCue(0.0, 0.5, "A")
    with pytest.raises(dataclasses.FrozenInstanceError):
        cue.viseme = "B"


def test_load_json_cues_sorted_normalised_and_string_times(tmp_path: Path) -> None:
    path = _write_json_cues(
        tmp_path / "cues.json",
        [
            {"start": "0.1", "end": "0.5", "value": " d "},
            {"start": 0.0, "end": 0.1, "value": "x"},
        ],
    )
    assert load_rhubarb_cues(path) == [MouthCue(0.0, 0.1, "X"), MouthCue(0.1, 0.5, "D")]
    assert load_rhubarb_cues(str(path)) == load_rhubarb_cues(path)


def test_load_json_accepts_bom_and_empty_cue_list(tmp_path: Path) -> None:
    path = tmp_path / "bom.json"
    path.write_text('\ufeff{"mouthCues": []}', encoding="utf-8")
    assert load_rhubarb_cues(path) == []


def test_load_tsv_cues_end_at_next_start_and_last_is_open(tmp_path: Path) -> None:
    path = tmp_path / "cues.tsv"
    path.write_text("0.0\tX\n# comment\n\n0.5 B\n0.25\tD\n", encoding="utf-8")
    cues = load_rhubarb_cues(path)
    assert cues == [
        MouthCue(0.0, 0.25, "X"),
        MouthCue(0.25, 0.5, "D"),
        MouthCue(0.5, math.inf, "B"),
    ]
    # Format detection is content based, so the extension does not matter.
    renamed = tmp_path / "cues_as_json.json"
    renamed.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    assert load_rhubarb_cues(renamed) == cues
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    assert load_rhubarb_cues(empty) == []


def test_load_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_rhubarb_cues(tmp_path / "missing.json")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"mouthCues": [', "Invalid Rhubarb JSON"),
        ('{"x": 1}', "mouthCues"),
        ('{"mouthCues": [1]}', "must be an object"),
        ('{"mouthCues": [{"start": 0}]}', "missing 'end'"),
        ('{"mouthCues": [{"start": 1, "end": 0, "value": "A"}]}', "before"),
        ('{"mouthCues": [{"start": true, "end": 1, "value": "A"}]}', "must be a number"),
        ('{"mouthCues": [{"start": null, "end": 1, "value": "A"}]}', "must be a number"),
        ('{"mouthCues": [{"start": 0, "end": 1, "value": "Z"}]}', "unknown viseme"),
        ('{"mouthCues": [{"start": 0, "end": 1, "value": 3}]}', "viseme string"),
        ("[]", "start<TAB>value"),
        ("0.0 X Y", "start<TAB>value"),
        ("abc\tX", "must be a number"),
        ("-1 X", "non-negative"),
        ("nan X", "non-negative"),
        ("0 Z", "unknown viseme"),
    ],
)
def test_load_rejects_malformed_content(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "bad.dat"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_rhubarb_cues(path)


def test_frames_sample_start_time_and_half_open_intervals() -> None:
    cues = [MouthCue(0.0, 0.5, "A"), MouthCue(0.5, 1.0, "D")]
    # fps 4 -> frame times 0, .25, .5, .75, 1.0; the cue ending at .5 hands off to D.
    assert cues_to_frame_shapes(cues, 4, 5, collapse_to_3shape=False) == [
        "A",
        "A",
        "D",
        "D",
        "X",
    ]


def test_uncovered_frames_use_rest_viseme() -> None:
    assert cues_to_frame_shapes([MouthCue(0.5, 1.0, "D")], 4, 3, collapse_to_3shape=False) == [
        "X",
        "X",
        "D",
    ]
    assert cues_to_frame_shapes([], 24, 3) == ["closed", "closed", "closed"]
    assert cues_to_frame_shapes([], 24, 0) == []


def test_latest_starting_cue_wins_on_overlap() -> None:
    cues = [MouthCue(0.0, 1.0, "A"), MouthCue(0.25, 0.5, "D")]
    assert cues_to_frame_shapes(cues, 4, 5, collapse_to_3shape=False) == [
        "A",
        "D",
        "A",
        "A",
        "X",
    ]


def test_unsorted_input_cues_and_zero_length_cues() -> None:
    cues = [MouthCue(0.5, 1.0, "D"), MouthCue(0.0, 0.5, "A")]
    assert cues_to_frame_shapes(cues, 4, 4, collapse_to_3shape=False) == ["A", "A", "D", "D"]
    assert cues_to_frame_shapes([MouthCue(0.5, 0.5, "D")], 4, 5, collapse_to_3shape=False) == [
        "X"
    ] * 5


def test_open_ended_tsv_cue_covers_remaining_frames(tmp_path: Path) -> None:
    path = tmp_path / "open.tsv"
    path.write_text("0.0\tX\n0.5\tD\n", encoding="utf-8")
    cues = load_rhubarb_cues(path)
    assert cues_to_frame_shapes(cues, 4, 6, collapse_to_3shape=False) == [
        "X",
        "X",
        "D",
        "D",
        "D",
        "D",
    ]
    assert cues_to_frame_shapes([MouthCue(0.0, math.inf, "D")], 4, 3) == ["open"] * 3


def test_collapse_to_three_shapes_matches_registry() -> None:
    cues = [MouthCue(i * 0.1, (i + 1) * 0.1, code) for i, code in enumerate(RHUBARB_VISEMES)]
    raw = cues_to_frame_shapes(cues, 10, len(RHUBARB_VISEMES), collapse_to_3shape=False)
    collapsed = cues_to_frame_shapes(cues, 10, len(RHUBARB_VISEMES))
    assert raw == list(RHUBARB_VISEMES)
    assert collapsed == [viseme_to_puppet(code) for code in raw]
    assert set(collapsed) <= {"closed", "half", "open"}
    assert collapsed[0] == "closed" and collapsed[3] == "open" and collapsed[-1] == "closed"


def test_cue_visemes_are_case_insensitive_in_frame_shapes() -> None:
    assert cues_to_frame_shapes((MouthCue(0.0, 1.0, " d "),), 4, 2, collapse_to_3shape=False) == [
        "D",
        "D",
    ]


@pytest.mark.parametrize(
    ("kwargs", "exc"),
    [
        ({"cues": "x"}, TypeError),
        ({"fps": True}, TypeError),
        ({"fps": "4"}, TypeError),
        ({"fps": 0}, ValueError),
        ({"fps": -4}, ValueError),
        ({"fps": math.inf}, ValueError),
        ({"fps": math.nan}, ValueError),
        ({"total_frames": True}, TypeError),
        ({"total_frames": 1.5}, TypeError),
        ({"total_frames": -1}, ValueError),
        ({"collapse_to_3shape": 1}, TypeError),
        ({"cues": [(0, 1, "A")]}, TypeError),
        ({"cues": [MouthCue(0.0, 1.0, "Z")]}, ValueError),
        ({"cues": [MouthCue(1.0, 0.0, "A")]}, ValueError),
        ({"cues": [MouthCue(0.0, math.nan, "A")]}, ValueError),
        ({"cues": [MouthCue(0.0, -math.inf, "A")]}, ValueError),
        ({"cues": [MouthCue(-0.1, 1.0, "A")]}, ValueError),
    ],
)
def test_cues_to_frame_shapes_rejects_invalid_arguments(
    kwargs: dict[str, object], exc: type[Exception]
) -> None:
    args: dict[str, object] = {"cues": [], "fps": 4, "total_frames": 2}
    args.update(kwargs)
    with pytest.raises(exc):
        cues_to_frame_shapes(**args)


# --------------------------------------------------------------------------- #
# Rig layers
# --------------------------------------------------------------------------- #

RED = (255, 0, 0, 255)
GREEN = (0, 255, 0, 255)
BLUE = (0, 0, 255, 255)


def _solid(width: int, height: int, color: tuple[int, ...], mode: str = "RGBA") -> Image.Image:
    return Image.new(mode, (width, height), color)


def _rgba(img: Image.Image) -> np.ndarray:
    return np.asarray(img, dtype=np.uint8)


def _opaque_points(img: Image.Image) -> set[tuple[int, int]]:
    ys, xs = np.nonzero(_rgba(img)[..., 3] > 127)
    return {(int(x), int(y)) for x, y in zip(xs, ys, strict=True)}


def _points_where(img: Image.Image, channel: int) -> set[tuple[int, int]]:
    arr = _rgba(img)
    mask = (arr[..., channel] > 127) & (arr[..., 3] > 127)
    ys, xs = np.nonzero(mask)
    return {(int(x), int(y)) for x, y in zip(xs, ys, strict=True)}


def _rect(x0: int, y0: int, width: int, height: int) -> set[tuple[int, int]]:
    return {(x, y) for x in range(x0, x0 + width) for y in range(y0, y0 + height)}


def test_rig_exports_and_node_defaults() -> None:
    assert set(rig_layers.__all__) == {"RigNode", "compose_rig_frame"}
    node = RigNode("body", _solid(2, 2, RED))
    assert node.parent is None
    assert node.pivot == (0.0, 0.0) and node.offset == (0.0, 0.0)
    assert node.z_order == 0 and node.breath_amp_px == 0.0 and node.breath_hz == 0.25


def test_empty_rig_is_fully_transparent() -> None:
    img = compose_rig_frame((6, 4), [], None, 0, 24)
    assert img.mode == "RGBA" and img.size == (6, 4)
    assert int(_rgba(img).sum()) == 0


def test_root_offset_places_pivot_on_canvas() -> None:
    node = RigNode("body", _solid(4, 4, RED), offset=(10, 10))
    img = compose_rig_frame((32, 32), [node], None, 0, 24)
    assert img.mode == "RGBA" and img.size == (32, 32)
    assert _opaque_points(img) == _rect(10, 10, 4, 4)
    assert tuple(_rgba(img)[11, 11]) == RED
    assert tuple(_rgba(img)[0, 0]) == (0, 0, 0, 0)


def test_dx_dy_translate_node() -> None:
    node = RigNode("body", _solid(4, 4, RED))
    img = compose_rig_frame((16, 16), [node], {"body": {"dx": 3, "dy": 5}}, 0, 24)
    assert _opaque_points(img) == _rect(3, 5, 4, 4)


def test_scale_acts_around_node_pivot() -> None:
    node = RigNode("body", _solid(4, 4, RED), offset=(10, 10))
    img = compose_rig_frame((32, 32), [node], {"body": {"scale": 2}}, 0, 24)
    assert _opaque_points(img) == _rect(10, 10, 8, 8)


def test_positive_rotation_is_clockwise_around_pivot() -> None:
    # A 4x2 bar whose pivot is its left-middle point; rotating +90 deg (clockwise,
    # y down) swings the bar to point straight down from the pivot.
    bar = RigNode("bar", _solid(4, 2, RED), pivot=(0, 1), offset=(10, 10))
    flat = compose_rig_frame((24, 24), [bar], None, 0, 24)
    assert _opaque_points(flat) == _rect(10, 9, 4, 2)
    turned = compose_rig_frame((24, 24), [bar], {"bar": {"rot_deg": 90}}, 0, 24)
    assert _opaque_points(turned) == _rect(9, 10, 2, 4)


def _body_and_arm() -> list[RigNode]:
    body = RigNode("body", _solid(10, 10, RED), pivot=(5, 5), offset=(16, 16))
    arm = RigNode("arm", _solid(2, 8, GREEN), parent="body", pivot=(1, 0), offset=(4, 0), z_order=1)
    return [body, arm]


def test_child_attaches_at_parent_pivot_plus_offset() -> None:
    img = compose_rig_frame((32, 32), _body_and_arm(), None, 0, 24)
    assert _opaque_points(img) == _rect(11, 11, 10, 10) | _rect(19, 16, 2, 8)
    assert _points_where(img, 1) == _rect(19, 16, 2, 8)


def test_parent_rotation_carries_children() -> None:
    img = compose_rig_frame((32, 32), _body_and_arm(), {"body": {"rot_deg": 90}}, 0, 24)
    # The arm hangs down from a point right of the body pivot; a clockwise quarter turn
    # swings it to the left.
    assert _points_where(img, 1) == _rect(8, 19, 8, 2)
    assert _rect(11, 11, 10, 10) <= _opaque_points(img)


def test_breathing_bob_is_sinusoidal_and_moves_descendants() -> None:
    node = RigNode("b", _solid(4, 4, BLUE), offset=(10, 10), breath_amp_px=4, breath_hz=1)
    tops = [min(y for _, y in _opaque_points(compose_rig_frame((32, 32), [node], None, f, 4)))
            for f in range(5)]
    assert tops == [10, 14, 10, 6, 10]

    nodes = _body_and_arm()
    nodes[0].breath_amp_px = 4
    nodes[0].breath_hz = 1
    still = _points_where(compose_rig_frame((32, 32), nodes, None, 0, 4), 1)
    quarter = _points_where(compose_rig_frame((32, 32), nodes, None, 1, 4), 1)
    assert still == _rect(19, 16, 2, 8)
    assert quarter == _rect(19, 20, 2, 8)


def test_zero_breath_amplitude_disables_bob_even_with_bad_frequency() -> None:
    node = RigNode("b", _solid(4, 4, BLUE), offset=(2, 2), breath_amp_px=0, breath_hz=math.nan)
    assert _opaque_points(compose_rig_frame((8, 8), [node], None, 3, 24)) == _rect(2, 2, 4, 4)


def test_z_order_controls_draw_order_and_ties_keep_input_order() -> None:
    red = RigNode("r", _solid(4, 4, RED), z_order=0)
    blue_over = RigNode("b", _solid(4, 4, (0, 0, 255, 128)), z_order=1)
    blue_under = RigNode("b", _solid(4, 4, (0, 0, 255, 128)), z_order=-1)
    assert tuple(_rgba(compose_rig_frame((4, 4), [red, blue_over], None, 0, 24))[1, 1]) == (
        127,
        0,
        128,
        255,
    )
    assert tuple(_rgba(compose_rig_frame((4, 4), [red, blue_under], None, 0, 24))[1, 1]) == RED
    blue = RigNode("b", _solid(4, 4, BLUE))
    assert tuple(_rgba(compose_rig_frame((4, 4), [red, blue], None, 0, 24))[1, 1]) == BLUE
    assert tuple(_rgba(compose_rig_frame((4, 4), [blue, red], None, 0, 24))[1, 1]) == RED


def test_semi_transparent_layer_keeps_straight_colour() -> None:
    node = RigNode("s", _solid(4, 4, (200, 100, 50, 128)), offset=(2, 2))
    assert tuple(_rgba(compose_rig_frame((8, 8), [node], None, 0, 24))[3, 3]) == (200, 100, 50, 128)


def test_transparent_top_layer_does_not_hide_lower_layer() -> None:
    red = RigNode("r", _solid(4, 4, RED))
    clear = RigNode("t", _solid(4, 4, (0, 0, 0, 0)), z_order=5)
    assert tuple(_rgba(compose_rig_frame((4, 4), [red, clear], None, 0, 24))[1, 1]) == RED


@pytest.mark.parametrize(
    ("mode", "color", "expected"),
    [("RGB", (10, 20, 30), (10, 20, 30, 255)), ("L", 77, (77, 77, 77, 255))],
)
def test_non_rgba_layer_images_are_converted(
    mode: str, color: object, expected: tuple[int, int, int, int]
) -> None:
    node = RigNode("g", _solid(4, 4, color, mode))
    assert tuple(_rgba(compose_rig_frame((4, 4), [node], None, 0, 24))[1, 1]) == expected


def test_layer_partly_off_canvas_is_clipped() -> None:
    node = RigNode("a", _solid(4, 4, RED), offset=(-2, -2))
    assert _opaque_points(compose_rig_frame((8, 8), [node], None, 0, 24)) == _rect(0, 0, 2, 2)


def test_compose_is_deterministic_and_accepts_integral_float_canvas() -> None:
    nodes = _body_and_arm()
    tf = {"arm": {"rot_deg": 17.5, "scale": 1.3}}
    a = compose_rig_frame((32, 32), nodes, tf, 5, 24)
    b = compose_rig_frame((32, 32), _body_and_arm(), tf, 5, 24)
    assert a.tobytes() == b.tobytes()
    assert compose_rig_frame((8.0, 8.0), [], None, 0, 24).size == (8, 8)


def _rig_error_cases() -> dict[str, object]:
    def n() -> RigNode:
        return RigNode("a", _solid(4, 4, RED))

    return {
        "dup": lambda: compose_rig_frame((8, 8), [n(), RigNode("a", _solid(2, 2, RED))], None, 0, 24),
        "notnode": lambda: compose_rig_frame((8, 8), ["a"], None, 0, 24),
        "emptyname": lambda: compose_rig_frame((8, 8), [RigNode("", _solid(2, 2, RED))], None, 0, 24),
        "noname": lambda: compose_rig_frame(
            (8, 8), [RigNode(None, _solid(2, 2, RED))], None, 0, 24
        ),
        "img": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", np.zeros((2, 2, 4)))], None, 0, 24
        ),
        "unknownparent": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", _solid(2, 2, RED), parent="zz")], None, 0, 24
        ),
        "selfparent": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", _solid(2, 2, RED), parent="a")], None, 0, 24
        ),
        "cycle": lambda: compose_rig_frame(
            (8, 8),
            [
                RigNode("a", _solid(2, 2, RED), parent="b"),
                RigNode("b", _solid(2, 2, RED), parent="a"),
            ],
            None,
            0,
            24,
        ),
        "unknowntf": lambda: compose_rig_frame((8, 8), [n()], {"zz": {}}, 0, 24),
        "tfnotmap": lambda: compose_rig_frame((8, 8), [n()], {"a": [1]}, 0, 24),
        "tflist": lambda: compose_rig_frame((8, 8), [n()], [], 0, 24),
        "tfkey": lambda: compose_rig_frame((8, 8), [n()], {"a": {"rot": 1}}, 0, 24),
        "tfnan": lambda: compose_rig_frame((8, 8), [n()], {"a": {"dx": math.nan}}, 0, 24),
        "tfbool": lambda: compose_rig_frame((8, 8), [n()], {"a": {"dy": True}}, 0, 24),
        "tfnegscale": lambda: compose_rig_frame((8, 8), [n()], {"a": {"scale": -1}}, 0, 24),
        "tfzeroscale": lambda: compose_rig_frame((8, 8), [n()], {"a": {"scale": 0}}, 0, 24),
        "frameneg": lambda: compose_rig_frame((8, 8), [n()], None, -1, 24),
        "framebool": lambda: compose_rig_frame((8, 8), [n()], None, True, 24),
        "framefloat": lambda: compose_rig_frame((8, 8), [n()], None, 1.0, 24),
        "fps0": lambda: compose_rig_frame((8, 8), [n()], None, 0, 0),
        "fpsneg": lambda: compose_rig_frame((8, 8), [n()], None, 0, -24),
        "fpsnan": lambda: compose_rig_frame((8, 8), [n()], None, 0, math.nan),
        "fpsstr": lambda: compose_rig_frame((8, 8), [n()], None, 0, "24"),
        "cszero": lambda: compose_rig_frame((0, 8), [n()], None, 0, 24),
        "csfrac": lambda: compose_rig_frame((4.5, 4), [n()], None, 0, 24),
        "csthree": lambda: compose_rig_frame((8, 8, 8), [n()], None, 0, 24),
        "csstr": lambda: compose_rig_frame("88", [n()], None, 0, 24),
        "pivot": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", _solid(2, 2, RED), pivot=(1,))], None, 0, 24
        ),
        "offsetinf": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", _solid(2, 2, RED), offset=(math.inf, 0))], None, 0, 24
        ),
        "ampnan": lambda: compose_rig_frame(
            (8, 8), [RigNode("a", _solid(2, 2, RED), breath_amp_px=math.nan)], None, 0, 24
        ),
        "hznan": lambda: compose_rig_frame(
            (8, 8),
            [RigNode("a", _solid(2, 2, RED), breath_amp_px=1, breath_hz=math.nan)],
            None,
            0,
            24,
        ),
    }


@pytest.mark.parametrize("case", sorted(_rig_error_cases()))
def test_compose_rig_frame_rejects_invalid_input(case: str) -> None:
    call = _rig_error_cases()[case]
    with pytest.raises(ValueError):
        call()
