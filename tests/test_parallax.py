"""Tests for the multi-plane parallax compositor (animepipe.puppet_2d.parallax)."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.puppet_2d import parallax
from animepipe.puppet_2d.camera_curves import CameraCurve
from animepipe.puppet_2d.parallax import (
    DEFAULT_PLANE_DEPTHS,
    PLANE_ROLES,
    CameraPose,
    ParallaxError,
    ParallaxLayer,
    ParallaxScene,
    camera_pose_for_frame,
    camera_pose_from_crop,
    compose_parallax_frame,
    layer_transform,
    make_plane_layer,
    render_parallax_sequence,
    validate_parallax_scene,
)

W, H = 64, 48


def _solid(color: tuple[int, int, int, int], size: tuple[int, int] = (W, H)) -> Image.Image:
    return Image.new("RGBA", size, color)


def _marker(x: int, y: int, size: tuple[int, int] = (W, H)) -> Image.Image:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.putpixel((x, y), (255, 255, 255, 255))
    return img


def _centroid_x(frame: Image.Image, channel: int = 1, thresh: int = 128) -> float:
    arr = np.asarray(frame)
    mask = arr[..., channel] > thresh
    ys, xs = np.nonzero(mask)
    assert xs.size > 0
    weights = arr[..., 3][mask].astype(np.float64)
    return float(np.average(xs, weights=weights))


def _digest(frames: list[Image.Image]) -> str:
    h = hashlib.sha256()
    for f in frames:
        h.update(f.tobytes())
    return h.hexdigest()


def _scene(**kw: object) -> ParallaxScene:
    layers = [ParallaxLayer("bg", _solid((200, 0, 0, 255)), depth=0.25)]
    base: dict[str, object] = {"width": W, "height": H, "layers": layers}
    base.update(kw)
    return ParallaxScene(**base)


# --------------------------------------------------------------------------- #
# Camera pose
# --------------------------------------------------------------------------- #
def test_full_frame_crop_is_identity_pose() -> None:
    pose = camera_pose_from_crop(W, H, (0, 0, W, H))
    assert pose == CameraPose(1.0, 1.0, 0.0, 0.0, (0, 0, W, H))


def test_pose_matches_camera_curve_crop_box() -> None:
    cam = CameraCurve("pan", easing="linear", zoom=1.5, pan_x=1.0)
    scene = _scene(camera=cam)
    for i in range(5):
        box = cam.crop_box(W, H, i, 5)
        pose = camera_pose_for_frame(scene, i, 5)
        assert pose.crop_box == box
        assert pose.zoom_x == pytest.approx(W / (box[2] - box[0]))
        assert pose.pan_x == pytest.approx((box[0] + box[2]) / 2 - W / 2)


def test_no_camera_gives_identity_pose() -> None:
    pose = camera_pose_for_frame(_scene(), 2, 3)
    assert (pose.zoom_x, pose.zoom_y, pose.pan_x, pose.pan_y) == (1.0, 1.0, 0.0, 0.0)


def test_pan_moves_crop_left_to_right() -> None:
    scene = _scene(camera=CameraCurve("pan", easing="linear", zoom=1.5, pan_x=1.0))
    pans = [camera_pose_for_frame(scene, i, 5).pan_x for i in range(5)]
    assert pans == sorted(pans)
    assert pans[0] < 0 < pans[-1]


@pytest.mark.parametrize("box", [(0, 0, 0, 5), (0, 0, W + 1, H), (-1, 0, 5, 5), (0, 0, 5)])
def test_bad_crop_box_rejected(box: tuple[int, ...]) -> None:
    with pytest.raises(ParallaxError):
        camera_pose_from_crop(W, H, box)


@pytest.mark.parametrize(("idx", "total"), [(-1, 3), (3, 3), (0, 0), (True, 3)])
def test_bad_frame_index_rejected(idx: int, total: int) -> None:
    with pytest.raises(ParallaxError):
        camera_pose_for_frame(_scene(), idx, total)
    with pytest.raises(ParallaxError):
        compose_parallax_frame(_scene(), idx, total)


# --------------------------------------------------------------------------- #
# Layer transform
# --------------------------------------------------------------------------- #
def test_layer_transform_depth_scaling() -> None:
    pose = CameraPose(1.5, 1.5, 4.0, -2.0, (0, 0, 1, 1))
    assert layer_transform(pose, 0.0) == (1.0, 1.0, 0.0, 0.0)
    assert layer_transform(pose, 1.0) == pytest.approx((1.5, 1.5, -6.0, 3.0))
    sx, sy, dx, dy = layer_transform(pose, 0.5)
    assert (sx, sy, dx, dy) == pytest.approx((1.25, 1.25, -3.0, 1.5))


def test_layer_transform_rejects_negative_depth() -> None:
    with pytest.raises(ParallaxError):
        layer_transform(CameraPose(1.0, 1.0, 0.0, 0.0, (0, 0, 1, 1)), -0.1)


# --------------------------------------------------------------------------- #
# Plane roles
# --------------------------------------------------------------------------- #
def test_plane_roles_and_default_depths() -> None:
    assert PLANE_ROLES == ("background", "midground", "rig", "foreground")
    depths = [DEFAULT_PLANE_DEPTHS[r] for r in PLANE_ROLES]
    assert depths == sorted(depths)
    assert DEFAULT_PLANE_DEPTHS["rig"] == 1.0


def test_make_plane_layer_defaults_and_override() -> None:
    img = _solid((0, 0, 0, 255))
    bg = make_plane_layer("background", img)
    assert bg.name == "background" and bg.role == "background"
    assert bg.depth == DEFAULT_PLANE_DEPTHS["background"]
    fg = make_plane_layer("foreground", img, name="fg_a", depth=2.0)
    assert (fg.name, fg.depth, fg.role) == ("fg_a", 2.0, "foreground")
    with pytest.raises(ParallaxError):
        make_plane_layer("sky", img)


# --------------------------------------------------------------------------- #
# Compositing
# --------------------------------------------------------------------------- #
def test_identity_camera_returns_layer_unchanged() -> None:
    rng = np.random.default_rng(7)
    arr = rng.integers(0, 256, size=(H, W, 4), dtype=np.uint8)
    arr[..., 3] = 255
    img = Image.fromarray(arr, mode="RGBA")
    for resample in ("bilinear", "nearest"):
        scene = ParallaxScene(W, H, [ParallaxLayer("bg", img)], resample=resample)
        out = compose_parallax_frame(scene, 0, 1)
        assert out.mode == "RGBA" and out.size == (W, H)
        assert np.array_equal(np.asarray(out), arr)


def test_none_fit_identity_placement() -> None:
    fg = _marker(10, 20)
    scene = ParallaxScene(W, H, [ParallaxLayer("fg", fg, fit="none")], resample="nearest")
    out = np.asarray(compose_parallax_frame(scene, 0, 1))
    assert np.array_equal(out, np.asarray(fg))


def test_back_to_front_order() -> None:
    back = ParallaxLayer("bg", _solid((255, 0, 0, 255)))
    front = ParallaxLayer("fg", _solid((0, 0, 255, 255)))
    out = compose_parallax_frame(ParallaxScene(W, H, [back, front]), 0, 1)
    assert out.getpixel((5, 5)) == (0, 0, 255, 255)
    out2 = compose_parallax_frame(ParallaxScene(W, H, [front, back]), 0, 1)
    assert out2.getpixel((5, 5)) == (255, 0, 0, 255)


def test_transparent_front_shows_back() -> None:
    back = ParallaxLayer("bg", _solid((255, 0, 0, 255)))
    front = ParallaxLayer("fg", _solid((0, 0, 255, 0)))
    out = compose_parallax_frame(ParallaxScene(W, H, [back, front]), 0, 1)
    assert out.getpixel((5, 5)) == (255, 0, 0, 255)


def test_opacity_blends_and_zero_opacity_skips() -> None:
    back = ParallaxLayer("bg", _solid((255, 0, 0, 255)))
    half = ParallaxLayer("fg", _solid((0, 0, 255, 255)), opacity=0.5)
    px = compose_parallax_frame(ParallaxScene(W, H, [back, half]), 0, 1).getpixel((5, 5))
    assert isinstance(px, tuple)
    assert px[0] == pytest.approx(128, abs=2) and px[2] == pytest.approx(128, abs=2)
    zero = ParallaxLayer("fg", _solid((0, 0, 255, 255)), opacity=0.0)
    out = compose_parallax_frame(ParallaxScene(W, H, [back, zero]), 0, 1)
    assert out.getpixel((5, 5)) == (255, 0, 0, 255)


def test_background_fill_used_when_layers_transparent() -> None:
    scene = ParallaxScene(
        W, H, [ParallaxLayer("fg", _solid((0, 0, 0, 0)))], background=(10, 20, 30)
    )
    assert compose_parallax_frame(scene, 0, 1).getpixel((1, 1)) == (10, 20, 30, 255)


def test_parallax_separates_depths_under_pan() -> None:
    cam = CameraCurve("pan", easing="linear", zoom=1.5, pan_x=1.0)
    bg = ParallaxLayer("bg", _solid((200, 0, 0, 255)), depth=0.0)
    far = ParallaxLayer("far", _marker(32, 24), depth=0.25, fit="none")
    ref = ParallaxLayer("ref", _marker(32, 24), depth=1.0, fit="none")
    near = ParallaxLayer("near", _marker(32, 24), depth=1.35, fit="none")

    def shift(layer: ParallaxLayer, idx: int) -> float:
        scene = ParallaxScene(W, H, [bg, layer], camera=cam)
        start = _centroid_x(compose_parallax_frame(scene, 0, 5))
        end = _centroid_x(compose_parallax_frame(scene, idx, 5))
        return end - start

    s_far, s_ref, s_near = shift(far, 4), shift(ref, 4), shift(near, 4)
    # Camera pans right, so content slides left; nearer planes slide further.
    assert s_near < s_ref < s_far < 0
    assert s_ref == pytest.approx(s_far * 4.0, rel=0.15)


def test_locked_depth_zero_layer_does_not_move() -> None:
    cam = CameraCurve("ken_burns", easing="linear", zoom=1.4, pan_x=1.0, pan_y=0.5)
    img = _solid((0, 200, 0, 255))
    locked = ParallaxScene(W, H, [ParallaxLayer("sky", img, depth=0.0)], camera=cam)
    still = ParallaxScene(W, H, [ParallaxLayer("sky", img, depth=0.0)])
    a = compose_parallax_frame(locked, 4, 5)
    b = compose_parallax_frame(still, 0, 1)
    assert np.array_equal(np.asarray(a), np.asarray(b))


def test_zoom_scales_reference_layer_about_centre() -> None:
    cam = CameraCurve("static", zoom=2.0)
    left = ParallaxLayer("m", _marker(16, 24), fit="none", depth=1.0)
    scene = ParallaxScene(W, H, [left], camera=cam, resample="nearest")
    pose = camera_pose_for_frame(scene, 0, 1)
    sx, _, dx, _ = layer_transform(pose, 1.0)
    expected = W / 2 + (16.5 - W / 2) * sx + dx
    got = _centroid_x(compose_parallax_frame(scene, 0, 1), thresh=20)
    assert got == pytest.approx(expected - 0.5, abs=1.0)


def test_cover_fit_scales_small_layer() -> None:
    small = _solid((0, 0, 255, 255), (8, 8))
    scene = ParallaxScene(W, H, [ParallaxLayer("bg", small, fit="cover")])
    out = compose_parallax_frame(scene, 0, 1)
    assert out.getpixel((0, 0)) == (0, 0, 255, 255)
    assert out.getpixel((W - 1, H - 1)) == (0, 0, 255, 255)


def test_none_fit_offset() -> None:
    fg = _marker(0, 0)
    scene = ParallaxScene(
        W, H, [ParallaxLayer("fg", fg, fit="none", offset=(5, 7))], resample="nearest"
    )
    out = np.asarray(compose_parallax_frame(scene, 0, 1))
    assert tuple(out[7, 5]) == (255, 255, 255, 255)
    assert out[..., 3].sum() == 255


def test_rgb_input_converted() -> None:
    rgb = Image.new("RGB", (W, H), (1, 2, 3))
    out = compose_parallax_frame(ParallaxScene(W, H, [ParallaxLayer("bg", rgb)]), 0, 1)
    assert out.mode == "RGBA" and out.getpixel((3, 3)) == (1, 2, 3, 255)


# --------------------------------------------------------------------------- #
# Sequence
# --------------------------------------------------------------------------- #
def _four_plane_scene() -> ParallaxScene:
    layers = [
        make_plane_layer("background", _solid((30, 30, 80, 255))),
        make_plane_layer("midground", _solid((20, 90, 20, 160))),
        make_plane_layer("rig", _marker(30, 20)),
        make_plane_layer("foreground", _solid((0, 0, 0, 0))),
    ]
    cam = CameraCurve("ken_burns", zoom=1.3, pan_x=1.0)
    return ParallaxScene(W, H, layers, camera=cam)


def test_sequence_length_and_determinism() -> None:
    a = render_parallax_sequence(_four_plane_scene(), 6)
    b = render_parallax_sequence(_four_plane_scene(), 6)
    assert len(a) == 6
    assert _digest(a) == _digest(b)
    for i, f in enumerate(a):
        assert np.array_equal(
            np.asarray(f), np.asarray(compose_parallax_frame(_four_plane_scene(), i, 6))
        )


def test_sequence_writes_pngs(tmp_path: Path) -> None:
    out_dir = tmp_path / "frames" / "nested"
    frames = render_parallax_sequence(_four_plane_scene(), 3, out_dir, prefix="shot")
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["shot_0000.png", "shot_0001.png", "shot_0002.png"]
    for i, f in enumerate(frames):
        with Image.open(out_dir / names[i]) as saved:
            assert np.array_equal(np.asarray(saved.convert("RGBA")), np.asarray(f))


def test_sequence_accepts_str_dir(tmp_path: Path) -> None:
    render_parallax_sequence(_scene(), 1, str(tmp_path))
    assert (tmp_path / "parallax_0000.png").is_file()


@pytest.mark.parametrize("prefix", ["", "a/b", "a\\b", 3])
def test_sequence_bad_prefix_rejected(prefix: object) -> None:
    with pytest.raises(ParallaxError):
        render_parallax_sequence(_scene(), 1, prefix=prefix)


def test_sequence_bad_total_rejected() -> None:
    with pytest.raises(ParallaxError):
        render_parallax_sequence(_scene(), 0)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_validate_ok() -> None:
    validate_parallax_scene(_four_plane_scene())


@pytest.mark.parametrize(
    "kw",
    [
        {"width": 0},
        {"height": -1},
        {"width": 1.5},
        {"layers": []},
        {"layers": "bg"},
        {"camera": "pan"},
        {"background": (0, 0)},
        {"background": (0, 0, 300)},
        {"background": (0, 0, True)},
        {"resample": "lanczos"},
    ],
)
def test_validate_scene_errors(kw: dict[str, object]) -> None:
    with pytest.raises(ParallaxError):
        validate_parallax_scene(_scene(**kw))


@pytest.mark.parametrize(
    "layer",
    [
        ParallaxLayer("", _solid((0, 0, 0, 255))),
        ParallaxLayer("x", "not an image"),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), depth=-1.0),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), depth=float("nan")),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), role="sky"),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), fit="stretch"),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), offset=(1,)),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), opacity=1.5),
        ParallaxLayer("x", _solid((0, 0, 0, 255)), opacity=-0.1),
    ],
)
def test_validate_layer_errors(layer: ParallaxLayer) -> None:
    with pytest.raises(ParallaxError):
        validate_parallax_scene(ParallaxScene(W, H, [layer]))


def test_non_layer_entry_rejected() -> None:
    with pytest.raises(ParallaxError):
        validate_parallax_scene(ParallaxScene(W, H, [object()]))


def test_duplicate_names_rejected() -> None:
    layers = [ParallaxLayer("a", _solid((0, 0, 0, 255))), ParallaxLayer("a", _solid((1, 1, 1, 255)))]
    with pytest.raises(ParallaxError, match="duplicate"):
        validate_parallax_scene(ParallaxScene(W, H, layers))


def test_non_scene_rejected() -> None:
    with pytest.raises(ParallaxError):
        validate_parallax_scene({})


def test_error_is_value_error() -> None:
    assert issubclass(ParallaxError, ValueError)


# --------------------------------------------------------------------------- #
# Hygiene
# --------------------------------------------------------------------------- #
def test_module_has_no_network_or_suppression() -> None:
    src = Path(parallax.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert not mods & {"requests", "httpx", "aiohttp", "urllib", "http", "socket"}
    banned = ["# " + "noqa", "# " + "type: ignore", "# " + "pragma", "/" + "workspace" + "/"]
    for token in banned:
        assert token not in src
        assert token not in Path(__file__).read_text(encoding="utf-8")


def test_public_api_exported() -> None:
    for name in parallax.__all__:
        assert hasattr(parallax, name)
    for name in ("ParallaxLayer", "ParallaxScene", "compose_parallax_frame", "render_parallax_sequence"):
        assert name in parallax.__all__
