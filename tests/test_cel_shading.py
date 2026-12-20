"""Tests for deterministic 2D cel-shading quantization and rim light (animepipe.puppet_2d.cel_shading)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animepipe.puppet_2d import cel_shading
from animepipe.puppet_2d.cel_shading import CelShadeSpec, apply_cel_quantization, apply_rim_light
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "puppet_2d" / "cel_shading.py",
    ROOT / "tests" / "test_cel_shading.py",
)
FILL = (120, 80, 60)


def _gradient(width: int = 64, height: int = 16) -> np.ndarray:
    row = np.linspace(0, 255, width).astype(np.uint8)
    return np.tile(row, (height, 1))


def _silhouette() -> Image.Image:
    img = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((8, 8, 31, 31), fill=FILL + (255,))
    return img


def _opaque_square() -> np.ndarray:
    arr = np.zeros((40, 40, 3), dtype=np.uint8)
    arr[10:30, 10:30] = 200
    return arr


def _changed(out: Image.Image, base: Image.Image | np.ndarray) -> np.ndarray:
    a = np.asarray(out.convert("RGB"), dtype=np.int32)
    b = np.asarray(base.convert("RGB") if isinstance(base, Image.Image) else base, dtype=np.int32)
    if b.ndim == 2:
        b = np.repeat(b[:, :, None], 3, axis=2)
    return np.abs(a - b[:, :, :3]).sum(axis=2) > 10


def test_exports_are_explicit_and_exact() -> None:
    assert cel_shading.__all__ == ["CelShadeSpec", "apply_cel_quantization", "apply_rim_light"]
    for name in cel_shading.__all__:
        assert hasattr(cel_shading, name)


def test_spec_is_frozen_with_defaults() -> None:
    spec = CelShadeSpec()
    assert spec.levels == 3
    assert spec.rim_width_px == 2
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.levels = 4


@pytest.mark.parametrize("levels", [2, 3, 4, 8, 16])
def test_quantization_limits_tone_count(levels: int) -> None:
    out = apply_cel_quantization(_gradient(), CelShadeSpec(levels=levels))
    assert out.mode == "L"
    values = np.unique(np.asarray(out))
    assert len(values) <= levels + 1  # +1 tolerates rounding of half levels
    assert values[0] == 0 and values[-1] == 255


def test_quantization_two_levels_is_black_or_white_for_gray() -> None:
    out = np.asarray(apply_cel_quantization(_gradient(), CelShadeSpec(levels=2)))
    assert set(np.unique(out).tolist()) == {0, 255}
    assert out[0, 0] == 0 and out[0, -1] == 255


def test_quantization_preserves_hue_ratios() -> None:
    arr = np.zeros((4, 4, 3), dtype=np.uint8)
    arr[:] = (200, 100, 50)
    out = np.asarray(apply_cel_quantization(arr, CelShadeSpec(levels=3))).astype(np.float64)
    r, g, b = out[0, 0]
    assert r > 0
    assert g / r == pytest.approx(0.5, abs=0.02)
    assert b / r == pytest.approx(0.25, abs=0.02)


def test_quantization_flat_black_stays_black() -> None:
    arr = np.zeros((5, 5, 3), dtype=np.uint8)
    assert not np.asarray(apply_cel_quantization(arr)).any()


def test_quantization_is_deterministic() -> None:
    rng = np.random.default_rng(7)
    arr = rng.integers(0, 256, size=(24, 32, 3), dtype=np.uint8)
    a = np.asarray(apply_cel_quantization(arr))
    b = np.asarray(apply_cel_quantization(arr.copy()))
    assert np.array_equal(a, b)


def test_color_shadow_tint_darkens_darkest_band_only() -> None:
    arr = np.zeros((4, 8, 3), dtype=np.uint8)
    arr[:, :4] = 60
    arr[:, 4:] = 250
    plain = np.asarray(apply_cel_quantization(arr, CelShadeSpec(levels=3))).astype(int)
    tinted = np.asarray(
        apply_cel_quantization(arr, CelShadeSpec(levels=3, shadow_tint=(255, 0, 0), tint_strength=1.0))
    ).astype(int)
    assert plain[0, 0].tolist() == [0, 0, 0]
    assert tinted[0, 0, 0] > 0 and tinted[0, 0, 1] == 0 and tinted[0, 0, 2] == 0
    assert np.array_equal(tinted[:, 4:], plain[:, 4:])


def test_highlight_tint_affects_brightest_band_only() -> None:
    arr = np.zeros((4, 8, 3), dtype=np.uint8)
    arr[:, :4] = 60
    arr[:, 4:] = 250
    plain = np.asarray(apply_cel_quantization(arr, CelShadeSpec(levels=3))).astype(int)
    tinted = np.asarray(
        apply_cel_quantization(arr, CelShadeSpec(levels=3, highlight_tint=(0, 0, 255), tint_strength=1.0))
    ).astype(int)
    assert tinted[0, 6, 0] < plain[0, 6, 0] and tinted[0, 6, 1] < plain[0, 6, 1]
    assert np.array_equal(tinted[:, :4], plain[:, :4])


def test_tint_strength_zero_is_noop() -> None:
    arr = _opaque_square()
    a = np.asarray(apply_cel_quantization(arr, CelShadeSpec()))
    b = np.asarray(
        apply_cel_quantization(arr, CelShadeSpec(shadow_tint=(0, 0, 0), highlight_tint=(0, 0, 0), tint_strength=0.0))
    )
    assert np.array_equal(a, b)


@pytest.mark.parametrize(
    ("angle", "axis", "side"),
    [(0, 1, "high"), (180, 1, "low"), (90, 0, "low"), (270, 0, "high")],
)
@pytest.mark.parametrize("kind", ["silhouette", "opaque"])
def test_rim_light_follows_light_direction(angle: int, axis: int, side: str, kind: str) -> None:
    base = _silhouette() if kind == "silhouette" else _opaque_square()
    out = apply_rim_light(base, CelShadeSpec(light_angle_deg=angle))
    mask = _changed(out, base)
    assert mask.any()
    coords = np.nonzero(mask)[axis]
    centre = 19.5
    if side == "high":
        assert coords.mean() > centre + 3
        assert coords.min() > centre
    else:
        assert coords.mean() < centre - 3
        assert coords.max() < centre


def test_rim_only_on_silhouette_band_and_alpha_preserved() -> None:
    base = _silhouette()
    out = apply_rim_light(base, CelShadeSpec(light_angle_deg=0, rim_width_px=2))
    assert out.mode == "RGBA"
    a = np.asarray(base)
    o = np.asarray(out)
    assert np.array_equal(a[:, :, 3], o[:, :, 3])
    mask = _changed(out, base)
    assert not mask[a[:, :, 3] == 0].any()
    assert mask.sum() < (a[:, :, 3] > 0).sum() / 2


def test_rim_disabled_returns_identical_pixels() -> None:
    base = _silhouette()
    for spec in (CelShadeSpec(rim_width_px=0), CelShadeSpec(rim_strength=0.0)):
        assert np.array_equal(np.asarray(apply_rim_light(base, spec)), np.asarray(base))


def test_rim_color_is_applied() -> None:
    base = _silhouette()
    out = np.asarray(
        apply_rim_light(base, CelShadeSpec(light_angle_deg=0, rim_color=(0, 255, 0), rim_strength=1.0))
    ).astype(int)
    mask = _changed(Image.fromarray(out.astype(np.uint8), "RGBA"), base)
    ys, xs = np.nonzero(mask)
    assert (out[ys, xs, 1] > out[ys, xs, 0]).all()


def test_rim_is_deterministic() -> None:
    base = _silhouette()
    a = np.asarray(apply_rim_light(base))
    b = np.asarray(apply_rim_light(base.copy()))
    assert np.array_equal(a, b)


def test_fully_opaque_rgba_uses_luminance_edges() -> None:
    rgb = _opaque_square()
    rgba = np.dstack([rgb, np.full(rgb.shape[:2], 255, np.uint8)])
    a = np.asarray(apply_rim_light(rgb, CelShadeSpec(light_angle_deg=180)))
    b = np.asarray(apply_rim_light(rgba, CelShadeSpec(light_angle_deg=180)))
    assert np.array_equal(a, b[:, :, :3])
    assert (b[:, :, 3] == 255).all()


def test_inputs_are_never_mutated() -> None:
    arr = _opaque_square()
    before = arr.copy()
    img = _silhouette()
    img_before = img.tobytes()
    spec = CelShadeSpec(shadow_tint=(10, 20, 30))
    for fn in (apply_cel_quantization, apply_rim_light):
        out_a = fn(arr, spec)
        out_i = fn(img, spec)
        assert out_a is not arr and out_i is not img
        assert np.array_equal(arr, before)
        assert img.tobytes() == img_before
        np.asarray(out_a)  # outputs are independent images
    view = arr[:, :, :]
    apply_rim_light(view)
    assert np.array_equal(arr, before)


@pytest.mark.parametrize(
    ("frame", "mode"),
    [
        (Image.new("L", (8, 8), 100), "L"),
        (Image.new("LA", (8, 8), (100, 255)), "RGBA"),
        (Image.new("RGB", (8, 8), FILL), "RGB"),
        (Image.new("RGBA", (8, 8), FILL + (200,)), "RGBA"),
        (Image.new("P", (8, 8)), "RGB"),
        (np.zeros((8, 8), np.uint8), "L"),
        (np.zeros((8, 8, 3), np.uint8), "RGB"),
        (np.zeros((8, 8, 4), np.uint8), "RGBA"),
    ],
)
def test_output_mode_follows_input_layout(frame: object, mode: str) -> None:
    assert apply_cel_quantization(frame).mode == mode
    assert apply_rim_light(frame).mode == mode


def test_none_spec_equals_default_spec() -> None:
    arr = _opaque_square()
    assert np.array_equal(
        np.asarray(apply_cel_quantization(arr)), np.asarray(apply_cel_quantization(arr, CelShadeSpec()))
    )
    assert np.array_equal(np.asarray(apply_rim_light(arr)), np.asarray(apply_rim_light(arr, CelShadeSpec())))


@pytest.mark.parametrize(
    "spec",
    [
        CelShadeSpec(levels=1),
        CelShadeSpec(levels=17),
        CelShadeSpec(levels=3.0),
        CelShadeSpec(levels=True),
        CelShadeSpec(rim_width_px=-1),
        CelShadeSpec(rim_width_px=65),
        CelShadeSpec(rim_strength=1.5),
        CelShadeSpec(rim_strength=-0.1),
        CelShadeSpec(tint_strength=2.0),
        CelShadeSpec(light_angle_deg=float("nan")),
        CelShadeSpec(light_angle_deg=float("inf")),
        CelShadeSpec(light_angle_deg="90"),
        CelShadeSpec(rim_facing_threshold=1.5),
        CelShadeSpec(edge_threshold=0.0),
        CelShadeSpec(edge_threshold=1.5),
        CelShadeSpec(rim_color=(1, 2)),
        CelShadeSpec(rim_color=(1, 2, 256)),
        CelShadeSpec(rim_color="fff"),
        CelShadeSpec(rim_color=None),
        CelShadeSpec(shadow_tint=(1, 2, -1)),
        CelShadeSpec(highlight_tint=(1.5, 2, 3)),
    ],
)
def test_invalid_specs_raise_value_error(spec: CelShadeSpec) -> None:
    arr = _opaque_square()
    with pytest.raises(ValueError):
        apply_cel_quantization(arr, spec)
    with pytest.raises(ValueError):
        apply_rim_light(arr, spec)


def test_non_spec_object_rejected() -> None:
    with pytest.raises(ValueError, match="spec"):
        apply_cel_quantization(_opaque_square(), {"levels": 3})


@pytest.mark.parametrize(
    "frame",
    [
        np.zeros((4, 4), dtype=np.float32),
        np.zeros((4, 4, 2), dtype=np.uint8),
        np.zeros((4,), dtype=np.uint8),
        np.zeros((0, 4, 3), dtype=np.uint8),
        Image.new("CMYK", (4, 4)),
        [[0, 0], [0, 0]],
        None,
    ],
)
def test_invalid_frames_raise_value_error(frame: object) -> None:
    with pytest.raises(ValueError):
        apply_cel_quantization(frame)
    with pytest.raises(ValueError):
        apply_rim_light(frame)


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
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "ssl", "asyncio"}
    assert _imported_modules(OWN_FILES[0]).isdisjoint(banned)


def test_own_files_respect_privacy_and_path_guardrails() -> None:
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    host = ["/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/"]
    for path in OWN_FILES:
        text = path.read_text(encoding="utf-8")
        low = text.lower()
        assert not contains_private_term(text), path.name
        assert all(term not in low for term in retired), path.name
        assert all(h not in text for h in host), path.name
        for token in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert token not in low, path.name
