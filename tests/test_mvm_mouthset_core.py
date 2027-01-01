"""Mouth-set renderer shared layer (W1-D): selection, retry, fallback, post, pack, receipt."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from animepipe.contract.asset_audit import audit_asset_pack
from animepipe.contract.validation_gate import load_schema
from animepipe.mouthset import capability, mapping, pack_writer, post, receipt
from animepipe.mouthset.backend_base import (
    BackendCapabilities,
    MouthSetBackend,
    MouthSetRequest,
    MouthSetResult,
)
from animepipe.mouthset.renderer import (
    MouthSetError,
    MouthSetRenderError,
    RenderOptions,
    render_mouth_set,
)

CHAR = "placeholder_singer_a"
FRAME = (64, 48)
CENTER = (32, 20)
PATCH = (20, 12)
ALL_SHAPES = ("closed", "half", "open", "A", "B", "C", "D", "E", "F", "G", "H", "X")
STANDARD = {
    "cc4_edition": "standard",
    "items": [{"item_id": "item_body", "tier": "Standard"}],
    "license_ref": "rights_record_001",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _background() -> np.ndarray:
    """Fixed background shared by every shape: gradient plus a head block."""
    w, h = FRAME
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    ys, xs = np.mgrid[0:h, 0:w]
    arr[..., 0] = (xs * 3) % 256
    arr[..., 1] = (ys * 5) % 256
    arr[..., 2] = 120
    arr[..., 3] = 255
    arr[6:40, 14:50, :3] = (210, 170, 150)
    return arr


class FakeBackend:
    """Protocol backend drawing synthetic mouths with Pillow."""

    def __init__(
        self,
        name: str,
        *,
        capable: bool = True,
        license_ok: bool = True,
        fail_times: int = 0,
        outside_drift: bool = False,
        result_backend: str | None = None,
        drop_shape: str | None = None,
    ) -> None:
        self.name = name
        self.capable = capable
        self.license_ok = license_ok
        self.fail_times = fail_times
        self.outside_drift = outside_drift
        self.result_backend = result_backend
        self.drop_shape = drop_shape
        self.render_calls = 0
        self.capability_calls = 0

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        self.capability_calls += 1
        return BackendCapabilities(
            backend=self.name,
            capable=self.capable,
            software_version=f"{self.name}-fake-1",
            license_ok=self.license_ok,
            unattended=self.name == "blender_headless",
            reasons=() if self.capable else ("fake backend disabled",),
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        self.render_calls += 1
        if self.render_calls <= self.fail_times:
            raise RuntimeError(f"{self.name} synthetic runtime failure {self.render_calls}")
        files: dict[str, Path] = {}
        work = Path(request.work_dir)
        work.mkdir(parents=True, exist_ok=True)
        for index, shape in enumerate(request.shapes):
            if shape == self.drop_shape:
                continue
            arr = _background()
            # Mouth drawing stays inside the patch box around CENTER.
            height = 1 + (index % 5)
            arr[CENTER[1] - height : CENTER[1] + height, CENTER[0] - 5 : CENTER[0] + 5, :3] = (
                90 + 10 * index,
                30,
                40,
            )
            if self.outside_drift and index == 1:
                arr[2, 2, 0] = (int(arr[2, 2, 0]) + 40) % 256
            path = work / f"{shape}.png"
            Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
            files[shape] = path
        return MouthSetResult(
            backend=self.result_backend or self.name,
            files=files,
            software_version=f"{self.name}-fake-1",
            receipt={"template_sha256": request.character_sha256},
        )


def _request(tmp_path: Path, *, license_record: dict | None = None, shapes=ALL_SHAPES, **kw) -> MouthSetRequest:
    ref = tmp_path / "character.blend"
    if not ref.exists():
        ref.write_bytes(b"placeholder character template")
    return MouthSetRequest(
        job_id=kw.pop("job_id", "job_001"),
        character_id=CHAR,
        character_ref=ref,
        character_sha256=_sha(ref),
        angle=kw.pop("angle", "front"),
        shapes=tuple(shapes),
        resolution=FRAME,
        work_dir=tmp_path / "work",
        license_record=STANDARD if license_record is None else license_record,
        **kw,
    )


def _options(tmp_path: Path, name: str = "pack", **kw) -> RenderOptions:
    kw.setdefault("run_mode", "test")
    return RenderOptions(
        pack_dir=tmp_path / name,
        mouth_center=CENTER,
        patch_size=PATCH,
        **kw,
    )


def _pair(**kw) -> dict[str, FakeBackend]:
    blender = kw.pop("blender", None) or FakeBackend("blender_headless")
    cc4 = kw.pop("cc4", None) or FakeBackend("cc4_rlpy")
    return {"blender_headless": blender, "cc4_rlpy": cc4}


def _manifest_validator() -> Draft202012Validator:
    return Draft202012Validator(load_schema("mouthset_manifest"))


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# ---------------------------------------------------------------- protocol


def test_fake_backends_implement_protocol() -> None:
    for backend in _pair().values():
        assert isinstance(backend, MouthSetBackend)


# ---------------------------------------------------------------- selection


def test_auto_picks_blender_when_capable(tmp_path: Path) -> None:
    backends = _pair()
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert out.backend_used == "blender_headless"
    assert backends["cc4_rlpy"].render_calls == 0
    assert out.manifest["backend"] == "blender_headless"
    assert out.manifest["backend_requested"] == "auto"
    assert out.fallbacks == ()


def test_auto_uses_cc4_when_blender_not_capable_and_records_reason(tmp_path: Path) -> None:
    backends = _pair(blender=FakeBackend("blender_headless", capable=False))
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert out.backend_used == "cc4_rlpy"
    assert len(out.fallbacks) == 1
    assert out.fallbacks[0]["from"] == "blender_headless"
    assert "not capable" in out.fallbacks[0]["reason"]
    assert out.receipt["fallback_reason"]
    assert out.manifest["fallback_reason"] == out.receipt["fallback_reason"]


def test_auto_license_gate_icontent_routes_to_cc4(tmp_path: Path) -> None:
    record = {"items": [{"item_id": "item_hair", "tier": "iContent"}], "license_ref": "rights_record_002"}
    backends = _pair()
    out = render_mouth_set(_request(tmp_path, license_record=record), _options(tmp_path), backends)
    assert out.backend_used == "cc4_rlpy"
    assert backends["blender_headless"].render_calls == 0
    assert "iContent" in out.fallbacks[0]["reason"]
    tiers = out.receipt["capabilities"]["cc4_rlpy"]["license"]["tiers"]
    assert tiers == [{"item_id": "item_hair", "tier": "iContent"}]


LICENSES_BLOCKING_BLENDER = [
    {"items": [{"item_id": "item_a", "tier": "unknown"}]},
    {},
    {"items": []},
    {"items": [{"item_id": "item_a", "tier": "Standard"}, {"item_id": "item_b", "tier": "unknown"}]},
]


@pytest.mark.parametrize("record", LICENSES_BLOCKING_BLENDER)
def test_unknown_tier_blocks_blender(record: dict) -> None:
    assert capability.license_verdict("blender_headless", record).license_ok is False
    assert capability.license_verdict("cc4_rlpy", record).license_ok is True


@pytest.mark.parametrize("tier", ["Standard", "Enterprise", "own_made"])
def test_exportable_tiers_allow_blender(tier: str) -> None:
    record = {"items": [{"item_id": "item_a", "tier": tier}]}
    assert capability.license_verdict("blender_headless", record).license_ok is True


def test_auto_stops_when_neither_backend_capable(tmp_path: Path) -> None:
    backends = _pair(
        blender=FakeBackend("blender_headless", capable=False),
        cc4=FakeBackend("cc4_rlpy", capable=False),
    )
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    rec = info.value.receipt
    assert rec["passed"] is False
    assert rec["backend_used"] is None
    assert "never falling back to Midjourney" in str(info.value)
    assert backends["blender_headless"].render_calls == 0
    assert backends["cc4_rlpy"].render_calls == 0
    assert not (tmp_path / "pack" / "mouths").exists()
    assert info.value.receipt_path is not None and info.value.receipt_path.is_file()


def test_explicit_backend_choice(tmp_path: Path) -> None:
    backends = _pair()
    out = render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    assert out.backend_used == "cc4_rlpy"
    assert backends["blender_headless"].render_calls == 0
    assert out.manifest["backend_requested"] == "cc4_rlpy"


def test_explicit_incapable_without_fallback_stops(tmp_path: Path) -> None:
    backends = _pair(cc4=FakeBackend("cc4_rlpy", capable=False))
    with pytest.raises(MouthSetRenderError, match="fallback disabled"):
        render_mouth_set(
            _request(tmp_path), _options(tmp_path, backend="cc4_rlpy", allow_fallback=False), backends
        )
    assert backends["blender_headless"].render_calls == 0


# ---------------------------------------------------------------- retry and fallback


def test_runtime_failure_retried_once_on_same_backend(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", fail_times=1)
    backends = _pair(blender=blender)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert out.backend_used == "blender_headless"
    assert blender.render_calls == 2
    assert backends["cc4_rlpy"].render_calls == 0
    assert [a["ok"] for a in out.receipt["attempts"]] == [False, True]
    assert out.fallbacks[0]["stage"] == "retry"
    assert "synthetic runtime failure 1" in out.fallbacks[0]["reason"]


def test_two_failures_switch_to_other_backend_when_capable(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", fail_times=5)
    backends = _pair(blender=blender)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert blender.render_calls == 2
    assert out.backend_used == "cc4_rlpy"
    runtime = [f for f in out.fallbacks if f["stage"] == "runtime"]
    assert len(runtime) == 1
    assert runtime[0]["from"] == "blender_headless" and runtime[0]["to"] == "cc4_rlpy"
    assert "failed after one retry" in runtime[0]["reason"]
    assert out.manifest["backend"] == "cc4_rlpy"


def test_no_switch_when_other_backend_license_fails(tmp_path: Path) -> None:
    # Explicit cc4 fails twice; blender is capable by its own report but the
    # character has an iContent item, so the license gate refuses the switch.
    record = {"items": [{"item_id": "item_hair", "tier": "iContent"}]}
    cc4 = FakeBackend("cc4_rlpy", fail_times=5)
    backends = _pair(cc4=cc4)
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(
            _request(tmp_path, license_record=record),
            _options(tmp_path, backend="cc4_rlpy"),
            backends,
        )
    assert cc4.render_calls == 2
    assert backends["blender_headless"].render_calls == 0
    assert "iContent" in str(info.value)
    assert info.value.receipt["passed"] is False


def test_no_switch_when_fallback_disabled(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", fail_times=5)
    backends = _pair(blender=blender)
    with pytest.raises(MouthSetRenderError, match="fallback disabled"):
        render_mouth_set(_request(tmp_path), _options(tmp_path, allow_fallback=False), backends)
    assert blender.render_calls == 2
    assert backends["cc4_rlpy"].render_calls == 0


def test_missing_output_counts_as_runtime_failure(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", drop_shape="D")
    backends = _pair(blender=blender)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert blender.render_calls == 2
    assert out.backend_used == "cc4_rlpy"
    assert "missing output" in out.receipt["attempts"][0]["reason"]


def test_result_naming_other_backend_is_rejected(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", result_backend="cc4_rlpy")
    backends = _pair(blender=blender)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert out.backend_used == "cc4_rlpy"
    assert "one backend must render the whole set" in out.receipt["attempts"][0]["reason"]


# ---------------------------------------------------------------- no mixing / no AI fallback


def test_never_mix_backends_within_character_angle_set(tmp_path: Path) -> None:
    first = render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    assert first.backend_used == "blender_headless"
    before = _tree(tmp_path / "pack")
    with pytest.raises(MouthSetRenderError, match="never mix backends"):
        render_mouth_set(
            _request(tmp_path, shapes=("closed", "half")),
            _options(tmp_path, backend="cc4_rlpy"),
            _pair(),
        )
    after = _tree(tmp_path / "pack")
    for rel, data in before.items():
        if rel.startswith("mouths/"):
            assert after[rel] == data


def test_mic_variant_must_match_main_set_backend(tmp_path: Path) -> None:
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    with pytest.raises(MouthSetRenderError, match="never mix backends"):
        render_mouth_set(
            _request(tmp_path, mic_variant=True, job_id="job_mic"),
            _options(tmp_path, backend="cc4_rlpy"),
            _pair(),
        )


def test_same_backend_rerun_is_allowed_and_identical(tmp_path: Path) -> None:
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    before = _tree(tmp_path / "pack")
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    assert _tree(tmp_path / "pack") == before


@pytest.mark.parametrize("name", ["midjourney", "midjourney_edit", "ai_editor", ""])
def test_rejects_non_backend_choices(tmp_path: Path, name: str) -> None:
    with pytest.raises(MouthSetError):
        render_mouth_set(_request(tmp_path), _options(tmp_path, backend=name), _pair())


def test_rejects_supplied_backend_outside_the_two(tmp_path: Path) -> None:
    backends = _pair()
    backends["other_editor"] = FakeBackend("other_editor")
    with pytest.raises(MouthSetError, match="unknown backend"):
        render_mouth_set(_request(tmp_path), _options(tmp_path), backends)


# ---------------------------------------------------------------- packs


def test_both_backends_yield_byte_compatible_packs(tmp_path: Path) -> None:
    a = render_mouth_set(_request(tmp_path), _options(tmp_path, "pack_a"), _pair())
    b = render_mouth_set(
        _request(tmp_path), _options(tmp_path, "pack_b", backend="cc4_rlpy"), _pair()
    )
    assert a.backend_used == "blender_headless" and b.backend_used == "cc4_rlpy"
    ta, tb = _tree(tmp_path / "pack_a"), _tree(tmp_path / "pack_b")
    pngs_a = {k: v for k, v in ta.items() if k.endswith(".png")}
    pngs_b = {k: v for k, v in tb.items() if k.endswith(".png")}
    assert pngs_a and pngs_a == pngs_b
    set_dir = f"mouths/{CHAR}/front"
    expected = {
        f"{set_dir}/mouth_closed.png",
        f"{set_dir}/mouth_half.png",
        f"{set_dir}/mouth_open.png",
        *(f"{set_dir}/mouth_rhubarb_{s}.png" for s in "ABCDEFGHX"),
    }
    assert set(pngs_a) == expected
    ma = json.loads(ta[f"{set_dir}/mouth_set.json"])
    mb = json.loads(tb[f"{set_dir}/mouth_set.json"])
    for key in ("backend", "backend_requested"):
        ma.pop(key)
        mb.pop(key)
    assert ma == mb


def test_manifest_validates_and_records_hashes_and_anchors(tmp_path: Path) -> None:
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    manifest = json.loads(out.manifest_path.read_text(encoding="utf-8"))
    assert list(_manifest_validator().iter_errors(manifest)) == []
    assert manifest["source"] == "mouth_set_renderer"
    assert manifest["backend"] == "blender_headless"
    assert manifest["license_ref"] == "rights_record_001"
    assert manifest["anchors"]["coordinate_space"] == "patch_px"
    assert manifest["anchors"]["mouth_center"] == {"x": PATCH[0] // 2, "y": PATCH[1] // 2}
    assert len(manifest["files"]) == 12
    for entry in manifest["files"]:
        path = out.manifest_path.parent / entry["name"]
        assert entry["sha256"] == _sha(path)
        with Image.open(path) as img:
            assert img.mode == "RGBA"
            assert img.size == PATCH
            assert entry["size"]["width"] == PATCH[0] and entry["size"]["height"] == PATCH[1]


def test_mic_variant_layout(tmp_path: Path) -> None:
    out = render_mouth_set(_request(tmp_path, mic_variant=True), _options(tmp_path), _pair())
    assert out.manifest_path == tmp_path / "pack" / "mouths" / CHAR / "front" / "mic" / "mouth_set.json"
    assert out.manifest["mic_variant"] is True
    assert all(f["mic_variant"] is True for f in out.manifest["files"])


def test_existing_sheet_json_is_never_modified(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    sheet = pack / "sheet.json"
    sheet.write_text(
        json.dumps({"pack_id": "placeholder_pack", "angles": {"front": f"angles/{CHAR}_front.png"}}),
        encoding="utf-8",
    )
    before = sheet.read_bytes()
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    assert sheet.read_bytes() == before


def test_pack_manifest_passes_audit_hash_rules(tmp_path: Path) -> None:
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    pack = tmp_path / "pack"
    doc = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert doc["license_ref"] == "rights_record_001"
    for rel, entry in doc["files"].items():
        assert entry["sha256"] == _sha(pack / rel)
    report = audit_asset_pack(pack)
    codes = {f.code for f in report.findings if f.severity == "error"}
    assert not codes & {"HASH_DRIFT", "HASH_INVALID", "FILE_MISSING", "MANIFEST_INVALID", "PATH_NOT_PORTABLE"}


def test_pack_manifest_keeps_existing_entries(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "manifest.json").write_text(
        json.dumps({"pack_id": "p", "files": {"angles/x.png": {"sha256": "0" * 64}}}),
        encoding="utf-8",
    )
    render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    doc = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert doc["files"]["angles/x.png"] == {"sha256": "0" * 64}
    assert doc["pack_id"] == "p"


def test_deterministic_rerun_in_fresh_pack(tmp_path: Path) -> None:
    render_mouth_set(_request(tmp_path), _options(tmp_path, "p1"), _pair())
    render_mouth_set(_request(tmp_path), _options(tmp_path, "p2"), _pair())
    assert _tree(tmp_path / "p1") == _tree(tmp_path / "p2")


# ---------------------------------------------------------------- post


def test_outside_patch_consistency_failure_switches_backend(tmp_path: Path) -> None:
    blender = FakeBackend("blender_headless", outside_drift=True)
    backends = _pair(blender=blender)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert blender.render_calls == 2
    assert out.backend_used == "cc4_rlpy"
    assert "consistency" in out.receipt["attempts"][0]["reason"]


def test_outside_patch_consistency_failure_on_both_stops(tmp_path: Path) -> None:
    backends = _pair(
        blender=FakeBackend("blender_headless", outside_drift=True),
        cc4=FakeBackend("cc4_rlpy", outside_drift=True),
    )
    with pytest.raises(MouthSetRenderError, match="both backends failed"):
        render_mouth_set(_request(tmp_path), _options(tmp_path), backends)
    assert not (tmp_path / "pack" / "mouths").exists()


def test_consistency_check_detects_single_pixel_change() -> None:
    a = _background()
    b = a.copy()
    box = post.patch_box(CENTER, PATCH, FRAME)
    assert post.check_outside_consistency({"closed": a, "open": b}, box).passed
    b[0, 0, 1] ^= 1
    result = post.check_outside_consistency({"closed": a, "open": b}, box)
    assert not result.passed
    assert result.differences[0]["changed_pixels"] == 1
    inside = a.copy()
    inside[CENTER[1], CENTER[0], 0] ^= 255
    assert post.check_outside_consistency({"closed": a, "open": inside}, box).passed
    with pytest.raises(post.ConsistencyError):
        post.require_outside_consistency({"closed": a, "open": b}, box)


def test_patch_crop_centred_and_same_size(tmp_path: Path) -> None:
    box = post.patch_box(CENTER, PATCH, FRAME)
    assert (box.x, box.y, box.w, box.h) == (CENTER[0] - PATCH[0] // 2, CENTER[1] - PATCH[1] // 2, *PATCH)
    with pytest.raises(post.PostError):
        post.patch_box((2, 2), PATCH, FRAME)
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    raw = post.read_rgba_png(tmp_path / "work" / "job_001" / "blender_headless_attempt1" / "closed.png")
    closed = post.read_rgba_png(out.manifest_path.parent / "mouth_closed.png")
    np.testing.assert_array_equal(closed, raw[box.y : box.bottom, box.x : box.right])
    # The crop is centred: the mouth centre pixel lands on patch pixel (w // 2, h // 2).
    np.testing.assert_array_equal(closed[PATCH[1] // 2, PATCH[0] // 2], raw[CENTER[1], CENTER[0]])
    assert not np.array_equal(closed[PATCH[1] // 2, PATCH[0] // 2], _background()[CENTER[1], CENTER[0]])
    sizes = set()
    for p in out.manifest_path.parent.glob("*.png"):
        with Image.open(p) as img:
            sizes.add(img.size)
    assert sizes == {PATCH}
    assert out.receipt["patch_boxes"][0]["x"] == box.x


def test_color_match_is_deterministic_and_shared() -> None:
    patch = _background()[14:26, 22:42].copy()
    ref = np.clip(patch.astype(np.int16) // 2 + 20, 0, 255).astype(np.uint8)
    m1 = post.compute_color_match(patch, ref, reference_shape="closed")
    m2 = post.compute_color_match(patch.copy(), ref.copy(), reference_shape="closed")
    assert m1 == m2
    o1 = post.apply_color_match(patch, m1)
    o2 = post.apply_color_match(patch, m2)
    assert post.encode_png(o1) == post.encode_png(o2)
    ident = post.apply_color_match(patch, post.IDENTITY_COLOR_MATCH)
    np.testing.assert_array_equal(ident, patch)
    np.testing.assert_array_equal(o1[..., 3], patch[..., 3])


def test_color_reference_applied_in_render(tmp_path: Path) -> None:
    ref = tmp_path / "ref.png"
    Image.fromarray(_background(), mode="RGBA").save(ref)
    plain = render_mouth_set(_request(tmp_path), _options(tmp_path, "plain"), _pair())
    matched = render_mouth_set(
        _request(tmp_path), _options(tmp_path, "matched", color_reference=ref), _pair()
    )
    assert plain.receipt["qc"]["color_match"] is None
    assert matched.receipt["qc"]["color_match"]["reference_shape"] == "closed"


def test_anchor_registration_spaces(tmp_path: Path) -> None:
    box = post.patch_box(CENTER, PATCH, FRAME)
    still = ("base_front.png", "a" * 64)
    px = post.register_anchors(
        box, mouth_center=CENTER, coordinate_space="base_still_px", base_still=still
    )
    assert px["mouth_center"] == {"x": float(CENTER[0]), "y": float(CENTER[1])}
    assert px["mouth_box"]["x"] == float(CENTER[0])
    assert px["mouth_box"]["y"] == float(CENTER[1])
    norm = post.register_anchors(
        box,
        mouth_center=CENTER,
        coordinate_space="base_still_normalized",
        base_still=still,
        base_still_size=FRAME,
    )
    assert norm["mouth_center"]["x"] == round(CENTER[0] / FRAME[0], 6)
    no_still = post.register_anchors(box, mouth_center=CENTER, coordinate_space="base_still_px")
    assert "base_still" not in no_still
    with pytest.raises(post.PostError):
        post.register_anchors(box, mouth_center=CENTER, coordinate_space="base_still_normalized")
    manifest = {
        "schema_version": 1,
        "character_id": CHAR,
        "angle": "front",
        "source": "mouth_set_renderer",
        "backend": "cc4_rlpy",
        "files": [
            {
                "name": "mouth_closed.png",
                "shape": "closed",
                "sha256": "b" * 64,
                "size": {"width": 1, "height": 1},
                "alpha": True,
            }
        ],
    }
    for anchors in (px, norm, no_still):
        assert pack_writer.manifest_errors({**manifest, "anchors": anchors}) == []


def test_base_still_anchors_in_render(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    (pack / "angles").mkdir(parents=True)
    still = pack / "angles" / f"{CHAR}_front.png"
    Image.fromarray(_background(), mode="RGBA").save(still)
    out = render_mouth_set(
        _request(tmp_path),
        _options(tmp_path, coordinate_space="base_still_px", base_still=still),
        _pair(),
    )
    anchors = out.manifest["anchors"]
    assert anchors["coordinate_space"] == "base_still_px"
    # angles/ sits outside the manifest directory, so the manifest cannot name it
    # without ".."; the receipt records the pack-relative path and hash instead.
    assert "base_still" not in anchors
    assert out.receipt["qc"]["base_still"] == {
        "path": f"angles/{CHAR}_front.png",
        "sha256": _sha(still),
    }
    assert pack_writer.manifest_errors(out.manifest) == []


# ---------------------------------------------------------------- receipt


def test_receipt_fields_and_no_wall_clock(tmp_path: Path) -> None:
    out = render_mouth_set(_request(tmp_path), _options(tmp_path), _pair())
    rec = json.loads(out.receipt_path.read_text(encoding="utf-8"))
    assert out.receipt_path.name == "mouth_set_blender_headless_job_001.json"
    assert out.receipt_path.parent.name == "receipts"
    assert rec["cost_usd"] == 0
    assert rec["deterministic"] is True
    assert rec["stochastic"] is False
    assert rec["stage"] == "mouth_set"
    assert "timestamp_utc" not in rec
    assert not any("time" in k.lower() for k in rec)
    assert rec["output_paths"] and len(rec["output_paths"]) == len(rec["output_hashes"])
    for rel, digest in zip(rec["output_paths"], rec["output_hashes"], strict=True):
        assert _sha(tmp_path / "pack" / rel) == digest
    assert rec["license_ref"] == "rights_record_001"
    assert set(rec["capabilities"]) == {"blender_headless", "cc4_rlpy"}
    assert rec["qc"]["passed"] is True
    receipt.validate_receipt(rec)


def test_receipt_rejects_wall_clock_and_cost() -> None:
    rec = receipt.build_receipt(
        job_id="j", input_hash="0" * 64, backend_requested="auto", backend_used=None, passed=False
    )
    with pytest.raises(receipt.ReceiptError):
        receipt.validate_receipt({**rec, "timestamp_utc": "2026-12-31T00:00:00Z"})
    with pytest.raises(receipt.ReceiptError):
        receipt.validate_receipt({**rec, "cost_usd": 1})
    with pytest.raises(receipt.ReceiptError):
        receipt.validate_receipt({**rec, "fallbacks": [{"from": "a", "to": "b"}]})


# ---------------------------------------------------------------- mapping


def test_builtin_mapping_covers_all_shapes() -> None:
    m = mapping.load_mapping()
    assert set(m.shapes) == set(ALL_SHAPES)
    assert m.basic_shape("D") == "open"
    assert m.basic_shape("X") == "closed"
    assert m.backend_values("A", "cc4_rlpy")["viseme"] == "M_B_P"
    assert m.backend_values("F", "blender_headless")["shape_keys"] == {"Mouth_Pucker": 0.8}


def test_mapping_file_roundtrip_and_hash(tmp_path: Path) -> None:
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(mapping.load_mapping().to_dict()), encoding="utf-8")
    loaded = mapping.load_mapping(path, expected_sha256=_sha(path))
    assert loaded.sha256 == _sha(path)
    with pytest.raises(mapping.MappingError, match="sha256 mismatch"):
        mapping.load_mapping(path, expected_sha256="0" * 64)
    out = render_mouth_set(
        _request(tmp_path, mapping_file=path),
        _options(tmp_path, mapping_sha256=_sha(path)),
        _pair(),
    )
    assert out.manifest["mapping_sha256"] == _sha(path)


def test_mapping_rejects_missing_shape_and_bad_weight(tmp_path: Path) -> None:
    doc = mapping.load_mapping().to_dict()
    del doc["shapes"]["H"]
    with pytest.raises(mapping.MappingError, match="missing"):
        mapping.parse_mapping(doc)
    doc = mapping.load_mapping().to_dict()
    doc["shapes"]["A"]["cc4_rlpy"]["sliders"]["Mouth_Close"] = 1.5
    with pytest.raises(mapping.MappingError, match=r"\[0, 1\]"):
        mapping.parse_mapping(doc)
    bad = tmp_path / "bad.json"
    bad.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(mapping.MappingError, match="duplicate"):
        mapping.load_mapping(bad)


def test_request_is_not_mutated(tmp_path: Path) -> None:
    req = _request(tmp_path)
    snapshot = replace(req)
    render_mouth_set(req, _options(tmp_path), _pair())
    assert req == snapshot


# ---------------------------------------------------------------- attended CC4 pending


class AwaitingRun(Exception):
    """Stand-in for the CC4 backend's awaiting-run exception (duck-typed status)."""

    status = "awaiting_attended_cc4_run"


class AttendedFake(FakeBackend):
    """cc4_rlpy stand-in: pending until ``ready`` is set; records work dirs."""

    def __init__(self, **kw) -> None:
        super().__init__("cc4_rlpy", **kw)
        self.ready = False
        self.work_dirs: list[Path] = []

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        self.work_dirs.append(Path(request.work_dir))
        if not self.ready:
            self.render_calls += 1
            Path(request.work_dir).mkdir(parents=True, exist_ok=True)
            (Path(request.work_dir) / "mouth_job.json").write_text("{}", encoding="utf-8")
            raise AwaitingRun("open CC4 and run the plugin")
        return super().render(request)


def test_attended_pending_is_not_failure_no_retry_no_fallback(tmp_path: Path) -> None:
    cc4 = AttendedFake()
    backends = _pair(cc4=cc4)
    with pytest.raises(renderer_pending()) as info:
        render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    exc = info.value
    assert exc.status == "pending"
    assert exc.backend == "cc4_rlpy"
    assert exc.work_dir.name == "cc4_rlpy_attempt1"
    assert cc4.render_calls == 1
    assert backends["blender_headless"].render_calls == 0
    rec = json.loads(exc.receipt_path.read_text(encoding="utf-8"))
    assert rec["status"] == "pending"
    assert rec["pending_reason"] == "awaiting_attended_cc4_run"
    assert rec["fallbacks"] == []
    assert rec["errors"] == []
    assert not (tmp_path / "pack" / "mouths").exists()


def renderer_pending():
    from animepipe.mouthset.renderer import MouthSetPending

    return MouthSetPending


def test_resume_reuses_same_attempt_directory(tmp_path: Path) -> None:
    cc4 = AttendedFake()
    backends = _pair(cc4=cc4)
    with pytest.raises(renderer_pending()):
        render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    cc4.ready = True
    out = render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    assert out.backend_used == "cc4_rlpy"
    assert [d.name for d in cc4.work_dirs] == ["cc4_rlpy_attempt1", "cc4_rlpy_attempt1"]
    assert not (tmp_path / "work" / "job_001" / "cc4_rlpy_attempt2").exists()
    assert out.fallbacks == ()
    assert not (tmp_path / "work" / "job_001" / "cc4_rlpy_pending").exists()


def test_pending_after_one_real_failure_resumes_attempt2(tmp_path: Path) -> None:
    class FlakyThenAttended(AttendedFake):
        def render(self, request: MouthSetRequest) -> MouthSetResult:
            if self.render_calls == 0 and not self.work_dirs:
                self.work_dirs.append(Path(request.work_dir))
                self.render_calls += 1
                raise RuntimeError("synthetic runtime failure")
            return super().render(request)

    cc4 = FlakyThenAttended()
    backends = _pair(cc4=cc4)
    with pytest.raises(renderer_pending()) as info:
        render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    assert info.value.work_dir.name == "cc4_rlpy_attempt2"
    cc4.ready = True
    out = render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    assert out.backend_used == "cc4_rlpy"
    assert cc4.work_dirs[-1].name == "cc4_rlpy_attempt2"
    assert backends["blender_headless"].render_calls == 0


def test_auto_pending_cc4_does_not_switch(tmp_path: Path) -> None:
    record = {"items": [{"item_id": "item_hair", "tier": "iContent"}]}
    cc4 = AttendedFake()
    backends = _pair(cc4=cc4)
    with pytest.raises(renderer_pending()):
        render_mouth_set(_request(tmp_path, license_record=record), _options(tmp_path), backends)
    assert cc4.render_calls == 1
    assert backends["blender_headless"].render_calls == 0


def test_pending_status_on_capability_check(tmp_path: Path) -> None:
    class PendingCaps(FakeBackend):
        def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
            raise AwaitingRun("not run yet")

    backends = _pair(cc4=PendingCaps("cc4_rlpy"))
    with pytest.raises(renderer_pending()):
        render_mouth_set(_request(tmp_path), _options(tmp_path, backend="cc4_rlpy"), backends)
    assert backends["blender_headless"].render_calls == 0
