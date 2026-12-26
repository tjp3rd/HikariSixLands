"""Tests for Phase 3 Chunk 3 Slice 1: schemas, 4-block compiler, 20-check Pre-Roll Lint, Kling 4.0/4.5 wiring.

All fixtures are 100% synthetic and lore-free.
"""

from __future__ import annotations

import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from animepipe.cli import main as cli_main
from animepipe.contract.validation_gate import ValidationGate, load_schema
from animepipe.skinning.kling_provider import (
    DEPRECATED_KLING_4X_FIELDS,
    KlingProvider,
    build_kling_45_conversion_payload,
    validate_kling_request_payload,
)
from animepipe.skinning.preroll_lint import (
    ALL_PREROLL_CODES,
    SEVERITY_FAIL,
    SEVERITY_WARN,
    run_preroll_lint,
)
from animepipe.skinning.prompt_compiler import (
    PromptCompileError,
    compile_structured_prompt,
    load_prompt_brief_sidecar,
)
from animepipe.skinning.provider import ProviderCapabilities
from animepipe.skinning.registry import get_provider_capabilities

GATE = ValidationGate()


def _post() -> dict:
    return {
        "strip_ai_audio": True,
        "dedup_frames": True,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "elden_dark_fantasy",
        "loudnorm": True,
    }


def _kling_contract(**over) -> dict:
    bp = {
        "control_mode": "start_end_frame",
        "execution_mode": "manual_handoff",
        "provider": "kling",
        "model": "kling-4.0",
        "prompt": "Hero A strides across stone bridge carrying crimson spear",
        "image": "frames/start.png",
        "last_frame": "frames/end.png",
    }
    if "blueprint" in over:
        bp.update(over.pop("blueprint"))
    c = {
        "shot_id": "syn_kling_01",
        "route": "BlueprintRoute",
        "duration_s": 6.0,
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "L_to_R",
        "transition": "cut",
        "asset_pack": "packs/hero_a",
        "seed": 7,
        "camera_continuity_mode": "continuous_single_take",
        "allow_fog": False,
        "audio_mode": "diegetic_foley_only",
        "native_audio_post_policy": "strip_after_sync",
        "blueprint": bp,
        "post": _post(),
        "budget": {"allow_paid": False, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0},
    }
    c.update(over)
    return c


def _asset_pack(**over) -> dict:
    ap = {
        "pack_id": "hero_a",
        "medium": "2d_anime",
        "angles": {"front": "angles/front.png"},
        "expressions": {"neutral": "expr/neutral.png"},
        "props": {"spear": "props/spear.png"},
        "deltas": {},
        "kinetic_signature": {
            "weight_class": "heavy",
            "stance_geometry": "low grounded spear guard",
            "attack_profile": "deliberate forward thrust",
            "forbidden_motion_primitives": ["acrobatic flips"],
        },
        "acoustic_signature": {
            "pitch_register": "low metallic",
            "signature_foley": ["iron boots on wet stone"],
            "breath_effort_profile": "measured exhale",
        },
        "signature_props": ["crimson spear"],
        "anti_mutation_guards": ["single straight spear shaft only"],
    }
    ap.update(over)
    return ap


def _brief(**over) -> dict:
    b = {
        "camera_continuity_mode": "continuous_single_take",
        "allow_fog": False,
        "audio_mode": "diegetic_foley_only",
        "native_audio_post_policy": "strip_after_sync",
    }
    b.update(over)
    return b


# ------------------------------------------------------------------ Schemas & Capabilities
def test_schema_accepts_phase2_fields_and_rejects_unknown():
    c = _kling_contract(
        duration_s=36.0,
        blueprint={"model": "kling-4.5-preview"},
        screen_direction_lock={
            "entity_a": {"name": "Hero A", "side": "left", "vector": "right"},
            "entity_b": {"name": "Hero B", "side": "right", "vector": "left"},
        },
    )
    assert GATE.validate_shot_contract(c).passed
    bad = dict(c, unexpected_key=123)
    assert not GATE.validate_shot_contract(bad).passed

    import jsonschema
    ap_schema = load_schema("asset_pack")
    jsonschema.validate(_asset_pack(), ap_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**_asset_pack(), "bogus": True}, ap_schema)


def test_provider_capabilities_extended_for_kling():
    caps = get_provider_capabilities("kling")
    assert isinstance(caps, ProviderCapabilities)
    assert "kling-4.0" in caps.supported_models
    assert "kling-4.5-preview" in caps.supported_models
    assert caps.max_reference_images == 15
    assert caps.max_keyframes == 10
    assert set(caps.supported_continuity_modes) == {"continuous_single_take", "hard_cut_multi_shot"}


# ------------------------------------------------------------------ 4-Block Compiler & Sidecar
def test_compile_structured_prompt_emits_4_blocks_and_tail_constraints(tmp_path):
    brief_path = tmp_path / "syn_kling_01.prompt_brief.json"
    brief = _brief(**{
        "shot_id": "syn_kling_01",
        "persistent_landmarks": ["far: ruined citadel", "mid: stone arch", "ground: wet cobbles"],
        "foley_cues": [{"object": "spear", "sound": "metallic ring"}],
        "acoustic_space": "open stone bridge canyon",
    })
    brief_path.write_text(json.dumps(brief), encoding="utf-8")
    res = compile_structured_prompt(_kling_contract(), asset_pack=_asset_pack(), prompt_brief_path=brief_path)
    assert res.passed
    assert "[Asset Roles]" in res.prompt
    assert "[Overall Settings]" in res.prompt
    assert "[Sequence of Events]" in res.prompt
    assert "[Audio]" in res.prompt
    assert res.prompt.index("[Audio]") < res.prompt.index("CONSTRAINTS:")
    assert "no background music" in res.blocks["audio"]
    assert "no background music" not in res.blocks["constraints"]
    assert "no fog or haze" in res.blocks["constraints"]


def test_sidecar_loader_fails_closed_on_malformed_or_mismatch(tmp_path):
    bad_json = tmp_path / "bad.prompt_brief.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(PromptCompileError, match="malformed"):
        load_prompt_brief_sidecar(bad_json)

    with pytest.raises(PromptCompileError, match="unknown keys"):
        load_prompt_brief_sidecar(_brief(shot_id="S1", unknown_field=1))

    with pytest.raises(PromptCompileError, match="does not match"):
        load_prompt_brief_sidecar(_brief(shot_id="S2"), expected_shot_id="S1")


# ------------------------------------------------------------------ All 20 Pre-Roll Lint Checks
def test_all_18_preroll_lint_codes_trigger_deterministically():
    assert len(ALL_PREROLL_CODES) == 20
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" in ALL_PREROLL_CODES
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" in ALL_PREROLL_CODES
    base_contract = _kling_contract()
    good = compile_structured_prompt(
        base_contract,
        asset_pack=_asset_pack(),
        prompt_brief=_brief(
            shot_id="syn_kling_01",
            persistent_landmarks=["far: peaks", "mid: arch", "ground: cobbles"],
        ),
    )
    assert good.preroll_lint.passed

    # 1. Fail: missing explicit duration on 4.5 Preview
    c1 = _kling_contract(blueprint={"model": "kling-4.5-preview"})
    c1.pop("duration_s")
    r1 = run_preroll_lint(good.prompt, c1, model="kling-4.5-preview")
    assert any(f.code == "PREROLL_01_DURATION_AND_PARAMS" and f.severity == SEVERITY_FAIL for f in r1.findings)

    # 2. Fail: Reference Board >6 panels at 480p
    c2 = _kling_contract(
        resolution={"width": 854, "height": 480},
        blueprint={"model": "kling-4.5-preview", "reference_board": {"panels": [
            {"panel_id": f"p{i}", "quadrant": f"q{i}", "role": "char"} for i in range(7)
        ]}},
    )
    r2 = run_preroll_lint(good.prompt, c2, model="kling-4.5-preview")
    assert any(f.code == "PREROLL_02_REFERENCE_BOARD_POLICY" and f.severity == SEVERITY_FAIL for f in r2.findings)

    # 3. Fail: continuous_single_take (via deprecated alias unbroken_long_take) + mid-sequence HARD CUT
    c3 = _kling_contract(camera_continuity_mode="unbroken_long_take")
    p3 = good.prompt.replace("Primary beat:", "HARD CUT to 50mm close-up:")
    r3 = run_preroll_lint(p3, c3)
    assert any(f.code == "PREROLL_03_CONTINUITY_CONTRADICTION" and f.severity == SEVERITY_FAIL for f in r3.findings)

    # 4. Fail: dramatic shot carrying sakuga anti-idle token
    p4 = good.prompt.replace("no watermarks", "no watermarks, no standing around")
    r4 = run_preroll_lint(p4, base_contract, prompt_brief={"shot_mood": "dramatic"})
    assert any(f.code == "PREROLL_04_MOOD_TEMPO_CONFLICT" and f.severity == SEVERITY_FAIL for f in r4.findings)

    # 5. Fail: [Audio] missing enumerated music exclusion
    p5 = good.prompt.replace("no trailer braams, ", "")
    r5 = run_preroll_lint(p5, base_contract)
    assert any(f.code == "PREROLL_05_AUDIO_POLICY" and f.severity == SEVERITY_FAIL for f in r5.findings)

    # 6. Fail: CONSTRAINTS >12 clauses + quality slop
    p6 = good.prompt.replace("CONSTRAINTS: ", "CONSTRAINTS: masterpiece, " + ", ".join(f"c{i}" for i in range(13)) + ", ")
    r6 = run_preroll_lint(p6, base_contract)
    assert any(f.code == "PREROLL_06_CONSTRAINTS_HYGIENE" and f.severity == SEVERITY_FAIL for f in r6.findings)

    # 7. Fail: >=2 named characters without Entity Cardinality Lock
    r7 = run_preroll_lint(
        good.prompt,
        base_contract,
        prompt_brief={"named_characters": [{"name": "Hero A"}, {"name": "Hero B"}]},
    )
    assert any(f.code == "PREROLL_07_ENTITY_CARDINALITY_LOCK" and f.severity == SEVERITY_FAIL for f in r7.findings)

    # 8. Fail: hard_cut_multi_shot missing screen_direction_lock
    c8 = _kling_contract(camera_continuity_mode="hard_cut_multi_shot")
    r8 = run_preroll_lint(good.prompt, c8)
    assert any(f.code == "PREROLL_08_SCREEN_DIRECTION_LOCK" and f.severity == SEVERITY_FAIL for f in r8.findings)

    # 9. Fail: copyrighted IP term (constructed via split fragment)
    ip_tok = "darth" + " vader"
    r9 = run_preroll_lint(good.prompt + f" {ip_tok}", base_contract)
    assert any(f.code == "PREROLL_09_COPYRIGHTED_IP" and f.severity == SEVERITY_FAIL for f in r9.findings)

    # 10. Fail: live-action token when medium is 2d_anime
    p10 = good.prompt.replace("2D hand-drawn", "ARRI Alexa 35mm film stock")
    r10 = run_preroll_lint(p10, base_contract)
    assert any(f.code == "PREROLL_10_MEDIUM_TOKEN_CONFLICT" and f.severity == SEVERITY_FAIL for f in r10.findings)

    # 11. Fail: band-aid exclusion on structural failure
    p11 = good.prompt.replace("no watermarks", "no watermarks, no extra limbs")
    r11 = run_preroll_lint(p11, base_contract, prompt_brief={"structural_check_failed": True})
    assert any(f.code == "PREROLL_11_BAND_AID_EXCLUSION" and f.severity == SEVERITY_FAIL for f in r11.findings)

    # 12. Fail: timeline gap in [Sequence of Events]
    p12 = good.prompt.replace(
        "01 | 00.00–06.00 | Primary beat: Hero A strides across stone bridge carrying crimson spear",
        "01 | 00.00–02.00 | Beat 1: step\n02 | 03.00–06.00 | Beat 2: strike",
    )
    r12 = run_preroll_lint(p12, base_contract)
    assert any(f.code == "PREROLL_12_TIMELINE_CONTINUITY" and f.severity == SEVERITY_FAIL for f in r12.findings)

    # 13. Warn: Editorial Cut Guard (adjacent same focal+size + terminal cut to black)
    p13 = good.prompt.replace(
        "01 | 00.00–06.00 | Primary beat: Hero A strides across stone bridge carrying crimson spear",
        "01 | 00.00–03.00 | A: HARD CUT to a 50mm medium shot.\n02 | 03.00–06.00 | B: HARD CUT to a 50mm medium shot, cut to black.",
    )
    r13 = run_preroll_lint(p13, base_contract)
    assert any(f.code == "PREROLL_13_EDITORIAL_CUT_GUARD" and f.severity == SEVERITY_WARN for f in r13.findings)

    # 14. Warn: beat < 1.5s
    p14 = good.prompt.replace("00.00–06.00", "00.00–01.00")
    r14 = run_preroll_lint(p14, base_contract)
    assert any(f.code == "PREROLL_14_BEAT_DURATION_BOUNDS" and f.severity == SEVERITY_WARN for f in r14.findings)

    # 15. Warn: <3 persistent landmarks on continuous_single_take
    r15 = run_preroll_lint(good.prompt, base_contract, prompt_brief={"persistent_landmarks": ["far: peaks"]})
    assert any(f.code == "PREROLL_15_PERSISTENT_LANDMARKS" and f.severity == SEVERITY_WARN for f in r15.findings)

    # 16. Warn: high-risk motion / fluid entropy
    p16 = good.prompt.replace("crimson spear", "blade twirl amid explosion fireball rain sparks")
    r16 = run_preroll_lint(p16, base_contract)
    assert any(f.code == "PREROLL_16_HIGH_RISK_MOTION_ENTROPY" and f.severity == SEVERITY_WARN for f in r16.findings)

    # 17. Warn: optical-finishing tokens while PostRecipe is active
    p17 = good.prompt.replace("2D hand-drawn", "2D hand-drawn with film grain and chromatic aberration")
    r17 = run_preroll_lint(p17, base_contract)
    assert any(f.code == "PREROLL_17_OPTICAL_FINISHING_IN_POST" and f.severity == SEVERITY_WARN for f in r17.findings)

    # 18. Warn: sakuga combat shot with empty foley list
    r18 = run_preroll_lint(good.prompt, base_contract, prompt_brief={"shot_mood": "sakuga", "foley_cues": []})
    assert any(f.code == "PREROLL_18_SAKUGA_EMPTY_FOLEY" and f.severity == SEVERITY_WARN for f in r18.findings)

    # ValidationGate.validate_preroll blocks on Fail, passes on Warn-only
    assert not GATE.validate_preroll(p5, base_contract).passed
    warn_only = GATE.validate_preroll(p17, base_contract)
    assert warn_only.passed and warn_only.warnings


# ------------------------------------------------------------------ Kling 4.0 / 4.5 Wiring
def test_kling_40_omni_payload_and_limits():
    kp = KlingProvider()
    c = _kling_contract(
        duration_s=12.0,
        blueprint={
            "model": "kling-4.0",
            "reference_images": [f"refs/r{i}.png" for i in range(4)],
            "elements": [{"id": "hero_el", "images": ["el/front.png", "el/side.png"]}],
            "keyframes": [{"image": "kf/mid.png", "timestamp_s": 6.0}],
            "feature_video": "ctrl/depth.mp4",
            "base_video": "edit/base.mp4",
        },
    )
    payload, lint_dict = kp.build_kling_request_payload(c, asset_pack=_asset_pack())
    assert lint_dict["passed"] is True
    assert payload["model"] == "kling-4.0"
    assert "[Asset Roles]" in payload["prompt"] and "CONSTRAINTS:" in payload["prompt"]
    assert len(payload["contents"]) == 7  # 4 images + 1 element + 2 videos
    assert payload["feature_video"] == "ctrl/depth.mp4"
    assert payload["base_video"] == "edit/base.mp4"
    for dep in DEPRECATED_KLING_4X_FIELDS:
        assert dep not in payload

    # >15 total refs fails closed
    c_over = _kling_contract(
        blueprint={
            "model": "kling-4.0",
            "reference_images": [f"refs/r{i}.png" for i in range(10)],
            "elements": [{"id": f"e{i}", "images": ["el/a.png"]} for i in range(6)],
        }
    )
    with pytest.raises(ValueError, match="at most 15"):
        kp.build_kling_request_payload(c_over)


def test_kling_45_preview_guards_and_14day_conversion():
    kp = KlingProvider()
    # Missing explicit duration fails closed
    c_nodur = _kling_contract(blueprint={"model": "kling-4.5-preview"})
    c_nodur.pop("duration_s")
    with pytest.raises(ValueError, match="explicit duration_s"):
        kp.build_kling_request_payload(c_nodur)

    # Omni refs / middle keyframes forbidden on 4.5 Preview
    c_omni = _kling_contract(blueprint={"model": "kling-4.5-preview", "reference_images": ["r.png"]})
    with pytest.raises(ValueError, match="Keyframes"):
        kp.build_kling_request_payload(c_omni)

    # Deprecated fields rejected fail-closed
    for dep in DEPRECATED_KLING_4X_FIELDS:
        with pytest.raises(ValueError, match="deprecated"):
            validate_kling_request_payload({"model": "kling-4.5-preview", dep: 1}, "kling-4.5-preview")

    # 480p Draft -> 1080p 14-day conversion
    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    ok_conv = build_kling_45_conversion_payload("task_123", (now - timedelta(days=5)).isoformat(), now_utc=now)
    assert ok_conv["target_resolution"] == "1080p" and ok_conv["reprompt"] is False
    with pytest.raises(ValueError, match="expired"):
        build_kling_45_conversion_payload("task_123", (now - timedelta(days=15)).isoformat(), now_utc=now)


# ------------------------------------------------------------------ CLI prompt-compile
def test_cli_prompt_compile_structured_pass_and_fail(tmp_path, capsys):
    c_path = tmp_path / "shot.json"
    ap_path = tmp_path / "sheet.json"
    c_path.write_text(json.dumps(_kling_contract()), encoding="utf-8")
    ap_path.write_text(json.dumps(_asset_pack()), encoding="utf-8")

    code = cli_main(["prompt-compile", "--contract", str(c_path), "--asset-pack", str(ap_path)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["passed"] is True and out["preroll_lint"]["fail_count"] == 0

    # Fail case: hard_cut_multi_shot without screen_direction_lock -> exit 1
    bad_c = _kling_contract(camera_continuity_mode="hard_cut_multi_shot")
    bad_path = tmp_path / "bad_shot.json"
    bad_path.write_text(json.dumps(bad_c), encoding="utf-8")
    code_fail = cli_main(["prompt-compile", "--contract", str(bad_path)])
    out_fail = json.loads(capsys.readouterr().out)
    assert code_fail == 1 and out_fail["passed"] is False and out_fail["preroll_lint"]["fail_count"] >= 1


# ================================================================== #
# Pass 1 review regressions (one or more dedicated tests per item)
# ================================================================== #

from animepipe.skinning.prompt_compiler import SIDECAR_REQUIRED_KEYS
from animepipe.skinning.provider import ProviderCapabilities as _Caps


def _codes(report, severity=None):
    return {f.code for f in report.findings if severity is None or f.severity == severity}


def _good_prompt():
    return compile_structured_prompt(
        _kling_contract(),
        asset_pack=_asset_pack(),
        prompt_brief=_brief(persistent_landmarks=["far: peaks", "mid: arch", "ground: cobbles"]),
    ).prompt


def _cli(capsys, argv):
    code = cli_main(argv)
    return code, capsys.readouterr().out


# ---- Must-Fix 1: sidecar fail-closed contract
def test_mf1_sidecar_rejects_missing_required_and_invalid_values():
    assert set(SIDECAR_REQUIRED_KEYS) == {
        "camera_continuity_mode", "allow_fog", "audio_mode", "native_audio_post_policy",
    }
    with pytest.raises(PromptCompileError, match="missing required"):
        load_prompt_brief_sidecar({})
    for over in (
        {"camera_continuity_mode": "spin"},
        {"allow_fog": "false"},
        {"audio_mode": "music"},
        {"native_audio_post_policy": []},
        {"camera_continuity_mode": "unbroken_long_take"},
    ):
        with pytest.raises(PromptCompileError):
            load_prompt_brief_sidecar(_brief(**over))
    with pytest.raises(PromptCompileError, match="screen_direction_lock"):
        load_prompt_brief_sidecar(_brief(camera_continuity_mode="hard_cut_multi_shot"))
    assert load_prompt_brief_sidecar(_brief())["allow_fog"] is False


def test_mf1_sidecar_rejects_nonfinite_and_duplicate_keys(tmp_path):
    with pytest.raises(PromptCompileError, match="non-finite"):
        load_prompt_brief_sidecar(_brief(shots=[{"t_start": float("nan")}]))
    with pytest.raises(PromptCompileError, match="non-finite"):
        load_prompt_brief_sidecar(_brief(shots=[{"t_end": float("inf")}]))
    with pytest.raises(PromptCompileError, match="non-finite"):
        load_prompt_brief_sidecar(_brief(shots=[{"t_start": 10**400}]))
    dup = tmp_path / "dup.prompt_brief.json"
    dup.write_text(
        '{"camera_continuity_mode": "continuous_single_take", "allow_fog": false, "allow_fog": true,'
        ' "audio_mode": "diegetic_foley_only", "native_audio_post_policy": "strip_after_sync"}',
        encoding="utf-8",
    )
    with pytest.raises(PromptCompileError, match="duplicate key"):
        load_prompt_brief_sidecar(dup)
    nan = tmp_path / "nan.prompt_brief.json"
    nan.write_text(json.dumps(_brief()).replace("false", "NaN"), encoding="utf-8")
    with pytest.raises(PromptCompileError, match="non-finite"):
        load_prompt_brief_sidecar(nan)


# ---- Must-Fix 2: symlinks and '..' traversal
def _mk_sidecar_tree(tmp_path):
    real = tmp_path / "realdir"
    real.mkdir()
    ok = real / "b.prompt_brief.json"
    ok.write_text(json.dumps(_brief()), encoding="utf-8")
    return real, ok


def test_mf2_sidecar_rejects_symlink_file_symlink_dir_and_dotdot(tmp_path, capsys):
    real, ok = _mk_sidecar_tree(tmp_path)
    assert load_prompt_brief_sidecar(ok)["allow_fog"] is False
    link = tmp_path / "link.prompt_brief.json"
    link.symlink_to(ok)
    linkdir = tmp_path / "linkdir"
    linkdir.symlink_to(real, target_is_directory=True)
    dotdot = str(real) + "/../realdir/b.prompt_brief.json"
    for bad in (link, linkdir / "b.prompt_brief.json", Path(dotdot)):
        with pytest.raises(PromptCompileError):
            load_prompt_brief_sidecar(bad)
    c_path = tmp_path / "shot.json"
    c_path.write_text(json.dumps(_kling_contract()), encoding="utf-8")
    for bad in (link, linkdir / "b.prompt_brief.json", Path(dotdot)):
        code, _ = _cli(capsys, ["prompt-compile", "--contract", str(c_path), "--prompt-brief", str(bad)])
        assert code == 1


# ---- Must-Fix 3: compiler output satisfies PREROLL_06 without dropping canon guards
def test_mf3_cardinality_lock_is_one_clause_and_guards_never_dropped():
    board = {"panels": [
        {"panel_id": "p1", "quadrant": "top-left", "role": "Hero A"},
        {"panel_id": "p2", "quadrant": "top-right", "role": "spear", "kind": "prop"},
    ]}
    pack = _asset_pack(anti_mutation_guards=["guard one only", "guard two only", "guard three only"])
    res = compile_structured_prompt(
        _kling_contract(blueprint={"reference_board": board}),
        asset_pack=pack,
        prompt_brief=_brief(
            shot_mood="sakuga",
            named_characters=[{"name": "Hero A"}, {"name": "Hero B"}],
            foley_cues=[{"object": "spear", "sound": "ring"}],
        ),
    )
    cons = res.blocks["constraints"]
    assert ";" not in cons
    assert "PREROLL_06_CONSTRAINTS_HYGIENE" not in _codes(res.preroll_lint)
    for g in ("guard one only", "guard two only", "guard three only"):
        assert g in cons
    # Over budget: fail loudly instead of silently truncating canon guards.
    pack_over = _asset_pack(anti_mutation_guards=[f"guard {w} only" for w in ("a", "b", "c", "d", "e")])
    with pytest.raises(PromptCompileError, match="CONSTRAINTS exceeds budget"):
        compile_structured_prompt(
            _kling_contract(blueprint={"reference_board": board}),
            asset_pack=pack_over,
            prompt_brief=_brief(shot_mood="sakuga", named_characters=["Hero A", "Hero B"]),
        )


def test_mf3_legacy_semicolon_lock_counts_as_single_clause():
    p = _good_prompt().replace(
        "CONSTRAINTS: ",
        "CONSTRAINTS: Exactly one Hero A (r) carrying x and exactly one Hero B (r) carrying y; "
        "never duplicate either character or swap signature props, ",
    )
    rep = run_preroll_lint(p, _kling_contract())
    assert "PREROLL_06_CONSTRAINTS_HYGIENE" not in _codes(rep)


# ---- Must-Fix 4: missing [Audio] / CONSTRAINTS blocks fail
def test_mf4_missing_audio_or_constraints_blocks_fail():
    p = _good_prompt()
    r_audio = run_preroll_lint(p.replace("[Audio]", "[Sound]"), _kling_contract())
    assert "PREROLL_05_AUDIO_POLICY" in _codes(r_audio, SEVERITY_FAIL)
    r_cons = run_preroll_lint(p[: p.index("CONSTRAINTS:")], _kling_contract())
    assert "PREROLL_06_CONSTRAINTS_HYGIENE" in _codes(r_cons, SEVERITY_FAIL)
    r_empty = run_preroll_lint(p[: p.index("CONSTRAINTS:")] + "CONSTRAINTS:   ", _kling_contract())
    assert "PREROLL_06_CONSTRAINTS_HYGIENE" in _codes(r_empty, SEVERITY_FAIL)


# ---- Must-Fix 5: PREROLL_12 full boundary coverage
@pytest.mark.parametrize(
    "old,new",
    [
        ("01 | 00.00–06.00 |", "01 | 01.00–06.00 |"),
        ("01 | 00.00–06.00 |", "01 | 00.00–04.00 |"),
        ("01 | 00.00–06.00 | Primary beat:", "Primary beat:"),
    ],
)
def test_mf5_timeline_boundaries_and_untimestamped_beats_fail(old, new):
    rep = run_preroll_lint(_good_prompt().replace(old, new), _kling_contract())
    assert "PREROLL_12_TIMELINE_CONTINUITY" in _codes(rep, SEVERITY_FAIL)


# ---- Must-Fix 6: prose duration conflicts
@pytest.mark.parametrize("phrase", ["Duration 12s", "over 10 seconds", "15-second", "duration of 9 seconds"])
def test_mf6_prose_duration_conflict_fails(phrase):
    p = _good_prompt().replace("real-time pacing", "real-time pacing. " + phrase)
    rep = run_preroll_lint(p, _kling_contract())
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(rep, SEVERITY_FAIL)


def test_mf6_matching_prose_duration_passes():
    p = _good_prompt().replace("real-time pacing", "real-time pacing. Duration 6s")
    rep = run_preroll_lint(p, _kling_contract())
    assert "PREROLL_01_DURATION_AND_PARAMS" not in _codes(rep, SEVERITY_FAIL)


# ---- Must-Fix 7: screen_direction_lock shape + prompt contradiction
_SDL = {
    "entity_a": {"name": "Hero A", "side": "left", "vector": "right"},
    "entity_b": {"name": "Hero B", "side": "right", "vector": "left"},
}


def test_mf7_screen_direction_lock_shape_and_prompt_contradiction():
    c = _kling_contract(camera_continuity_mode="hard_cut_multi_shot", screen_direction_lock=_SDL)
    p = _good_prompt()
    assert "PREROLL_08_SCREEN_DIRECTION_LOCK" not in _codes(run_preroll_lint(p, c))
    bad_shape = _kling_contract(
        camera_continuity_mode="hard_cut_multi_shot",
        screen_direction_lock={"entity_a": "left", "entity_b": "right"},
    )
    assert "PREROLL_08_SCREEN_DIRECTION_LOCK" in _codes(run_preroll_lint(p, bad_shape), SEVERITY_FAIL)
    contra = p.replace("Primary beat:", "Hero A on screen-right. Primary beat:")
    assert "PREROLL_08_SCREEN_DIRECTION_LOCK" in _codes(run_preroll_lint(contra, c), SEVERITY_FAIL)


# ---- Must-Fix 8: CLI sanitizes host paths
def test_mf8_cli_prompt_compile_errors_use_basename_only(tmp_path, capsys):
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(tmp_path / "secret" / "nope.json")])
    assert code == 1 and "nope.json" in out and str(tmp_path) not in out and "/secret" not in out
    c_path = tmp_path / "shot.json"
    c_path.write_text(json.dumps(_kling_contract()), encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(c_path), "--asset-pack", str(tmp_path / "pk" / "sheet.json")])
    assert code == 1 and "sheet.json" in out and str(tmp_path) not in out
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(bad)])
    assert code == 1 and str(tmp_path) not in out


# ---- Should-Fix 9: typed errors instead of raw exceptions
def test_sf9_raw_exceptions_wrapped_in_typed_errors(tmp_path):
    kp = KlingProvider()
    with pytest.raises(ValueError, match="finite"):
        kp.build_kling_request_payload(_kling_contract(duration_s=10**400))
    rep = run_preroll_lint(_good_prompt(), _kling_contract(duration_s=10**400))
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(rep, SEVERITY_FAIL)
    deep = tmp_path / "deep.prompt_brief.json"
    deep.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    with pytest.raises(PromptCompileError):
        load_prompt_brief_sidecar(deep)
    badutf = tmp_path / "bad.prompt_brief.json"
    badutf.write_bytes(b"\xff\xfe{}")
    with pytest.raises(PromptCompileError, match="UnicodeDecodeError"):
        load_prompt_brief_sidecar(badutf)
    for bad in ("x", None, [1]):
        with pytest.raises(PromptCompileError):
            compile_structured_prompt(
                _kling_contract(), prompt_brief=_brief(shots=[{"t_start": bad, "t_end": 3}]),
                validate=False, strict=False,
            )
    with pytest.raises(ValueError):
        run_preroll_lint(None, _kling_contract())
    with pytest.raises(ValueError):
        run_preroll_lint("x", ["not", "a", "mapping"])


# ---- Should-Fix 10: NaN/Inf never reach prompt text
def test_sf10_nan_inf_rejected_even_without_validation():
    for bad in (float("nan"), float("inf")):
        with pytest.raises(PromptCompileError):
            compile_structured_prompt(_kling_contract(duration_s=bad), validate=False, strict=False)
        with pytest.raises(PromptCompileError):
            compile_structured_prompt(
                _kling_contract(), prompt_brief=_brief(shots=[{"t_start": 0.0, "t_end": bad}]),
                validate=False, strict=False,
            )
    rep = run_preroll_lint(_good_prompt(), _kling_contract(duration_s=float("nan")))
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(rep, SEVERITY_FAIL)


# ---- Should-Fix 11: sidecar error hygiene
def test_sf11_sidecar_errors_hide_directories_and_surrogates(tmp_path):
    with pytest.raises(PromptCompileError) as ei:
        load_prompt_brief_sidecar(tmp_path)
    assert tmp_path.name in str(ei.value) and str(tmp_path.parent) not in str(ei.value)
    with pytest.raises(PromptCompileError) as ei2:
        load_prompt_brief_sidecar(str(tmp_path / (chr(0xD800) + "missing.prompt_brief.json")))
    str(ei2.value).encode("utf-8")  # must be UTF-8 encodable


# ---- Should-Fix 12: named characters as strings and 3+ characters
def test_sf12_string_and_three_plus_named_characters_all_locked():
    res = compile_structured_prompt(
        _kling_contract(),
        asset_pack=_asset_pack(anti_mutation_guards=[]),
        prompt_brief=_brief(named_characters=["Hero A", "Hero B", {"name": "Hero C", "prop": "gold shield"}]),
    )
    cons = res.blocks["constraints"]
    for nm in ("Hero A", "Hero B", "Hero C"):
        assert f"exactly one {nm.lower()}" in cons.lower()
    assert "gold shield" in cons
    assert "PREROLL_07_ENTITY_CARDINALITY_LOCK" not in _codes(res.preroll_lint)


# ---- Should-Fix 13: Kling 4.5 conversion path runs checks and requires a 480p source
def test_sf13_conversion_path_checks_duration_lint_and_480p_source():
    kp = KlingProvider()
    conv = dict(
        model="kling-4.5-preview", conversion_target="1080p_conversion",
        draft_task_id="t1", draft_created_utc="2026-12-22T00:00:00Z",
    )
    with pytest.raises(ValueError, match="480p draft source"):
        kp.build_kling_request_payload(_kling_contract(blueprint=conv))
    payload, lint = kp.build_kling_request_payload(_kling_contract(blueprint={**conv, "draft_resolution": "480p"}))
    assert payload["action"] == "convert_480p_to_1080p" and lint["passed"] is True
    nodur = _kling_contract(blueprint={**conv, "draft_resolution": "480p"})
    nodur.pop("duration_s")
    with pytest.raises(ValueError, match="explicit duration_s"):
        kp.build_kling_request_payload(nodur)
    failing = _kling_contract(
        camera_continuity_mode="hard_cut_multi_shot", blueprint={**conv, "draft_resolution": "480p"}
    )
    with pytest.raises(PromptCompileError):
        kp.build_kling_request_payload(failing)


# ---- Should-Fix 14: execute() lints legacy Kling contracts
def test_sf14_execute_runs_4x_lint_on_legacy_contracts(tmp_path):
    kp = KlingProvider()
    legacy = {"shot_id": "S01", "blueprint": {"control_mode": "ref_image", "prompt": "a stone bridge at dusk"}, "seed": 7}
    r = kp.execute(legacy, tmp_path / "ok")
    assert r["status"] == "awaiting_manual_handoff"
    spec = json.loads((tmp_path / "ok" / "kling_handoff_spec.json").read_text(encoding="utf-8"))
    assert spec["model"] == "kling-4.0" and "preroll_lint" in spec and "[Audio]" in spec["prompt"]
    bad = _kling_contract(camera_continuity_mode="hard_cut_multi_shot")
    bad["blueprint"].pop("model")
    bad.pop("screen_direction_lock", None)
    r_bad = kp.execute(bad, tmp_path / "bad")
    assert r_bad["status"] == "invalid_blueprint"


# ---- Should-Fix 15: 30s video-ref limit reachable via object refs
def test_sf15_video_ref_duration_metadata_enforced():
    import jsonschema

    from animepipe.contract.validation_gate import load_schema

    validator = jsonschema.Draft202012Validator(load_schema("shot_contract"))
    for v in ("v.mp4", {"path": "v.mp4", "duration_s": 12}, {"uri": "v.mp4"}):
        assert not list(validator.iter_errors(_kling_contract(blueprint={"feature_video": v})))
    for v in ({"path": "v.mp4", "x": 1}, {"duration_s": 2}):
        assert list(validator.iter_errors(_kling_contract(blueprint={"feature_video": v})))
    kp = KlingProvider()
    with pytest.raises(ValueError, match="exceeds 30"):
        kp.build_kling_request_payload(_kling_contract(blueprint={"feature_video": {"path": "v.mp4", "duration_s": 40}}))
    payload, _ = kp.build_kling_request_payload(
        _kling_contract(blueprint={"base_video": {"uri": "edit/base.mp4", "duration_s": 20}})
    )
    assert payload["base_video"] == "edit/base.mp4"


# ---- Should-Fix 16: default model duration guard + conflicting audio policy
def test_sf16_gate_defaults_kling_model_and_rejects_policy_conflict():
    c = _kling_contract(duration_s=2.0)
    c["blueprint"].pop("model")
    assert any("kling_guard" in e for e in GATE.validate_shot_contract(c).errors)
    c = _kling_contract(duration_s=float("nan"))
    c["blueprint"].pop("model")
    assert any("kling_guard" in e for e in GATE.validate_shot_contract(c).errors)
    c = _kling_contract(native_audio_post_policy="keep_foley_bed_48k")
    c["audio"] = {
        "path": "a.wav", "sample_rate_hz": 48000, "channels": 2, "license_ref": "x", "is_voice": False,
        "native_audio_post_policy": "strip_after_sync",
    }
    assert any("audio_policy" in e for e in GATE.validate_shot_contract(c).errors)
    c["audio"]["native_audio_post_policy"] = "keep_foley_bed_48k"
    assert not any("audio_policy" in e for e in GATE.validate_shot_contract(c).errors)


# ---- Should-Fix 17: cross-block repetition in CONSTRAINTS
def test_sf17_constraints_repeating_earlier_phrase_fails():
    p = _good_prompt().replace("CONSTRAINTS: ", "CONSTRAINTS: real-time pacing, ")
    assert "PREROLL_06_CONSTRAINTS_HYGIENE" in _codes(run_preroll_lint(p, _kling_contract()), SEVERITY_FAIL)


# ---- Should-Fix 18: photorealism token
@pytest.mark.parametrize("tok", ["photorealism", "photorealistic", "photoreal rendering"])
def test_sf18_photorealism_variants_fail_for_2d_anime(tok):
    p = _good_prompt().replace("2D hand-drawn", tok + " 2D hand-drawn")
    assert "PREROLL_10_MEDIUM_TOKEN_CONFLICT" in _codes(run_preroll_lint(p, _kling_contract()), SEVERITY_FAIL)


# ---- Should-Fix 19: CLI --model validation
def test_sf19_cli_rejects_unknown_model(tmp_path, capsys):
    c_path = tmp_path / "shot.json"
    c_path.write_text(json.dumps(_kling_contract()), encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(c_path), "--model", "kling-9"])
    assert code == 1 and "unknown --model" in out
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(c_path), "--model", "kling-4.0"])
    assert code == 0


# ---- Nits 20-22
def test_nit20_kling_capability_max_duration_is_45():
    assert get_provider_capabilities("kling").max_duration_sec == 45.0


def test_nit21_capabilities_reject_bare_string_supported_models():
    with pytest.raises(ValueError, match="bare string"):
        _Caps("x", ("a",), 1, True, True, supported_models="kling-4.0")


def test_nit22_medium_lock_includes_no_live_action_texture():
    res = compile_structured_prompt(_kling_contract(), asset_pack=_asset_pack())
    assert "no live-action texture" in res.blocks["constraints"]


# ================================================================== #
# Pass 2 review regressions (final items + nit)
# ================================================================== #


def _kling_36s_no_model() -> dict:
    c = _kling_contract(duration_s=36.0)
    c["blueprint"].pop("model", None)
    return c


def test_p2_model_override_applied_before_gate_36s_kling_45(tmp_path, capsys):
    c = _kling_36s_no_model()
    res = compile_structured_prompt(c, asset_pack=_asset_pack(), model="kling-4.5-preview")
    assert res.model == "kling-4.5-preview" and res.passed
    assert "model" not in c["blueprint"]  # caller's contract is never mutated
    c_path = tmp_path / "shot36.json"
    c_path.write_text(json.dumps(c), encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(c_path), "--model", "kling-4.5-preview"])
    assert code == 0, out
    # Without the override, the omitted model still defaults to kling-4.0 (30s cap).
    with pytest.raises(Exception, match="kling-4.0 requires"):
        compile_structured_prompt(c, asset_pack=_asset_pack())
    # Override to kling-4.0 on a 4.5 contract of 36s still enforces the 30s cap.
    c45 = _kling_contract(duration_s=36.0, blueprint={"model": "kling-4.5-preview"})
    with pytest.raises(Exception, match="kling-4.0 requires"):
        compile_structured_prompt(c45, asset_pack=_asset_pack(), model="kling-4.0")


def test_p2_cli_deeply_nested_json_fails_cleanly(tmp_path, capsys):
    deep = tmp_path / "deepdir" / "deep.json"
    deep.parent.mkdir()
    deep.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(deep)])
    assert code == 1 and "deep.json" in out and str(tmp_path) not in out and "Traceback" not in out
    ok = tmp_path / "shot.json"
    ok.write_text(json.dumps(_kling_contract()), encoding="utf-8")
    pack = tmp_path / "packdir" / "deep_pack.json"
    pack.parent.mkdir()
    pack.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    code, out = _cli(capsys, ["prompt-compile", "--contract", str(ok), "--asset-pack", str(pack)])
    assert code == 1 and "deep_pack.json" in out and str(tmp_path) not in out and "Traceback" not in out


@pytest.mark.parametrize(
    ("model", "duration", "expect_error"),
    [
        ("kling-4.0", 40.0, True),
        ("kling-4.0", 30.0, False),
        ("kling-4.0", 1.0, False),
        ("kling-4.5-preview", 45.0, False),
        ("kling-4.5-preview", 1.0, False),
    ],
)
def test_p2_gap_bridge_exempts_only_lower_floor(model, duration, expect_error):
    c = _kling_contract(duration_s=duration, blueprint={"model": model, "gap_bridge_s": 1.0})
    errs = [e for e in GATE.validate_shot_contract(c).errors if "kling_guard" in e]
    assert bool(errs) is expect_error, errs


def test_p2_gap_bridge_omitted_model_40s_fails():
    c = _kling_contract(duration_s=40.0, blueprint={"gap_bridge_s": 1.0})
    c["blueprint"].pop("model", None)
    assert any("kling_guard" in e for e in GATE.validate_shot_contract(c).errors)


@pytest.mark.parametrize(
    "phrase",
    [
        "Hero A on the right side of frame",
        "Hero A at the right side of the frame",
        "Hero A on frame-right",
        "Hero A stands frame-right",
        "Hero A (right)",
        "Hero A stands on the right",
        "Hero A is on the right",
    ],
)
def test_p2_preroll08_catches_frame_side_phrasings(phrase):
    c = _kling_contract(camera_continuity_mode="hard_cut_multi_shot", screen_direction_lock=_SDL)
    q = _good_prompt().replace("Primary beat:", phrase + ". Primary beat:")
    assert "PREROLL_08_SCREEN_DIRECTION_LOCK" in _codes(run_preroll_lint(q, c), SEVERITY_FAIL)


@pytest.mark.parametrize(
    "phrase",
    ["Hero A on the left side of frame", "Hero A frame-left", "Hero A stands on the left"],
)
def test_p2_preroll08_matching_side_phrasings_pass(phrase):
    c = _kling_contract(camera_continuity_mode="hard_cut_multi_shot", screen_direction_lock=_SDL)
    q = _good_prompt().replace("Primary beat:", phrase + ". Primary beat:")
    assert "PREROLL_08_SCREEN_DIRECTION_LOCK" not in _codes(run_preroll_lint(q, c), SEVERITY_FAIL)
