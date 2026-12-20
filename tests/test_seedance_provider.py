"""Tests for SeedanceProvider (skinning), the $0 manual-handoff bundle, and the paid-call guard.

All fixtures are synthetic; no lore content. Everything is offline: network access is blocked.
"""

from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path

import pytest

from animepipe.skinning import seedance_provider as sp
from animepipe.skinning.provider import SkinProvider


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
    assert sp.DEFAULT_EXECUTION_MODE == "manual_handoff"
    assert sp.EXECUTION_MODES == ("manual_handoff", "api_live")
    assert sp.PROMPT_FILENAME == "prompt.txt"
    assert sp.HANDOFF_MANIFEST_FILENAME == "handoff_manifest.json"
    assert sp.BUNDLE_FILENAMES == ("prompt.txt", "handoff_manifest.json")
    assert sp.SUPPORTED_CONTROL_MODES == (
        "text_to_video", "image_to_video", "first_last_frame", "reference_guided",
    )
    assert sp.MAX_DURATION_S == 10.0
    assert (sp.MIN_RESOLUTION_P, sp.MAX_RESOLUTION_P) == (480, 768)
    provider = sp.SeedanceProvider()
    assert provider.name == "seedance"
    assert provider.supported_control_modes == sp.SUPPORTED_CONTROL_MODES
    assert isinstance(provider, SkinProvider)
    assert set(sp.__all__) >= {"SeedanceProvider", "normalize_resolution", "to_stage_receipt"}


@pytest.mark.parametrize("mode", sp.SUPPORTED_CONTROL_MODES)
def test_resolve_control_mode_supported(mode):
    assert sp.SeedanceProvider().resolve_control_mode(_c(mode)) == mode


def test_resolve_control_mode_top_level_fallback():
    assert sp.SeedanceProvider().resolve_control_mode({"control_mode": "image_to_video"}) == "image_to_video"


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
    assert sp.SeedanceProvider().resolve_control_mode(contract) == expected


@pytest.mark.parametrize("mode", ["ref_image", "pinned_keyframes", "start_end_frame", "bogus"])
def test_resolve_control_mode_rejects_unsupported(mode, tmp_path):
    with pytest.raises(ValueError, match="does not support"):
        sp.SeedanceProvider().resolve_control_mode(_c(mode))
    with pytest.raises(ValueError):
        sp.SeedanceProvider().execute(_c(mode), tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------- #
# Resolution checks
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("480p", "480p"), ("720P", "720p"), (" 768p ", "768p"), (480, "480p"), (720.0, "720p"),
        ("720", "720p"), ("854x480", "480p"), ("1280x720", "720p"), ("720*1280", "720p"),
        ({"width": 1366, "height": 768}, "768p"),
    ],
)
def test_normalize_resolution_ok(value, expected):
    assert sp.normalize_resolution(value) == expected


@pytest.mark.parametrize("value", ["360p", "1080p", "4k", 479, 769, 1920, "1920x1080", "2160x1080",
                                   True, 720.5, {"width": 1}, None, [720]])
def test_normalize_resolution_rejects(value):
    with pytest.raises(ValueError):
        sp.normalize_resolution(value)


def test_manifest_resolution_default_and_sources():
    p = sp.SeedanceProvider()
    assert p.compile_handoff_manifest(_c())["resolution"] == "480p"
    assert p.compile_handoff_manifest(_c(resolution="720p"))["resolution"] == "720p"
    assert p.compile_handoff_manifest(_c(target_resolution=768))["resolution"] == "768p"
    c = _c()
    c["resolution"] = "1280x720"
    # Top-level resolution is the final-output size; the Seedance target defaults to 480p.
    assert p.compile_handoff_manifest(c)["resolution"] == "480p"


# --------------------------------------------------------------------------- #
# Manifest compilation
# --------------------------------------------------------------------------- #
def test_manifest_text_to_video_deterministic_and_drops_assets(tmp_path):
    c = _c("text_to_video", image="a.png", reference_images=["r.png"], duration_s=5)
    m = sp.SeedanceProvider().compile_handoff_manifest(c)
    assert m == sp.SeedanceProvider().compile_handoff_manifest(c)
    assert m["shot_id"] == "S01" and m["provider"] == "seedance"
    assert m["execution_mode"] == "manual_handoff"
    assert m["control_mode"] == "text_to_video"
    assert m["prompt_file"] == "prompt.txt"
    assert m["first_frame_path"] is None and m["last_frame_path"] is None
    assert m["reference_images"] == [] and m["assets"] == []
    assert m["duration_s"] == 5.0 and m["seed"] == 11
    assert m["cost_usd"] == 0.0 and m["allow_paid"] is False


def test_manifest_text_to_video_requires_prompt():
    with pytest.raises(ValueError, match="prompt"):
        sp.SeedanceProvider().compile_handoff_manifest({"shot_id": "S", "blueprint": {"control_mode": "text_to_video"}})


def test_manifest_image_to_video(tmp_path):
    m = sp.SeedanceProvider().compile_handoff_manifest(
        _c("image_to_video", image=str(tmp_path / "media" / "hero.png"), last_frame="x.png"), base_dir=tmp_path
    )
    assert m["first_frame_path"] == "media/hero.png"
    assert m["last_frame_path"] is None
    assert m["assets"] == [{"role": "first_frame", "path": "media/hero.png"}]


def test_manifest_image_to_video_hero_frame_fallback_and_required():
    m = sp.SeedanceProvider().compile_handoff_manifest(
        {"shot_id": "S2", "hero_frame": "hf.png", "blueprint": {"control_mode": "image_to_video"}}
    )
    assert m["first_frame_path"] == "hf.png"
    with pytest.raises(ValueError, match="first frame"):
        sp.SeedanceProvider().compile_handoff_manifest(_c("image_to_video"))


def test_manifest_first_last_frame():
    m = sp.SeedanceProvider().compile_handoff_manifest(
        _c("first_last_frame", image="a\\start.png", last_frame="./end.png")
    )
    assert m["first_frame_path"] == "a/start.png"
    assert m["last_frame_path"] == "end.png"
    assert [a["role"] for a in m["assets"]] == ["first_frame", "last_frame"]
    m2 = sp.SeedanceProvider().compile_handoff_manifest(
        _c("first_last_frame", hero_frames=["h/1.png", "h/2.png", "h/3.png"])
    )
    assert (m2["first_frame_path"], m2["last_frame_path"]) == ("h/1.png", "h/3.png")


@pytest.mark.parametrize("bp", [{}, {"image": "a.png"}, {"last_frame": "b.png"}])
def test_manifest_first_last_frame_requires_both(bp):
    with pytest.raises(ValueError, match="first_last_frame"):
        sp.SeedanceProvider().compile_handoff_manifest(_c("first_last_frame", **bp))


def test_manifest_reference_guided():
    m = sp.SeedanceProvider().compile_handoff_manifest(
        _c("reference_guided", image="a.png", last_frame="b.png",
           reference_images=[{"path": "refs/a.png"}, "refs\\b.png", "refs/a.png", {}])
    )
    assert m["reference_images"] == ["refs/a.png", "refs/b.png"]
    assert m["first_frame_path"] == "a.png" and m["last_frame_path"] is None
    assert [a["role"] for a in m["assets"]] == ["first_frame", "reference_image", "reference_image"]
    with pytest.raises(ValueError, match="reference"):
        sp.SeedanceProvider().compile_handoff_manifest(_c("reference_guided"))
    with pytest.raises(ValueError, match="at most"):
        sp.SeedanceProvider().compile_handoff_manifest(
            _c("reference_guided", reference_images=[f"r{i}.png" for i in range(sp.MAX_REFERENCE_IMAGES + 1)])
        )


def test_manifest_absolute_paths_become_portable(tmp_path):
    m = sp.SeedanceProvider().compile_handoff_manifest(
        _c("reference_guided", reference_images=[str(tmp_path / "refs" / "a.png"), "/elsewhere/deep/b.png"]),
        base_dir=tmp_path,
    )
    assert m["reference_images"] == ["refs/a.png", "b.png"]
    blob = json.dumps(m)
    assert str(tmp_path) not in blob and "/workspace" not in blob and "/elsewhere" not in blob


def test_manifest_rejects_escaping_relative_path():
    with pytest.raises(ValueError):
        sp.SeedanceProvider().compile_handoff_manifest(_c("image_to_video", image="../secret.png"))


def test_manifest_gap_bridge_overrides_duration():
    m = sp.SeedanceProvider().compile_handoff_manifest(_c(gap_bridge_s=1.5, duration_s=9))
    assert m["gap_bridge_s"] == 1.5 and m["duration_s"] == 1.5


@pytest.mark.parametrize("gap", [0, -1, 2.5])
def test_manifest_rejects_bad_gap_bridge(gap):
    with pytest.raises(ValueError, match="gap_bridge_s"):
        sp.SeedanceProvider().compile_handoff_manifest(_c(gap_bridge_s=gap))


@pytest.mark.parametrize("dur", [0, -2, 10.5, 15])
def test_manifest_rejects_bad_duration(dur):
    with pytest.raises(ValueError, match="duration_s"):
        sp.SeedanceProvider().compile_handoff_manifest(_c(duration_s=dur))


def test_manifest_accepts_duration_limit():
    assert sp.SeedanceProvider().compile_handoff_manifest(_c(duration_s=10))["duration_s"] == 10.0


def test_compile_handoff_spec_alias():
    assert sp.SeedanceProvider.compile_handoff_spec is sp.SeedanceProvider.compile_handoff_manifest


def test_write_bundle_deterministic(tmp_path):
    m = sp.SeedanceProvider().compile_handoff_manifest(_c())
    a, b = tmp_path / "a", tmp_path / "b" / "deep"
    pa = sp.SeedanceProvider.write_bundle(m, a)
    pb = sp.SeedanceProvider.write_bundle(m, b)
    assert [p.name for p in pa] == list(sp.BUNDLE_FILENAMES)
    assert pa[0].read_bytes() == pb[0].read_bytes() and pa[1].read_bytes() == pb[1].read_bytes()
    assert pa[0].read_text(encoding="utf-8") == m["prompt"] + "\n"
    assert json.loads(pa[1].read_text(encoding="utf-8")) == m


# --------------------------------------------------------------------------- #
# Execution: manual handoff
# --------------------------------------------------------------------------- #
def test_execute_awaits_manual_handoff(tmp_path):
    out = tmp_path / "out"
    r = sp.SeedanceProvider().execute(_c("image_to_video", image=str(tmp_path / "hero.png")), out)
    assert r["status"] == "awaiting_manual_handoff" and r["passed"] is False and r["errors"] == []
    assert r["stage"] == "skinning" and r["provider"] == "seedance"
    assert r["execution_mode"] == "manual_handoff" and r["control_mode"] == "image_to_video"
    assert r["resolution"] == "480p"
    assert r["output_paths"] == ["prompt.txt", "handoff_manifest.json"]
    assert r["output_hashes"] == [_sha(out / "prompt.txt"), _sha(out / "handoff_manifest.json")]
    assert r["handoff_manifest_path"] == "handoff_manifest.json" and r["prompt_path"] == "prompt.txt"
    assert r["cost_usd"] == 0.0
    manifest = json.loads((out / "handoff_manifest.json").read_text(encoding="utf-8"))
    assert manifest["first_frame_path"] == "hero.png"
    for f in out.iterdir():
        assert "/workspace" not in f.read_text(encoding="utf-8")
        assert str(tmp_path) not in f.read_text(encoding="utf-8")


def test_execute_bundle_bytes_stable_across_dirs(tmp_path):
    c = _c("first_last_frame", image="a.png", last_frame="b.png")
    sp.SeedanceProvider().execute(c, tmp_path / "x")
    sp.SeedanceProvider().execute(c, tmp_path / "y")
    for n in sp.BUNDLE_FILENAMES:
        assert (tmp_path / "x" / n).read_bytes() == (tmp_path / "y" / n).read_bytes()


def test_execute_missing_clip_reports_error(tmp_path):
    r = sp.SeedanceProvider().execute(_c(manual_clip_path=str(tmp_path / "nope.mp4")), tmp_path / "out")
    assert r["status"] == "awaiting_manual_handoff" and r["passed"] is False
    assert len(r["errors"]) == 1 and "nope.mp4" in r["errors"][0]
    assert str(tmp_path) not in r["errors"][0]


def test_execute_ingests_manual_clip(tmp_path):
    clip = tmp_path / "made.mp4"
    clip.write_bytes(b"synthetic-clip-bytes")
    r = sp.SeedanceProvider().execute(_c(manual_clip_path=str(clip)), tmp_path / "out")
    assert r["status"] == "ingested_manual_clip" and r["passed"] is True
    assert r["output_paths"] == ["S01_skinned.mp4"]
    assert (tmp_path / "out" / "S01_skinned.mp4").read_bytes() == clip.read_bytes()
    assert r["output_hashes"] == [_sha(clip)]
    assert (tmp_path / "out" / "handoff_manifest.json").is_file()
    assert r["cost_usd"] == 0.0


@pytest.mark.parametrize(
    "bp",
    [
        {"duration_s": 12},
        {"resolution": "1080p"},
        {"gap_bridge_s": 3},
        {"control_mode": "first_last_frame"},
        {"control_mode": "image_to_video", "image": "../up.png"},
    ],
)
def test_execute_invalid_blueprint(tmp_path, bp):
    r = sp.SeedanceProvider().execute(_c(**bp), tmp_path / "out")
    assert r["status"] == "invalid_blueprint" and r["passed"] is False
    assert r["errors"]
    assert not (tmp_path / "out").exists()


def test_execute_unknown_execution_mode(tmp_path):
    r = sp.SeedanceProvider().execute(_c(execution_mode="warp"), tmp_path / "out")
    assert r["status"] == "invalid_execution_mode" and "warp" in r["errors"][0]
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------- #
# Ingest
# --------------------------------------------------------------------------- #
def test_ingest_clip_missing(tmp_path):
    r = sp.SeedanceProvider().ingest_clip(tmp_path / "gone.mov", tmp_path / "out", "S09", control_mode="text_to_video")
    assert r["status"] == "manual_clip_missing" and r["passed"] is False
    assert r["control_mode"] == "text_to_video" and r["input_hash"]


def test_ingest_clip_without_suffix_and_self_copy(tmp_path):
    out = tmp_path / "out"
    src = tmp_path / "clip"
    src.write_bytes(b"abc")
    r = sp.SeedanceProvider().ingest_clip(src, out, "S03")
    assert r["output_paths"] == ["S03_skinned.mp4"]
    dest = out / "S03_skinned.mp4"
    again = sp.SeedanceProvider().ingest_clip(dest, out, "S03", contract=_c())
    assert again["passed"] is True and dest.read_bytes() == b"abc"


# --------------------------------------------------------------------------- #
# Paid guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("budget", "match"),
    [
        ({}, "allow_paid"),
        ({"allow_paid": False, "estimated_cost_usd": 0.0}, "allow_paid"),
        ({"allow_paid": True, "max_cost_usd": 5.0}, "unknown"),
        ({"allow_paid": True, "max_cost_usd": 1.0, "estimated_cost_usd": 2.0}, "max_cost_usd"),
    ],
)
def test_api_live_budget_guard(tmp_path, budget, match):
    c = _c(execution_mode="api_live")
    c["budget"] = budget
    with pytest.raises(PermissionError, match=match):
        sp.SeedanceProvider().execute(c, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_api_live_default_budget_blocks_from_skinning_section(tmp_path):
    c = _c()
    c["skinning"] = {"execution_mode": "api_live"}
    with pytest.raises(PermissionError, match="allow_paid"):
        sp.SeedanceProvider().execute(c, tmp_path / "out")


def test_api_live_within_budget_has_no_transport(tmp_path):
    c = _c()
    c["execution_mode"] = "api_live"
    c["budget"] = {"allow_paid": True, "max_cost_usd": 2.0}
    c["estimated_cost_usd"] = 1.0
    r = sp.SeedanceProvider().execute(c, tmp_path / "out")
    assert r["status"] == "api_live_not_implemented_v0" and r["execution_mode"] == "api_live"
    assert r["passed"] is False and r["cost_usd"] == 0.0
    assert not (tmp_path / "out").exists()


def test_to_stage_receipt_projection():
    full = {k: i for i, k in enumerate(sp.STAGE_RECEIPT_FIELDS) if k != "fallback_audit"}
    full.update(status="x", handoff_manifest_path="y")
    projected = sp.to_stage_receipt(full)
    assert "status" not in projected and "handoff_manifest_path" not in projected
    assert set(projected) <= set(sp.STAGE_RECEIPT_FIELDS)
    audit = {"rung": 1}
    with_audit = sp.to_stage_receipt(full, audit)
    assert with_audit["fallback_audit"] == audit and with_audit["fallback_audit"] is not audit


def test_source_has_no_banned_terms_or_workspace_paths():
    import re

    root = Path(__file__).resolve().parents[1]
    banned = ["anim" + "pipe", "Shot" + "Manifest", "Sheet" + "Manifest"]
    for rel in ("animepipe/skinning/seedance_provider.py", "tests/test_seedance_provider.py"):
        text = (root / rel).read_text(encoding="utf-8")
        for term in banned:
            assert term not in text
        assert re.search(r"\b" + "I" + "GS" + r"\b", text) is None
        assert "/" + "workspace/" not in text.replace('"/" + "workspace/"', "")

def test_manifest_ignores_top_level_final_output_resolution():
    # Review Must-Fix: top-level resolution is the final-output size, not the Seedance target.
    p = sp.SeedanceProvider()
    c = _c()
    c["resolution"] = {"width": 1920, "height": 1080}
    assert p.compile_handoff_manifest(c)["resolution"] == sp.DEFAULT_RESOLUTION == "480p"
    c["blueprint"]["resolution"] = "720p"
    assert p.compile_handoff_manifest(c)["resolution"] == "720p"


@pytest.mark.parametrize("gap", [0.2, 0.49])
def test_manifest_rejects_gap_bridge_below_floor(gap):
    with pytest.raises(ValueError, match="gap_bridge_s"):
        sp.SeedanceProvider().compile_handoff_manifest(_c(gap_bridge_s=gap))


def test_manifest_accepts_gap_bridge_floor():
    assert sp.SeedanceProvider().compile_handoff_manifest(_c(gap_bridge_s=0.5))["gap_bridge_s"] == 0.5


@pytest.mark.parametrize("bad_id", ["../escape", "..", "../../x", "a/b", "a\\b"])
def test_seedance_ingest_sanitizes_shot_id(tmp_path, bad_id):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"synthetic-clip")
    out = tmp_path / "deep" / "out"
    r = sp.SeedanceProvider().ingest_clip(src, out, bad_id)
    assert r["passed"] is True
    assert len(r["output_paths"]) == 1
    name = r["output_paths"][0]
    assert "/" not in name and "\\" not in name and not name.startswith(".")
    written = out / name
    assert written.is_file() and written.resolve().parent == out.resolve()
    assert not (tmp_path / "deep" / "escape_skinned.mp4").exists()
    assert not (tmp_path / "escape_skinned.mp4").exists()

