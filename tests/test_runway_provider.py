"""Tests for RunwayProvider (skinning), the $0 manual-handoff bundle, and the paid-call guard.

All fixtures are synthetic; no lore content. Everything is offline: network access is blocked.
"""

from __future__ import annotations

import ast
import hashlib
import json
import socket
from pathlib import Path

import pytest

from animepipe.skinning import registry
from animepipe.skinning import runway_provider as rp
from animepipe.skinning.provider import SkinProvider

ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = ("animepipe/skinning/runway_provider.py", "tests/test_runway_provider.py")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _c(mode: str | None = "text_to_video", **bp) -> dict:
    blueprint: dict = {"prompt": "a misty valley at dawn, slow push in"}
    if mode is not None:
        blueprint["control_mode"] = mode
    blueprint.update(bp)
    return {"shot_id": "S01", "blueprint": blueprint, "seed": 11}


# --------------------------------------------------------------------------- #
# Constants and protocol
# --------------------------------------------------------------------------- #
def test_constants_and_protocol():
    assert rp.DEFAULT_EXECUTION_MODE == "manual_handoff"
    assert rp.EXECUTION_MODES == ("manual_handoff", "api_live")
    assert rp.PROMPT_FILENAME == "prompt.txt"
    assert rp.HANDOFF_MANIFEST_FILENAME == "handoff_manifest.json"
    assert rp.BUNDLE_FILENAMES == ("prompt.txt", "handoff_manifest.json")
    assert rp.SUPPORTED_CONTROL_MODES == (
        "text_to_video", "image_to_video", "first_last_frame", "reference_guided",
    )
    assert rp.MAX_DURATION_S == 15.0
    assert rp.DEFAULT_ASPECT_RATIO == "16:9"
    provider = rp.RunwayProvider()
    assert provider.name == "runway"
    assert provider.supported_control_modes == rp.SUPPORTED_CONTROL_MODES
    assert isinstance(provider, SkinProvider)
    assert set(rp.__all__) >= {"RunwayProvider", "normalize_resolution", "normalize_aspect_ratio",
                               "to_stage_receipt"}
    for name in rp.__all__:
        assert hasattr(rp, name)


def test_path_base_constructor(tmp_path):
    p = rp.RunwayProvider(path_base=tmp_path)
    m = p.compile_handoff_manifest(_c("image_to_video", image=str(tmp_path / "sub" / "h.png")))
    assert m["first_frame_path"] == "sub/h.png"
    assert rp.RunwayProvider().path_base is None


@pytest.mark.parametrize("mode", rp.SUPPORTED_CONTROL_MODES)
def test_resolve_control_mode_supported(mode):
    assert rp.RunwayProvider().resolve_control_mode(_c(mode)) == mode


def test_resolve_control_mode_top_level_fallback():
    assert rp.RunwayProvider().resolve_control_mode({"control_mode": "image_to_video"}) == "image_to_video"


@pytest.mark.parametrize(
    ("contract", "expected"),
    [
        ({"blueprint": {"prompt": "p"}}, "text_to_video"),
        ({"blueprint": {"image": "a.png"}}, "image_to_video"),
        ({"hero_frame": "a.png", "blueprint": {}}, "image_to_video"),
        ({"blueprint": {"image": "a.png", "last_frame": "b.png"}}, "first_last_frame"),
        ({"blueprint": {"hero_frames": ["a.png", "b.png"]}}, "first_last_frame"),
        ({"blueprint": {"reference_images": ["r.png"]}}, "reference_guided"),
    ],
)
def test_resolve_control_mode_inferred(contract, expected):
    assert rp.RunwayProvider().resolve_control_mode(contract) == expected


@pytest.mark.parametrize("mode", ["ref_image", "pinned_keyframes", "start_end_frame", "bogus"])
def test_resolve_control_mode_rejects_unsupported(mode, tmp_path):
    with pytest.raises(ValueError, match="does not support"):
        rp.RunwayProvider().resolve_control_mode(_c(mode))
    with pytest.raises(ValueError):
        rp.RunwayProvider().execute(_c(mode), tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------- #
# Normalization
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("480p", "480p"), ("720P", "720p"), (" 1080p ", "1080p"), (480, "480p"), (720.0, "720p"),
        ("720", "720p"), ("854x480", "480p"), ("1920x1080", "1080p"), ("2160*3840", "2160p"),
        ({"width": 1280, "height": 720}, "720p"),
    ],
)
def test_normalize_resolution_ok(value, expected):
    assert rp.normalize_resolution(value) == expected


@pytest.mark.parametrize("value", ["144p", "4320p", "4k", 239, 2161, "1920x100", True, 720.5,
                                   {"width": 1}, {"width": True, "height": 720}, None, [720]])
def test_normalize_resolution_rejects(value):
    with pytest.raises(ValueError):
        rp.normalize_resolution(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("16:9", "16:9"), (" 9:16 ", "9:16"), ("16/9", "16:9"), ("32x18", "16:9"),
        ("1920:1080", "16:9"), ("1:1", "1:1"), ("21:9", "21:9"),
        ({"width": 1080, "height": 1920}, "9:16"), ({"width": 4, "height": 3}, "4:3"),
    ],
)
def test_normalize_aspect_ratio_ok(value, expected):
    assert rp.normalize_aspect_ratio(value) == expected


@pytest.mark.parametrize("value", ["5:4", "wide", "", "0:9", "16:0", None, 1.77, True,
                                   {"width": "a"}, {"width": True, "height": 1}])
def test_normalize_aspect_ratio_rejects(value):
    with pytest.raises(ValueError):
        rp.normalize_aspect_ratio(value)


# --------------------------------------------------------------------------- #
# Manifest compilation
# --------------------------------------------------------------------------- #
def test_manifest_text_to_video_deterministic_and_drops_assets():
    c = _c("text_to_video", image="a.png", reference_images=["r.png"], duration_s=5)
    m = rp.RunwayProvider().compile_handoff_manifest(c)
    assert m == rp.RunwayProvider().compile_handoff_manifest(c)
    assert m["shot_id"] == "S01" and m["provider"] == "runway"
    assert m["model"] is None
    assert m["execution_mode"] == "manual_handoff"
    assert m["control_mode"] == "text_to_video"
    assert m["prompt_file"] == "prompt.txt"
    assert m["first_frame_path"] is None and m["last_frame_path"] is None
    assert m["reference_images"] == [] and m["assets"] == []
    assert m["duration_s"] == 5.0 and m["seed"] == 11
    assert m["aspect_ratio"] == "16:9" and m["resolution"] is None
    assert m["cost_usd"] == 0.0 and m["allow_paid"] is False


def test_manifest_is_model_agnostic():
    p = rp.RunwayProvider()
    assert p.compile_handoff_manifest(_c(model="  model-a "))["model"] == "model-a"
    c = _c()
    c["model"] = "model-b"
    assert p.compile_handoff_manifest(c)["model"] == "model-b"
    c["blueprint"]["model"] = "model-c"
    assert p.compile_handoff_manifest(c)["model"] == "model-c"
    for bad in ("", "   ", 3, ["x"]):
        with pytest.raises(ValueError, match="model"):
            p.compile_handoff_manifest(_c(model=bad))


def test_manifest_text_to_video_requires_prompt():
    with pytest.raises(ValueError, match="prompt"):
        rp.RunwayProvider().compile_handoff_manifest(
            {"shot_id": "S", "blueprint": {"control_mode": "text_to_video"}})


def test_manifest_image_to_video(tmp_path):
    m = rp.RunwayProvider().compile_handoff_manifest(
        _c("image_to_video", image=str(tmp_path / "media" / "hero.png"), last_frame="x.png"), base_dir=tmp_path
    )
    assert m["first_frame_path"] == "media/hero.png"
    assert m["last_frame_path"] is None
    assert m["assets"] == [{"role": "first_frame", "path": "media/hero.png"}]


def test_manifest_image_to_video_hero_frame_fallback_and_required():
    m = rp.RunwayProvider().compile_handoff_manifest(
        {"shot_id": "S2", "hero_frame": "hf.png", "blueprint": {"control_mode": "image_to_video"}}
    )
    assert m["first_frame_path"] == "hf.png"
    with pytest.raises(ValueError, match="first frame"):
        rp.RunwayProvider().compile_handoff_manifest(_c("image_to_video"))


def test_manifest_first_last_frame():
    m = rp.RunwayProvider().compile_handoff_manifest(
        _c("first_last_frame", image="a\\start.png", last_frame="./end.png")
    )
    assert m["first_frame_path"] == "a/start.png"
    assert m["last_frame_path"] == "end.png"
    assert [a["role"] for a in m["assets"]] == ["first_frame", "last_frame"]
    m2 = rp.RunwayProvider().compile_handoff_manifest(
        _c("first_last_frame", hero_frames=["h/1.png", "h/2.png", "h/3.png"])
    )
    assert (m2["first_frame_path"], m2["last_frame_path"]) == ("h/1.png", "h/3.png")


@pytest.mark.parametrize("bp", [{}, {"image": "a.png"}, {"last_frame": "b.png"}])
def test_manifest_first_last_frame_requires_both(bp):
    with pytest.raises(ValueError, match="first_last_frame"):
        rp.RunwayProvider().compile_handoff_manifest(_c("first_last_frame", **bp))


def test_manifest_reference_guided():
    m = rp.RunwayProvider().compile_handoff_manifest(
        _c("reference_guided", image="a.png", last_frame="b.png",
           reference_images=[{"path": "refs/a.png"}, "refs\\b.png", "refs/a.png", {}])
    )
    assert m["reference_images"] == ["refs/a.png", "refs/b.png"]
    assert m["first_frame_path"] == "a.png" and m["last_frame_path"] is None
    assert [a["role"] for a in m["assets"]] == ["first_frame", "reference_image", "reference_image"]
    with pytest.raises(ValueError, match="reference"):
        rp.RunwayProvider().compile_handoff_manifest(_c("reference_guided"))
    with pytest.raises(ValueError, match="at most"):
        rp.RunwayProvider().compile_handoff_manifest(
            _c("reference_guided", reference_images=[f"r{i}.png" for i in range(rp.MAX_REFERENCE_IMAGES + 1)])
        )


def test_manifest_absolute_paths_become_portable(tmp_path):
    m = rp.RunwayProvider().compile_handoff_manifest(
        _c("reference_guided", reference_images=[str(tmp_path / "refs" / "a.png"), "/elsewhere/deep/b.png"]),
        base_dir=tmp_path,
    )
    assert m["reference_images"] == ["refs/a.png", "b.png"]
    blob = json.dumps(m)
    assert str(tmp_path) not in blob and "/workspace" not in blob and "/elsewhere" not in blob


def test_manifest_rejects_escaping_relative_path():
    with pytest.raises(ValueError):
        rp.RunwayProvider().compile_handoff_manifest(_c("image_to_video", image="../secret.png"))


def test_manifest_resolution_and_aspect_sources():
    p = rp.RunwayProvider()
    assert p.compile_handoff_manifest(_c())["resolution"] is None
    assert p.compile_handoff_manifest(_c(resolution="720p"))["resolution"] == "720p"
    assert p.compile_handoff_manifest(_c(target_resolution=1080))["resolution"] == "1080p"
    c = _c()
    c["resolution"] = {"width": 1920, "height": 1080}
    # Top-level resolution is the final-output size, not the generation target.
    assert p.compile_handoff_manifest(c)["resolution"] is None
    assert p.compile_handoff_manifest(_c(aspect_ratio="9:16"))["aspect_ratio"] == "9:16"
    c = _c()
    c["aspect_ratio"] = "1:1"
    assert p.compile_handoff_manifest(c)["aspect_ratio"] == "1:1"
    with pytest.raises(ValueError):
        p.compile_handoff_manifest(_c(aspect_ratio="5:4"))
    with pytest.raises(ValueError):
        p.compile_handoff_manifest(_c(resolution="4k"))


def test_manifest_gap_bridge_overrides_duration():
    m = rp.RunwayProvider().compile_handoff_manifest(_c(gap_bridge_s=1.5, duration_s=9))
    assert m["gap_bridge_s"] == 1.5 and m["duration_s"] == 1.5


@pytest.mark.parametrize("gap", [0, 0.2, 0.49, -1, 2.5])
def test_manifest_rejects_bad_gap_bridge(gap):
    with pytest.raises(ValueError, match="gap_bridge_s"):
        rp.RunwayProvider().compile_handoff_manifest(_c(gap_bridge_s=gap))


@pytest.mark.parametrize("dur", [0, -2, 15.5, 30])
def test_manifest_rejects_bad_duration(dur):
    with pytest.raises(ValueError, match="duration_s"):
        rp.RunwayProvider().compile_handoff_manifest(_c(duration_s=dur))


def test_manifest_accepts_duration_limits():
    p = rp.RunwayProvider()
    assert p.compile_handoff_manifest(_c(duration_s=10))["duration_s"] == 10.0
    assert p.compile_handoff_manifest(_c(duration_s=15))["duration_s"] == 15.0


def test_compile_handoff_spec_alias():
    assert rp.RunwayProvider.compile_handoff_spec is rp.RunwayProvider.compile_handoff_manifest


def test_write_bundle_deterministic(tmp_path):
    m = rp.RunwayProvider().compile_handoff_manifest(_c())
    a, b = tmp_path / "a", tmp_path / "b" / "deep"
    pa = rp.RunwayProvider.write_bundle(m, a)
    pb = rp.RunwayProvider.write_bundle(m, b)
    assert [p.name for p in pa] == list(rp.BUNDLE_FILENAMES)
    assert pa[0].read_bytes() == pb[0].read_bytes() and pa[1].read_bytes() == pb[1].read_bytes()
    assert pa[0].read_text(encoding="utf-8") == m["prompt"] + "\n"
    text = pa[1].read_text(encoding="utf-8")
    assert json.loads(text) == m
    assert text == json.dumps(m, indent=2, sort_keys=True) + "\n"


# --------------------------------------------------------------------------- #
# Execution: manual handoff
# --------------------------------------------------------------------------- #
def test_execute_awaits_manual_handoff(tmp_path):
    out = tmp_path / "out"
    r = rp.RunwayProvider().execute(_c("image_to_video", image=str(tmp_path / "hero.png")), out)
    assert r["status"] == "awaiting_manual_handoff" and r["passed"] is False and r["errors"] == []
    assert r["stage"] == "skinning" and r["provider"] == "runway"
    assert r["execution_mode"] == "manual_handoff" and r["control_mode"] == "image_to_video"
    assert r["aspect_ratio"] == "16:9" and r["resolution"] is None
    assert r["output_paths"] == ["prompt.txt", "handoff_manifest.json"]
    assert r["output_hashes"] == [_sha(out / "prompt.txt"), _sha(out / "handoff_manifest.json")]
    assert r["handoff_manifest_path"] == "handoff_manifest.json" and r["prompt_path"] == "prompt.txt"
    assert r["cost_usd"] == 0.0 and r["stochastic"] is True
    manifest = json.loads((out / "handoff_manifest.json").read_text(encoding="utf-8"))
    assert manifest["first_frame_path"] == "hero.png" and manifest["allow_paid"] is False
    for f in out.iterdir():
        assert "/workspace" not in f.read_text(encoding="utf-8")
        assert str(tmp_path) not in f.read_text(encoding="utf-8")


def test_execute_bundle_bytes_stable_across_dirs(tmp_path):
    c = _c("first_last_frame", image="a.png", last_frame="b.png")
    rp.RunwayProvider().execute(c, tmp_path / "x")
    rp.RunwayProvider().execute(c, tmp_path / "y")
    for n in rp.BUNDLE_FILENAMES:
        assert (tmp_path / "x" / n).read_bytes() == (tmp_path / "y" / n).read_bytes()


def test_execute_default_mode_when_unspecified(tmp_path):
    r = rp.RunwayProvider().execute({"shot_id": "S", "blueprint": {"prompt": "slow pan"}}, tmp_path / "o")
    assert r["execution_mode"] == "manual_handoff" and r["status"] == "awaiting_manual_handoff"


def test_execute_missing_clip_reports_error(tmp_path):
    r = rp.RunwayProvider().execute(_c(manual_clip_path=str(tmp_path / "nope.mp4")), tmp_path / "out")
    assert r["status"] == "awaiting_manual_handoff" and r["passed"] is False
    assert len(r["errors"]) == 1 and "nope.mp4" in r["errors"][0]
    assert str(tmp_path) not in r["errors"][0]


def test_execute_ingests_manual_clip(tmp_path):
    clip = tmp_path / "made.mp4"
    clip.write_bytes(b"synthetic-clip-bytes")
    r = rp.RunwayProvider().execute(_c(manual_clip_path=str(clip)), tmp_path / "out")
    assert r["status"] == "ingested_manual_clip" and r["passed"] is True
    assert r["output_paths"] == ["S01_skinned.mp4"]
    assert (tmp_path / "out" / "S01_skinned.mp4").read_bytes() == clip.read_bytes()
    assert r["output_hashes"] == [_sha(clip)]
    assert (tmp_path / "out" / "handoff_manifest.json").is_file()
    assert r["cost_usd"] == 0.0


@pytest.mark.parametrize(
    "bp",
    [
        {"duration_s": 16},
        {"resolution": "4k"},
        {"aspect_ratio": "5:4"},
        {"gap_bridge_s": 3},
        {"control_mode": "first_last_frame"},
        {"control_mode": "image_to_video", "image": "../up.png"},
        {"model": 5},
    ],
)
def test_execute_invalid_blueprint(tmp_path, bp):
    r = rp.RunwayProvider().execute(_c(**bp), tmp_path / "out")
    assert r["status"] == "invalid_blueprint" and r["passed"] is False
    assert r["errors"]
    assert not (tmp_path / "out").exists()


def test_execute_unknown_execution_mode(tmp_path):
    r = rp.RunwayProvider().execute(_c(execution_mode="warp"), tmp_path / "out")
    assert r["status"] == "invalid_execution_mode" and "warp" in r["errors"][0]
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------- #
# Ingest
# --------------------------------------------------------------------------- #
def test_ingest_clip_missing(tmp_path):
    r = rp.RunwayProvider().ingest_clip(tmp_path / "gone.mov", tmp_path / "out", "S09",
                                        control_mode="text_to_video")
    assert r["status"] == "manual_clip_missing" and r["passed"] is False
    assert r["control_mode"] == "text_to_video" and r["input_hash"]
    assert "gone.mov" in r["errors"][0] and str(tmp_path) not in r["errors"][0]


def test_ingest_clip_without_suffix_and_self_copy(tmp_path):
    out = tmp_path / "out"
    src = tmp_path / "clip"
    src.write_bytes(b"abc")
    r = rp.RunwayProvider().ingest_clip(src, out, "S03")
    assert r["output_paths"] == ["S03_skinned.mp4"]
    dest = out / "S03_skinned.mp4"
    again = rp.RunwayProvider().ingest_clip(dest, out, "S03", contract=_c())
    assert again["passed"] is True and dest.read_bytes() == b"abc"
    assert again["input_hash"]


@pytest.mark.parametrize("bad_id", ["../escape", "..", "../../x", "a/b", "a\\b"])
def test_ingest_sanitizes_shot_id(tmp_path, bad_id):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"synthetic-clip")
    out = tmp_path / "deep" / "out"
    r = rp.RunwayProvider().ingest_clip(src, out, bad_id)
    assert r["passed"] is True
    name = r["output_paths"][0]
    assert "/" not in name and "\\" not in name and not name.startswith(".")
    assert (out / name).resolve().parent == out.resolve()
    assert not (tmp_path / "escape_skinned.mp4").exists()


# --------------------------------------------------------------------------- #
# Paid guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "budget",
    [
        {},
        {"allow_paid": False, "estimated_cost_usd": 0.0},
        {"allow_paid": True, "max_cost_usd": 5.0, "estimated_cost_usd": 1.0},
    ],
)
def test_api_live_always_blocked(tmp_path, budget):
    c = _c(execution_mode="api_live")
    c["budget"] = budget
    with pytest.raises(PermissionError, match="blocked"):
        rp.RunwayProvider().execute(c, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_api_live_default_budget_blocks_with_allow_paid_message(tmp_path):
    c = _c()
    c["skinning"] = {"execution_mode": "api_live"}
    with pytest.raises(PermissionError, match="allow_paid"):
        rp.RunwayProvider().execute(c, tmp_path / "out")
    c2 = _c()
    c2["execution_mode"] = "api_live"
    with pytest.raises(PermissionError, match="allow_paid is false"):
        rp.RunwayProvider().execute(c2, tmp_path / "out")


def test_api_live_with_allow_paid_true_still_blocked(tmp_path):
    c = _c()
    c["execution_mode"] = "api_live"
    c["budget"] = {"allow_paid": True, "max_cost_usd": 100.0, "estimated_cost_usd": 0.0}
    with pytest.raises(PermissionError, match="explicit user authorization"):
        rp.RunwayProvider().execute(c, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_manual_handoff_stays_zero_cost_regardless_of_budget(tmp_path):
    c = _c()
    c["budget"] = {"allow_paid": True, "max_cost_usd": 5.0}
    r = rp.RunwayProvider().execute(c, tmp_path / "out")
    assert r["cost_usd"] == 0.0
    assert json.loads((tmp_path / "out" / "handoff_manifest.json").read_text())["allow_paid"] is False


def test_registry_hook_can_register_runway_with_paid_guard():
    name = "runway"
    already = name in registry.list_skin_providers()
    if not already:
        registry.register_skin_provider(
            name,
            rp.RunwayProvider,
            registry.ProviderCapabilities(
                name=name,
                supported_control_modes=rp.SUPPORTED_CONTROL_MODES,
                max_duration_sec=rp.MAX_DURATION_S,
                supports_api_live=False,
                default_free_tier=True,
                notes="Runway manual-handoff SkinProvider ($0); no live transport.",
            ),
        )
    try:
        provider = registry.get_skin_provider(name)
        assert provider.name == "runway"
        assert isinstance(provider, SkinProvider)
        if not already:
            assert registry.get_provider_capabilities(name).supports_api_live is False
            with pytest.raises(ValueError, match="api_live"):
                registry.get_skin_provider(name, execution_mode="api_live", allow_paid=True)
        with pytest.raises(PermissionError):
            registry.get_skin_provider(name, paid=True)
    finally:
        if not already:
            registry.unregister_skin_provider(name)


# --------------------------------------------------------------------------- #
# Receipts and hygiene
# --------------------------------------------------------------------------- #
def test_to_stage_receipt_projection():
    full = {k: i for i, k in enumerate(rp.STAGE_RECEIPT_FIELDS) if k != "fallback_audit"}
    full.update(status="x", handoff_manifest_path="y")
    projected = rp.to_stage_receipt(full)
    assert "status" not in projected and "handoff_manifest_path" not in projected
    assert set(projected) <= set(rp.STAGE_RECEIPT_FIELDS)
    audit = {"rung": 1}
    with_audit = rp.to_stage_receipt(full, audit)
    assert with_audit["fallback_audit"] == audit and with_audit["fallback_audit"] is not audit


def test_source_has_no_network_imports_suppressions_or_banned_terms():
    import re

    banned = ["anim" + "pipe", "Shot" + "Manifest", "Sheet" + "Manifest"]
    suppressions = ["# " + "noqa", "# " + "type: ignore", "# " + "pragma"]
    net = {"requests", "httpx", "urllib", "aiohttp", "http"}
    for rel in OWN_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for term in banned:
            assert term not in text
        assert re.search(r"\b" + "I" + "GS" + r"\b", text) is None
        for s in suppressions:
            assert s not in text
        assert "/" + "workspace/" not in text
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not ({a.name.split(".")[0] for a in node.names} & net)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in net
