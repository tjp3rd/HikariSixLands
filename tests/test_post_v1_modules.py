"""Tests for post/effects.py (Slice 13) and post/timeline.py (Slice 14).

All inputs are synthetic (flat colours, gradients, seeded noise). Offline and
deterministic: no network, no external files beyond tmp_path saves.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from PIL import Image

from animepipe.post import effects, timeline
from animepipe.post.effects import (
    apply_dark_fantasy_vignette,
    apply_motion_blur,
    apply_seeded_grain,
    apply_speed_lines,
)
from animepipe.post.timeline import (
    TimelineError,
    export_cmx3600_edl,
    export_srt_subtitles,
    validate_timeline_contiguous,
)

W, H = 96, 64


def flat(mode: str = "RGB", color=(100, 120, 140), size=(W, H)) -> Image.Image:
    fill = (*color, 200) if mode == "RGBA" else color
    return Image.new(mode, size, fill)


def noise_image(mode: str = "RGB", seed: int = 3, size=(W, H)) -> Image.Image:
    rng = np.random.default_rng(seed)
    chans = 4 if mode == "RGBA" else 3
    arr = rng.integers(0, 256, size=(size[1], size[0], chans), dtype=np.uint8)
    return Image.fromarray(arr, mode=mode)


def arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img, dtype=np.int64)


def rgb_of(img: Image.Image) -> np.ndarray:
    return arr(img)[..., :3]


ALL_EFFECTS = [
    lambda im: apply_speed_lines(im, 7),
    lambda im: apply_motion_blur(im, 25.0, 4),
    lambda im: apply_dark_fantasy_vignette(im, 0.6),
    lambda im: apply_seeded_grain(im, 11, 6.0),
]


# --------------------------------------------------------------------------- effects: shared


def test_effects_public_symbols():
    assert effects.__all__ == [
        "apply_speed_lines",
        "apply_motion_blur",
        "apply_dark_fantasy_vignette",
        "apply_seeded_grain",
    ]


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("effect", ALL_EFFECTS)
def test_effects_preserve_size_mode_and_do_not_mutate_input(mode, effect):
    src = noise_image(mode)
    before = arr(src).copy()
    out = effect(src)
    assert isinstance(out, Image.Image)
    assert out is not src
    assert out.size == src.size
    assert out.mode == mode
    np.testing.assert_array_equal(arr(src), before)


@pytest.mark.parametrize("effect", ALL_EFFECTS)
def test_effects_leave_alpha_untouched(effect):
    src = noise_image("RGBA", seed=5)
    out = effect(src)
    np.testing.assert_array_equal(arr(out)[..., 3], arr(src)[..., 3])


@pytest.mark.parametrize("effect", ALL_EFFECTS)
def test_effects_rgb_and_rgba_colour_channels_match(effect):
    rgb = noise_image("RGB", seed=9)
    rgba = noise_image("RGB", seed=9).convert("RGBA")
    np.testing.assert_array_equal(rgb_of(effect(rgb)), rgb_of(effect(rgba)))


@pytest.mark.parametrize("effect", ALL_EFFECTS)
@pytest.mark.parametrize("size", [(1, 1), (1, 7), (7, 1), (2, 3)])
def test_effects_handle_tiny_images(effect, size):
    src = flat(size=size)
    out = effect(src)
    assert out.size == size and out.mode == "RGB"


@pytest.mark.parametrize("bad", [None, "not an image", np.zeros((4, 4, 3), dtype=np.uint8), 5])
def test_effects_reject_non_image(bad):
    for call in (
        lambda: apply_speed_lines(bad, 1),
        lambda: apply_motion_blur(bad, 0),
        lambda: apply_dark_fantasy_vignette(bad),
        lambda: apply_seeded_grain(bad, 1),
    ):
        with pytest.raises(ValueError, match="PIL"):
            call()


@pytest.mark.parametrize("mode", ["L", "P", "LA", "1", "CMYK"])
def test_effects_reject_unsupported_modes(mode):
    src = Image.new(mode, (8, 8))
    for call in (
        lambda: apply_speed_lines(src, 1),
        lambda: apply_motion_blur(src, 0),
        lambda: apply_dark_fantasy_vignette(src),
        lambda: apply_seeded_grain(src, 1),
    ):
        with pytest.raises(ValueError, match="mode"):
            call()


# --------------------------------------------------------------------------- effects: speed lines


def test_speed_lines_deterministic_for_same_seed():
    src = noise_image()
    a = apply_speed_lines(src, 42)
    b = apply_speed_lines(src, 42)
    assert a.tobytes() == b.tobytes()


def test_speed_lines_seed_changes_pattern():
    src = flat()
    a = arr(apply_speed_lines(src, 1))
    b = arr(apply_speed_lines(src, 2))
    assert not np.array_equal(a, b)


def test_speed_lines_accept_negative_seed_reproducibly():
    src = flat()
    assert apply_speed_lines(src, -5).tobytes() == apply_speed_lines(src, -5).tobytes()


def test_speed_lines_density_zero_returns_unchanged_copy():
    src = noise_image("RGBA")
    out = apply_speed_lines(src, 1, density=0.0)
    assert out is not src
    assert out.tobytes() == src.tobytes()


def test_speed_lines_add_bright_lines():
    src = flat()
    diff = rgb_of(apply_speed_lines(src, 3, density=1.0)) - rgb_of(src)
    assert diff.max() > 0
    assert diff.min() == 0  # speed lines only brighten


def test_speed_lines_keep_central_region_clear():
    src = flat()
    out = rgb_of(apply_speed_lines(src, 3, density=1.0))
    ys = np.arange(H) - (H - 1) / 2.0
    xs = np.arange(W) - (W - 1) / 2.0
    yy, xx = np.meshgrid(ys, xs, indexing="ij")
    radius = np.hypot(yy, xx) / math.hypot((H - 1) / 2.0, (W - 1) / 2.0)
    center = radius <= 0.3
    np.testing.assert_array_equal(out[center], np.broadcast_to(rgb_of(src)[center], out[center].shape))


@pytest.mark.parametrize("density", [-0.01, 1.01])
def test_speed_lines_density_out_of_range(density):
    with pytest.raises(ValueError, match="density"):
        apply_speed_lines(flat(), 1, density=density)


@pytest.mark.parametrize("density", [True, "0.5", None, float("nan"), float("inf")])
def test_speed_lines_density_bad_type(density):
    with pytest.raises(ValueError, match="density"):
        apply_speed_lines(flat(), 1, density=density)


@pytest.mark.parametrize("seed", [True, 1.5, "3", None, -(2**63) - 1])
def test_speed_lines_bad_seed(seed):
    with pytest.raises(ValueError, match="seed"):
        apply_speed_lines(flat(), seed)


# --------------------------------------------------------------------------- effects: motion blur


@pytest.mark.parametrize("angle", [0.0, 45.0, 90.0, 200.0])
def test_motion_blur_radius_zero_is_identity(angle):
    src = noise_image("RGBA")
    out = apply_motion_blur(src, angle, radius=0)
    assert out.tobytes() == src.tobytes()


def test_motion_blur_flat_image_stays_flat():
    src = flat()
    out = apply_motion_blur(src, 33.0, radius=6)
    np.testing.assert_array_equal(arr(out), arr(src))


def test_motion_blur_horizontal_spreads_a_vertical_line():
    data = np.zeros((H, W, 3), dtype=np.uint8)
    data[:, W // 2] = 255
    src = Image.fromarray(data, mode="RGB")
    row = rgb_of(apply_motion_blur(src, 0.0, radius=4))[H // 2, :, 0]
    lit = np.flatnonzero(row)
    assert len(lit) > 1
    assert lit.max() - lit.min() <= 2 * 4 + 1
    assert row[W // 2] < 255


def test_motion_blur_vertical_does_not_spread_horizontally():
    data = np.zeros((H, W, 3), dtype=np.uint8)
    data[:, W // 2] = 255
    src = Image.fromarray(data, mode="RGB")
    out = rgb_of(apply_motion_blur(src, 90.0, radius=4))
    np.testing.assert_array_equal(out, arr(src))


def test_motion_blur_angle_wraps_modulo_360():
    src = noise_image()
    a = apply_motion_blur(src, 30.0, radius=3)
    b = apply_motion_blur(src, 390.0, radius=3)
    c = apply_motion_blur(src, -330.0, radius=3)
    assert a.tobytes() == b.tobytes() == c.tobytes()


def test_motion_blur_is_deterministic():
    src = noise_image()
    assert apply_motion_blur(src, 17.5, 5).tobytes() == apply_motion_blur(src, 17.5, 5).tobytes()


@pytest.mark.parametrize("radius", [-1, 2.5, True, "3", None])
def test_motion_blur_bad_radius(radius):
    with pytest.raises(ValueError, match="radius"):
        apply_motion_blur(flat(), 0.0, radius=radius)


@pytest.mark.parametrize("angle", [True, "0", None, float("nan"), float("inf")])
def test_motion_blur_bad_angle(angle):
    with pytest.raises(ValueError, match="angle_deg"):
        apply_motion_blur(flat(), angle)


# --------------------------------------------------------------------------- effects: vignette


def test_vignette_strength_zero_is_identity():
    src = noise_image("RGBA")
    assert apply_dark_fantasy_vignette(src, 0.0).tobytes() == src.tobytes()


def test_vignette_keeps_center_and_darkens_corners_only():
    src = flat()
    base = rgb_of(src)
    out = rgb_of(apply_dark_fantasy_vignette(src, 1.0))
    np.testing.assert_array_equal(out[H // 2, W // 2], base[H // 2, W // 2])
    for corner in ((0, 0), (0, W - 1), (H - 1, 0), (H - 1, W - 1)):
        np.testing.assert_array_equal(out[corner], [0, 0, 0])
    assert np.all(out <= base)  # never lightens / adds haze
    # clear central region (radius <= 0.35) untouched
    ys = np.arange(H) - (H - 1) / 2.0
    xs = np.arange(W) - (W - 1) / 2.0
    yy, xx = np.meshgrid(ys, xs, indexing="ij")
    radius = np.hypot(yy, xx) / math.hypot((H - 1) / 2.0, (W - 1) / 2.0)
    clear = radius <= 0.35
    np.testing.assert_array_equal(out[clear], base[clear])


def test_vignette_stronger_strength_is_darker_at_edge():
    src = flat()
    weak = rgb_of(apply_dark_fantasy_vignette(src, 0.3))[0, 0].sum()
    strong = rgb_of(apply_dark_fantasy_vignette(src, 0.8))[0, 0].sum()
    assert strong < weak < rgb_of(src)[0, 0].sum()


@pytest.mark.parametrize("strength", [-0.1, 1.1])
def test_vignette_strength_out_of_range(strength):
    with pytest.raises(ValueError, match="strength"):
        apply_dark_fantasy_vignette(flat(), strength)


@pytest.mark.parametrize("strength", [True, "0.5", None, float("nan")])
def test_vignette_bad_strength(strength):
    with pytest.raises(ValueError, match="strength"):
        apply_dark_fantasy_vignette(flat(), strength)


# --------------------------------------------------------------------------- effects: grain


def test_grain_sigma_zero_is_identity():
    src = noise_image("RGBA")
    assert apply_seeded_grain(src, 4, sigma=0.0).tobytes() == src.tobytes()


def test_grain_deterministic_per_seed():
    src = flat()
    assert apply_seeded_grain(src, 8).tobytes() == apply_seeded_grain(src, 8).tobytes()
    assert apply_seeded_grain(src, 8).tobytes() != apply_seeded_grain(src, 9).tobytes()


def test_grain_is_monochrome():
    src = flat(color=(128, 128, 128))
    out = rgb_of(apply_seeded_grain(src, 2, sigma=10.0))
    np.testing.assert_array_equal(out[..., 0], out[..., 1])
    np.testing.assert_array_equal(out[..., 1], out[..., 2])
    assert out[..., 0].std() > 0


def test_grain_sigma_controls_spread():
    src = flat(color=(128, 128, 128))
    low = (rgb_of(apply_seeded_grain(src, 2, sigma=2.0)) - 128).std()
    high = (rgb_of(apply_seeded_grain(src, 2, sigma=12.0)) - 128).std()
    assert high > low * 3


def test_grain_clips_to_valid_range():
    white = flat(color=(255, 255, 255))
    black = flat(color=(0, 0, 0))
    for src in (white, black):
        out = arr(apply_seeded_grain(src, 1, sigma=60.0))
        assert out.min() >= 0 and out.max() <= 255


@pytest.mark.parametrize("sigma", [-0.5, True, "4", None, float("nan"), float("inf")])
def test_grain_bad_sigma(sigma):
    with pytest.raises(ValueError, match="sigma"):
        apply_seeded_grain(flat(), 1, sigma=sigma)


@pytest.mark.parametrize("seed", [True, 2.0, None])
def test_grain_bad_seed(seed):
    with pytest.raises(ValueError, match="seed"):
        apply_seeded_grain(flat(), seed)


def test_effects_roundtrip_through_png(tmp_path):
    src = noise_image("RGBA")
    path = tmp_path / "frame.png"
    src.save(path)
    with Image.open(path) as loaded:
        loaded.load()
        out = apply_seeded_grain(apply_dark_fantasy_vignette(loaded), 1)
    out_path = tmp_path / "out.png"
    out.save(out_path)
    with Image.open(out_path) as saved:
        assert saved.size == (W, H)


# --------------------------------------------------------------------------- timeline: validate


def pos(shot_id, rec_in, rec_out, **extra):
    return {"shot_id": shot_id, "record_in_s": rec_in, "record_out_s": rec_out, **extra}


def test_timeline_public_symbols():
    assert timeline.__all__ == [
        "TimelineError",
        "export_cmx3600_edl",
        "export_srt_subtitles",
        "validate_timeline_contiguous",
    ]
    assert issubclass(TimelineError, ValueError)


def test_validate_empty_and_unpositioned_are_valid():
    assert validate_timeline_contiguous([]) == []
    assert validate_timeline_contiguous([{"shot_id": "a", "duration_s": 2}, {"shot_id": "b", "duration_s": 1.5}]) == []
    assert validate_timeline_contiguous([{"reel": "RA", "duration_s": 1}]) == []


def test_validate_contiguous_positioned_with_tolerance():
    entries = [pos("a", 0.0, 2.0), pos("b", 2.0 + 5e-7, 4.0), pos("c", 4.0, 5.0)]
    assert validate_timeline_contiguous(entries) == []


def test_validate_gap_and_overlap_reported_in_order():
    entries = [pos("a", 1.0, 3.0), pos("b", 3.5, 4.0), pos("c", 3.0, 5.0)]
    errors = validate_timeline_contiguous(entries)
    assert errors == [
        "entry 2 (b): gap of 0.500000 s after entry 1 (a)",
        "entry 3 (c): overlap of 1.000000 s with entry 2 (b)",
    ]


def test_validate_mixed_positioned_unpositioned():
    errors = validate_timeline_contiguous([{"shot_id": "a", "duration_s": 1}, pos("b", 1.0, 2.0)])
    assert errors == [
        "entry 1 (a): missing 'record_in_s' and 'record_out_s' (other entries give record positions)"
    ]


@pytest.mark.parametrize("bad", ["abc", b"abc", {"shot_id": "a"}, 3, None])
def test_validate_non_sequence_input(bad):
    assert validate_timeline_contiguous(bad) == ["sequence_entries: expected a list of entry dicts"]


def test_validate_non_dict_entry():
    assert validate_timeline_contiguous(["x"]) == ["entry 1: expected a dict, got str"]


@pytest.mark.parametrize(
    ("entry", "fragment"),
    [
        ({"duration_s": 1}, "missing required key 'shot_id' (or 'reel')"),
        ({"shot_id": "a", "record_in_s": 0.0}, "missing required key 'record_out_s'"),
        ({"shot_id": "a", "record_out_s": 1.0}, "missing required key 'record_in_s'"),
        ({"shot_id": "a"}, "missing required keys"),
        ({"shot_id": "a", "duration_s": 0}, "zero duration"),
        ({"shot_id": "a", "duration_s": -1}, "negative duration"),
        (pos("a", 2.0, 2.0), "zero duration"),
        (pos("a", 2.0, 1.0), "negative duration"),
        (pos("a", -1.0, 1.0), "negative 'record_in_s'"),
        (pos("a", 0.0, 2.0, duration_s=3.0), "disagrees"),
        ({"shot_id": "a", "duration_s": "2"}, "'duration_s' must be a finite number"),
        ({"shot_id": "a", "duration_s": True}, "'duration_s' must be a finite number"),
        ({"shot_id": "a", "duration_s": float("nan")}, "'duration_s' must be a finite number"),
        ({"shot_id": "a", "duration_s": 2, "source_in_s": -1}, "negative 'source_in_s'"),
        ({"shot_id": "a", "duration_s": 2, "source_in_s": 1, "source_out_s": 1}, "'source_out_s' must be after"),
    ],
)
def test_validate_entry_problems(entry, fragment):
    errors = validate_timeline_contiguous([entry])
    assert errors, entry
    assert any(fragment in e for e in errors), errors
    assert all(e.startswith("entry 1") for e in errors)


def test_validate_returns_only_structural_errors_before_contiguity():
    errors = validate_timeline_contiguous([pos("a", 0.0, 1.0), pos("b", 5.0, 5.0)])
    assert len(errors) == 1 and "zero duration" in errors[0]


def test_validate_does_not_mutate_input():
    entries = [{"shot_id": "a", "duration_s": 2}, pos("b", 2.0, 3.0)]
    snapshot = [dict(e) for e in entries]
    validate_timeline_contiguous(entries)
    assert entries == snapshot


# --------------------------------------------------------------------------- timeline: EDL


def test_edl_basic_unpositioned_layout():
    text = export_cmx3600_edl([{"shot_id": "s1", "duration_s": 2}, {"shot_id": "s2", "duration_s": 1.5}], 24)
    assert text == (
        "TITLE: ANIMEPIPE_SEQ\n"
        "FCM: NON-DROP FRAME\n"
        "\n"
        "001  S1       V     C        00:00:00:00 00:00:02:00 00:00:00:00 00:00:02:00\n"
        "* FROM CLIP NAME: s1\n"
        "002  S2       V     C        00:00:00:00 00:00:01:12 00:00:02:00 00:00:03:12\n"
        "* FROM CLIP NAME: s2\n"
    )


def test_edl_positioned_with_source_points():
    entries = [
        pos("shot a", 0.0, 1.0, source_in_s=2.0, source_out_s=3.0),
        pos("b", 1.0, 2.0, source_in_s=0.5),
    ]
    lines = export_cmx3600_edl(entries, 24, title="My  Cut").splitlines()
    assert lines[0] == "TITLE: My Cut"
    assert lines[3] == "001  SHOT_A   V     C        00:00:02:00 00:00:03:00 00:00:00:00 00:00:01:00"
    assert lines[4] == "* FROM CLIP NAME: shot a"
    assert lines[5] == "002  B        V     C        00:00:00:12 00:00:01:12 00:00:01:00 00:00:02:00"


def test_edl_reel_override_sanitized_and_truncated():
    text = export_cmx3600_edl([{"shot_id": "s1", "reel": "reel-name-long", "duration_s": 1}], 24)
    assert text.splitlines()[3].startswith("001  REEL_NAM ")


def test_edl_reel_only_entry_has_no_clip_name_comment():
    text = export_cmx3600_edl([{"reel": "R", "duration_s": 1}], 24)
    assert "FROM CLIP NAME" not in text
    assert text.splitlines()[3].startswith("001  R ")


def test_edl_default_reel_when_names_sanitize_to_empty():
    text = export_cmx3600_edl([{"reel": "---", "duration_s": 1}], 24)
    assert text.splitlines()[3].split()[1] == "___"


def test_edl_blank_title_falls_back():
    text = export_cmx3600_edl([], 24, title="   ")
    assert text == "TITLE: ANIMEPIPE_SEQ\nFCM: NON-DROP FRAME\n\n"


def test_edl_title_must_be_string():
    with pytest.raises(TimelineError, match="title"):
        export_cmx3600_edl([], 24, title=5)


def test_edl_timecode_rolls_over_minutes_and_hours():
    text = export_cmx3600_edl([{"shot_id": "a", "duration_s": 3661.0}], 24)
    assert "00:00:00:00 01:01:01:00 00:00:00:00 01:01:01:00" in text


def test_edl_fractional_fps_uses_nominal_rate():
    # 23.976 frames counted at the nominal rate 24, so 1.0 s is 24 frames = 1 s.
    text = export_cmx3600_edl([{"shot_id": "a", "duration_s": 1.0}], 23.976)
    assert "00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00" in text
    # 30 s * 23.976 = 719.28 -> 719 frames = 00:00:29:23 (vs 720 frames at 24 fps).
    text = export_cmx3600_edl([{"shot_id": "a", "duration_s": 30.0}], 23.976)
    assert "00:00:00:00 00:00:29:23 00:00:00:00 00:00:29:23" in text


def test_edl_is_deterministic():
    entries = [{"shot_id": "a", "duration_s": 2}, {"shot_id": "b", "duration_s": 3}]
    assert export_cmx3600_edl(entries, 30) == export_cmx3600_edl(entries, 30)


def test_edl_can_be_written(tmp_path):
    path = tmp_path / "seq.edl"
    path.write_text(export_cmx3600_edl([{"shot_id": "a", "duration_s": 1}], 24), encoding="utf-8")
    assert path.read_text(encoding="utf-8").startswith("TITLE: ")


@pytest.mark.parametrize("fps", [0, -24, True, "24", None, float("nan"), 0.2])
def test_edl_invalid_fps(fps):
    with pytest.raises(TimelineError, match="fps"):
        export_cmx3600_edl([{"shot_id": "a", "duration_s": 1}], fps)


def test_edl_invalid_timeline_raises_with_details():
    with pytest.raises(TimelineError, match="invalid timeline: .*gap of 1.000000 s"):
        export_cmx3600_edl([pos("a", 0.0, 1.0), pos("b", 2.0, 3.0)], 24)


def test_edl_sub_frame_clip_raises():
    with pytest.raises(TimelineError, match="shorter than one frame"):
        export_cmx3600_edl([{"shot_id": "a", "duration_s": 0.001}], 24)


def test_edl_more_than_999_events_raises():
    entries = [{"shot_id": f"s{i}", "duration_s": 1} for i in range(1000)]
    with pytest.raises(TimelineError, match="999"):
        export_cmx3600_edl(entries, 24)


# --------------------------------------------------------------------------- timeline: SRT


def test_srt_empty_when_no_dialogue():
    assert export_srt_subtitles([]) == ""
    assert export_srt_subtitles([{"duration_s": 2}, {"duration_s": 2, "beats": None}]) == ""
    assert export_srt_subtitles([{"duration_s": 2, "beats": [{"action": "x"}, {"dialogue": "  "}, {"dialogue": 3}]}]) == ""


def test_srt_basic_cues_and_numbering():
    shots = [
        {"duration_s": 3, "beats": [{"dialogue": "hi", "start_s": 0.5, "end_s": 2}, {"action": "walk"}]},
        {"duration_s": 2, "beats": [{"dialogue": "x\r\ny"}]},
    ]
    assert export_srt_subtitles(shots) == (
        "1\n00:00:00,500 --> 00:00:02,000\nhi\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nx\ny\n\n"
    )


def test_srt_explicit_shot_start_and_untimed_beat_spans_shot():
    shots = [{"duration_s": 2}, {"duration_s": 4, "start_s": 10, "beats": [{"dialogue": "  late  "}]}]
    assert export_srt_subtitles(shots) == "1\n00:00:10,000 --> 00:00:14,000\nlate\n\n"


def test_srt_hour_formatting():
    shots = [{"duration_s": 5, "start_s": 3661.25, "beats": [{"dialogue": "h"}]}]
    assert export_srt_subtitles(shots).startswith("1\n01:01:01,250 --> 01:01:06,250\n")


def test_srt_is_deterministic():
    shots = [{"duration_s": 2, "beats": [{"dialogue": "a"}]}]
    assert export_srt_subtitles(shots) == export_srt_subtitles(shots)


@pytest.mark.parametrize("bad", ["x", b"x", {"duration_s": 1}, None])
def test_srt_non_sequence_input(bad):
    with pytest.raises(TimelineError, match="expected a list"):
        export_srt_subtitles(bad)


@pytest.mark.parametrize(
    ("shots", "fragment"),
    [
        ([5], "expected a dict"),
        ([{}], "missing required key 'duration_s'"),
        ([{"duration_s": 0}], "positive number"),
        ([{"duration_s": -1}], "positive number"),
        ([{"duration_s": "2"}], "positive number"),
        ([{"duration_s": 2, "start_s": -1}], "'start_s' must be a non-negative"),
        ([{"duration_s": 2, "beats": "x"}], "'beats' must be a list"),
        ([{"duration_s": 2, "beats": [1]}], "expected a dict"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 0}]}], "missing 'end_s'"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "end_s": 1}]}], "missing 'start_s'"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": "0", "end_s": 1}]}], "finite numbers"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": -1, "end_s": 1}]}], "negative 'start_s'"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 1, "end_s": 1}]}], "zero or negative"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 0, "end_s": 3}]}], "past the shot duration"),
        ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 0, "end_s": 0.0002}]}], "shorter than one millisecond"),
    ],
)
def test_srt_malformed_input_raises(shots, fragment):
    with pytest.raises(TimelineError) as exc:
        export_srt_subtitles(shots)
    assert fragment in str(exc.value)
