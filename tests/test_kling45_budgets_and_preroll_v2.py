"""Kling 4.x model prompt budgets, portable AssetPack labels, and Pre-Roll Lint upgrades.

Covers model-aware prompt budgets (legacy defaults preserved), ``file://`` / ``~/``
AssetPack label hardening, timestamp-aware duration checks, the single-climax
speed-ramp exception, reporting of every offending beat, the thin articulated
prop hazard warning, the multi-beat zero-camera warning, and prompt telemetry.

All fixtures are 100% synthetic and lore-free.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_kling_4x_slice1 import _asset_pack, _brief, _good_prompt, _kling_contract

from animepipe.skinning.preroll_lint import (
    SEVERITY_FAIL,
    SEVERITY_WARN,
    prompt_telemetry,
    run_preroll_lint,
)
from animepipe.skinning.prompt_compiler import (
    KLING_MODEL_PROMPT_BUDGETS,
    PromptCompileError,
    _asset_pack_prompt_label,
    compile_structured_prompt,
    lint_prompt,
    provider_prompt_limit,
)

# ------------------------------------------------------------------ Prompt budgets


def test_model_budget_table_matches_official_limits():
    assert KLING_MODEL_PROMPT_BUDGETS["kling-4.0"] == {"compact": 4000, "structured": 26000, "master": 26000}
    assert KLING_MODEL_PROMPT_BUDGETS["kling-4.5-preview"] == {"compact": 4000, "structured": 52000, "master": 52000}


def test_legacy_kling_default_without_model_or_profile():
    assert provider_prompt_limit("kling") == 2500
    assert provider_prompt_limit("kling", model=None, profile=None) == 2500
    assert provider_prompt_limit("generic") == 2000


@pytest.mark.parametrize(
    ("model", "profile", "expected"),
    [
        ("kling-4.0", None, 4000),
        ("kling-4.0", "compact", 4000),
        ("kling-4.0", "structured", 26000),
        ("kling-4.0", "master", 26000),
        ("kling-4.5-preview", None, 4000),
        ("kling-4.5-preview", "compact", 4000),
        ("kling-4.5-preview", "structured", 52000),
        ("kling-4.5-preview", "master", 52000),
        (" KLING-4.5-Preview ", "master", 52000),
    ],
)
def test_model_budgets_apply_when_model_supplied(model, profile, expected):
    assert provider_prompt_limit("kling", model=model, profile=profile) == expected


def test_structured_profile_without_budgeted_model_keeps_legacy_floor():
    assert provider_prompt_limit("kling", profile="structured") == 4000
    assert provider_prompt_limit("kling", profile="master") == 4000
    assert provider_prompt_limit("kling", model="kling-3.0", profile="master") == 4000
    assert provider_prompt_limit("kling", profile="compact") == 2500


def test_model_budget_ignored_for_non_kling_provider():
    assert provider_prompt_limit("generic", model="kling-4.5-preview", profile="master") == 4000


def test_explicit_max_chars_override_wins_over_model_budget():
    assert provider_prompt_limit("kling", 1234, model="kling-4.5-preview", profile="master") == 1234


def test_unknown_profile_and_provider_rejected():
    with pytest.raises(PromptCompileError):
        provider_prompt_limit("kling", profile="bogus")
    with pytest.raises(PromptCompileError):
        provider_prompt_limit("not_a_provider", model="kling-4.5-preview")
    with pytest.raises(PromptCompileError):
        provider_prompt_limit("kling", 0, model="kling-4.5-preview")


def test_lint_prompt_honors_model_budget():
    long_prompt = " ".join(["stone"] * 1200)  # ~7k chars
    assert 4000 < len(long_prompt) < 26000
    legacy = lint_prompt(long_prompt, provider="kling")
    assert any(i.code == "prompt_too_long" for i in legacy.issues)
    compact = lint_prompt(long_prompt, provider="kling", model="kling-4.5-preview")
    assert any(i.code == "prompt_too_long" for i in compact.issues)
    master = lint_prompt(long_prompt, provider="kling", model="kling-4.5-preview", profile="master")
    assert not any(i.code == "prompt_too_long" for i in master.issues)
    huge = " ".join(["stone"] * 9000)  # ~54k chars
    over = lint_prompt(huge, provider="kling", model="kling-4.5-preview", profile="master")
    assert any(i.code == "prompt_too_long" for i in over.issues)


def _too_long(result) -> bool:
    return any(i.code == "prompt_too_long" for i in result.lint.issues)


def _padded_pack(repeats: int) -> dict:
    pack = _asset_pack()
    pack["kinetic_signature"] = dict(pack["kinetic_signature"], stance_geometry="low grounded guard " * repeats)
    return pack


LM = ["far: peaks", "mid: arch", "ground: cobbles"]


def test_structured_compile_uses_declared_model_budget():
    brief = _brief(persistent_landmarks=LM)
    c45 = compile_structured_prompt(
        _kling_contract(blueprint={"model": "kling-4.5-preview"}), asset_pack=_padded_pack(260), prompt_brief=brief,
        strict=False,
    )
    assert 4000 < len(c45.prompt) < 52000
    assert not _too_long(c45)
    c40 = compile_structured_prompt(_kling_contract(), asset_pack=_padded_pack(260), prompt_brief=brief, strict=False)
    assert not _too_long(c40)
    c40_big = compile_structured_prompt(_kling_contract(), asset_pack=_padded_pack(1600), prompt_brief=brief, strict=False)
    assert 26000 < len(c40_big.prompt) < 52000
    assert _too_long(c40_big)
    c45_big = compile_structured_prompt(
        _kling_contract(blueprint={"model": "kling-4.5-preview"}), asset_pack=_padded_pack(1600), prompt_brief=brief,
        strict=False,
    )
    assert not _too_long(c45_big)


def test_structured_compile_explicit_model_override_selects_budget():
    res = compile_structured_prompt(
        _kling_contract(),
        asset_pack=_padded_pack(1600),
        prompt_brief=_brief(persistent_landmarks=LM),
        model="kling-4.5-preview",
        strict=False,
    )
    assert res.model == "kling-4.5-preview"
    assert 26000 < len(res.prompt) < 52000
    assert not _too_long(res)


# ------------------------------------------------------------------ AssetPack labels


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("file:///home/user/packs/hero_a", "hero_a"),
        ("FILE:///home/user/packs/hero_a/", "hero_a"),
        ("file://~/packs/hero_a", "hero_a"),
        ("~/packs/hero_a", "hero_a"),
        ("~\\packs\\hero_a", "hero_a"),
        ("~", "default"),
        ("file://", "default"),
        ("file:///", "default"),
        ("/abs/path/hero_a", "hero_a"),
        ("C:\\packs\\hero_a", "hero_a"),
        ("packs/hero_a", "packs/hero_a"),
        ("hero_a", "hero_a"),
        ("", "default"),
        (None, "default"),
    ],
)
def test_asset_pack_label_is_portable(value, expected):
    assert _asset_pack_prompt_label(value) == expected


def test_structured_prompt_never_leaks_host_paths_from_file_uri_or_home():
    for pack_ref in ("file:///home/user/packs/hero_a", "~/packs/hero_a"):
        prompt = compile_structured_prompt(
            _kling_contract(asset_pack=pack_ref), asset_pack=_asset_pack(), prompt_brief=_brief()
        ).prompt
        assert "AssetPack hero_a:" in prompt
        assert "/home/" not in prompt and "~" not in prompt and "file://" not in prompt


# ------------------------------------------------------------------ Pre-Roll Lint helpers

_SEQ_RE = re.compile(r"(\[Sequence of Events\]\n).*?(\n\n\[Audio\])", re.S)


def _prompt(lines=None, overall_extra="", constraints_extra="", drop_camera=False, duration_phrase=""):
    p = _good_prompt()
    if overall_extra:
        p = p.replace("real-time pacing.", "real-time pacing. " + overall_extra)
    if duration_phrase:
        p = p.replace("real-time pacing.", "real-time pacing. " + duration_phrase)
    if drop_camera:
        p = p.replace("Camera continuity:", "Continuity:")
    if lines is not None:
        p = _SEQ_RE.sub(lambda m: m.group(1) + "\n".join(lines) + m.group(2), p)
    if constraints_extra:
        p = p + ", " + constraints_extra
    return p


def _codes(report, severity=None):
    return [f.code for f in report.findings if severity is None or f.severity == severity]


C12 = _kling_contract(duration_s=12.0)
L3 = [
    "01 | 00.00\u201304.00 | Hero A strides forward",
    "02 | 04.00\u201308.00 | Hero A raises spear",
    "03 | 08.00\u201312.00 | Hero A plants spear",
]
SLOW = [L3[0], "02 | 04.00\u201308.00 | Hero A raises spear in slow-mo", L3[2]]
RAMP = [L3[0], "02 | 04.00\u201308.00 | brief slow-mo apex then snap strike then slow-mo fallout", L3[2]]


def test_fixture_builder_replaces_sequence_block():
    p = _prompt(lines=L3)
    assert "Primary beat" not in p
    assert p.count("Hero A") >= 3
    assert "[Audio]" in p and "CONSTRAINTS:" in p


# ------------------------------------------------------------------ PREROLL_01 timestamps


@pytest.mark.parametrize(
    "phrase",
    [
        "Beats span 0.0-4.0s.",
        "Beats span 0.0\u20134.0s.",
        "Final beat 40.5-45.0s.",
        "Final beat 40.5\u201345.0s.",
        "Marker at 0:05.",
        "01 | 0.00\u20135.50 marker.",
    ],
)
def test_preroll01_ignores_timestamp_ranges_and_clock_stamps(phrase):
    r = run_preroll_lint(_prompt(duration_phrase=phrase), _kling_contract(duration_s=6.0))
    assert "PREROLL_01_DURATION_AND_PARAMS" not in _codes(r)


@pytest.mark.parametrize("phrase", ["Clip duration 30 seconds.", "A 10-second clip.", "Runs for 2.0 seconds."])
def test_preroll01_still_flags_real_duration_declarations(phrase):
    r = run_preroll_lint(_prompt(duration_phrase=phrase), _kling_contract(duration_s=6.0))
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(r, SEVERITY_FAIL)


def test_preroll01_flags_duration_declaration_next_to_timestamp_range():
    p = _prompt(duration_phrase="Beats span 0.0-4.0s. Clip duration 30 seconds.")
    r = run_preroll_lint(p, _kling_contract(duration_s=6.0))
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(r, SEVERITY_FAIL)


# ------------------------------------------------------------------ PREROLL_04 tempo


def test_preroll04_realtime_plus_slowmo_fails():
    r = run_preroll_lint(_prompt(lines=SLOW), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


def test_preroll04_blanket_ban_plus_slowmo_fails():
    p = _prompt(lines=SLOW, constraints_extra="no slow motion").replace("real-time pacing", "steady pacing")
    r = run_preroll_lint(p, C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


@pytest.mark.parametrize(
    "exception",
    [
        "real-time pacing except the single climax speed-ramp.",
        "natural full-speed combat cadence except the single brief climax speed-ramp.",
        "Normal speed throughout excepting one climax speed ramp.",
    ],
)
def test_preroll04_allows_explicit_single_climax_speed_ramp_exception(exception):
    r = run_preroll_lint(_prompt(lines=RAMP, overall_extra=exception), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" not in _codes(r)


def test_preroll04_speed_ramp_exception_does_not_override_blanket_ban():
    p = _prompt(
        lines=RAMP,
        overall_extra="real-time pacing except the single climax speed-ramp.",
        constraints_extra="no slow motion",
    )
    r = run_preroll_lint(p, C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


def test_preroll04_speed_ramp_mention_without_except_clause_still_fails():
    r = run_preroll_lint(_prompt(lines=SLOW, overall_extra="a speed-ramp appears."), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


def test_preroll04_negated_slow_motion_in_sequence_is_not_a_conflict():
    lines = [L3[0], "02 | 04.00\u201308.00 | Hero A raises spear with no slow motion", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" not in _codes(r)


# ------------------------------------------------------------------ PREROLL_14 all beats


def test_preroll14_reports_every_offending_beat():
    lines = [
        "01 | 00.00\u201301.00 | Hero A steps",
        "02 | 01.00\u201302.00 | Hero A turns",
        "03 | 02.00\u201312.00 | Hero A holds guard",
    ]
    r = run_preroll_lint(_prompt(lines=lines), C12, prompt_brief={"shot_mood": "sakuga"})
    msgs = [f.message for f in r.findings if f.code == "PREROLL_14_BEAT_DURATION_BOUNDS"]
    assert len(msgs) == 3
    assert any("0.00-1.00s shorter" in m for m in msgs)
    assert any("1.00-2.00s shorter" in m for m in msgs)
    assert any("2.00-12.00s exceeds" in m for m in msgs)


def test_preroll14_reports_multiple_long_combat_beats():
    lines = ["01 | 00.00\u201307.00 | Hero A advances", "02 | 07.00\u201314.00 | Hero A retreats"]
    r = run_preroll_lint(_prompt(lines=lines), _kling_contract(duration_s=14.0), prompt_brief={"shot_mood": "combat"})
    msgs = [f.message for f in r.findings if f.code == "PREROLL_14_BEAT_DURATION_BOUNDS"]
    assert len(msgs) == 2


# ------------------------------------------------------------------ PREROLL_19 thin props


@pytest.mark.parametrize(
    "beat",
    [
        "Hero A swings a chain violently",
        "Hero A spins fast, tassels trailing",
        "Hero A swings a flail",
        "Hero A swings the whip violently",
        "the whips lash rapidly",
    ],
)
def test_preroll19_warns_on_thin_prop_under_high_velocity(beat):
    lines = [L3[0], f"02 | 04.00\u201308.00 | {beat}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" in _codes(r, SEVERITY_WARN)
    assert r.passed  # warning only


@pytest.mark.parametrize(
    "beat",
    [
        "Hero A swings violently, no chains",
        "Hero A strikes fast without a whip",
        "Hero A spins fast with no trailing tassels",
        "fast whip pan to Hero A",
        "Hero A performs a fast chiburi whip",
        "crimson streaks whip across the foreground lens plane rapidly",
        "ink streaks whip past the lens plane fast",
        "camera whips with operator burst lag",
        "mountain wind whips the cloth violently",
        "Hero A whips the spear violently",
        "Hero A swings a chain violently, rigid single-piece prop",
        "Hero A swings a chain violently, anchored to the gauntlet",
        "a chain hangs from the wall",
    ],
)
def test_preroll19_ignores_negations_camera_moves_anchors_and_slow_props(beat):
    lines = [L3[0], f"02 | 04.00\u201308.00 | {beat}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" not in _codes(r)


# ------------------------------------------------------------------ PREROLL_20 camera coverage


def test_preroll20_warns_on_multibeat_prompt_with_zero_camera_cues():
    r = run_preroll_lint(_prompt(lines=L3, drop_camera=True), C12)
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" in _codes(r, SEVERITY_WARN)
    assert r.telemetry["timed_beat_count"] == 3
    assert r.telemetry["camera_cue_count"] == 0


def test_preroll20_silent_with_two_beats_or_with_camera_cue():
    two = ["01 | 00.00\u201306.00 | Hero A strides", "02 | 06.00\u201312.00 | Hero A stops"]
    r2 = run_preroll_lint(_prompt(lines=two, drop_camera=True), C12)
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" not in _codes(r2)
    with_cam = [L3[0], "02 | 04.00\u201308.00 | low-angle framing on Hero A", L3[2]]
    r3 = run_preroll_lint(_prompt(lines=with_cam, drop_camera=True), C12)
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" not in _codes(r3)


# ------------------------------------------------------------------ Telemetry


def test_telemetry_reports_shares_beats_camera_and_speed_ramps():
    p = _prompt(lines=RAMP, overall_extra="real-time pacing except the single climax speed-ramp.")
    t = prompt_telemetry(p)
    assert t["char_count"] == len(p)
    assert 0.0 < t["sequence_share"] < 1.0
    assert t["timed_beat_count"] == 3
    # The compiler's "Camera continuity:" boilerplate is not a camera cue.
    assert "Camera continuity:" in p
    assert t["camera_cue_count"] == 0
    assert t["speed_ramp_mentions"] == 1
    assert t["slow_motion_banned"] is False
    r = run_preroll_lint(p, C12)
    assert r.to_dict()["telemetry"] == t
    banned = prompt_telemetry(_prompt(constraints_extra="no slow motion"))
    assert banned["slow_motion_banned"] is True


def test_telemetry_empty_prompt_is_safe():
    t = prompt_telemetry("")
    assert t["char_count"] == 0 and t["sequence_share"] == 0.0 and t["timed_beat_count"] == 0

# ------------------------------------------------------------------ review Pass 1: AssetPack host-path leaks


HOST_PATH_CASES = [
    ("file://localhost/home/alice/secretpack", "secretpack"),
    ("file://Alice-PC/share/secretpack", "secretpack"),
    ("file:/tmp/alice/secretpack", "secretpack"),
    ("file:///workspace/x/hero", "hero"),
    ("~alice/secretpack", "secretpack"),
    (" /tmp/alice/secretpack", "secretpack"),
    ("\t/home/alice/secretpack", "secretpack"),
    ("C:secretpack", "secretpack"),
    ("C:\\Users\\x\\hero_a", "hero_a"),
    ("/tmp/alice/secretpack\n", "secretpack"),
    ("C:\\Users\\x\\hero_a\r\n", "hero_a"),
    ("file://localhost/home/alice/secretpack\n", "secretpack"),
    ("packs/a\nb", "packs/a/b"),
    ("/tmp/a\nb/hero", "hero"),
]
HOST_PATH_LEAK_TOKENS = ("alice", "Alice-PC", "localhost", "/home", "/tmp", "/workspace", "~", "file:", "C:", "Users", "\\")


@pytest.mark.parametrize(("value", "expected"), HOST_PATH_CASES)
def test_asset_pack_label_strips_adversarial_host_paths(value, expected):
    label = _asset_pack_prompt_label(value)
    assert label == expected
    assert "\n" not in label and "\r" not in label


@pytest.mark.parametrize(("value", "expected"), HOST_PATH_CASES)
def test_compiled_prompt_never_leaks_adversarial_host_paths(value, expected):
    prompt = compile_structured_prompt(
        _kling_contract(asset_pack=value), asset_pack=_asset_pack(), prompt_brief=_brief(), validate=True
    ).prompt
    roles = prompt.split("[Overall Settings]")[0]
    assert f"AssetPack {expected}:" in roles
    assert len([line for line in roles.splitlines() if line.startswith("- AssetPack ")]) == 1
    for token in HOST_PATH_LEAK_TOKENS:
        assert token not in prompt, (value, token)


def test_asset_roles_line_never_splits_on_embedded_newline():
    for value in ("/tmp/alice/secretpack\n", "packs/a\nb", "C:\\Users\\x\\hero_a\r\n"):
        prompt = compile_structured_prompt(
            _kling_contract(asset_pack=value), asset_pack=_asset_pack(), prompt_brief=_brief(), validate=True
        ).prompt
        roles_lines = prompt.split("[Overall Settings]")[0].strip().splitlines()
        assert roles_lines[0] == "[Asset Roles]"
        assert len(roles_lines) == 2 and roles_lines[1].endswith(": primary subject anchor.")


# ------------------------------------------------------------------ review Pass 1: PREROLL_20 on compiler output


def _three_beat_sheet() -> dict:
    labels = ("Approach", "Clash", "Settle")
    return {
        "beat_sheet_id": "bs_syn",
        "beats": [{"beat_id": f"b{i}", "shot_id": "syn_kling_01", "label": label} for i, label in enumerate(labels)],
    }


def test_preroll20_fires_on_compiled_three_beat_prompt_without_camera_direction():
    contract = _kling_contract(duration_s=12.0)
    prompt = compile_structured_prompt(
        contract, asset_pack=_asset_pack(), prompt_brief=_brief(), beat_sheet=_three_beat_sheet()
    ).prompt
    assert "Camera continuity:" in prompt  # boilerplate left untouched
    r = run_preroll_lint(prompt, contract)
    assert r.telemetry["timed_beat_count"] == 3
    assert r.telemetry["camera_cue_count"] == 0
    assert r.telemetry["beats_with_camera_cue"] == 0
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" in _codes(r, SEVERITY_WARN)


def test_preroll20_compiled_prompt_with_real_camera_cue_is_silent():
    contract = _kling_contract(duration_s=12.0)
    prompt = compile_structured_prompt(
        contract, asset_pack=_asset_pack(), prompt_brief=_brief(), beat_sheet=_three_beat_sheet()
    ).prompt
    prompt = prompt.replace("| Clash:", "| Clash: low-angle framing,")
    r = run_preroll_lint(prompt, contract)
    assert r.telemetry["camera_cue_count"] >= 1
    assert r.telemetry["beats_with_camera_cue"] == 1
    assert "PREROLL_20_CAMERA_CUE_COVERAGE" not in _codes(r)


def test_telemetry_counts_real_camera_cue_beside_boilerplate():
    p = _prompt(lines=[L3[0], "02 | 04.00\u201308.00 | crash-zoom on Hero A", L3[2]])
    assert prompt_telemetry(p)["camera_cue_count"] == 1


# ------------------------------------------------------------------ review Pass 1: PREROLL_01 "to" ranges and unicode dashes


@pytest.mark.parametrize(
    ("phrase", "duration"),
    [("runs 0 to 30 seconds", 10.0), ("Range 5 to 10 seconds.", 6.0), ("The shot runs 0 to 30 seconds.", 10.0)],
)
def test_preroll01_prose_to_ranges_are_duration_conflicts(phrase, duration):
    r = run_preroll_lint(_prompt(duration_phrase=phrase), _kling_contract(duration_s=duration))
    assert "PREROLL_01_DURATION_AND_PARAMS" in _codes(r, SEVERITY_FAIL)


def test_preroll01_beat_prefix_to_range_inside_sequence_is_masked():
    lines = ["01 | 00.00 to 04.00 | Hero A strides forward", "02 | 04.00 to 12.00 | Hero A stops"]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_01_DURATION_AND_PARAMS" not in _codes(r)


@pytest.mark.parametrize(
    "phrase",
    [
        "Span 0.0\u22124.0s.",
        "Span 0.0\u20154.0s.",
        "Beats span 0.0\u20144.0s.",
        "Beats span 0.0-4.0s.",
        "Beats span 0.0\u20134.0s.",
        "Marker at 0:05.",
        "01 | 0.00\u20135.50 marker.",
    ],
)
def test_preroll01_masks_every_dash_variant_in_timestamp_ranges(phrase):
    r = run_preroll_lint(_prompt(duration_phrase=phrase), _kling_contract(duration_s=6.0))
    assert "PREROLL_01_DURATION_AND_PARAMS" not in _codes(r)


# ------------------------------------------------------------------ review Pass 1: PREROLL_04 speed-ramp exception


@pytest.mark.parametrize(
    "exception",
    [
        "real-time except speed-ramp",
        "except every climax speed-ramp",
        "except two climax speed-ramps",
        "not excepting any speed-ramp",
        "except no speed-ramp",
        "not except the single climax speed-ramp",
        "except all climax speed-ramps",
        "except multiple climax speed-ramps",
        "except the single climax speed-ramps",
    ],
)
def test_preroll04_rejects_loose_or_negated_speed_ramp_exceptions(exception):
    r = run_preroll_lint(_prompt(lines=RAMP, overall_extra=exception), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


@pytest.mark.parametrize(
    "exception",
    [
        "real-time combat cadence except the single brief climax speed-ramp",
        "natural full-speed combat cadence except the single brief climax speed-ramp",
    ],
)
def test_preroll04_accepts_affirmative_single_climax_speed_ramp_exception(exception):
    r = run_preroll_lint(_prompt(lines=RAMP, overall_extra=exception), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" not in _codes(r)


def test_preroll04_no_hero_slow_motion_is_not_a_negation():
    lines = [L3[0], "02 | 04.00\u201308.00 | Hero A raises spear with no hero slow motion", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" in _codes(r, SEVERITY_FAIL)


@pytest.mark.parametrize("negated", ["no slow motion", "without slow-mo", "zero slow motion", "never slow motion"])
def test_preroll04_directly_negated_slow_motion_is_not_a_conflict(negated):
    lines = [L3[0], f"02 | 04.00\u201308.00 | Hero A raises spear with {negated}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_04_MOOD_TEMPO_CONFLICT" not in _codes(r)


# ------------------------------------------------------------------ review Pass 1: PREROLL_19 negation and anchors


@pytest.mark.parametrize(
    "beat",
    [
        "Hero A swings violently, avoid chains",
        "Hero A swings violently, chains are absent",
        "Hero A swings violently, no: chains",
        "Hero A swings fast without chains",
        "Hero A swings fast, zero chains",
        "Hero A swings fast, free of chains",
    ],
)
def test_preroll19_recognizes_additional_prop_negations(beat):
    lines = [L3[0], f"02 | 04.00\u201308.00 | {beat}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" not in _codes(r)


@pytest.mark.parametrize(
    "beat",
    [
        "Hero A swings a chain violently, not rigid",
        "Hero A swings a chain violently, never rigid",
        "Hero A swings a chain violently, no anchor",
        "Hero A swings a chain violently on solid ground",
        "Hero A swings a chain violently against solid stone",
        "Hero A swings a chain violently on a solid floor",
    ],
)
def test_preroll19_negated_or_terrain_anchor_words_do_not_clear_warning(beat):
    lines = [L3[0], f"02 | 04.00\u201308.00 | {beat}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" in _codes(r, SEVERITY_WARN)


@pytest.mark.parametrize(
    "anchor",
    [
        "rigid single piece",
        "rigid piece",
        "single rigid shaft",
        "anchored to the gauntlet",
        "fixed anchor",
        "rigidly mounted",
        "solid steel blade",
        "solid iron",
        "rigid",
    ],
)
def test_preroll19_genuine_unnegated_anchor_language_clears_warning(anchor):
    lines = [L3[0], f"02 | 04.00\u201308.00 | Hero A swings a chain violently, {anchor}", L3[2]]
    r = run_preroll_lint(_prompt(lines=lines), C12)
    assert "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD" not in _codes(r)


# ------------------------------------------------------------------ review Pass 1: telemetry input guard


@pytest.mark.parametrize("bad", [None, 3, b"prompt", ["prompt"]])
def test_prompt_telemetry_rejects_non_str_like_run_preroll_lint(bad):
    with pytest.raises(ValueError, match="prompt must be a string"):
        prompt_telemetry(bad)
    with pytest.raises(ValueError, match="prompt must be a string"):
        run_preroll_lint(bad, C12)


# ------------------------------------------------------------------ review Pass 1: 20-check naming


def test_preroll_pack_docs_say_20_check():
    root = Path(__file__).resolve().parents[1]
    stale = []
    for rel in (
        "animepipe/skinning/prompt_compiler.py",
        "animepipe/skinning/preroll_lint.py",
        "animepipe/contract/validation_gate.py",
        "animepipe/skinning/kling_provider.py",
        "docs/reference/glossary-12-terms.md",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        if "18-check" in text or "12 Fail + 6 Warn" in text:
            stale.append(rel)
    assert stale == []
