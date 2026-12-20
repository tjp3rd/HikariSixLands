"""Unit tests for animepipe v0 contracts, ValidationGate, AssetPack and sha256 DAG cache.

All fixtures are 100% synthetic and non-canon.
"""

from __future__ import annotations

import hashlib
import json
import sys
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term
from PIL import Image

from animepipe.cache import (
    build_receipt,
    compute_input_hash,
    hash_file,
    load_receipt,
    lookup_cache,
    write_receipt,
)
from animepipe.cache.dag_cache import validate_receipt
from animepipe.contract import AssetPack, ValidationGate, compile_sheet, load_schema, select_reference_slots

GATE = ValidationGate()


def post_block(**over):
    p = {
        "strip_ai_audio": True,
        "dedup_frames": True,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "elden_dark_fantasy",
        "loudnorm": True,
    }
    p.update(over)
    return p


def puppet_contract(**over):
    c = {
        "shot_id": "syn_shot_001",
        "route": "PuppetRoute",
        "duration_s": 3.0,
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "L_to_R",
        "transition": "cut",
        "asset_pack": "packs/synthetic_subject_a",
        "seed": 7,
        "puppet": {"mode": "dialogue", "mouth_cue_fps": 24},
        "post": post_block(),
        "budget": {"allow_paid": False, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0},
    }
    c.update(over)
    return c


def blueprint_contract(control_mode="image_to_video", **bp_over):
    bp = {
        "control_mode": control_mode,
        "execution_mode": "manual_handoff",
        "provider": "grok_imagine",
        "prompt": "synthetic placeholder subject, neutral studio backdrop",
        "image": "frames/syn_first.png",
    }
    bp.update(bp_over)
    upscale = "none" if control_mode == "image_to_video" else "ffmpeg_lanczos"
    return puppet_contract(
        shot_id="syn_shot_002",
        route="BlueprintRoute",
        duration_s=2.0,
        blueprint=bp,
        puppet=None,
        post=post_block(upscale=upscale),
    ) | {}


def clean_blueprint(control_mode="image_to_video", **bp_over):
    c = blueprint_contract(control_mode, **bp_over)
    c.pop("puppet")
    return c


def write_wav(path: Path, rate: int, channels: int = 1, seconds: float = 0.1) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * channels * int(rate * seconds))
    return path


def assert_fail(result, needle):
    assert not result.passed, "expected failure"
    assert any(needle in e for e in result.errors), f"{needle!r} not in {result.errors}"


# ------------------------------------------------------------------ schemas
def test_all_schemas_are_valid_draft_2020_12():
    from jsonschema import Draft202012Validator

    for name in ("shot_contract", "beat_sheet", "asset_pack", "stage_receipt"):
        schema = load_schema(name)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        Draft202012Validator.check_schema(schema)


def test_retired_terms_absent_everywhere():
    """One case-insensitive sweep: retired names and bot names never appear in engine code, tests or config."""
    root = Path(__file__).resolve().parents[1]
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    scanned = (
        list((root / "animepipe").rglob("*"))
        + list((root / "tests").rglob("*"))
        + [root / "pyproject.toml", root / "requirements.lock"]
    )
    checked = 0
    for p in scanned:
        if not p.is_file() or "__pycache__" in p.parts or ".pytest_cache" in p.parts:
            continue
        if p.suffix.lower() not in (".py", ".json", ".toml", ".md", ".lock", ".txt", ""):
            continue
        text = p.read_text(encoding="utf-8", errors="ignore").lower()
        checked += 1
        for term in retired:
            assert term not in text, f"retired term {term!r} found in {p}"
        assert not contains_private_term(text), f"private term (hash match) found in {p}"
    assert checked > 10, checked


def test_valid_puppet_contract_passes():
    r = GATE.validate_shot_contract(puppet_contract())
    assert r.passed, r.errors


def test_valid_blueprint_contracts_pass():
    assert GATE.validate_shot_contract(clean_blueprint("image_to_video")).passed
    assert GATE.validate_shot_contract(clean_blueprint("pinned_keyframes")).passed


def test_fps_optional_defaults_documented():
    c = puppet_contract()
    del c["fps"]
    assert GATE.validate_shot_contract(c).passed
    assert load_schema("shot_contract")["properties"]["fps"]["default"] == 24


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("shot_id"),
        lambda c: c.update(route="OtherRoute"),
        lambda c: c.update(duration_s=0),
        lambda c: c.update(duration_s=15.01),
        lambda c: c.update(cadence="on_4s"),
        lambda c: c.update(screen_direction="left"),
        lambda c: c.update(transition="dissolve"),
        lambda c: c.update(seed="7"),
        lambda c: c.update(extra_field=1),
        lambda c: c.update(resolution={"width": 1920}),
        lambda c: c.pop("post"),
        lambda c: c.pop("budget"),
        lambda c: c["post"].update(upscale="bicubic"),
        lambda c: c["post"].update(grade="sepia"),
        lambda c: c["budget"].update(allow_paid="no"),
        lambda c: c.update(route="BlueprintRoute"),  # BlueprintRoute requires blueprint
        lambda c: c.update(puppet=None) or c.update(blueprint={"control_mode": "image_to_video", "execution_mode": "manual_handoff", "provider": "grok_imagine"}),
    ],
)
def test_schema_failures(mutate):
    c = puppet_contract()
    mutate(c)
    r = GATE.validate_shot_contract(c)
    assert not r.passed
    assert all(e.startswith("schema:") for e in r.errors)


def test_duration_upper_bound_inclusive():
    assert GATE.validate_shot_contract(puppet_contract(duration_s=15)).passed


# ------------------------------------------------------------------ (a) 1080p vs 720p
@pytest.mark.parametrize(
    "extra",
    [
        {"last_frame": "frames/syn_last.png"},
        {"keyframes": [{"timestamp_s": 1.0, "image": "frames/syn_mid.png"}]},
        {"reference_images": ["refs/syn_ref.png"]},
    ],
)
def test_image_to_video_rejects_reference_inputs(extra):
    assert_fail(GATE.validate_shot_contract(clean_blueprint("image_to_video", **extra)), "resolution_guard")


def test_image_to_video_allows_empty_reference_inputs():
    c = clean_blueprint("image_to_video", last_frame=None, keyframes=[], reference_images=[])
    assert GATE.validate_shot_contract(c).passed


@pytest.mark.parametrize("upscale", ["ffmpeg_lanczos", "realesrgan"])
def test_image_to_video_requires_upscale_none(upscale):
    c = clean_blueprint("image_to_video")
    c["post"]["upscale"] = upscale
    r = GATE.validate_shot_contract(c)
    assert not r.passed
    if upscale == "ffmpeg_lanczos":
        assert_fail(r, "native 1080p")
    else:
        assert_fail(r, "realesrgan")  # rejected outright: not supported in v0


def test_pinned_keyframes_requires_upscale():
    c = clean_blueprint("pinned_keyframes", keyframes=[{"timestamp_s": 1.0, "image": "frames/m.png"}])
    assert GATE.validate_shot_contract(c).passed
    c["post"]["upscale"] = "realesrgan"
    assert not GATE.validate_shot_contract(c).passed  # realesrgan is not supported in v0
    c["post"]["upscale"] = "ffmpeg_lanczos"
    assert GATE.validate_shot_contract(c).passed
    c["post"]["upscale"] = "none"
    assert_fail(GATE.validate_shot_contract(c), "720p")


def test_pinned_keyframes_reference_limit():
    ok = clean_blueprint("pinned_keyframes", reference_images=[f"refs/r{i}.png" for i in range(14)])
    assert GATE.validate_shot_contract(ok).passed
    bad = clean_blueprint("pinned_keyframes", reference_images=[f"refs/r{i}.png" for i in range(15)])
    # schema caps at 14 as well
    assert not GATE.validate_shot_contract(bad).passed


def test_pinned_keyframes_keyframe_limit_and_timestamps():
    five = clean_blueprint("pinned_keyframes", keyframes=[{"timestamp_s": 0.2 * i, "image": f"k{i}.png"} for i in range(5)])
    assert not GATE.validate_shot_contract(five).passed
    late = clean_blueprint("pinned_keyframes", keyframes=[{"timestamp_s": 2.5, "image": "k.png"}])
    assert_fail(GATE.validate_shot_contract(late), "keyframes[0].timestamp_s")


def test_pinned_keyframes_duration_limit():
    c = clean_blueprint("pinned_keyframes")
    c["duration_s"] = 16
    assert not GATE.validate_shot_contract(c).passed


# ------------------------------------------------------------------ (b) budget
def test_budget_api_live_rejected_by_default():
    assert_fail(GATE.validate_shot_contract(clean_blueprint(execution_mode="api_live")), "budget_gate")


def test_budget_missing_budget_keys_default_to_zero():
    c = clean_blueprint(execution_mode="api_live")
    c["budget"] = {}
    assert_fail(GATE.validate_shot_contract(c), "allow_paid")


def test_budget_api_live_allowed_when_paid_and_within_cap():
    c = clean_blueprint(execution_mode="api_live")
    c["budget"] = {"allow_paid": True, "max_cost_usd": 1.0, "estimated_cost_usd": 0.5}
    assert GATE.validate_shot_contract(c).passed


def test_budget_estimated_over_max_rejected():
    c = clean_blueprint(execution_mode="api_live")
    c["budget"] = {"allow_paid": True, "max_cost_usd": 0.25, "estimated_cost_usd": 0.5}
    assert_fail(GATE.validate_shot_contract(c), "exceeds max_cost_usd")


def test_budget_positive_estimate_on_manual_handoff_rejected():
    c = puppet_contract(budget={"allow_paid": False, "max_cost_usd": 5.0, "estimated_cost_usd": 0.1})
    assert_fail(GATE.validate_shot_contract(c), "budget_gate")


def test_budget_manual_handoff_zero_cost_passes():
    assert GATE.validate_shot_contract(clean_blueprint(execution_mode="manual_handoff")).passed


def make_sheet_pack(root: Path) -> Path:
    """Create a minimal valid synthetic AssetPack directory with sheet.json."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "props").mkdir(exist_ok=True)
    Image.new("RGB", (8, 8), (20, 20, 20)).save(root / "props" / "background.png")
    (root / "sheet.json").write_text(
        json.dumps({"pack_id": root.name, "angles": {}, "expressions": {},
                    "props": {"background": "props/background.png"}, "deltas": {}}),
        encoding="utf-8",
    )
    return root


# ------------------------------------------------------------------ (c) audio
def audio(**over):
    a = {"path": "audio/syn_line.wav", "sample_rate_hz": 48000, "channels": 1, "license_ref": "synthetic_test", "is_voice": True}
    a.update(over)
    return a


def test_audio_valid_passes():
    assert GATE.validate_shot_contract(puppet_contract(audio=audio())).passed


def test_audio_wrong_declared_rate():
    assert_fail(GATE.validate_shot_contract(puppet_contract(audio=audio(sample_rate_hz=44100))), "48000")


def test_audio_non_wav_extension():
    assert_fail(GATE.validate_shot_contract(puppet_contract(audio=audio(path="audio/syn_line.mp3"))), ".wav")


@pytest.mark.parametrize("lic", ["", "   "])
def test_audio_empty_license_ref(lic):
    assert_fail(GATE.validate_shot_contract(puppet_contract(audio=audio(license_ref=lic))), "license_ref")


def test_audio_check_files_reads_wav_header(tmp_path):
    good = write_wav(tmp_path / "good.wav", 48000)
    c = puppet_contract(audio=audio(path=str(good)), asset_pack=str(make_sheet_pack(tmp_path / "pack")))
    assert GATE.validate_shot_contract(c, check_files=True).passed

    bad = write_wav(tmp_path / "bad.wav", 44100)
    # declares 48000 but file is 44100
    c = puppet_contract(audio=audio(path=str(bad)), asset_pack=str(make_sheet_pack(tmp_path / "pack_bad")))
    assert GATE.validate_shot_contract(c, check_files=False).passed
    assert_fail(GATE.validate_shot_contract(c, check_files=True), "WAV header sample rate")


def test_audio_check_files_missing_file(tmp_path):
    c = puppet_contract(audio=audio(path=str(tmp_path / "nope.wav")))
    assert_fail(GATE.validate_shot_contract(c, check_files=True), "not found")


def test_audio_check_files_corrupt_wav(tmp_path):
    p = tmp_path / "corrupt.wav"
    p.write_bytes(b"not a wav")
    assert_fail(GATE.validate_shot_contract(puppet_contract(audio=audio(path=str(p))), check_files=True), "cannot read WAV")


# ------------------------------------------------------------------ (d) PostRecipe bounds
@pytest.mark.parametrize("hold", [2, 3])
def test_hit_stop_valid_holds(hold):
    assert GATE.validate_shot_contract(puppet_contract(post=post_block(hit_stop={"timestamp_s": 1.0, "hold_frames": hold}))).passed


@pytest.mark.parametrize("hold", [1, 4])
def test_hit_stop_invalid_holds(hold):
    assert not GATE.validate_shot_contract(puppet_contract(post=post_block(hit_stop={"timestamp_s": 1.0, "hold_frames": hold}))).passed


def test_hit_stop_timestamp_bounds():
    assert GATE.validate_shot_contract(puppet_contract(post=post_block(hit_stop={"timestamp_s": 2.99, "hold_frames": 2}))).passed
    # ts == duration_s is rejected: the timestamp must be strictly inside the shot
    assert_fail(
        GATE.validate_shot_contract(puppet_contract(post=post_block(hit_stop={"timestamp_s": 3.0, "hold_frames": 2}))),
        "hit_stop.timestamp_s",
    )
    assert_fail(
        GATE.validate_shot_contract(puppet_contract(post=post_block(hit_stop={"timestamp_s": 3.5, "hold_frames": 2}))),
        "hit_stop.timestamp_s",
    )


def test_impact_flash_timestamp_bounds():
    assert GATE.validate_shot_contract(puppet_contract(post=post_block(impact_flash={"timestamp_s": 0.0}))).passed
    assert_fail(GATE.validate_shot_contract(puppet_contract(post=post_block(impact_flash={"timestamp_s": 3.01}))), "impact_flash")


def test_camera_shake_crop_margin():
    ok = {"max_shake_px": 12, "crop_margin_px": 12, "seed": 1}
    assert GATE.validate_shot_contract(puppet_contract(post=post_block(camera_shake=ok))).passed
    bad = {"max_shake_px": 12, "crop_margin_px": 11, "seed": 1}
    assert_fail(GATE.validate_shot_contract(puppet_contract(post=post_block(camera_shake=bad))), "crop_margin_px")


# ------------------------------------------------------------------ (e) gap bridge
@pytest.mark.parametrize("gap", [0.5, 1.0, 2.0])
def test_gap_bridge_valid(gap):
    assert GATE.validate_shot_contract(clean_blueprint("pinned_keyframes", gap_bridge_s=gap)).passed


@pytest.mark.parametrize("gap", [0.25, 2.5])
def test_gap_bridge_invalid(gap):
    assert not GATE.validate_shot_contract(clean_blueprint("pinned_keyframes", gap_bridge_s=gap)).passed


# ------------------------------------------------------------------ BeatSheet / 180 axis
def shot(sid, direction, transition="cut"):
    return puppet_contract(shot_id=sid, screen_direction=direction, transition=transition)


def beats(*ids):
    return {"beat_sheet_id": "syn_beats", "beats": [{"beat_id": f"b{i}", "shot_id": s} for i, s in enumerate(ids)]}


def test_axis_same_direction_passes():
    assert GATE.validate_beat_sheet(beats("s1", "s2"), [shot("s1", "L_to_R"), shot("s2", "L_to_R")]).passed


@pytest.mark.parametrize("a,b", [("L_to_R", "R_to_L"), ("R_to_L", "L_to_R")])
def test_axis_direct_flip_on_cut_rejected(a, b):
    r = GATE.validate_beat_sheet(beats("s1", "s2"), [shot("s1", a), shot("s2", b, "cut")])
    assert_fail(r, "axis_180")


def test_axis_flip_with_neutral_bridge_passes():
    r = GATE.validate_beat_sheet(
        beats("s1", "s2", "s3"), [shot("s1", "L_to_R"), shot("s2", "neutral"), shot("s3", "R_to_L")]
    )
    assert r.passed, r.errors


@pytest.mark.parametrize("transition", ["whip_pan", "camera_cross"])
def test_axis_flip_with_bridge_transition_passes(transition):
    r = GATE.validate_beat_sheet(beats("s1", "s2"), [shot("s1", "L_to_R"), shot("s2", "R_to_L", transition)])
    assert r.passed, r.errors


def test_axis_outgoing_transition_does_not_bridge():
    # The bridge must be on the incoming shot, not the outgoing one.
    r = GATE.validate_beat_sheet(beats("s1", "s2"), [shot("s1", "L_to_R", "whip_pan"), shot("s2", "R_to_L", "cut")])
    assert_fail(r, "axis_180")


def test_axis_order_follows_beat_sheet_not_contract_list():
    contracts = [shot("s2", "R_to_L"), shot("s1", "L_to_R")]
    assert_fail(GATE.validate_beat_sheet(beats("s1", "s2"), contracts), "axis_180")
    assert GATE.validate_beat_sheet(beats("s2", "s1"), [shot("s2", "R_to_L"), shot("s1", "R_to_L")]).passed


def test_beat_sheet_unknown_shot_and_schema_fail():
    assert_fail(GATE.validate_beat_sheet(beats("s1", "ghost"), [shot("s1", "neutral")]), "unknown shot_id")
    assert_fail(GATE.validate_beat_sheet({"beat_sheet_id": "x", "beats": []}, []), "schema:beat_sheet")


def test_beat_sheet_propagates_invalid_contract():
    bad = shot("s1", "L_to_R")
    bad["duration_s"] = -1
    assert_fail(GATE.validate_beat_sheet(beats("s1"), [bad]), "shot_contract[s1]")


# ------------------------------------------------------------------ fallback audit
def test_fallback_audit_valid_and_receipt_compatible(tmp_path):
    audit = GATE.record_fallback_audit(2, "harmony_hold", "skinning clip failed validation", "a" * 64)
    assert audit == {"rung": 2, "action": "harmony_hold", "reason": "skinning clip failed validation", "trigger_hash": "a" * 64}
    out = tmp_path / "o.bin"
    out.write_bytes(b"x")
    receipt = build_receipt("syn_shot_001", "skinning", "b" * 64, [out], stochastic=True, passed=True, fallback_audit=audit)
    assert receipt["fallback_audit"]["rung"] == 2


@pytest.mark.parametrize(
    "args",
    [
        (0, "a", "r", "a" * 64),
        (5, "a", "r", "a" * 64),
        (True, "a", "r", "a" * 64),
        (1, "", "r", "a" * 64),
        (1, "a", "", "a" * 64),
        (1, "a", "r", "not-a-hash"),
    ],
)
def test_fallback_audit_invalid(args):
    with pytest.raises(ValueError):
        GATE.record_fallback_audit(*args)


# ------------------------------------------------------------------ AssetPack
def make_pack(tmp_path: Path) -> Path:
    root = tmp_path / "synthetic_subject_a"
    for cat, names in {
        "angles": ["front", "side"],
        "expressions": ["neutral", "alert"],
        "props": ["staff"],
        "deltas": ["cloak_torn"],
    }.items():
        (root / cat).mkdir(parents=True)
        for n in names:
            Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(root / cat / f"{n}.png")
    (root / "angles" / "notes.txt").write_text("ignored", encoding="utf-8")
    return root


def test_compile_sheet_deterministic(tmp_path):
    root = make_pack(tmp_path)
    s1 = compile_sheet(root)
    b1 = (root / "sheet.json").read_bytes()
    s2 = compile_sheet(root)
    assert s1 == s2 and b1 == (root / "sheet.json").read_bytes()
    assert s1["pack_id"] == "synthetic_subject_a"
    assert s1["angles"] == {"front": "angles/front.png", "side": "angles/side.png"}
    assert s1["deltas"] == {"cloak_torn": "deltas/cloak_torn.png"}
    pack = AssetPack.load(root)
    assert pack.pack_id == "synthetic_subject_a"


def test_asset_pack_load_missing_file(tmp_path):
    root = make_pack(tmp_path)
    compile_sheet(root)
    (root / "angles" / "front.png").unlink()
    with pytest.raises(ValueError, match="missing files"):
        AssetPack.load(root)


def test_asset_pack_load_invalid_sheet(tmp_path):
    root = make_pack(tmp_path)
    (root / "sheet.json").write_text(json.dumps({"pack_id": "x"}), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid AssetPack"):
        AssetPack.load(root)


def test_reference_slots_three(tmp_path):
    root = make_pack(tmp_path)
    compile_sheet(root)
    got = select_reference_slots(root, "front", "neutral", "staff")
    assert [p.name for p in got] == ["front.png", "neutral.png", "staff.png"]
    got = select_reference_slots(AssetPack.load(root), "side", "alert", "cloak_torn")
    assert [p.name for p in got] == ["side.png", "alert.png", "cloak_torn.png"]
    assert len(select_reference_slots(root, "front", "neutral")) == 2


def test_reference_slots_budget_exceeded(tmp_path):
    root = make_pack(tmp_path)
    compile_sheet(root)
    with pytest.raises(ValueError, match="budget exceeded"):
        select_reference_slots(root, ["front", "side"], "neutral")
    with pytest.raises(ValueError, match="budget exceeded"):
        select_reference_slots(root, "front", ["neutral", "alert"])
    with pytest.raises(ValueError, match="budget exceeded"):
        select_reference_slots(root, "front", "neutral", ["staff", "cloak_torn"])


def test_reference_slots_missing_file_or_name(tmp_path):
    root = make_pack(tmp_path)
    compile_sheet(root)
    with pytest.raises(ValueError, match="no angles slot"):
        select_reference_slots(root, "back", "neutral")
    with pytest.raises(ValueError, match="no prop or delta slot"):
        select_reference_slots(root, "front", "neutral", "shield")
    (root / "props" / "staff.png").unlink()
    with pytest.raises(ValueError):
        select_reference_slots(root, "front", "neutral", "staff")


# ------------------------------------------------------------------ sha256 DAG cache
def test_hash_file_matches_hashlib(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"synthetic" * 1000)
    assert hash_file(p) == hashlib.sha256(p.read_bytes()).hexdigest()


def test_input_hash_deterministic_and_sensitive(tmp_path):
    f = tmp_path / "in.bin"
    f.write_bytes(b"a")
    h1 = compute_input_hash({"b": 2, "a": 1}, [f])
    h2 = compute_input_hash({"a": 1, "b": 2}, [f])
    assert h1 == h2 and len(h1) == 64
    assert compute_input_hash({"a": 1, "b": 3}, [f]) != h1
    f.write_bytes(b"b")
    assert compute_input_hash({"a": 1, "b": 2}, [f]) != h1


def test_receipt_roundtrip_and_validation(tmp_path):
    out = tmp_path / "frame.png"
    out.write_bytes(b"png")
    r = build_receipt("syn_shot_001", "puppet_2d", "c" * 64, [out], stochastic=False, passed=True)
    assert r["stochastic"] is False and r["output_hashes"] == [hash_file(out)]
    p = write_receipt(tmp_path / "puppet_2d.receipt.json", r)
    assert load_receipt(p) == r
    bad = dict(r)
    del bad["stochastic"]
    with pytest.raises(ValueError):
        validate_receipt(bad)
    mismatch = dict(r, output_hashes=[])
    with pytest.raises(ValueError, match="length mismatch"):
        validate_receipt(mismatch)


def test_cache_hit_miss_and_early_cutoff(tmp_path):
    inp = tmp_path / "input.bin"
    inp.write_bytes(b"v1")
    out = tmp_path / "stage_a.out"
    out.write_bytes(b"output-A")
    h = compute_input_hash({"stage": "a"}, [inp])
    rp = tmp_path / "a.receipt.json"
    assert lookup_cache(rp, h) is None  # no receipt yet

    write_receipt(rp, build_receipt("syn_shot_001", "a", h, ["stage_a.out"], stochastic=False, passed=True, base_dir=tmp_path))
    assert lookup_cache(rp, h) is not None  # hit

    # Input changed -> miss
    inp.write_bytes(b"v2")
    h2 = compute_input_hash({"stage": "a"}, [inp])
    assert lookup_cache(rp, h2) is None

    # Rebuild stage a with new input but byte-identical output -> downstream early cutoff
    write_receipt(rp, build_receipt("syn_shot_001", "a", h2, ["stage_a.out"], stochastic=False, passed=True, base_dir=tmp_path))
    downstream_before = compute_input_hash({"stage": "b"}, [out])
    assert lookup_cache(rp, h2) is not None
    downstream_after = compute_input_hash({"stage": "b"}, [out])
    assert downstream_before == downstream_after

    # Output tampered -> miss
    out.write_bytes(b"output-B")
    assert lookup_cache(rp, h2) is None

    # Output deleted -> miss
    out.write_bytes(b"output-A")
    assert lookup_cache(rp, h2) is not None
    out.unlink()
    assert lookup_cache(rp, h2) is None


def test_cache_failed_and_stochastic_receipts(tmp_path):
    out = tmp_path / "o.bin"
    out.write_bytes(b"o")
    rp = tmp_path / "r.receipt.json"
    write_receipt(rp, build_receipt("s", "skinning", "d" * 64, [out], stochastic=False, passed=False, errors=["boom"]))
    assert lookup_cache(rp, "d" * 64) is None
    write_receipt(rp, build_receipt("s", "skinning", "d" * 64, [out], stochastic=True, passed=True))
    assert lookup_cache(rp, "d" * 64) is None
    assert lookup_cache(rp, "d" * 64, allow_stochastic=True) is not None
    rp.write_text("{broken", encoding="utf-8")
    assert lookup_cache(rp, "d" * 64) is None


# ------------------------------------------------------------------ validate/run alignment (review fixes)
def _loose_schema(monkeypatch, mutate):
    """Patch load_schema so a schema constraint is removed and the gate's own rule is exercised."""
    from animepipe.contract import validation_gate as vg

    real = vg.load_schema

    def patched(name):
        s = json.loads(json.dumps(real(name)))
        if name == "shot_contract":
            mutate(s)
        return s

    monkeypatch.setattr(vg, "load_schema", patched)


def test_realesrgan_rejected_by_schema_and_gate_in_v0():
    schema = load_schema("shot_contract")
    assert schema["properties"]["post"]["properties"]["upscale"]["enum"] == ["none", "ffmpeg_lanczos"]
    for c in (puppet_contract(), clean_blueprint("pinned_keyframes")):
        c["post"]["upscale"] = "realesrgan"
        assert_fail(GATE.validate_shot_contract(c), "realesrgan")


def test_gate_rejects_realesrgan_even_without_schema(monkeypatch):
    def allow(s):
        s["properties"]["post"]["properties"]["upscale"]["enum"].append("realesrgan")

    _loose_schema(monkeypatch, allow)
    c = clean_blueprint("pinned_keyframes")
    c["post"]["upscale"] = "realesrgan"
    assert_fail(GATE.validate_shot_contract(c), "not supported in v0")


def test_impact_flash_at_duration_rejected():
    assert GATE.validate_shot_contract(puppet_contract(post=post_block(impact_flash={"timestamp_s": 2.99}))).passed
    assert_fail(
        GATE.validate_shot_contract(puppet_contract(post=post_block(impact_flash={"timestamp_s": 3.0}))),
        "impact_flash.timestamp_s",
    )


def test_odd_resolution_rejected_by_schema():
    res = load_schema("shot_contract")["properties"]["resolution"]["properties"]
    assert res["width"]["multipleOf"] == 2 and res["height"]["multipleOf"] == 2
    for bad in ({"width": 1921, "height": 1080}, {"width": 1920, "height": 1079}):
        r = GATE.validate_shot_contract(puppet_contract(resolution=bad))
        assert not r.passed and all(e.startswith("schema:") for e in r.errors), r.errors
    assert GATE.validate_shot_contract(puppet_contract(resolution={"width": 1280, "height": 720})).passed


def test_gate_rejects_odd_resolution_even_without_schema(monkeypatch):
    def loosen(s):
        for dim in ("width", "height"):
            s["properties"]["resolution"]["properties"][dim].pop("multipleOf")

    _loose_schema(monkeypatch, loosen)
    assert_fail(
        GATE.validate_shot_contract(puppet_contract(resolution={"width": 1921, "height": 1080})),
        "resolution.width must be even",
    )
    assert_fail(
        GATE.validate_shot_contract(puppet_contract(resolution={"width": 1920, "height": 1079})),
        "resolution.height must be even",
    )


SYN = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot"


def _syn(name: str) -> dict:
    return json.loads((SYN / name).read_text(encoding="utf-8"))


def _resolve_syn(c: dict) -> dict:
    from animepipe.cli import resolve_contract_paths

    return resolve_contract_paths(c, SYN)


def test_check_files_accepts_synthetic_fixture_inputs():
    for name in ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"):
        r = GATE.validate_shot_contract(_resolve_syn(_syn(name)), check_files=True)
        assert r.passed, (name, r.errors)


def test_check_files_verifies_asset_pack_dir_and_sheet(tmp_path):
    c = _resolve_syn(_syn("shot_01_dialogue.json"))
    missing = dict(c, asset_pack=str(tmp_path / "no_pack"))
    assert GATE.validate_shot_contract(missing, check_files=False).passed
    assert_fail(GATE.validate_shot_contract(missing, check_files=True), "AssetPack directory not found")

    no_sheet = tmp_path / "no_sheet"
    no_sheet.mkdir()
    assert_fail(
        GATE.validate_shot_contract(dict(c, asset_pack=str(no_sheet)), check_files=True),
        "AssetPack sheet.json not found",
    )

    broken = make_sheet_pack(tmp_path / "broken")
    (broken / "props" / "background.png").unlink()
    assert_fail(
        GATE.validate_shot_contract(dict(c, asset_pack=str(broken)), check_files=True),
        "missing files",
    )


def test_check_files_verifies_blueprint_images(tmp_path):
    import shutil

    pack = tmp_path / "fx"
    shutil.copytree(SYN, pack)
    from animepipe.cli import resolve_contract_paths

    def check():
        c = json.loads((pack / "shot_02_bridge.json").read_text(encoding="utf-8"))
        c["blueprint"]["keyframes"] = [{"timestamp_s": 0.5, "image": "asset_pack/char_angle_front.png"}]
        return GATE.validate_shot_contract(resolve_contract_paths(c, pack), check_files=True)

    assert check().passed, check().errors
    for rel, label in (
        ("asset_pack/hero_slash_start.png", "blueprint.image"),
        ("asset_pack/hero_slash_end.png", "blueprint.last_frame"),
        ("asset_pack/char_angle_front.png", "blueprint.keyframes[0].image"),
        ("asset_pack/char_prop_blade.png", "blueprint.reference_images[2]"),
    ):
        data = (pack / rel).read_bytes()
        (pack / rel).unlink()
        r = check()
        (pack / rel).write_bytes(data)
        assert_fail(r, label + " not found")
        assert check().passed


def test_puppet_schema_matches_renderer_keys():
    puppet = load_schema("shot_contract")["properties"]["puppet"]
    assert puppet["additionalProperties"] is False
    props = puppet["properties"]
    assert props["camera_drift"]["type"] == "boolean"
    renderer_keys = {
        "mode", "camera_pan_px", "camera_drift", "background_path", "foreground_path",
        "foreground_position", "blink_period_s", "blink_hold_s", "mouth_closed_path",
        "mouth_half_path", "mouth_open_path", "eyes_closed_path", "mouth_box",
        "eye_left_box", "eye_right_box", "eyelid_rgb",
    }
    assert renderer_keys <= set(props), renderer_keys - set(props)
    c = puppet_contract(puppet={
        "mode": "harmony_hold",
        "camera_drift": False,
        "background_path": "packs/bg.png",
        "foreground_path": {"path": "packs/fg.png"},
        "foreground_position": [10, 20],
        "blink_period_s": 3.0,
        "blink_hold_s": 0.125,
        "mouth_box": [0.5, 0.3, 0.18, 0.1],
        "eye_left_box": {"x": 1, "y": 2, "w": 3, "h": 4},
        "eyelid_rgb": [40, 30, 28],
    })
    r = GATE.validate_shot_contract(c)
    assert r.passed, r.errors
    bad = puppet_contract(puppet={"mode": "harmony_hold", "camera_drift": "no"})
    assert not GATE.validate_shot_contract(bad).passed
    unknown = puppet_contract(puppet={"mode": "harmony_hold", "not_a_renderer_key": 1})
    assert not GATE.validate_shot_contract(unknown).passed
