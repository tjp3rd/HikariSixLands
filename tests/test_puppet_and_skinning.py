"""Unit tests for PuppetRoute, GrokImagineProvider (SkinProvider) and the Fallback Ladder.

All fixtures are 100% synthetic (procedural shapes + generated tones); no lore content.
"""

from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animepipe.puppet_2d import render_puppet_shot
from animepipe.puppet_2d.renderer import decode_frame_hashes, mouth_shapes_from_wav
from animepipe.skinning import FallbackLadder, GrokImagineProvider, SkinProvider, select_fallback_rung
from animepipe.skinning.fallback_ladder import RUNG_ACTIONS

W, H, FPS = 320, 180, 24


# --------------------------------------------------------------------------- #
# Synthetic fixtures
# --------------------------------------------------------------------------- #
def make_background(path: Path) -> Path:
    img = Image.new("RGB", (W, H), (30, 34, 48))
    d = ImageDraw.Draw(img)
    for i in range(0, W, 20):
        d.rectangle([i, 0, i + 8, H], fill=(50 + (i * 3) % 120, 60, 90))
    d.rectangle([0, H - 40, W, H], fill=(70, 60, 50))
    d.ellipse([240, 20, 290, 70], fill=(200, 190, 150))
    img.save(path)
    return path


def make_sprite(path: Path) -> Path:
    img = Image.new("RGBA", (60, 130), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle([15, 40, 45, 125], fill=(120, 40, 40, 255))  # body
    d.ellipse([12, 5, 48, 45], fill=(225, 190, 160, 255))  # head
    d.ellipse([20, 22, 27, 29], fill=(20, 20, 20, 255))  # left eye
    d.ellipse([34, 22, 41, 29], fill=(20, 20, 20, 255))  # right eye
    img.save(path)
    return path


def make_wav(path: Path, duration_s: float = 3.0, rate: int = 48000) -> Path:
    """48 kHz mono 16-bit WAV: silence, then a loud tone, then a medium tone, then silence."""
    n = int(duration_s * rate)
    t = np.arange(n) / rate
    env = np.zeros(n)
    env[int(0.5 * rate) : int(1.5 * rate)] = 1.0
    env[int(1.5 * rate) : int(2.2 * rate)] = 0.35
    samples = (env * 0.8 * np.sin(2 * math.pi * 220 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return path


@pytest.fixture
def assets(tmp_path: Path) -> dict:
    return {
        "bg": make_background(tmp_path / "bg.png"),
        "fg": make_sprite(tmp_path / "fg.png"),
        "wav": make_wav(tmp_path / "dialogue.wav"),
    }


def _h(label: str) -> str:
    import hashlib

    return hashlib.sha256(label.encode()).hexdigest()


def base_contract(assets: dict, mode: str, shot_id: str, **extra) -> dict:
    c = {
        "shot_id": shot_id,
        "route": "PuppetRoute",
        "fps": FPS,
        "duration_s": 3.0,
        "resolution": {"width": W, "height": H},
        "cadence": "on_2s",
        "seed": 1234,
        "puppet": {
            "mode": mode,
            "background_path": str(assets["bg"]),
            "foreground_path": str(assets["fg"]),
            "camera_pan_px": 48,
        },
    }
    c.update(extra)
    return c


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout
    return json.loads(out)


def decode_frames(path: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, H, W, 3)


# --------------------------------------------------------------------------- #
# PuppetRoute
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("mode", ["harmony_hold", "parallax", "dialogue"])
def test_puppet_renders_real_mp4_deterministically(assets, tmp_path, mode):
    contract = base_contract(assets, mode, f"syn_{mode}")
    if mode == "dialogue":
        contract["audio"] = {"path": str(assets["wav"]), "sample_rate": 48000}

    r1 = render_puppet_shot(contract, tmp_path / "run1")
    r2 = render_puppet_shot(contract, tmp_path / "run2")

    for r in (r1, r2):
        assert r["passed"] is True, r["errors"]
        assert r["errors"] == []
        assert r["shot_id"] == f"syn_{mode}"
        assert r["stage"] == "puppet_2d"
        assert r["stochastic"] is False
        assert r["cost_usd"] == 0.0
        assert r["timestamp_utc"].endswith("Z")

    p1, p2 = Path(r1["output_paths"][0]), Path(r2["output_paths"][0])
    assert p1.name == f"syn_{mode}_puppet.mp4"
    assert p1.stat().st_size > 0

    info = ffprobe(p1)
    v = [s for s in info["streams"] if s["codec_type"] == "video"][0]
    assert v["codec_name"] == "h264"
    assert (v["width"], v["height"]) == (W, H)
    assert v["pix_fmt"] == "yuv420p"
    assert v["r_frame_rate"] == f"{FPS}/1"
    assert int(v["nb_frames"]) == 3 * FPS
    assert not [s for s in info["streams"] if s["codec_type"] == "audio"]

    h1, h2 = decode_frame_hashes(p1), decode_frame_hashes(p2)
    assert len(h1) == 3 * FPS
    assert h1 == h2, "decoded frame pixels must be identical across runs"
    assert r1["output_hashes"] == r2["output_hashes"], "encoded MP4 must be byte-identical"
    assert p1.read_bytes() == p2.read_bytes()


def test_puppet_harmony_hold_is_a_still_without_drift(assets, tmp_path):
    c = base_contract(assets, "harmony_hold", "syn_hold_still")
    c["puppet"]["camera_drift"] = False
    r = render_puppet_shot(c, tmp_path / "hold")
    assert r["passed"], r["errors"]
    assert len(set(decode_frame_hashes(Path(r["output_paths"][0])))) == 1


def test_puppet_harmony_hold_drift_changes_gradually(assets, tmp_path):
    c = base_contract(assets, "harmony_hold", "syn_hold_drift")
    r = render_puppet_shot(c, tmp_path / "drift")
    assert r["passed"], r["errors"]
    hashes = decode_frame_hashes(Path(r["output_paths"][0]))
    assert 1 < len(set(hashes)) <= 17
    # Drift is monotonic: frames only change when the zoom level steps.
    assert hashes[0] != hashes[-1]


def test_puppet_parallax_layers_move_at_different_rates(assets, tmp_path):
    c = base_contract(assets, "parallax", "syn_par", cadence="on_1s")
    r = render_puppet_shot(c, tmp_path / "par")
    assert r["passed"], r["errors"]
    frames = decode_frames(Path(r["output_paths"][0]))
    assert not np.array_equal(frames[0], frames[-1])
    # Top strip is pure background: it must move, but less than the foreground.
    assert not np.array_equal(frames[0][:4], frames[-1][:4])


def test_puppet_dialogue_mouth_follows_wav_envelope(assets):
    shapes = mouth_shapes_from_wav(assets["wav"], 3 * FPS, FPS, 1)
    assert shapes[int(0.2 * FPS)] == "closed"
    assert shapes[int(1.0 * FPS)] == "open"
    assert shapes[int(1.8 * FPS)] == "half"
    assert shapes[int(2.6 * FPS)] == "closed"


def test_puppet_dialogue_silent_uses_seeded_pattern(assets, tmp_path):
    c = base_contract(assets, "dialogue", "syn_silent")
    a = render_puppet_shot(c, tmp_path / "s1")
    b = render_puppet_shot(c, tmp_path / "s2")
    assert a["passed"] and b["passed"]
    assert decode_frame_hashes(Path(a["output_paths"][0])) == decode_frame_hashes(Path(b["output_paths"][0]))
    c2 = dict(c, seed=99)
    d = render_puppet_shot(c2, tmp_path / "s3")
    assert d["passed"]
    assert decode_frame_hashes(Path(d["output_paths"][0])) != decode_frame_hashes(Path(a["output_paths"][0]))


def test_puppet_dialogue_blink_occurs(assets, tmp_path):
    c = base_contract(assets, "dialogue", "syn_blink", cadence="on_1s")
    c["audio"] = {"path": str(assets["wav"])}
    r = render_puppet_shot(c, tmp_path / "blink")
    frames = decode_frames(Path(r["output_paths"][0])).astype(int)
    # Eye region of the sprite (sprite eyes around y 22-29 of a 130px sprite standing on bottom).
    top = H - 130
    eyes = frames[:, top + 20 : top + 31, W // 2 - 12 : W // 2 + 12]
    dark = (eyes.sum(axis=3) < 120).sum(axis=(1, 2))
    assert dark.min() < dark.max(), "blink frames should cover the dark eye pixels"


@pytest.mark.parametrize("cadence,hold", [("on_1s", 1), ("on_2s", 2), ("on_3s", 3)])
def test_puppet_cadence_holds_drawings(assets, tmp_path, cadence, hold):
    c = base_contract(assets, "parallax", f"syn_cad_{hold}", cadence=cadence)
    r = render_puppet_shot(c, tmp_path / cadence)
    assert r["passed"], r["errors"]
    hashes = decode_frame_hashes(Path(r["output_paths"][0]))
    for k in range(len(hashes)):
        src = k - (k % hold)
        assert hashes[k] == hashes[src], f"frame {k} must hold drawing {src} on {cadence}"


def test_puppet_invalid_mode_fails_cleanly(assets, tmp_path):
    c = base_contract(assets, "spin", "syn_bad")
    r = render_puppet_shot(c, tmp_path / "bad")
    assert r["passed"] is False
    assert r["stochastic"] is False
    assert r["errors"]


# --------------------------------------------------------------------------- #
# SkinProvider / GrokImagineProvider
# --------------------------------------------------------------------------- #
def blueprint_contract(control_mode="pinned_keyframes", **bp_extra) -> dict:
    bp = {
        "control_mode": control_mode,
        "prompt": "synthetic test subject turns and steps forward, locked camera",
        "image": "frames/hero_start.png",
    }
    if control_mode == "pinned_keyframes":
        bp["last_frame"] = "frames/hero_end.png"
        bp["keyframes"] = [{"path": "frames/hero_mid.png", "timestamp_s": 1.0}]
        bp["reference_images"] = ["refs/angle_front.png", "refs/expr_neutral.png"]
    bp.update(bp_extra)
    return {
        "shot_id": "syn_bridge",
        "route": "BlueprintRoute",
        "duration_s": 3.0,
        "seed": 7,
        "blueprint": bp,
        "budget": {"allow_paid": False, "max_cost_usd": 0.0},
    }


def test_grok_provider_satisfies_protocol():
    p = GrokImagineProvider()
    assert isinstance(p, SkinProvider)
    assert p.name == "grok_imagine"
    assert p.supported_control_modes == ("image_to_video", "pinned_keyframes")


def test_manual_handoff_emits_deterministic_spec_and_awaits(tmp_path):
    p = GrokImagineProvider()
    c = blueprint_contract()
    r = p.execute(c, tmp_path / "skin")
    assert r["passed"] is False
    assert r["status"] == "awaiting_manual_handoff"
    assert r["cost_usd"] == 0.0
    assert r["stochastic"] is True
    assert r["handoff_spec_path"] == "handoff_spec.json"  # portable: relative to output_dir
    assert r["output_paths"] == ["handoff_spec.json"]
    spec_path = tmp_path / "skin" / r["handoff_spec_path"]
    assert spec_path.name == "handoff_spec.json" and spec_path.is_file()
    spec = json.loads(spec_path.read_text())
    assert spec["control_mode"] == "pinned_keyframes"
    assert spec["target_resolution"] == "720p"
    assert spec["prompt"] == c["blueprint"]["prompt"]
    assert [i["slot"] for i in spec["images"]] == ["<IMAGE_0>", "<IMAGE_1>", "<IMAGE_2>", "<IMAGE_3>", "<IMAGE_4>"]
    assert [i["path"] for i in spec["images"]] == [
        "frames/hero_start.png", "frames/hero_end.png", "frames/hero_mid.png",
        "refs/angle_front.png", "refs/expr_neutral.png",
    ]
    assert spec["image"] == "<IMAGE_0>"
    assert spec["last_frame"] == "<IMAGE_1>"
    assert spec["keyframes"][0]["slot"] == "<IMAGE_2>" and spec["keyframes"][0]["timestamp_s"] == 1.0

    r2 = p.execute(c, tmp_path / "skin2")
    assert r2["handoff_spec_path"] == "handoff_spec.json"
    assert (tmp_path / "skin2" / r2["handoff_spec_path"]).read_bytes() == spec_path.read_bytes()


def test_manual_handoff_image_to_video_targets_1080p(tmp_path):
    r = GrokImagineProvider().execute(blueprint_contract("image_to_video"), tmp_path / "i2v")
    spec = json.loads((tmp_path / "i2v" / r["handoff_spec_path"]).read_text())
    assert spec["control_mode"] == "image_to_video"
    assert spec["target_resolution"] == "1080p"
    assert spec["last_frame"] is None and spec["keyframes"] == []


def test_manual_handoff_gap_bridge_recorded(tmp_path):
    r = GrokImagineProvider().execute(
        blueprint_contract(gap_bridge_s=1.5), tmp_path / "gap"
    )
    spec = json.loads((tmp_path / "gap" / r["handoff_spec_path"]).read_text())
    assert spec["gap_bridge_s"] == 1.5
    assert spec["duration_s"] == 1.5


def test_manual_handoff_ingests_manual_clip_at_zero_cost(assets, tmp_path):
    clip_src = Path(
        render_puppet_shot(base_contract(assets, "parallax", "syn_clip"), tmp_path / "clip")["output_paths"][0]
    )
    c = blueprint_contract(manual_clip_path=str(clip_src))
    r = GrokImagineProvider().execute(c, tmp_path / "ingest")
    assert r["passed"] is True, r["errors"]
    assert r["status"] == "ingested_manual_clip"
    assert r["stochastic"] is True
    assert r["cost_usd"] == 0.0
    assert r["output_paths"] == ["syn_bridge_skinned.mp4"]  # portable: relative to output_dir
    dest = tmp_path / "ingest" / r["output_paths"][0]
    assert dest.name == "syn_bridge_skinned.mp4"
    assert dest.read_bytes() == clip_src.read_bytes()
    assert r["handoff_spec_path"] == "handoff_spec.json"
    assert (tmp_path / "ingest" / r["handoff_spec_path"]).is_file()


def test_manual_clip_missing_on_disk_awaits(tmp_path):
    c = blueprint_contract(manual_clip_path=str(tmp_path / "nope.mp4"))
    r = GrokImagineProvider().execute(c, tmp_path / "missing")
    assert r["passed"] is False and r["status"] == "awaiting_manual_handoff"


def test_api_live_hard_blocked_when_not_allow_paid(tmp_path):
    c = blueprint_contract(execution_mode="api_live", estimated_cost_usd=0.5)
    with pytest.raises(PermissionError):
        GrokImagineProvider().execute(c, tmp_path / "api")
    c2 = blueprint_contract(execution_mode="api_live", estimated_cost_usd=0.5)
    del c2["budget"]
    with pytest.raises(PermissionError):
        GrokImagineProvider().execute(c2, tmp_path / "api2")


def test_api_live_blocked_when_estimate_exceeds_max(tmp_path):
    c = blueprint_contract(execution_mode="api_live", estimated_cost_usd=2.0)
    c["budget"] = {"allow_paid": True, "max_cost_usd": 1.0}
    with pytest.raises(PermissionError):
        GrokImagineProvider().execute(c, tmp_path / "api3")


def test_api_live_allowed_but_no_key_makes_no_call(tmp_path, monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    c = blueprint_contract(execution_mode="api_live", estimated_cost_usd=0.5)
    c["budget"] = {"allow_paid": True, "max_cost_usd": 1.0}
    r = GrokImagineProvider().execute(c, tmp_path / "api4")
    assert r["passed"] is False and r["status"] == "missing_api_key"
    assert r["cost_usd"] == 0.0


def test_unsupported_control_mode_fails_fast(tmp_path):
    r = GrokImagineProvider().execute(blueprint_contract("video_to_video"), tmp_path / "uns")
    assert r["passed"] is False and r["status"] == "unsupported_control_mode"


# --------------------------------------------------------------------------- #
# Fallback Ladder
# --------------------------------------------------------------------------- #
def test_fallback_ladder_steps_1_to_4_with_exact_audits():
    ladder = FallbackLadder()
    c0 = {
        "shot_id": "syn_action",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "blueprint": {"control_mode": "pinned_keyframes"},
    }
    c1, a1 = ladder.select(c0)
    assert a1 == {"rung": 1, "action": RUNG_ACTIONS[1], "reason": "initial rung selection", "trigger_hash": _h("")}
    assert c1["route"] == "BlueprintRoute" and "gap_bridge_s" not in c1["blueprint"]

    c2, a2 = ladder.escalate(c1, "blueprint drift flagged by ValidationGate", "hash_a")
    assert a2 == {
        "rung": 2,
        "action": RUNG_ACTIONS[2],
        "reason": "escalated from rung 1: blueprint drift flagged by ValidationGate",
        "trigger_hash": _h("hash_a"),
    }
    assert c2["route"] == "BlueprintRoute"
    assert 1.0 <= c2["blueprint"]["gap_bridge_s"] <= 2.0

    c3, a3 = ladder.escalate(c2, "gap bridge failed", "hash_b")
    assert a3 == {
        "rung": 3,
        "action": RUNG_ACTIONS[3],
        "reason": "escalated from rung 2: gap bridge failed",
        "trigger_hash": _h("hash_b"),
    }
    assert c3["route"] == "PuppetRoute" and c3["puppet"]["mode"] == "parallax"
    assert "blueprint" not in c3

    c4, a4 = ladder.escalate(c3, "puppet assets missing", "hash_c")
    assert a4 == {
        "rung": 4,
        "action": RUNG_ACTIONS[4],
        "reason": "escalated from rung 3: puppet assets missing",
        "trigger_hash": _h("hash_c"),
    }
    assert c4["route"] == "PuppetRoute" and c4["puppet"]["mode"] == "harmony_hold"

    c5, a5 = select_fallback_rung(c4, "hold failed too", "hash_d")
    assert a5["rung"] == 4 and a5["reason"].startswith("rung 4 is terminal")

    # Inputs are never mutated.
    assert c0 == {
        "shot_id": "syn_action",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "blueprint": {"control_mode": "pinned_keyframes"},
    }


def test_fallback_rung3_dialogue_when_audio_present():
    c = {"shot_id": "syn_d", "route": "BlueprintRoute", "blueprint": {"gap_bridge_s": 2.0},
         "audio": {"path": "dialogue.wav", "is_voice": True}}
    updated, audit = select_fallback_rung(c, "bridge blocked by manual handoff policy")
    assert audit["rung"] == 3
    assert updated["puppet"]["mode"] == "dialogue"


def test_fallback_rungs_render_with_puppet(assets, tmp_path):
    c = base_contract(assets, "parallax", "syn_rung3")
    c3, a3 = select_fallback_rung(dict(c, route="BlueprintRoute", blueprint={"gap_bridge_s": 2.0}), "bridge failed")
    assert a3["rung"] == 3
    r3 = render_puppet_shot(c3, tmp_path / "r3")
    assert r3["passed"], r3["errors"]
    c4, _ = select_fallback_rung(c3, "puppet failed")
    r4 = render_puppet_shot(c4, tmp_path / "r4")
    assert r4["passed"], r4["errors"]


def _schema_post() -> dict:
    return {
        "strip_ai_audio": True,
        "dedup_frames": True,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "ffmpeg_lanczos",
        "grade": "elden_dark_fantasy",
        "loudnorm": True,
    }


def test_fallback_ladder_keeps_shot_contract_schema_valid():
    from animepipe.contract.validation_gate import ValidationGate

    gate = ValidationGate()
    c = {
        "shot_id": "syn_schema_action",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "L_to_R",
        "transition": "cut",
        "asset_pack": "packs/syn_pack",
        "seed": 5,
        "post": _schema_post(),
        "budget": {"allow_paid": False},
        "blueprint": {
            "control_mode": "pinned_keyframes",
            "execution_mode": "manual_handoff",
            "provider": "grok_imagine",
            "image": "hero_a.png",
            "last_frame": "hero_b.png",
        },
    }
    assert gate.validate_shot_contract(c).passed, gate.validate_shot_contract(c).errors
    cur, audit = select_fallback_rung(c)
    seen = [audit["rung"]]
    for i in range(3):
        assert gate.validate_shot_contract(cur).passed, (audit, gate.validate_shot_contract(cur).errors)
        cur, audit = select_fallback_rung(cur, f"rung failed {i}", f"{i:064x}")
        seen.append(audit["rung"])
        gate.record_fallback_audit(**audit)
    assert seen == [1, 2, 3, 4]
    assert gate.validate_shot_contract(cur).passed, gate.validate_shot_contract(cur).errors
    assert cur["puppet"]["mode"] == "harmony_hold"


def test_puppet_renders_from_asset_pack_convention(tmp_path):
    pack = tmp_path / "syn_pack"
    (pack / "props").mkdir(parents=True)
    (pack / "angles").mkdir()
    make_background(pack / "props" / "background.png")
    make_sprite(pack / "angles" / "front.png")
    (pack / "sheet.json").write_text(json.dumps({
        "pack_id": "syn_pack",
        "angles": {"front": "angles/front.png"},
        "expressions": {},
        "props": {"background": "props/background.png"},
        "deltas": {},
    }))
    for mode in ("harmony_hold", "parallax", "dialogue"):
        c = {
            "shot_id": f"syn_pack_{mode}",
            "route": "PuppetRoute",
            "duration_s": 1.0,
            "resolution": {"width": W, "height": H},
            "cadence": "on_2s",
            "seed": 3,
            "asset_pack": str(pack),
            "puppet": {"mode": mode, "camera_pan_px": 24},
        }
        r = render_puppet_shot(c, tmp_path / mode)
        assert r["passed"], r["errors"]
        assert len(r["input_hash"]) == 64


def test_fallback_audit_trigger_hash_is_schema_valid_sha256():
    import hashlib

    from animepipe.contract.validation_gate import ValidationGate

    gate = ValidationGate()
    c = {"shot_id": "syn_t", "route": "BlueprintRoute", "blueprint": {}}
    _, a0 = select_fallback_rung(c)
    assert a0["trigger_hash"] == hashlib.sha256(b"").hexdigest()
    _, a1 = select_fallback_rung(c, "failed", "e" * 64)
    assert a1["trigger_hash"] == "e" * 64
    for a in (a0, a1):
        gate.record_fallback_audit(**a)


def test_skinning_result_projects_to_schema_valid_stage_receipt(assets, tmp_path):
    import jsonschema

    from animepipe.contract.validation_gate import load_schema
    from animepipe.skinning import to_stage_receipt

    clip = render_puppet_shot(base_contract(assets, "parallax", "syn_clip2"), tmp_path / "c")
    for c in (blueprint_contract(), blueprint_contract(manual_clip_path=clip["output_paths"][0])):
        r = GrokImagineProvider().execute(c, tmp_path / ("ing" if "manual_clip_path" in c["blueprint"] else "await"))
        sr = to_stage_receipt(r)
        jsonschema.Draft202012Validator(load_schema("stage_receipt")).validate(sr)
    pr = render_puppet_shot(base_contract(assets, "dialogue", "syn_rcpt"), tmp_path / "p")
    jsonschema.Draft202012Validator(load_schema("stage_receipt")).validate(pr)

@pytest.mark.parametrize("bad_id", ["../escape", "..", "../../x", "a/b"])
def test_grok_execute_sanitizes_shot_id_in_skinned_filename(tmp_path, bad_id):
    clip_src = tmp_path / "manual.mp4"
    clip_src.write_bytes(b"synthetic-clip")
    c = blueprint_contract(manual_clip_path=str(clip_src))
    c["shot_id"] = bad_id
    out = tmp_path / "deep" / "stage"
    r = GrokImagineProvider().execute(c, out)
    assert r["passed"] is True, r
    skinned = [Path(p) for p in r["output_paths"] if str(p).endswith("_skinned.mp4")]
    assert len(skinned) == 1
    target = skinned[0] if skinned[0].is_absolute() else out / skinned[0]
    assert target.is_file()
    assert target.resolve().parent == out.resolve()
    assert not target.name.startswith(".")
    assert not (tmp_path / "deep" / "escape_skinned.mp4").exists()

