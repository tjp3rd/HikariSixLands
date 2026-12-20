"""Tests for deterministic ControlPass preprocessors derived from HeroFrame stills."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from PIL import Image

from animepipe.blueprint_3d import preprocessors as pp

MODULE_PATH = Path(pp.__file__)


def _scene(h: int = 32, w: int = 48) -> np.ndarray:
    img = np.zeros((h, w), dtype=np.uint8)
    img[:, w // 2 :] = 200
    img[h // 4 : h // 2, w // 12 : w // 4] = 90
    return img


def _save_hero(tmp_path: Path, arr: np.ndarray | None = None, name: str = "hero.png") -> Path:
    path = tmp_path / name
    Image.fromarray(_scene() if arr is None else arr).save(path)
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def test_load_from_path_str_and_pathlike(tmp_path):
    hero = _save_hero(tmp_path)
    a = pp.load_hero_frame_luma(hero)
    b = pp.load_hero_frame_luma(str(hero))
    assert a.shape == (32, 48)
    assert a.dtype == np.float64
    np.testing.assert_array_equal(a, b)
    np.testing.assert_array_equal(a, _scene().astype(np.float64))


def test_load_grayscale_rgb_and_modes():
    gray = _scene()
    rgb = np.stack([gray, gray, gray], axis=-1)
    np.testing.assert_array_equal(pp.load_hero_frame_luma(gray), pp.load_hero_frame_luma(rgb))
    np.testing.assert_array_equal(
        pp.load_hero_frame_luma(gray), pp.load_hero_frame_luma(gray[..., None])
    )
    np.testing.assert_array_equal(
        pp.load_hero_frame_luma(Image.fromarray(gray).convert("P")), gray.astype(np.float64)
    )


def test_load_luma_weights_for_colour():
    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    rgb[..., 0] = 255
    assert np.allclose(pp.load_hero_frame_luma(rgb), 0.299 * 255)
    rgb[..., 0] = 0
    rgb[..., 1] = 255
    assert np.allclose(pp.load_hero_frame_luma(rgb), 0.587 * 255)


def test_transparency_is_composited_over_white():
    rgba = np.zeros((3, 3, 4), dtype=np.uint8)
    luma = pp.load_hero_frame_luma(rgba)
    assert np.allclose(luma, 255.0)
    img = Image.fromarray(rgba, mode="RGBA")
    assert np.allclose(pp.load_hero_frame_luma(img), 255.0)
    half = rgba.copy()
    half[..., 3] = 255
    half[..., :3] = 0
    assert np.allclose(pp.load_hero_frame_luma(half), 0.0)


def test_float_arrays_in_unit_range_are_scaled():
    f = np.zeros((4, 4), dtype=np.float64)
    f[:, 2:] = 1.0
    luma = pp.load_hero_frame_luma(f)
    assert luma.max() == 255.0
    assert luma.min() == 0.0
    big = np.zeros((4, 4), dtype=np.float32)
    big[:, 2:] = 200.0
    assert pp.load_hero_frame_luma(big).max() == 200.0


def test_dark_float_hero_frame_matches_generate(tmp_path):
    dark = np.zeros((16, 16), dtype=np.float64)
    dark[:, 8:] = 0.004
    direct = pp.save_control_pass_png(pp.extract_edge_map(dark), tmp_path / "direct.png")
    res = pp.generate_control_passes(dark, tmp_path / "gen", passes=["canny"])
    assert res.output_hashes == (direct,)
    assert pp.extract_edge_map(dark).sum() > 0


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((2, 2), dtype=bool),
        np.zeros((2, 2), dtype=np.complex128),
        np.zeros((2, 2, 2), dtype=np.uint8),
        np.zeros((2, 2, 3, 1), dtype=np.uint8),
        np.zeros((0, 3), dtype=np.uint8),
        np.full((2, 2), np.nan),
        np.full((2, 2), np.inf),
        5,
        None,
        ["a"],
    ],
)
def test_load_rejects_invalid_sources(bad):
    with pytest.raises(pp.PreprocessorError):
        pp.load_hero_frame_luma(bad)


def test_load_rejects_bad_paths(tmp_path):
    with pytest.raises(pp.PreprocessorError, match="not found"):
        pp.load_hero_frame_luma(tmp_path / "missing.png")
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"not an image")
    with pytest.raises(pp.PreprocessorError, match="cannot be read"):
        pp.load_hero_frame_luma(junk)
    with pytest.raises(pp.PreprocessorError):
        pp.load_hero_frame_luma("   ")
    with pytest.raises(pp.PreprocessorError):
        pp.load_hero_frame_luma("a\x00b.png")


# --------------------------------------------------------------------------- #
# Edge map
# --------------------------------------------------------------------------- #
def test_edge_map_binary_and_locates_vertical_boundary():
    e = pp.extract_edge_map(_scene())
    assert e.dtype == np.uint8 and e.shape == (32, 48)
    assert set(np.unique(e).tolist()) <= {0, 255}
    cols = np.nonzero(e[0])[0]
    assert cols.size > 0
    assert cols.min() >= 20 and cols.max() <= 27
    assert e[24:, :16].sum() == 0
    assert e[:, 32:].sum() == 0


def test_edge_map_flat_image_is_empty():
    assert pp.extract_edge_map(np.full((8, 8), 77, dtype=np.uint8)).sum() == 0
    assert pp.extract_edge_map(np.array([[3]], dtype=np.uint8)).tolist() == [[0]]


def test_edge_map_accepts_path_and_pil(tmp_path):
    hero = _save_hero(tmp_path)
    a = pp.extract_edge_map(hero)
    b = pp.extract_edge_map(Image.open(hero))
    c = pp.extract_edge_map(_scene())
    np.testing.assert_array_equal(a, b)
    np.testing.assert_array_equal(a, c)


def test_edge_map_without_blur_is_thinner():
    sharp = pp.extract_edge_map(_scene(), blur_sigma=0.0)
    soft = pp.extract_edge_map(_scene())
    assert (sharp > 0).sum() <= (soft > 0).sum()
    assert sharp[0].sum() > 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"low": 0.5, "high": 0.5},
        {"low": 0.6, "high": 0.2},
        {"low": -0.1},
        {"high": 1.5},
        {"low": True},
        {"high": "0.3"},
        {"blur_sigma": -1.0},
        {"blur_sigma": 21.0},
        {"blur_sigma": float("nan")},
    ],
)
def test_edge_map_rejects_bad_options(kwargs):
    with pytest.raises(pp.PreprocessorError):
        pp.extract_edge_map(_scene(), **cast(Any, kwargs))


def test_hysteresis_keeps_connected_weak_pixels_only():
    strong = np.zeros((5, 5), dtype=bool)
    weak = np.zeros((5, 5), dtype=bool)
    strong[2, 0] = True
    weak[2, 1] = True
    weak[3, 2] = True
    weak[0, 4] = True
    kept = pp._hysteresis(strong, weak)
    assert kept[2, 1] and kept[3, 2]
    assert not kept[0, 4]


# --------------------------------------------------------------------------- #
# Lineart map
# --------------------------------------------------------------------------- #
def test_lineart_black_lines_on_white():
    ln = pp.extract_lineart_map(_scene())
    assert ln.dtype == np.uint8 and ln.shape == (32, 48)
    assert set(np.unique(ln).tolist()) <= {0, 255}
    assert (ln[0, 22:27] == 0).any()
    assert (ln[:, 40:] == 255).all()
    assert (ln[:, :2] == 255).all()


def test_lineart_flat_image_is_white():
    assert (pp.extract_lineart_map(np.full((6, 6), 10, dtype=np.uint8)) == 255).all()


def test_lineart_threshold_controls_density():
    loose = pp.extract_lineart_map(_scene(), threshold=0.01)
    strict = pp.extract_lineart_map(_scene(), threshold=0.9)
    assert (loose == 0).sum() >= (strict == 0).sum()
    zero = pp.extract_lineart_map(_scene(), threshold=0.0)
    assert (zero == 0).sum() >= (loose == 0).sum()


@pytest.mark.parametrize("kwargs", [{"threshold": -0.1}, {"threshold": 1.1}, {"threshold": None}, {"blur_sigma": "x"}])
def test_lineart_rejects_bad_options(kwargs):
    with pytest.raises(pp.PreprocessorError):
        pp.extract_lineart_map(_scene(), **cast(Any, kwargs))


# --------------------------------------------------------------------------- #
# Luma depth proxy
# --------------------------------------------------------------------------- #
def test_depth_proxy_normalized_range_and_order():
    d = pp.extract_luma_depth_proxy(_scene(), blur_sigma=0.0)
    assert d.dtype == np.uint8 and d.shape == (32, 48)
    assert d.min() == 0 and d.max() == 255
    assert d[0, 0] == 0 and d[10, 6] > 0 and d[0, 47] == 255


def test_depth_proxy_invert_and_no_normalize():
    base = pp.extract_luma_depth_proxy(_scene())
    inv = pp.extract_luma_depth_proxy(_scene(), invert=True)
    np.testing.assert_array_equal(inv.astype(int), 255 - base.astype(int))
    raw = pp.extract_luma_depth_proxy(_scene(), normalize=False, blur_sigma=0.0)
    np.testing.assert_array_equal(raw, _scene())


def test_depth_proxy_flat_image_keeps_level():
    d = pp.extract_luma_depth_proxy(np.full((5, 5), 77, dtype=np.uint8))
    assert (d == 77).all()


def test_depth_proxy_blur_smooths():
    sharp = pp.extract_luma_depth_proxy(_scene(), blur_sigma=0.0)
    blurred = pp.extract_luma_depth_proxy(_scene(), blur_sigma=3.0)
    assert not np.array_equal(sharp, blurred)


@pytest.mark.parametrize("kwargs", [{"invert": 1}, {"normalize": "yes"}, {"blur_sigma": 100}])
def test_depth_proxy_rejects_bad_options(kwargs):
    with pytest.raises(pp.PreprocessorError):
        pp.extract_luma_depth_proxy(_scene(), **cast(Any, kwargs))


# --------------------------------------------------------------------------- #
# Dispatch, saving
# --------------------------------------------------------------------------- #
def test_extract_control_pass_map_dispatch():
    s = _scene()
    np.testing.assert_array_equal(pp.extract_control_pass_map(s, "canny"), pp.extract_edge_map(s))
    np.testing.assert_array_equal(pp.extract_control_pass_map(s, "lineart"), pp.extract_lineart_map(s))
    np.testing.assert_array_equal(pp.extract_control_pass_map(s, "depth"), pp.extract_luma_depth_proxy(s))
    for bad in ("normal", "pose", "", None, 3):
        with pytest.raises(pp.PreprocessorError, match="unknown pass"):
            pp.extract_control_pass_map(s, cast(Any, bad))


def test_save_png_is_grayscale_without_metadata(tmp_path):
    out = tmp_path / "nested" / "map.png"
    digest = pp.save_control_pass_png(pp.extract_edge_map(_scene()), out)
    assert digest == _sha(out)
    with Image.open(out) as im:
        assert im.mode == "L"
        assert im.size == (48, 32)
        assert im.info == {}
    again = pp.save_control_pass_png(pp.extract_edge_map(_scene()), tmp_path / "again.png")
    assert again == digest


@pytest.mark.parametrize(
    "arr",
    [np.zeros((2, 2), dtype=np.float64), np.zeros((2, 2, 3), dtype=np.uint8), np.zeros((0, 2), dtype=np.uint8)],
)
def test_save_png_rejects_bad_arrays(tmp_path, arr):
    with pytest.raises(pp.PreprocessorError):
        pp.save_control_pass_png(arr, tmp_path / "x.png")


# --------------------------------------------------------------------------- #
# generate_control_passes
# --------------------------------------------------------------------------- #
def test_generate_writes_named_passes_and_receipt(tmp_path):
    hero = _save_hero(tmp_path)
    out = tmp_path / "cp"
    res = pp.generate_control_passes(hero, out, shot_id="S01_A")
    assert res.passes == ("depth", "canny", "lineart")
    assert res.output_paths == (
        "depth/S01_A_depth_0001.png",
        "canny/S01_A_canny_0001.png",
        "lineart/S01_A_lineart_0001.png",
    )
    for rel, digest in zip(res.output_paths, res.output_hashes, strict=True):
        assert _sha(out / rel) == digest
    d = res.to_dict()
    assert d["stage"] == "control_pass_preprocess"
    assert d["hero_frame"] == "hero.png"
    assert d["source_sha256"] == _sha(hero)
    assert (d["width"], d["height"], d["frame"]) == (48, 32, 1)
    assert d["passed"] is True and d["cost_usd"] == 0.0 and d["stochastic"] is False
    text = json.dumps(d)
    assert str(tmp_path) not in text


def test_generate_matches_direct_extractors(tmp_path):
    hero = _save_hero(tmp_path)
    res = pp.generate_control_passes(hero, tmp_path / "cp")
    for name, rel in zip(res.passes, res.output_paths, strict=True):
        direct = pp.save_control_pass_png(pp.extract_control_pass_map(hero, name), tmp_path / f"{name}.png")
        with Image.open(tmp_path / "cp" / rel) as a, Image.open(tmp_path / f"{name}.png") as b:
            np.testing.assert_array_equal(np.asarray(a), np.asarray(b))
        assert direct == _sha(tmp_path / f"{name}.png")


def test_generate_is_byte_identical_across_runs(tmp_path):
    hero = _save_hero(tmp_path)
    a = pp.generate_control_passes(hero, tmp_path / "a")
    b = pp.generate_control_passes(hero, tmp_path / "b")
    assert a.output_hashes == b.output_hashes
    for rel in a.output_paths:
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()
    c = pp.generate_control_passes(hero, tmp_path / "a")
    assert c == a


def test_generate_in_subprocess_is_identical(tmp_path):
    hero = _save_hero(tmp_path)
    code = (
        "import sys; from animepipe.blueprint_3d import preprocessors as pp; "
        "r = pp.generate_control_passes(sys.argv[1], sys.argv[2], shot_id='S02'); print(','.join(r.output_hashes))"
    )
    root = Path(__file__).resolve().parents[1]
    outs = []
    for i in range(2):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code, str(hero), str(tmp_path / f"sub{i}")],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        outs.append(proc.stdout.strip())
    local = pp.generate_control_passes(hero, tmp_path / "local", shot_id="S02")
    assert outs[0] == outs[1] == ",".join(local.output_hashes)


def test_generate_subset_reorder_and_frame_padding(tmp_path):
    res = pp.generate_control_passes(
        _scene(), tmp_path, shot_id="S03", passes=["lineart", "depth"], frame=12345
    )
    assert res.passes == ("depth", "lineart")
    assert res.output_paths == ("depth/S03_depth_12345.png", "lineart/S03_lineart_12345.png")
    assert res.hero_frame == "<memory>" and res.source_sha256 is None
    zero = pp.generate_control_passes(_scene(), tmp_path, passes=("canny",), frame=0)
    assert zero.output_paths == ("canny/shot_canny_0000.png",)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"shot_id": ""},
        {"shot_id": "../x"},
        {"shot_id": "a/b"},
        {"shot_id": 5},
        {"frame": -1},
        {"frame": True},
        {"frame": 1.0},
        {"passes": "canny"},
        {"passes": []},
        {"passes": ["canny", "canny"]},
        {"passes": ["normal"]},
        {"passes": [1]},
        {"passes": None},
    ],
)
def test_generate_rejects_bad_arguments(tmp_path, kwargs):
    with pytest.raises(pp.PreprocessorError):
        pp.generate_control_passes(_scene(), tmp_path, **cast(Any, kwargs))
    assert list(tmp_path.iterdir()) == []


def test_generate_rejects_bad_output_dir():
    with pytest.raises(pp.PreprocessorError):
        pp.generate_control_passes(_scene(), "")


def test_tiny_and_odd_sizes(tmp_path):
    for shape in ((1, 1), (1, 5), (5, 1), (2, 3)):
        arr = np.arange(shape[0] * shape[1], dtype=np.uint8).reshape(shape) * 20
        res = pp.generate_control_passes(arr, tmp_path / f"{shape[0]}x{shape[1]}")
        assert (res.height, res.width) == shape
        assert len(res.output_paths) == 3


# --------------------------------------------------------------------------- #
# Module hygiene
# --------------------------------------------------------------------------- #
def test_module_public_api_and_constants():
    for name in pp.__all__:
        assert hasattr(pp, name)
    assert pp.PREPROCESSOR_PASSES == ("depth", "canny", "lineart")
    assert issubclass(pp.PreprocessorError, ValueError)


def test_module_has_no_network_or_ml_imports():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "hashlib", "math", "os", "re", "collections", "dataclasses", "pathlib", "typing", "numpy", "PIL"}


def test_module_and_tests_have_no_host_paths_or_suppressions():
    host = "/" + "workspace" + "/"
    suppression = re.compile("#\\s*(no" + "qa|type:\\s*ign" + "ore|prag" + "ma)")
    for path in (MODULE_PATH, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert host not in text
        assert not suppression.search(text)
