"""Offline tests for post/loudness_presets.py (Wave 7 Slice 13).

Pure-data tests: no media, no subprocesses, 100% offline and deterministic.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
from pathlib import Path
from types import MappingProxyType

import pytest

from animepipe.post import audio_mix
from animepipe.post import loudness_presets as lp
from animepipe.post.loudness_presets import (
    LOUDNESS_PRESETS,
    PRESET_IDS,
    LoudnessCompliance,
    LoudnessPreset,
    LoudnessPresetError,
    check_loudness_compliance,
    get_loudness_preset,
    list_loudness_presets,
)
from tests.private_term_hashes import contains_private_term

EXPECTED_IDS = (
    "youtube",
    "broadcast_ebu_r128",
    "broadcast_atsc_a85",
    "streaming_cinema",
    "social_short",
    "podcast_dialogue",
    "web_preview",
)

# (target_lufs, tolerance_lu, true_peak_max_dbtp)
EXPECTED_TARGETS = {
    "youtube": (-14.0, 1.0, -1.0),
    "broadcast_ebu_r128": (-23.0, 0.5, -1.0),
    "broadcast_atsc_a85": (-24.0, 2.0, -2.0),
    "streaming_cinema": (-27.0, 2.0, -2.0),
    "social_short": (-14.0, 1.0, -1.0),
    "podcast_dialogue": (-16.0, 1.0, -1.0),
    "web_preview": (-16.0, 1.0, -1.0),
}


def _ok_peak(preset: LoudnessPreset) -> float:
    return preset.true_peak_max_dbtp - 1.0


# --------------------------------------------------------------------------- public surface


def test_required_exports() -> None:
    for name in ("LoudnessPreset", "LOUDNESS_PRESETS", "get_loudness_preset", "check_loudness_compliance"):
        assert name in lp.__all__
        assert hasattr(lp, name)
    assert len(set(lp.__all__)) == len(lp.__all__)
    for name in lp.__all__:
        assert hasattr(lp, name)
    assert issubclass(LoudnessPresetError, ValueError)


def test_preset_fields_match_spec() -> None:
    names = [f.name for f in dataclasses.fields(LoudnessPreset)]
    assert names == [
        "preset_id", "label", "target_lufs", "tolerance_lu", "true_peak_max_dbtp",
        "lra_target_lu", "lra_max_lu", "sample_rate_hz", "notes",
    ]


# --------------------------------------------------------------------------- preset table


def test_all_canonical_presets_present_in_stable_order() -> None:
    assert tuple(LOUDNESS_PRESETS) == EXPECTED_IDS
    assert PRESET_IDS == EXPECTED_IDS
    assert list_loudness_presets() == EXPECTED_IDS


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_preset_values_are_sane(preset_id: str) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    assert isinstance(p, LoudnessPreset)
    assert p.preset_id == preset_id
    assert p.label.strip()
    assert p.notes.strip()
    target, tol, peak = EXPECTED_TARGETS[preset_id]
    assert (p.target_lufs, p.tolerance_lu, p.true_peak_max_dbtp) == (target, tol, peak)
    assert -40.0 <= p.target_lufs <= -8.0
    assert p.tolerance_lu > 0.0
    assert p.true_peak_max_dbtp <= 0.0
    assert 0.0 < p.lra_target_lu <= p.lra_max_lu
    assert p.sample_rate_hz == 48000
    for value in (p.target_lufs, p.tolerance_lu, p.true_peak_max_dbtp, p.lra_target_lu, p.lra_max_lu):
        assert math.isfinite(value)


def test_web_preview_matches_audio_mix_defaults() -> None:
    p = get_loudness_preset("web_preview")
    assert p.target_lufs == audio_mix.DEFAULT_TARGET_LUFS
    assert p.true_peak_max_dbtp == audio_mix.DEFAULT_MAX_TRUE_PEAK_DBFS
    assert p.tolerance_lu == audio_mix.LOUDNESS_TOLERANCE_LU


def test_preset_to_dict_is_json_serialisable() -> None:
    for preset_id in EXPECTED_IDS:
        p = LOUDNESS_PRESETS[preset_id]
        d = p.to_dict()
        assert json.loads(json.dumps(d)) == d
        assert d["preset_id"] == preset_id
        assert set(d) == {f.name for f in dataclasses.fields(LoudnessPreset)}


# --------------------------------------------------------------------------- lookup


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_lookup_every_preset(preset_id: str) -> None:
    assert get_loudness_preset(preset_id) is LOUDNESS_PRESETS[preset_id]


@pytest.mark.parametrize(
    ("variant", "preset_id"),
    [
        ("YOUTUBE", "youtube"),
        ("  YouTube  ", "youtube"),
        ("Broadcast_EBU_R128", "broadcast_ebu_r128"),
        ("broadcast-ebu-r128", "broadcast_ebu_r128"),
        ("Broadcast EBU R128", "broadcast_ebu_r128"),
        ("BROADCAST  ATSC-A85", "broadcast_atsc_a85"),
        ("Streaming-Cinema", "streaming_cinema"),
        ("social short", "social_short"),
        ("Podcast-Dialogue", "podcast_dialogue"),
        ("WEB__PREVIEW", "web_preview"),
    ],
)
def test_lookup_is_case_insensitive_and_normalized(variant: str, preset_id: str) -> None:
    assert get_loudness_preset(variant).preset_id == preset_id


def test_lookup_passes_through_preset_instance() -> None:
    p = LOUDNESS_PRESETS["youtube"]
    assert get_loudness_preset(p) is p


@pytest.mark.parametrize("bad", ["", "   ", "unknown", "youtube2", "netflix", "broadcast"])
def test_lookup_unknown_name_raises(bad: str) -> None:
    with pytest.raises(LoudnessPresetError, match="unknown loudness preset"):
        get_loudness_preset(bad)
    with pytest.raises(ValueError):
        get_loudness_preset(bad)


@pytest.mark.parametrize("bad", [None, 3, 1.5, True, b"youtube", ["youtube"]])
def test_lookup_non_string_raises(bad: object) -> None:
    with pytest.raises(LoudnessPresetError):
        get_loudness_preset(bad)


# --------------------------------------------------------------------------- compliance: pass


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_exact_target_passes_for_every_preset(preset_id: str) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    r = check_loudness_compliance(preset_id, integrated_lufs=p.target_lufs, true_peak_dbtp=_ok_peak(p))
    assert isinstance(r, LoudnessCompliance)
    assert r.passed is True
    assert r.preset_id == preset_id
    assert r.violations == ()
    assert r.gain_adjustment_db == 0.0
    assert math.copysign(1.0, r.gain_adjustment_db) == 1.0
    assert r.lra_lu is None


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_tolerance_boundaries_pass(preset_id: str, sign: float) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    measured = p.target_lufs + sign * p.tolerance_lu
    r = check_loudness_compliance(p, integrated_lufs=measured, true_peak_dbtp=p.true_peak_max_dbtp)
    assert r.passed is True


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_lra_at_maximum_passes(preset_id: str) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    r = check_loudness_compliance(
        preset_id, integrated_lufs=p.target_lufs, true_peak_dbtp=_ok_peak(p), lra_lu=p.lra_max_lu
    )
    assert r.passed is True
    assert r.lra_lu == p.lra_max_lu


def test_lra_zero_is_allowed() -> None:
    r = check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=-2.0, lra_lu=0)
    assert r.passed is True
    assert r.lra_lu == 0.0


# --------------------------------------------------------------------------- compliance: fail


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_lufs_outside_tolerance_fails(preset_id: str, sign: float) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    measured = p.target_lufs + sign * (p.tolerance_lu + 0.1)
    r = check_loudness_compliance(preset_id, integrated_lufs=measured, true_peak_dbtp=_ok_peak(p))
    assert r.passed is False
    assert len(r.violations) == 1
    assert "integrated_lufs" in r.violations[0]
    assert ("above" if sign > 0 else "below") in r.violations[0]


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_true_peak_above_ceiling_fails(preset_id: str) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    r = check_loudness_compliance(
        preset_id, integrated_lufs=p.target_lufs, true_peak_dbtp=p.true_peak_max_dbtp + 0.1
    )
    assert r.passed is False
    assert len(r.violations) == 1
    assert "true_peak_dbtp" in r.violations[0]


@pytest.mark.parametrize("preset_id", EXPECTED_IDS)
def test_lra_above_maximum_fails(preset_id: str) -> None:
    p = LOUDNESS_PRESETS[preset_id]
    r = check_loudness_compliance(
        preset_id, integrated_lufs=p.target_lufs, true_peak_dbtp=_ok_peak(p), lra_lu=p.lra_max_lu + 0.5
    )
    assert r.passed is False
    assert len(r.violations) == 1
    assert "lra_lu" in r.violations[0]


def test_all_three_violations_reported_in_order() -> None:
    r = check_loudness_compliance("youtube", integrated_lufs=-10.0, true_peak_dbtp=0.0, lra_lu=25.0)
    assert r.passed is False
    assert len(r.violations) == 3
    assert r.violations[0].startswith("integrated_lufs")
    assert r.violations[1].startswith("true_peak_dbtp")
    assert r.violations[2].startswith("lra_lu")


def test_same_measurement_judged_differently_per_preset() -> None:
    assert check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=-1.5).passed
    assert not check_loudness_compliance(
        "broadcast_ebu_r128", integrated_lufs=-14.0, true_peak_dbtp=-1.5
    ).passed


# --------------------------------------------------------------------------- gain adjustment


@pytest.mark.parametrize(
    ("preset_id", "measured", "expected_gain"),
    [
        ("youtube", -16.0, 2.0),
        ("youtube", -12.5, -1.5),
        ("broadcast_ebu_r128", -20.0, -3.0),
        ("broadcast_ebu_r128", -26.25, 3.25),
        ("broadcast_atsc_a85", -24.0, 0.0),
        ("streaming_cinema", -22.0, -5.0),
        ("social_short", -18.75, 4.75),
        ("podcast_dialogue", -19.0, 3.0),
        ("web_preview", -14.0, -2.0),
    ],
)
def test_gain_adjustment_is_exact_delta(preset_id: str, measured: float, expected_gain: float) -> None:
    r = check_loudness_compliance(preset_id, integrated_lufs=measured, true_peak_dbtp=-6.0)
    assert r.gain_adjustment_db == pytest.approx(expected_gain, abs=1e-9)
    assert measured + r.gain_adjustment_db == pytest.approx(get_loudness_preset(preset_id).target_lufs)


def test_gain_reported_even_when_compliant_within_tolerance() -> None:
    r = check_loudness_compliance("youtube", integrated_lufs=-14.4, true_peak_dbtp=-3.0)
    assert r.passed is True
    assert r.gain_adjustment_db == pytest.approx(0.4)


def test_integer_measurements_are_accepted() -> None:
    r = check_loudness_compliance("youtube", integrated_lufs=-14, true_peak_dbtp=-2, lra_lu=5)
    assert r.passed is True
    assert r.integrated_lufs == -14.0
    assert isinstance(r.integrated_lufs, float)


# --------------------------------------------------------------------------- invalid input


NON_FINITE = [float("nan"), float("inf"), float("-inf")]


@pytest.mark.parametrize("bad", NON_FINITE)
def test_non_finite_integrated_rejected(bad: float) -> None:
    with pytest.raises(LoudnessPresetError, match="integrated_lufs must be finite"):
        check_loudness_compliance("youtube", integrated_lufs=bad, true_peak_dbtp=-2.0)


@pytest.mark.parametrize("bad", NON_FINITE)
def test_non_finite_true_peak_rejected(bad: float) -> None:
    with pytest.raises(LoudnessPresetError, match="true_peak_dbtp must be finite"):
        check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=bad)


@pytest.mark.parametrize("bad", NON_FINITE)
def test_non_finite_lra_rejected(bad: float) -> None:
    with pytest.raises(LoudnessPresetError, match="lra_lu must be finite"):
        check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=-2.0, lra_lu=bad)


@pytest.mark.parametrize("bad", ["-14", None, True, False, [1], complex(1, 0)])
def test_non_numeric_measurements_rejected(bad: object) -> None:
    with pytest.raises(LoudnessPresetError, match="real number"):
        check_loudness_compliance("youtube", integrated_lufs=bad, true_peak_dbtp=-2.0)
    with pytest.raises(LoudnessPresetError, match="real number"):
        check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=bad)
    if bad is not None:  # None means "loudness range not measured" and skips the LRA check.
        with pytest.raises(LoudnessPresetError, match="real number"):
            check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=-2.0, lra_lu=bad)


def test_negative_lra_rejected() -> None:
    with pytest.raises(LoudnessPresetError, match="lra_lu must be >= 0"):
        check_loudness_compliance("youtube", integrated_lufs=-14.0, true_peak_dbtp=-2.0, lra_lu=-0.1)


def test_compliance_rejects_unknown_preset() -> None:
    with pytest.raises(LoudnessPresetError, match="unknown loudness preset"):
        check_loudness_compliance("nope", integrated_lufs=-14.0, true_peak_dbtp=-2.0)


def test_compliance_requires_keyword_measurements() -> None:
    with pytest.raises(TypeError):
        check_loudness_compliance("youtube", -14.0, -2.0)


# --------------------------------------------------------------------------- immutability / determinism


def test_preset_table_is_immutable() -> None:
    assert isinstance(LOUDNESS_PRESETS, MappingProxyType)
    with pytest.raises(TypeError):
        LOUDNESS_PRESETS["youtube"] = None
    with pytest.raises(TypeError):
        del LOUDNESS_PRESETS["youtube"]


def test_preset_is_frozen() -> None:
    p = LOUDNESS_PRESETS["youtube"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.target_lufs = -10.0


def test_compliance_result_is_frozen_and_violations_are_tuple() -> None:
    r = check_loudness_compliance("youtube", integrated_lufs=-10.0, true_peak_dbtp=-2.0)
    assert isinstance(r.violations, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.passed = True


def test_compliance_to_dict_is_json_serialisable_copy() -> None:
    r = check_loudness_compliance("social_short", integrated_lufs=-12.0, true_peak_dbtp=-0.2, lra_lu=16.0)
    d = r.to_dict()
    assert json.loads(json.dumps(d)) == d
    assert d["passed"] is False
    assert d["preset_id"] == "social_short"
    assert d["gain_adjustment_db"] == pytest.approx(-2.0)
    assert isinstance(d["violations"], list)
    assert len(d["violations"]) == 3
    d["violations"].clear()
    assert len(r.violations) == 3


def test_compliance_is_deterministic() -> None:
    a = check_loudness_compliance("podcast_dialogue", integrated_lufs=-18.3, true_peak_dbtp=-0.7, lra_lu=11.0)
    b = check_loudness_compliance("Podcast Dialogue", integrated_lufs=-18.3, true_peak_dbtp=-0.7, lra_lu=11.0)
    assert a == b
    assert a.to_dict() == b.to_dict()


# --------------------------------------------------------------------------- hygiene


def test_sources_are_clean() -> None:
    module_src = Path(lp.__file__).read_text(encoding="utf-8")
    test_src = Path(__file__).read_text(encoding="utf-8")
    for text in (module_src, test_src):
        assert not contains_private_term(text)
        low = text.lower()
        for retired in ("ani" "mpipe", "shot" "manifest", "sheet" "manifest"):
            assert retired not in low
        assert "ig" "s" not in {w for w in low.replace("_", " ").split()}
        for banned in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert banned not in low
        assert "/" "workspace/" not in text
        assert "/" "home/box" not in text
    assert "__all__" in module_src
    tree = ast.parse(module_src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for bad in ("requests", "httpx", "aiohttp", "urllib", "urllib.request", "http.client", "socket", "subprocess"):
        assert bad not in imported
