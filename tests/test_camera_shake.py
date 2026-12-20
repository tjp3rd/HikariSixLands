"""Tests for seeded deterministic 2D camera shake (animepipe.puppet_2d.camera_shake)."""

from __future__ import annotations

import ast
import dataclasses
import math
import random
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.puppet_2d import camera_shake
from animepipe.puppet_2d.camera_shake import (
    BORDER_MODES,
    ShakeOffset,
    ShakeSpec,
    apply_shake_to_frame,
    generate_shake_offsets,
)
from tests.private_term_hashes import contains_private_term

W, H = 32, 24
ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "puppet_2d" / "camera_shake.py",
    ROOT / "tests" / "test_camera_shake.py",
)


def _noise(seed: int = 5, channels: int | None = 3, dtype: type = np.uint8) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(seed))
    shape = (H, W) if channels is None else (H, W, channels)
    if np.dtype(dtype).kind == "u":
        return rng.integers(0, np.iinfo(dtype).max + 1, size=shape, dtype=dtype)
    return rng.random(size=shape).astype(dtype)


def _dot(x: int = 16, y: int = 12) -> np.ndarray:
    a = np.zeros((H, W), dtype=np.float64)
    a[y, x] = 1.0
    return a


def _centroid(a: np.ndarray) -> tuple[float, float]:
    total = float(a.sum())
    ys, xs = np.mgrid[0 : a.shape[0], 0 : a.shape[1]]
    return float((a * xs).sum() / total), float((a * ys).sum() / total)


# --------------------------------------------------------------------------- #
# Exports and dataclasses
# --------------------------------------------------------------------------- #
def test_exports_are_explicit_and_exact() -> None:
    assert camera_shake.__all__ == [
        "BORDER_MODES",
        "ShakeOffset",
        "ShakeSpec",
        "apply_shake_to_frame",
        "generate_shake_offsets",
    ]
    for name in camera_shake.__all__:
        assert hasattr(camera_shake, name)
    assert BORDER_MODES == ("clamp", "reflect", "constant")


def test_dataclasses_are_frozen_with_expected_fields() -> None:
    spec_fields = [f.name for f in dataclasses.fields(ShakeSpec)]
    assert spec_fields == [
        "amplitude_x",
        "amplitude_y",
        "rotation_deg",
        "frequency_hz",
        "decay",
        "seed",
        "impact_frame",
        "duration_frames",
        "fps",
    ]
    assert [f.name for f in dataclasses.fields(ShakeOffset)] == [
        "frame",
        "dx",
        "dy",
        "dtheta_deg",
        "intensity",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ShakeSpec().seed = 3  # type assignment on frozen instance
    with pytest.raises(dataclasses.FrozenInstanceError):
        ShakeOffset(0, 0.0, 0.0, 0.0, 0.0).dx = 1.0


# --------------------------------------------------------------------------- #
# Offset generation
# --------------------------------------------------------------------------- #
def test_generate_returns_one_offset_per_frame_in_order() -> None:
    offsets = generate_shake_offsets(ShakeSpec(duration_frames=30))
    assert isinstance(offsets, tuple)
    assert len(offsets) == 30
    assert [o.frame for o in offsets] == list(range(30))
    assert all(isinstance(o, ShakeOffset) for o in offsets)


def test_seed_determinism() -> None:
    spec = ShakeSpec(seed=123, impact_frame=4, duration_frames=40)
    assert generate_shake_offsets(spec) == generate_shake_offsets(spec)
    assert generate_shake_offsets(spec) == generate_shake_offsets(dataclasses.replace(spec))


def test_different_seeds_differ() -> None:
    base = ShakeSpec(duration_frames=24)
    a = generate_shake_offsets(dataclasses.replace(base, seed=1))
    b = generate_shake_offsets(dataclasses.replace(base, seed=2))
    assert a != b
    assert any(abs(x.dx - y.dx) > 1e-9 for x, y in zip(a, b, strict=True))


def test_global_rng_state_is_not_mutated() -> None:
    before = random.getstate()
    np_before = np.random.get_state()[1].copy()
    generate_shake_offsets(ShakeSpec(seed=99))
    assert random.getstate() == before
    assert np.array_equal(np.random.get_state()[1], np_before)


def test_frames_before_impact_are_still() -> None:
    offsets = generate_shake_offsets(ShakeSpec(impact_frame=5, duration_frames=20))
    for o in offsets[:5]:
        assert (o.dx, o.dy, o.dtheta_deg, o.intensity) == (0.0, 0.0, 0.0, 0.0)


def test_impact_frame_is_the_intensity_peak() -> None:
    offsets = generate_shake_offsets(ShakeSpec(impact_frame=3, duration_frames=30, decay=0.1))
    intensities = [o.intensity for o in offsets]
    assert intensities[3] == 1.0
    assert max(intensities) == 1.0
    assert intensities.index(max(intensities)) == 3
    for o in offsets[4:]:
        assert o.intensity < 1.0
        assert abs(o.dx) <= 8.0 * o.intensity + 1e-12
        assert abs(o.dy) <= 8.0 * o.intensity + 1e-12
        assert abs(o.dtheta_deg) <= 1.0 * o.intensity + 1e-12


def test_intensity_decays_monotonically_to_zero() -> None:
    offsets = generate_shake_offsets(ShakeSpec(impact_frame=2, duration_frames=25, decay=0.2))
    shaken = [o.intensity for o in offsets[2:]]
    assert all(b < a for a, b in zip(shaken, shaken[1:], strict=False))
    last = offsets[-1]
    assert last.intensity == 0.0
    assert last.dx == 0.0 and last.dy == 0.0 and last.dtheta_deg == 0.0


def test_zero_decay_still_settles_at_end() -> None:
    offsets = generate_shake_offsets(ShakeSpec(decay=0.0, duration_frames=10))
    assert offsets[0].intensity == 1.0
    assert offsets[-1].intensity == 0.0
    assert offsets[5].intensity == pytest.approx((1.0 - 5 / 9) ** 2)


def test_single_shaken_frame_keeps_peak() -> None:
    offsets = generate_shake_offsets(ShakeSpec(impact_frame=4, duration_frames=5))
    assert len(offsets) == 5
    assert offsets[4].intensity == 1.0


def test_zero_amplitudes_give_zero_offsets_but_envelope() -> None:
    offsets = generate_shake_offsets(
        ShakeSpec(amplitude_x=0.0, amplitude_y=0.0, rotation_deg=0.0, duration_frames=8)
    )
    assert all(o.dx == 0.0 and o.dy == 0.0 and o.dtheta_deg == 0.0 for o in offsets)
    assert offsets[0].intensity == 1.0


def test_frequency_sets_oscillation_period() -> None:
    # At 24 fps and 6 Hz the period is 4 frames, so frame k+2 flips sign of frame k
    # when the envelope is ignored (decay 0, long shot keeps envelope near 1 early).
    offsets = generate_shake_offsets(
        ShakeSpec(frequency_hz=6.0, fps=24.0, decay=0.0, duration_frames=400, seed=7)
    )
    o0, o2 = offsets[0], offsets[2]
    ratio0 = o0.dx / o0.intensity
    ratio2 = o2.dx / o2.intensity
    assert ratio0 == pytest.approx(-ratio2, abs=1e-9)


def test_all_offset_values_are_finite_floats() -> None:
    for o in generate_shake_offsets(ShakeSpec(duration_frames=50, seed=3)):
        for v in (o.dx, o.dy, o.dtheta_deg, o.intensity):
            assert isinstance(v, float) and math.isfinite(v)
        assert 0.0 <= o.intensity <= 1.0


@pytest.mark.parametrize(
    "changes",
    [
        {"amplitude_x": -1.0},
        {"amplitude_y": -0.5},
        {"rotation_deg": -2.0},
        {"amplitude_x": float("nan")},
        {"amplitude_y": float("inf")},
        {"rotation_deg": float("-inf")},
        {"frequency_hz": float("nan")},
        {"frequency_hz": -1.0},
        {"decay": -0.1},
        {"decay": float("inf")},
        {"fps": 0.0},
        {"fps": float("nan")},
        {"seed": 1.5},
        {"seed": True},
        {"duration_frames": 0},
        {"duration_frames": -3},
        {"duration_frames": 2.0},
        {"impact_frame": -1},
        {"impact_frame": 24},
        {"impact_frame": True},
        {"amplitude_x": "big"},
    ],
)
def test_invalid_spec_values_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        generate_shake_offsets(dataclasses.replace(ShakeSpec(), **changes))


def test_non_spec_input_rejected() -> None:
    with pytest.raises(ValueError, match="ShakeSpec"):
        generate_shake_offsets({"seed": 1})


# --------------------------------------------------------------------------- #
# Frame application
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("channels", "dtype"),
    [
        (None, np.uint8),
        (None, np.float32),
        (1, np.uint8),
        (3, np.uint8),
        (3, np.float64),
        (4, np.uint8),
        (4, np.float32),
        (3, np.uint16),
    ],
)
def test_apply_preserves_shape_and_dtype(channels: int | None, dtype: type) -> None:
    frame = _noise(channels=channels, dtype=dtype)
    offset = generate_shake_offsets(ShakeSpec(seed=4))[0]
    out = apply_shake_to_frame(frame, offset)
    assert isinstance(out, np.ndarray)
    assert out.shape == frame.shape
    assert out.dtype == frame.dtype


@pytest.mark.parametrize(("channels", "dtype"), [(3, np.uint8), (None, np.float64), (4, np.uint8)])
def test_zero_offset_is_identity(channels: int | None, dtype: type) -> None:
    frame = _noise(channels=channels, dtype=dtype)
    original = frame.copy()
    out = apply_shake_to_frame(frame, ShakeOffset(0, 0.0, 0.0, 0.0, 0.0))
    assert np.array_equal(out, frame)
    assert out is not frame
    out[...] = 0
    assert np.array_equal(frame, original)


def test_apply_does_not_modify_input() -> None:
    frame = _noise()
    original = frame.copy()
    apply_shake_to_frame(frame, ShakeOffset(1, 3.5, -2.25, 4.0, 1.0))
    assert np.array_equal(frame, original)


def test_apply_is_deterministic() -> None:
    frame = _noise()
    offset = ShakeOffset(2, 2.3, -1.7, 3.0, 0.8)
    a = apply_shake_to_frame(frame, offset)
    b = apply_shake_to_frame(frame, offset)
    assert np.array_equal(a, b)


def test_positive_dx_moves_picture_right_and_dy_down() -> None:
    dot = _dot(16, 12)
    out = apply_shake_to_frame(dot, ShakeOffset(0, 3.0, 2.0, 0.0, 1.0))
    cx, cy = _centroid(out)
    assert cx == pytest.approx(19.0, abs=1e-6)
    assert cy == pytest.approx(14.0, abs=1e-6)
    assert out.sum() == pytest.approx(1.0, abs=1e-6)


def test_positive_rotation_is_clockwise_on_screen() -> None:
    dot = _dot(24, 12)  # right of centre (15.5, 11.5)
    out = apply_shake_to_frame(dot, ShakeOffset(0, 0.0, 0.0, 90.0, 1.0))
    cx, cy = _centroid(out)
    # (24, 12) is (8.5, 0.5) from the centre (15.5, 11.5); clockwise 90 deg -> (-0.5, 8.5).
    assert cx == pytest.approx(15.0, abs=1e-6)
    assert cy == pytest.approx(20.0, abs=1e-6)


def test_border_modes() -> None:
    frame = np.zeros((H, W), dtype=np.float64)
    frame[:, 0] = 1.0  # bright left edge
    offset = ShakeOffset(0, 0.0, 0.0, 0.0, 0.0)
    shifted = dataclasses.replace(offset, dx=-4.0)  # picture moves left, right side exposed
    clamp = apply_shake_to_frame(frame, dataclasses.replace(shifted, dx=4.0), border_mode="clamp")
    assert np.all(clamp[:, 0] == 1.0)
    const = apply_shake_to_frame(frame, dataclasses.replace(shifted, dx=4.0), border_mode="constant")
    assert np.all(const[:, :4] == 0.0)
    assert np.all(const[:, 4] == 1.0)
    reflect = apply_shake_to_frame(
        frame, dataclasses.replace(shifted, dx=4.0), border_mode="reflect"
    )
    assert reflect.shape == frame.shape
    # Whole-pixel mirror: columns -1..-4 map to source columns 0..3.
    # Edge-duplicating mirror: source -1..-4 read columns 0..3.
    assert np.array_equal(reflect[:, :4], frame[:, 3::-1])
    assert np.all(reflect[:, 3] == 1.0)
    assert np.array_equal(reflect[:, 4:], clamp[:, 4:])


def test_uint8_values_stay_in_range() -> None:
    frame = _noise(dtype=np.uint8)
    out = apply_shake_to_frame(frame, ShakeOffset(0, 5.0, 5.0, 10.0, 1.0))
    assert out.min() >= 0 and out.max() <= 255


@pytest.mark.parametrize("mode", ["L", "RGB", "RGBA", "F"])
def test_pil_images_keep_mode_and_size(mode: str) -> None:
    if mode == "L":
        img = Image.fromarray(_noise(channels=None), "L")
    elif mode == "F":
        img = Image.fromarray(_noise(channels=None, dtype=np.float32), "F")
    else:
        img = Image.fromarray(_noise(channels=3 if mode == "RGB" else 4), mode)
    out = apply_shake_to_frame(img, ShakeOffset(0, 1.5, 0.5, 2.0, 1.0))
    assert isinstance(out, Image.Image)
    assert out.mode == mode
    assert out.size == img.size
    same = apply_shake_to_frame(img, ShakeOffset(0, 0.0, 0.0, 0.0, 0.0))
    assert np.array_equal(np.asarray(same), np.asarray(img))


@pytest.mark.parametrize(
    "offset",
    [
        ShakeOffset(0, float("nan"), 0.0, 0.0, 1.0),
        ShakeOffset(0, 0.0, float("inf"), 0.0, 1.0),
        ShakeOffset(0, 0.0, 0.0, float("-inf"), 1.0),
        ShakeOffset(0, True, 0.0, 0.0, 1.0),
    ],
)
def test_invalid_offsets_rejected(offset: ShakeOffset) -> None:
    with pytest.raises(ValueError):
        apply_shake_to_frame(_noise(), offset)


def test_non_offset_rejected() -> None:
    with pytest.raises(ValueError, match="ShakeOffset"):
        apply_shake_to_frame(_noise(), (1.0, 2.0))


@pytest.mark.parametrize("mode", ["wrap", "", None, 3])
def test_invalid_border_mode_rejected(mode: object) -> None:
    with pytest.raises(ValueError, match="border_mode"):
        apply_shake_to_frame(_noise(), ShakeOffset(0, 1.0, 0.0, 0.0, 1.0), border_mode=mode)


@pytest.mark.parametrize(
    "frame",
    [
        np.zeros((4, 4, 4, 4), dtype=np.uint8),
        np.zeros((0, 4), dtype=np.uint8),
        np.zeros((4, 4, 5), dtype=np.uint8),
        np.zeros((4, 4), dtype=np.int32),
        np.zeros((4, 4), dtype=bool),
        np.full((4, 4), np.nan, dtype=np.float32),
        [[0, 1], [2, 3]],
        Image.new("P", (4, 4)),
    ],
)
def test_invalid_frames_rejected(frame: object) -> None:
    with pytest.raises(ValueError):
        apply_shake_to_frame(frame, ShakeOffset(0, 1.0, 1.0, 0.0, 1.0))


def test_generated_offsets_apply_across_sequence() -> None:
    frame = _noise(channels=4)
    for offset in generate_shake_offsets(ShakeSpec(impact_frame=2, duration_frames=12, seed=8)):
        out = apply_shake_to_frame(frame, offset)
        assert out.shape == frame.shape and out.dtype == frame.dtype


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_module_has_no_network_imports() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "ssl", "subprocess", "cv2"}
    assert _imported_modules(OWN_FILES[0]).isdisjoint(banned)


def test_own_files_respect_privacy_and_path_guardrails() -> None:
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    word = "IG" + "S"
    host = ["/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/"]
    for path in OWN_FILES:
        text = path.read_text(encoding="utf-8")
        low = text.lower()
        assert not contains_private_term(text), path.name
        assert all(term not in low for term in retired), path.name
        assert word not in text.split() and f"{word}." not in text, path.name
        assert all(h not in text for h in host), path.name
        for token in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert token not in low, path.name
