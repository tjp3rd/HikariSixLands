"""Tests for deterministic seeded 2D atmospheric particle overlays (animepipe.puppet_2d.fx_particles)."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.puppet_2d import fx_particles
from animepipe.puppet_2d.fx_particles import (
    ParticlePreset,
    ParticleSpec,
    composite_particles_on_frame,
    render_particle_frame,
)
from tests.private_term_hashes import contains_private_term

W, H = 96, 64
PRESETS = ["rain", "snow", "embers", "dust", "speedlines"]
ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "puppet_2d" / "fx_particles.py",
    ROOT / "tests" / "test_fx_particles.py",
)


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img, dtype=np.uint8)


def _spec(preset: str, **kw: object) -> ParticleSpec:
    params: dict[str, object] = {"preset": preset, "seed": 11, "density": 12.0}
    params.update(kw)
    return ParticleSpec(**params)


def test_exports_are_explicit_and_exact() -> None:
    assert fx_particles.__all__ == [
        "ParticlePreset",
        "ParticleSpec",
        "composite_particles_on_frame",
        "render_particle_frame",
    ]
    for name in fx_particles.__all__:
        assert hasattr(fx_particles, name)


def test_preset_enum_values() -> None:
    assert sorted(p.value for p in ParticlePreset) == sorted(PRESETS)
    assert ParticlePreset.RAIN == "rain"


@pytest.mark.parametrize("preset", PRESETS)
def test_render_returns_rgba_overlay(preset: str) -> None:
    img = render_particle_frame(W, H, 3, _spec(preset))
    assert isinstance(img, Image.Image)
    assert img.mode == "RGBA"
    assert img.size == (W, H)
    alpha = _arr(img)[..., 3]
    assert int((alpha > 0).sum()) > 0
    assert int((alpha == 0).sum()) > 0


@pytest.mark.parametrize("preset", PRESETS)
def test_same_inputs_bit_identical(preset: str) -> None:
    spec = _spec(preset, seed=42)
    a = _arr(render_particle_frame(W, H, 7, spec))
    b = _arr(render_particle_frame(W, H, 7, ParticleSpec(preset=ParticlePreset(preset), seed=42, density=12.0)))
    assert a.tobytes() == b.tobytes()


@pytest.mark.parametrize("preset", PRESETS)
def test_frames_render_independent_of_order(preset: str) -> None:
    spec = _spec(preset)
    forward = [_arr(render_particle_frame(W, H, i, spec)).tobytes() for i in range(4)]
    backward = [_arr(render_particle_frame(W, H, i, spec)).tobytes() for i in reversed(range(4))]
    assert forward == list(reversed(backward))


@pytest.mark.parametrize("preset", PRESETS)
def test_animation_changes_between_frames(preset: str) -> None:
    spec = _spec(preset)
    a = _arr(render_particle_frame(W, H, 0, spec)).tobytes()
    b = _arr(render_particle_frame(W, H, 1, spec)).tobytes()
    assert a != b


@pytest.mark.parametrize("preset", PRESETS)
def test_different_seeds_differ(preset: str) -> None:
    a = _arr(render_particle_frame(W, H, 2, _spec(preset, seed=1))).tobytes()
    b = _arr(render_particle_frame(W, H, 2, _spec(preset, seed=2))).tobytes()
    assert a != b


def test_different_presets_differ() -> None:
    outs = {_arr(render_particle_frame(W, H, 2, _spec(p))).tobytes() for p in PRESETS}
    assert len(outs) == len(PRESETS)


def test_no_global_rng_mutation() -> None:
    np_before = np.random.get_state()
    py_before = random.getstate()
    for preset in PRESETS:
        render_particle_frame(W, H, 5, _spec(preset))
    np.random.seed(123)
    seeded_first = np.random.rand(4)
    np.random.seed(123)
    for preset in PRESETS:
        composite_particles_on_frame(Image.new("RGBA", (W, H)), 5, _spec(preset))
    seeded_second = np.random.rand(4)
    assert np.array_equal(seeded_first, seeded_second)
    np.random.set_state(np_before)
    assert random.getstate() == py_before


def test_global_numpy_seed_does_not_affect_output() -> None:
    spec = _spec("snow")
    np.random.seed(1)
    a = _arr(render_particle_frame(W, H, 4, spec)).tobytes()
    np.random.seed(999)
    np.random.rand(10)
    b = _arr(render_particle_frame(W, H, 4, spec)).tobytes()
    assert a == b


def test_zero_density_or_opacity_gives_empty_overlay() -> None:
    for kw in ({"density": 0.0}, {"opacity": 0.0}, {"size": 0.0}):
        img = render_particle_frame(W, H, 1, _spec("rain", **kw))
        assert int(_arr(img)[..., 3].sum()) == 0


def test_tiny_canvas_with_positive_density_has_particle() -> None:
    img = render_particle_frame(8, 8, 0, ParticleSpec(preset="dust", seed=3))
    assert img.size == (8, 8)
    assert int((_arr(img)[..., 3] > 0).sum()) >= 1


def test_one_pixel_canvas() -> None:
    img = render_particle_frame(1, 1, 9, _spec("speedlines"))
    assert img.size == (1, 1)


def test_custom_color_is_used() -> None:
    img = render_particle_frame(W, H, 0, _spec("snow", color=(255, 0, 0)))
    a = _arr(img)
    lit = a[a[..., 3] > 0]
    assert len(lit) > 0
    assert set(np.unique(lit[:, 0]).tolist()) == {255}
    assert int(lit[:, 1].max()) == 0 and int(lit[:, 2].max()) == 0


def test_wind_override_changes_output() -> None:
    a = _arr(render_particle_frame(W, H, 3, _spec("rain"))).tobytes()
    b = _arr(render_particle_frame(W, H, 3, _spec("rain", wind_deg=-30.0))).tobytes()
    assert a != b


def test_composite_on_pil_image_matches_alpha_composite() -> None:
    base = Image.new("RGBA", (W, H), (20, 40, 60, 255))
    spec = _spec("embers")
    out = composite_particles_on_frame(base, 6, spec)
    expected = Image.alpha_composite(base, render_particle_frame(W, H, 6, spec))
    assert out.mode == "RGBA" and out.size == (W, H)
    assert _arr(out).tobytes() == _arr(expected).tobytes()
    assert _arr(base).tobytes() == _arr(Image.new("RGBA", (W, H), (20, 40, 60, 255))).tobytes()


def test_composite_opaque_base_stays_opaque() -> None:
    base = Image.new("RGB", (W, H), (10, 10, 10))
    out = composite_particles_on_frame(base, 2, _spec("snow"))
    assert int(_arr(out)[..., 3].min()) == 255
    assert _arr(out)[..., :3].tobytes() != _arr(base.convert("RGBA"))[..., :3].tobytes()


def test_composite_accepts_numpy_arrays() -> None:
    rgba = np.full((H, W, 4), 128, dtype=np.uint8)
    rgb = np.full((H, W, 3), 128, dtype=np.uint8)
    spec = _spec("dust")
    out_a = composite_particles_on_frame(rgba, 1, spec)
    out_b = composite_particles_on_frame(rgb, 1, spec)
    assert out_a.mode == "RGBA" and out_a.size == (W, H)
    assert _arr(out_a).tobytes() == _arr(composite_particles_on_frame(Image.fromarray(rgba, "RGBA"), 1, spec)).tobytes()
    assert _arr(out_b).tobytes() == _arr(composite_particles_on_frame(Image.fromarray(rgb, "RGB"), 1, spec)).tobytes()
    assert int(_arr(out_b)[..., 3].min()) == 255
    assert int(rgba.min()) == 128 and int(rgba.max()) == 128


def test_composite_is_deterministic() -> None:
    base = Image.new("RGBA", (W, H), (5, 5, 5, 200))
    spec = _spec("speedlines", seed=77)
    a = _arr(composite_particles_on_frame(base, 8, spec)).tobytes()
    b = _arr(composite_particles_on_frame(base, 8, spec)).tobytes()
    assert a == b


@pytest.mark.parametrize(
    ("args", "match"),
    [
        ((0, H, 0), "width"),
        ((W, -1, 0), "height"),
        ((W, H, -1), "frame_idx"),
        ((True, H, 0), "width"),
        ((W, H, 1.5), "frame_idx"),
    ],
)
def test_render_rejects_bad_dimensions(args: tuple[object, object, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        render_particle_frame(*args, ParticleSpec())


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"preset": "fog"}, "preset"),
        ({"preset": 3}, "preset"),
        ({"seed": -1}, "seed"),
        ({"seed": True}, "seed"),
        ({"density": -0.1}, "density"),
        ({"density": float("nan")}, "density"),
        ({"opacity": 1.5}, "opacity"),
        ({"opacity": "x"}, "opacity"),
        ({"size": -1.0}, "size"),
        ({"speed": float("inf")}, "speed"),
        ({"wind_deg": "left"}, "wind_deg"),
        ({"color": (1, 2)}, "color"),
        ({"color": (0, 0, 256)}, "color"),
        ({"color": "red"}, "color"),
        ({"color": (0.5, 0, 0)}, "color"),
    ],
)
def test_render_rejects_bad_spec(kw: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        render_particle_frame(W, H, 0, ParticleSpec(**kw))


def test_render_rejects_non_spec() -> None:
    with pytest.raises(ValueError, match="ParticleSpec"):
        render_particle_frame(W, H, 0, {"preset": "rain"})


@pytest.mark.parametrize(
    "bad",
    [
        "not an image",
        np.zeros((H, W, 4), dtype=np.float32),
        np.zeros((H, W), dtype=np.uint8),
        np.zeros((H, W, 2), dtype=np.uint8),
        np.zeros((0, W, 4), dtype=np.uint8),
    ],
)
def test_composite_rejects_bad_frames(bad: object) -> None:
    with pytest.raises(ValueError):
        composite_particles_on_frame(bad, 0, ParticleSpec())


def test_composite_validates_frame_idx_and_spec() -> None:
    base = Image.new("RGBA", (W, H))
    with pytest.raises(ValueError, match="frame_idx"):
        composite_particles_on_frame(base, -2, ParticleSpec())
    with pytest.raises(ValueError, match="preset"):
        composite_particles_on_frame(base, 0, ParticleSpec(preset="fog"))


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
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "ssl"}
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
        if "animepipe" in path.parts:
            assert all(h not in text for h in host), path.name
        for token in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert token not in low, path.name
