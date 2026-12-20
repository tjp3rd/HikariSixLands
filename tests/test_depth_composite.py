"""Tests for animepipe.blueprint_3d.depth_composite (Z-depth fog and depth of field)."""

from __future__ import annotations

import ast
import dataclasses
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.blueprint_3d import depth_composite as dc
from animepipe.blueprint_3d.depth_composite import (
    DepthCompSpec,
    apply_depth_dof,
    apply_depth_fog,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(dc.__file__)
TEST_PATH = Path(__file__)
H, W = 24, 40


def _frame(seed: int = 1, channels: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, size=(H, W, channels), dtype=np.uint8)


def _ramp_depth() -> np.ndarray:
    row = np.linspace(0.0, 1.0, W)
    return np.tile(row, (H, 1)).astype(np.float64)


def _bands_depth() -> np.ndarray:
    d = np.ones((H, W), dtype=np.float64)
    d[:, : W // 3] = 0.0
    d[:, W // 3 : 2 * W // 3] = 0.25
    return d


# --------------------------------------------------------------------------- #
# Exports and spec defaults
# --------------------------------------------------------------------------- #
def test_public_exports() -> None:
    assert dc.__all__ == ["DepthCompSpec", "apply_depth_dof", "apply_depth_fog"]
    for name in dc.__all__:
        assert hasattr(dc, name)


def test_spec_is_frozen_and_fog_off_by_default() -> None:
    spec = DepthCompSpec()
    assert spec.fog_strength == 0.0
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.fog_strength = 0.5


# --------------------------------------------------------------------------- #
# Fog
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("spec", [None, DepthCompSpec()])
def test_default_fog_is_identity_copy(spec: DepthCompSpec | None) -> None:
    frame = _frame()
    out = apply_depth_fog(frame, _ramp_depth(), spec)
    assert isinstance(out, np.ndarray)
    assert np.array_equal(out, frame)
    assert not np.shares_memory(out, frame)


def test_default_fog_identity_for_pil() -> None:
    img = Image.fromarray(_frame(), "RGB")
    out = apply_depth_fog(img, _ramp_depth())
    assert isinstance(out, Image.Image)
    assert out.mode == "RGB"
    assert np.array_equal(np.asarray(out), np.asarray(img))


def test_fog_increases_with_depth_toward_fog_color() -> None:
    frame = np.full((H, W, 3), 20, dtype=np.uint8)
    spec = DepthCompSpec(fog_strength=0.8, fog_color=(200, 210, 220), fog_start=0.2)
    out = apply_depth_fog(frame, _ramp_depth(), spec)
    assert isinstance(out, np.ndarray)
    means = out[:, :, 0].astype(np.float64).mean(axis=0)
    assert np.all(np.diff(means) >= 0)
    assert np.array_equal(out[:, 0], frame[:, 0])
    expected_far = round(20 * 0.2 + 200 * 0.8)
    assert abs(int(out[0, -1, 0]) - expected_far) <= 1
    assert int(out[0, -1, 2]) > int(out[0, -1, 0])


def test_fog_full_strength_reaches_fog_color_at_far() -> None:
    frame = _frame()
    depth = np.ones((H, W), dtype=np.float64)
    out = apply_depth_fog(frame, depth, DepthCompSpec(fog_strength=1.0, fog_color=(10, 20, 30)))
    assert isinstance(out, np.ndarray)
    assert np.all(out == np.array([10, 20, 30], dtype=np.uint8))


def test_fog_gamma_above_one_reduces_mid_fog() -> None:
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    depth = np.full((H, W), 0.65, dtype=np.float64)
    linear = apply_depth_fog(frame, depth, DepthCompSpec(fog_strength=1.0, fog_gamma=1.0))
    curved = apply_depth_fog(frame, depth, DepthCompSpec(fog_strength=1.0, fog_gamma=3.0))
    assert isinstance(linear, np.ndarray) and isinstance(curved, np.ndarray)
    assert curved.mean() < linear.mean()


def test_invert_depth_swaps_near_and_far() -> None:
    frame = np.full((H, W, 3), 0, dtype=np.uint8)
    depth = _ramp_depth()
    normal = apply_depth_fog(frame, depth, DepthCompSpec(fog_strength=1.0, fog_start=0.0))
    inverted = apply_depth_fog(
        frame, depth, DepthCompSpec(fog_strength=1.0, fog_start=0.0, invert_depth=True)
    )
    assert isinstance(normal, np.ndarray) and isinstance(inverted, np.ndarray)
    assert np.array_equal(normal[:, ::-1], inverted)


def test_uint8_and_float_depth_agree() -> None:
    frame = _frame()
    fdepth = _ramp_depth()
    udepth = np.floor(fdepth * 255.0 + 0.5).astype(np.uint8)
    spec = DepthCompSpec(fog_strength=0.7)
    a = apply_depth_fog(frame, fdepth, spec)
    b = apply_depth_fog(frame, udepth, spec)
    assert isinstance(a, np.ndarray) and isinstance(b, np.ndarray)
    assert np.abs(a.astype(int) - b.astype(int)).max() <= 1


def test_pil_l_depth_and_rgba_alpha_preserved() -> None:
    frame = _frame(channels=4)
    img = Image.fromarray(frame, "RGBA")
    depth_img = Image.fromarray(np.floor(_ramp_depth() * 255 + 0.5).astype(np.uint8), "L")
    out = apply_depth_fog(img, depth_img, DepthCompSpec(fog_strength=0.5))
    assert isinstance(out, Image.Image)
    assert out.mode == "RGBA"
    arr = np.asarray(out)
    assert np.array_equal(arr[:, :, 3], frame[:, :, 3])
    ref = apply_depth_fog(frame, _ramp_depth(), DepthCompSpec(fog_strength=0.5))
    assert isinstance(ref, np.ndarray)
    assert np.abs(arr.astype(int) - ref.astype(int)).max() <= 1


# --------------------------------------------------------------------------- #
# Depth of field
# --------------------------------------------------------------------------- #
def test_dof_keeps_focus_band_and_blurs_far() -> None:
    frame = _frame(seed=7)
    depth = _bands_depth()
    out = apply_depth_dof(frame, depth, DepthCompSpec(max_blur_radius=5.0))
    assert isinstance(out, np.ndarray)
    focus = slice(W // 3 + 6, 2 * W // 3 - 6)
    assert np.array_equal(out[:, focus], frame[:, focus])
    far = slice(2 * W // 3 + 6, W - 6)
    assert not np.array_equal(out[:, far], frame[:, far])
    assert out[:, far].astype(float).std() < frame[:, far].astype(float).std()


def test_dof_near_side_blurs_when_focus_is_far() -> None:
    frame = _frame(seed=3)
    depth = _bands_depth()
    spec = DepthCompSpec(focus_depth=1.0, focus_range=0.05, max_blur_radius=5.0)
    out = apply_depth_dof(frame, depth, spec)
    assert isinstance(out, np.ndarray)
    near = slice(6, W // 3 - 6)
    assert out[:, near].astype(float).std() < frame[:, near].astype(float).std()
    assert np.array_equal(out[:, -6:], frame[:, -6:])


def test_dof_zero_radius_is_identity() -> None:
    frame = _frame()
    out = apply_depth_dof(frame, _bands_depth(), DepthCompSpec(max_blur_radius=0.0))
    assert isinstance(out, np.ndarray)
    assert np.array_equal(out, frame)
    assert not np.shares_memory(out, frame)


def test_dof_uniform_frame_stays_uniform() -> None:
    frame = np.full((H, W, 3), (90, 140, 60), dtype=np.uint8)
    out = apply_depth_dof(frame, _ramp_depth(), DepthCompSpec(max_blur_radius=8.0))
    assert isinstance(out, np.ndarray)
    assert np.array_equal(out, frame)


def test_dof_sharp_foreground_does_not_bleed_into_itself() -> None:
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    frame[:, W // 2 - 2 : W // 2 + 2] = 255
    depth = np.ones((H, W), dtype=np.float64)
    depth[:, W // 2 - 2 : W // 2 + 2] = 0.25
    out = apply_depth_dof(frame, depth, DepthCompSpec(max_blur_radius=6.0))
    assert isinstance(out, np.ndarray)
    assert np.array_equal(out[:, W // 2 - 2 : W // 2 + 2], frame[:, W // 2 - 2 : W // 2 + 2])


def test_dof_rgba_array_preserves_alpha_and_type() -> None:
    frame = _frame(seed=5, channels=4)
    out = apply_depth_dof(frame, _bands_depth())
    assert isinstance(out, np.ndarray)
    assert out.dtype == np.uint8 and out.shape == frame.shape
    assert np.array_equal(out[:, :, 3], frame[:, :, 3])


def test_dof_pil_returns_same_mode() -> None:
    img = Image.fromarray(_frame(channels=4), "RGBA")
    out = apply_depth_dof(img, Image.fromarray(_bands_depth().astype(np.float32), "F"))
    assert isinstance(out, Image.Image)
    assert out.mode == "RGBA" and out.size == img.size


# --------------------------------------------------------------------------- #
# Determinism and non-mutation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("func", [apply_depth_fog, apply_depth_dof])
def test_deterministic_and_inputs_not_mutated(func: object) -> None:
    frame = _frame(channels=4)
    depth = _bands_depth()
    fcopy, dcopy = frame.copy(), depth.copy()
    img = Image.fromarray(frame, "RGBA")
    spec = DepthCompSpec(fog_strength=0.6)
    a = func(frame, depth, spec)
    b = func(frame, depth, spec)
    c = func(img, depth, spec)
    assert np.array_equal(a, b)
    assert np.array_equal(a, np.asarray(c))
    assert np.array_equal(frame, fcopy)
    assert np.array_equal(depth, dcopy)
    assert np.array_equal(np.asarray(img), fcopy)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "kwargs",
    [
        {"fog_strength": 1.5},
        {"fog_strength": -0.1},
        {"fog_strength": float("nan")},
        {"fog_strength": True},
        {"fog_color": (1, 2)},
        {"fog_color": (1, 2, 300)},
        {"fog_color": "abc"},
        {"fog_start": 0.9, "fog_end": 0.5},
        {"fog_gamma": 0.0},
        {"focus_depth": 1.2},
        {"focus_range": -0.1},
        {"max_blur_radius": 100.0},
        {"blur_levels": 1},
        {"blur_levels": 2.5},
        {"invert_depth": 1},
    ],
)
def test_invalid_spec_rejected(kwargs: dict[str, object]) -> None:
    spec = DepthCompSpec(**kwargs)
    with pytest.raises(ValueError):
        apply_depth_fog(_frame(), _ramp_depth(), spec)
    with pytest.raises(ValueError):
        apply_depth_dof(_frame(), _ramp_depth(), spec)


def test_non_spec_rejected() -> None:
    with pytest.raises(ValueError):
        apply_depth_fog(_frame(), _ramp_depth(), {"fog_strength": 0.5})


@pytest.mark.parametrize(
    "frame",
    [
        np.zeros((H, W), dtype=np.uint8),
        np.zeros((H, W, 3), dtype=np.float32),
        np.zeros((H, W, 2), dtype=np.uint8),
        np.zeros((0, W, 3), dtype=np.uint8),
        Image.new("L", (W, H)),
        "not a frame",
    ],
)
def test_invalid_frame_rejected(frame: object) -> None:
    with pytest.raises(ValueError):
        apply_depth_fog(frame, _ramp_depth(), DepthCompSpec(fog_strength=0.5))
    with pytest.raises(ValueError):
        apply_depth_dof(frame, _ramp_depth())


@pytest.mark.parametrize(
    "depth",
    [
        np.zeros((H, W + 1), dtype=np.float64),
        np.zeros((H, W, 3), dtype=np.uint8),
        np.full((H, W), 1.5, dtype=np.float64),
        np.full((H, W), np.nan, dtype=np.float64),
        np.zeros((H, W), dtype=bool),
        np.zeros((0, 0), dtype=np.uint8),
        None,
    ],
)
def test_invalid_depth_rejected(depth: object) -> None:
    with pytest.raises(ValueError):
        apply_depth_fog(_frame(), depth, DepthCompSpec(fog_strength=0.5))
    with pytest.raises(ValueError):
        apply_depth_dof(_frame(), depth)


# --------------------------------------------------------------------------- #
# Hygiene
# --------------------------------------------------------------------------- #
def test_slice_files_have_no_private_terms_paths_or_retired_terms() -> None:
    retired = ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest")
    paths = ("/work" + "space/", "/home" + "/box/")
    suppress = ("# no" + "qa", "# type: " + "ignore", "# prag" + "ma")
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        for term in retired:
            assert term.lower() not in text.lower(), (path.name, term)
        assert ("IG" + "S") not in text.split(), path.name
        for literal in paths:
            assert literal not in text, (path.name, literal)
    module_text = MODULE_PATH.read_text(encoding="utf-8")
    for marker in suppress:
        assert marker not in module_text


def test_module_has_no_network_or_paid_imports() -> None:
    banned = {"requests", "httpx", "aiohttp", "urllib", "http", "socket", "fal_client"}
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    assert not (found & banned)


def test_module_imports_cleanly_under_dash_b() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.blueprint_3d.depth_composite as m; print(len(m.__all__))"],
        cwd=str(MODULE_PATH.parents[2]),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "3"
