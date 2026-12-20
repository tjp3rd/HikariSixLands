"""Tests for deterministic directional and shutter-angle motion blur (animepipe.puppet_2d.motion_blur)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.puppet_2d import motion_blur
from animepipe.puppet_2d.motion_blur import (
    MotionBlurSpec,
    apply_directional_blur,
    blend_shutter_frames,
)
from tests.private_term_hashes import contains_private_term

W, H = 32, 24
ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "puppet_2d" / "motion_blur.py",
    ROOT / "tests" / "test_motion_blur.py",
)


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img, dtype=np.uint8)


def _dot(x: int = 16, y: int = 12) -> np.ndarray:
    a = np.zeros((H, W, 4), dtype=np.uint8)
    a[..., 3] = 255
    a[y, x] = (255, 255, 255, 255)
    return a


def _noise(seed: int = 5, alpha: bool = True) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(seed))
    a = rng.integers(0, 256, size=(H, W, 4 if alpha else 3), dtype=np.uint8)
    return a


def _flat(value: int, alpha: int = 255) -> np.ndarray:
    a = np.zeros((H, W, 4), dtype=np.uint8)
    a[..., :3] = value
    a[..., 3] = alpha
    return a


def test_exports_are_explicit_and_exact() -> None:
    assert motion_blur.__all__ == [
        "MotionBlurSpec",
        "apply_directional_blur",
        "blend_shutter_frames",
    ]
    for name in motion_blur.__all__:
        assert hasattr(motion_blur, name)


def test_spec_is_frozen_with_defaults() -> None:
    spec = MotionBlurSpec()
    assert (spec.length_px, spec.angle_deg, spec.samples, spec.centered) == (0.0, 0.0, 0, True)
    assert spec.shutter_angle_deg == 180.0
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.length_px = 3.0


@pytest.mark.parametrize("frame", [Image.new("RGB", (W, H), (9, 8, 7)), _noise(), _noise(alpha=False)])
def test_zero_length_returns_rgba_copy(frame: object) -> None:
    out = apply_directional_blur(frame, MotionBlurSpec())
    assert isinstance(out, Image.Image)
    assert out.mode == "RGBA" and out.size == (W, H)
    expected = frame if isinstance(frame, np.ndarray) else _arr(frame)
    if expected.ndim == 3 and expected.shape[2] == 3:
        expected = np.concatenate([expected, np.full((H, W, 1), 255, np.uint8)], axis=2)
    assert _arr(out).tobytes() == expected.tobytes()


def test_grayscale_array_supported() -> None:
    g = np.full((H, W), 77, dtype=np.uint8)
    out = _arr(apply_directional_blur(g, MotionBlurSpec()))
    assert np.all(out[..., :3] == 77) and np.all(out[..., 3] == 255)


def test_horizontal_blur_spreads_along_row_only() -> None:
    out = _arr(apply_directional_blur(_dot(), MotionBlurSpec(length_px=6.0, angle_deg=0.0)))
    lum = out[..., 0].astype(int)
    row = lum[12]
    assert row[16] >= row[14] > 0
    assert row[13] > 0 and row[19] > 0
    assert all(row[16 - k] == row[16 + k] for k in range(1, 16))
    assert np.all(lum[:9] == 0) and np.all(lum[15:] == 0)


def test_vertical_blur_spreads_along_column_only() -> None:
    out = _arr(apply_directional_blur(_dot(), MotionBlurSpec(length_px=6.0, angle_deg=90.0)))
    lum = out[..., 0].astype(int)
    assert lum[10, 16] > 0 and lum[14, 16] > 0
    assert np.all(lum[:, :16] == 0) and np.all(lum[:, 17:] == 0)


def test_angle_180_matches_angle_0_when_centered() -> None:
    src = _noise()
    a = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=5.0, angle_deg=0.0)))
    b = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=5.0, angle_deg=180.0)))
    c = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=5.0, angle_deg=360.0)))
    assert a.tobytes() == b.tobytes() == c.tobytes()


def test_diagonal_blur_spreads_diagonally() -> None:
    out = _arr(apply_directional_blur(_dot(), MotionBlurSpec(length_px=8.0, angle_deg=45.0)))
    lum = out[..., 0].astype(int)
    assert lum[14, 18] > 0 and lum[10, 14] > 0
    assert lum[14, 14] == 0 and lum[10, 18] == 0


def test_trailing_blur_trails_opposite_motion() -> None:
    out = _arr(
        apply_directional_blur(
            _dot(), MotionBlurSpec(length_px=5.0, angle_deg=0.0, centered=False)
        )
    )
    row = out[12, :, 0].astype(int)
    assert row[16] > 0 and row[13] > 0
    assert np.all(row[17:] == 0)


def test_longer_length_spreads_further() -> None:
    short = _arr(apply_directional_blur(_dot(), MotionBlurSpec(length_px=3.0)))[12, :, 0]
    long_ = _arr(apply_directional_blur(_dot(), MotionBlurSpec(length_px=12.0)))[12, :, 0]
    assert int((short > 0).sum()) < int((long_ > 0).sum())


def test_explicit_samples_changes_sampling() -> None:
    src = _noise()
    a = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=9.0, samples=2))).tobytes()
    b = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=9.0, samples=64))).tobytes()
    assert a != b


def test_directional_is_deterministic() -> None:
    src = _noise()
    spec = MotionBlurSpec(length_px=7.5, angle_deg=33.0)
    a = _arr(apply_directional_blur(src, spec)).tobytes()
    b = _arr(apply_directional_blur(src.copy(), MotionBlurSpec(length_px=7.5, angle_deg=33.0)))
    assert a == b.tobytes()


def test_directional_does_not_mutate_inputs() -> None:
    src = _noise()
    before = src.copy()
    img = Image.fromarray(src, "RGBA")
    spec = MotionBlurSpec(length_px=6.0, angle_deg=20.0)
    apply_directional_blur(src, spec)
    apply_directional_blur(img, spec)
    assert np.array_equal(src, before)
    assert _arr(img).tobytes() == before.tobytes()


def test_uniform_opaque_frame_is_unchanged_by_directional_blur() -> None:
    src = _flat(120)
    out = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=10.0, angle_deg=70.0)))
    assert np.array_equal(out, src)


def test_transparent_pixels_do_not_bleed_colour() -> None:
    src = np.zeros((H, W, 4), dtype=np.uint8)
    src[..., :3] = (0, 0, 255)
    src[12, 16] = (255, 0, 0, 255)
    out = _arr(apply_directional_blur(src, MotionBlurSpec(length_px=6.0)))
    lit = out[..., 3] > 0
    assert int(lit.sum()) > 1
    assert np.all(out[..., 2][lit] == 0)
    assert np.all(out[..., 0][lit] == 255)


def test_one_pixel_frame() -> None:
    out = apply_directional_blur(np.full((1, 1, 3), 50, np.uint8), MotionBlurSpec(length_px=5.0))
    assert out.size == (1, 1)
    assert _arr(out)[0, 0].tolist() == [50, 50, 50, 255]


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"length_px": -1.0}, "length_px"),
        ({"length_px": 5000.0}, "length_px"),
        ({"length_px": float("nan")}, "length_px"),
        ({"length_px": "3"}, "length_px"),
        ({"length_px": True}, "length_px"),
        ({"angle_deg": float("inf")}, "angle_deg"),
        ({"angle_deg": None}, "angle_deg"),
        ({"samples": 1}, "samples"),
        ({"samples": -2}, "samples"),
        ({"samples": 5000}, "samples"),
        ({"samples": 2.5}, "samples"),
        ({"samples": True}, "samples"),
        ({"centered": 1}, "centered"),
        ({"shutter_angle_deg": -1.0}, "shutter_angle_deg"),
        ({"shutter_angle_deg": 361.0}, "shutter_angle_deg"),
    ],
)
def test_rejects_bad_spec_fields(kw: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        apply_directional_blur(_flat(1), MotionBlurSpec(**kw))
    with pytest.raises(ValueError, match=match):
        blend_shutter_frames([_flat(1)], MotionBlurSpec(**kw))


def test_rejects_non_spec() -> None:
    with pytest.raises(ValueError, match="MotionBlurSpec"):
        apply_directional_blur(_flat(1), {"length_px": 2})
    with pytest.raises(ValueError, match="MotionBlurSpec"):
        blend_shutter_frames([_flat(1)], None)


@pytest.mark.parametrize(
    "bad",
    [
        "not an image",
        np.zeros((H, W, 4), dtype=np.float32),
        np.zeros((H, W, 2), dtype=np.uint8),
        np.zeros((2, H, W, 4), dtype=np.uint8),
        np.zeros((0, W, 4), dtype=np.uint8),
    ],
)
def test_rejects_bad_frames(bad: object) -> None:
    with pytest.raises(ValueError):
        apply_directional_blur(bad, MotionBlurSpec(length_px=2.0))
    with pytest.raises(ValueError):
        blend_shutter_frames([bad], MotionBlurSpec())




def test_shutter_zero_returns_rgba_copies() -> None:
    seq = [_noise(1), _noise(2, alpha=False), Image.new("RGB", (W, H), (3, 4, 5))]
    out = blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=0.0))
    assert len(out) == 3
    assert all(f.mode == "RGBA" and f.size == (W, H) for f in out)
    assert _arr(out[0]).tobytes() == seq[0].tobytes()
    assert np.all(_arr(out[1])[..., 3] == 255)
    assert np.all(_arr(out[2])[..., :3] == (3, 4, 5))


@pytest.mark.parametrize(
    ("shutter", "side"),
    [(90.0, 0.03125), (180.0, 0.0625), (360.0, 0.125)],
)
def test_shutter_interior_weights(shutter: float, side: float) -> None:
    seq = [_flat(0), _flat(80), _flat(200), _flat(40), _flat(255)]
    out = blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=shutter))
    got = float(_arr(out[2])[H // 2, W // 2, 0])
    expected = side * 80 + (1.0 - 2.0 * side) * 200 + side * 40
    assert abs(got - expected) <= 1.0


def test_shutter_clamps_at_sequence_ends() -> None:
    seq = [_flat(80), _flat(200), _flat(40)]
    out = blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=360.0))
    first = float(_arr(out[0])[0, 0, 0])
    last = float(_arr(out[2])[0, 0, 0])
    assert abs(first - (0.875 * 80 + 0.125 * 200)) <= 1.0
    assert abs(last - (0.875 * 40 + 0.125 * 200)) <= 1.0


def test_shutter_single_frame_unchanged() -> None:
    src = _noise()
    src[..., 3] = 255
    out = blend_shutter_frames([src], MotionBlurSpec(shutter_angle_deg=360.0))
    assert _arr(out[0]).tobytes() == src.tobytes()


def test_larger_shutter_blends_more() -> None:
    seq = [_flat(0), _flat(255), _flat(0)]
    small = float(_arr(blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=90.0))[1])[0, 0, 0])
    big = float(_arr(blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=360.0))[1])[0, 0, 0])
    assert big < small < 255.0


def test_shutter_accepts_tuple_and_is_deterministic() -> None:
    seq = tuple(_noise(i) for i in range(4))
    spec = MotionBlurSpec(shutter_angle_deg=200.0)
    a = [f.tobytes() for f in map(_arr, blend_shutter_frames(seq, spec))]
    b = [f.tobytes() for f in map(_arr, blend_shutter_frames(list(seq), spec))]
    assert a == b


def test_shutter_does_not_mutate_inputs() -> None:
    seq = [_noise(1), _noise(2)]
    before = [s.copy() for s in seq]
    blend_shutter_frames(seq, MotionBlurSpec(shutter_angle_deg=360.0))
    assert all(np.array_equal(s, b) for s, b in zip(seq, before, strict=True))


def test_shutter_rejects_bad_sequences() -> None:
    with pytest.raises(ValueError, match="sequence"):
        blend_shutter_frames(_flat(1), MotionBlurSpec())
    with pytest.raises(ValueError, match="at least one"):
        blend_shutter_frames([], MotionBlurSpec())
    with pytest.raises(ValueError, match="shape"):
        blend_shutter_frames([_flat(1), np.zeros((H + 1, W, 4), np.uint8)], MotionBlurSpec())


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
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "ssl", "subprocess"}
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
