"""Offline tests for animepipe.qa.hook_pacing (Wave 5 Slice 11)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

import animepipe.qa.hook_pacing as hp
from animepipe.qa.hook_pacing import (
    PacingMetrics,
    PacingReport,
    analyze_shot_pacing,
    evaluate_hook_strength,
)
from private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "qa" / "hook_pacing.py"


# ---------------------------------------------------------------- exports


def test_public_exports_are_exact() -> None:
    assert hp.__all__ == [
        "PacingMetrics",
        "PacingReport",
        "analyze_shot_pacing",
        "evaluate_hook_strength",
    ]


def test_format_presets_cover_three_kinds() -> None:
    assert hp.FORMAT_KINDS == ("short", "teaser", "episode")


# ---------------------------------------------------------------- metrics math


def test_basic_metrics_even_shots() -> None:
    m = analyze_shot_pacing([2.0, 2.0, 2.0, 2.0, 2.0])
    assert isinstance(m, PacingMetrics)
    assert m.shot_count == 5
    assert m.cut_count == 4
    assert m.picture_duration_s == pytest.approx(10.0)
    assert m.total_duration_s == pytest.approx(10.0)
    assert m.cuts_per_minute == pytest.approx(24.0)
    assert m.avg_shot_duration_s == pytest.approx(2.0)
    assert m.min_shot_duration_s == pytest.approx(2.0)
    assert m.max_shot_duration_s == pytest.approx(2.0)
    assert m.dead_air_s == 0.0
    assert m.dead_air_ratio == 0.0
    assert m.retention_rhythm_variance == pytest.approx(0.0)


def test_first_3s_cut_count_counts_boundaries_at_or_before_three_seconds() -> None:
    # Boundaries at 1.0, 2.5, 3.0, 5.0 -> three cuts at or before 3.0 s.
    m = analyze_shot_pacing([1.0, 1.5, 0.5, 2.0, 3.0])
    assert m.first_3s_cut_count == 3


def test_cut_exactly_at_three_seconds_counts() -> None:
    m = analyze_shot_pacing([3.0, 3.0])
    assert m.first_3s_cut_count == 1


def test_single_shot_has_no_cuts() -> None:
    m = analyze_shot_pacing([10.0])
    assert m.cut_count == 0
    assert m.cuts_per_minute == 0.0
    assert m.first_3s_cut_count == 0
    assert m.retention_rhythm_variance == 0.0


def test_silence_extends_runtime_and_dead_air() -> None:
    m = analyze_shot_pacing([5.0, 5.0], intro_silence_s=1.0, outro_silence_s=4.0)
    assert m.picture_duration_s == pytest.approx(10.0)
    assert m.total_duration_s == pytest.approx(15.0)
    assert m.dead_air_s == pytest.approx(5.0)
    assert m.dead_air_ratio == pytest.approx(1.0 / 3.0)
    assert m.cuts_per_minute == pytest.approx(4.0)


def test_intro_silence_shifts_cuts_out_of_hook_window() -> None:
    no_intro = analyze_shot_pacing([1.0, 1.0, 5.0])
    with_intro = analyze_shot_pacing([1.0, 1.0, 5.0], intro_silence_s=1.5)
    assert no_intro.first_3s_cut_count == 2
    # Boundaries move to 2.5 and 3.5 s.
    assert with_intro.first_3s_cut_count == 1


def test_rhythm_variance_is_population_variance() -> None:
    durations = [1.0, 3.0, 5.0]
    m = analyze_shot_pacing(durations)
    mean = 3.0
    expected = sum((d - mean) ** 2 for d in durations) / 3
    assert m.retention_rhythm_variance == pytest.approx(expected)


def test_min_max_and_longest_shot_start() -> None:
    m = analyze_shot_pacing([1.0, 2.0, 7.0, 1.5], intro_silence_s=0.5)
    assert m.min_shot_duration_s == pytest.approx(1.0)
    assert m.max_shot_duration_s == pytest.approx(7.0)
    assert m.longest_shot_start_s == pytest.approx(3.5)


def test_longest_shot_tie_keeps_first_occurrence() -> None:
    m = analyze_shot_pacing([4.0, 1.0, 4.0])
    assert m.longest_shot_start_s == pytest.approx(0.0)


def test_integer_durations_accepted() -> None:
    m = analyze_shot_pacing([1, 2, 3])
    assert m.picture_duration_s == pytest.approx(6.0)


def test_tuple_input_accepted_and_stored_as_tuple() -> None:
    m = analyze_shot_pacing((1.5, 2.5))
    assert m.shot_durations_s == (1.5, 2.5)


def test_metrics_are_deterministic() -> None:
    a = analyze_shot_pacing([0.7, 1.3, 2.9, 0.4], intro_silence_s=0.2, outro_silence_s=0.1)
    b = analyze_shot_pacing([0.7, 1.3, 2.9, 0.4], intro_silence_s=0.2, outro_silence_s=0.1)
    assert a == b
    assert a.to_json() == b.to_json()


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "bad",
    [[], (), [0.0], [-1.0], [1.0, -0.5], [math.nan], [math.inf], [True], ["1.0"], None, "1,2", 3.0],
)
def test_invalid_shot_durations_raise(bad: object) -> None:
    with pytest.raises(ValueError):
        analyze_shot_pacing(bad)


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, "0", None, True])
def test_invalid_intro_silence_raises(bad: object) -> None:
    with pytest.raises(hp.HookPacingError):
        analyze_shot_pacing([1.0, 1.0], intro_silence_s=bad)


@pytest.mark.parametrize("bad", [-1, math.nan, [1.0]])
def test_invalid_outro_silence_raises(bad: object) -> None:
    with pytest.raises(hp.HookPacingError):
        analyze_shot_pacing([1.0, 1.0], outro_silence_s=bad)


def test_error_type_is_value_error() -> None:
    assert issubclass(hp.HookPacingError, ValueError)


# ---------------------------------------------------------------- evaluation


def _good_short() -> PacingMetrics:
    # 12 shots of 1.5 s = 18 s, 11 cuts -> 36.7 cuts/min, cuts at 1.5 and 3.0 s.
    return analyze_shot_pacing([1.5] * 12)


def test_strong_short_passes_without_warnings() -> None:
    report = evaluate_hook_strength(_good_short())
    assert isinstance(report, PacingReport)
    assert report.format_kind == "short"
    assert report.warnings == ()
    assert report.warning_codes == ()
    assert report.passed is True
    assert report.hook_score == pytest.approx(100.0)
    assert report.hook_strength == "strong"


def test_default_format_is_short() -> None:
    assert evaluate_hook_strength(_good_short()).format_kind == "short"


def test_format_kind_is_case_insensitive() -> None:
    report = evaluate_hook_strength(_good_short(), format_kind=" Short ")
    assert report.format_kind == "short"


def test_weak_opening_warns_for_short() -> None:
    report = evaluate_hook_strength(analyze_shot_pacing([5.0, 5.0, 5.0]))
    assert hp.WARN_WEAK_OPENING in report.warning_codes
    assert report.passed is False
    assert any("Opening hook" in w for w in report.warnings)


def test_teaser_requires_two_opening_cuts() -> None:
    m = analyze_shot_pacing([2.0] * 10)  # one cut inside first 3 s (at 2.0)
    assert m.first_3s_cut_count == 1
    short = evaluate_hook_strength(m, "short")
    teaser = evaluate_hook_strength(m, "teaser")
    assert hp.WARN_WEAK_OPENING not in short.warning_codes
    assert hp.WARN_WEAK_OPENING in teaser.warning_codes


def test_episode_tolerates_slow_opening() -> None:
    m = analyze_shot_pacing([6.0, 6.0, 6.0, 6.0, 6.0])
    report = evaluate_hook_strength(m, "episode")
    assert hp.WARN_WEAK_OPENING not in report.warning_codes
    assert report.passed is True


def test_intro_silence_warning() -> None:
    m = analyze_shot_pacing([1.5] * 12, intro_silence_s=1.0)
    report = evaluate_hook_strength(m, "short")
    assert hp.WARN_INTRO_SILENCE in report.warning_codes
    assert report.passed is False


def test_dead_air_warning_from_outro_silence() -> None:
    m = analyze_shot_pacing([1.5] * 12, outro_silence_s=3.0)
    report = evaluate_hook_strength(m, "short")
    assert hp.WARN_DEAD_AIR in report.warning_codes


def test_slow_cut_rate_warning() -> None:
    m = analyze_shot_pacing([1.0, 1.0] + [4.0] * 10)
    report = evaluate_hook_strength(m, "short")
    assert m.cuts_per_minute < 18.0
    assert hp.WARN_SLOW_CUTS in report.warning_codes


def test_frantic_cut_rate_warning() -> None:
    m = analyze_shot_pacing([0.3] * 40)  # 39 cuts in 12 s -> 195 cuts/min
    report = evaluate_hook_strength(m, "short")
    assert hp.WARN_FRANTIC_CUTS in report.warning_codes


def test_long_average_shot_warning() -> None:
    report = evaluate_hook_strength(analyze_shot_pacing([5.0] * 6), "short")
    assert hp.WARN_LONG_SHOTS in report.warning_codes


def test_long_stretch_warning_names_start_time() -> None:
    m = analyze_shot_pacing([1.0, 1.0, 1.0, 9.0, 1.0, 1.0])
    report = evaluate_hook_strength(m, "short")
    assert hp.WARN_LONG_STRETCH in report.warning_codes
    text = report.warnings[report.warning_codes.index(hp.WARN_LONG_STRETCH)]
    assert "starting at 3.00 s" in text


def test_uneven_rhythm_warning() -> None:
    m = analyze_shot_pacing([0.2, 0.2, 0.2, 0.2, 12.0])
    report = evaluate_hook_strength(m, "episode")
    assert hp.WARN_UNEVEN_RHYTHM in report.warning_codes


def test_weak_pacing_scores_weak() -> None:
    report = evaluate_hook_strength(
        analyze_shot_pacing([15.0, 15.0], intro_silence_s=3.0, outro_silence_s=5.0), "teaser"
    )
    assert report.hook_strength == "weak"
    assert report.hook_score < 55.0
    assert report.passed is False


def test_score_is_bounded_and_components_present() -> None:
    report = evaluate_hook_strength(analyze_shot_pacing([15.0]), "teaser")
    assert 0.0 <= report.hook_score <= 100.0
    names = [name for name, _ in report.component_scores]
    assert names == ["opening", "cut_rate", "dead_air", "shot_length", "intro_silence", "rhythm"]
    assert all(0.0 <= score <= 1.0 for _, score in report.component_scores)


def test_warnings_and_codes_align() -> None:
    report = evaluate_hook_strength(analyze_shot_pacing([20.0], intro_silence_s=2.0), "short")
    assert len(report.warnings) == len(report.warning_codes)
    assert len(report.warnings) >= 3


@pytest.mark.parametrize("bad", ["feature", "", "reel", None, 3])
def test_unknown_format_raises(bad: object) -> None:
    with pytest.raises(hp.HookPacingError):
        evaluate_hook_strength(_good_short(), format_kind=bad)


def test_mapping_metrics_are_reanalyzed() -> None:
    direct = evaluate_hook_strength(_good_short())
    via_map = evaluate_hook_strength({"shot_durations_s": [1.5] * 12, "cuts_per_minute": 0.0})
    assert via_map == direct


def test_mapping_metrics_with_silence() -> None:
    direct = evaluate_hook_strength(analyze_shot_pacing([1.5] * 12, intro_silence_s=0.2))
    via_map = evaluate_hook_strength({"shot_durations_s": [1.5] * 12, "intro_silence_s": 0.2})
    assert via_map == direct


@pytest.mark.parametrize("bad", [{}, {"metrics": {}}, None, [1.5, 1.5], 5])
def test_invalid_metrics_input_raises(bad: object) -> None:
    with pytest.raises(hp.HookPacingError):
        evaluate_hook_strength(bad)


# ---------------------------------------------------------------- serialization


def test_metrics_dict_is_json_and_deterministic() -> None:
    m = analyze_shot_pacing([1.0, 2.0, 3.0], intro_silence_s=0.25)
    data = m.to_dict()
    text = json.dumps(data)
    assert json.loads(text) == data
    assert list(data) == [
        "shot_durations_s",
        "shot_count",
        "cut_count",
        "intro_silence_s",
        "outro_silence_s",
        "picture_duration_s",
        "total_duration_s",
        "cuts_per_minute",
        "avg_shot_duration_s",
        "min_shot_duration_s",
        "max_shot_duration_s",
        "dead_air_s",
        "dead_air_ratio",
        "hook_window_s",
        "first_3s_cut_count",
        "retention_rhythm_variance",
        "longest_shot_start_s",
    ]
    assert m.to_json().endswith("\n")


def test_report_dict_round_trips_json() -> None:
    report = evaluate_hook_strength(analyze_shot_pacing([1.0 / 3.0] * 9, outro_silence_s=0.1))
    data = report.to_dict()
    assert json.loads(json.dumps(data)) == data
    assert data["format_kind"] == "short"
    assert set(data) == {
        "format_kind",
        "preset",
        "metrics",
        "hook_score",
        "hook_strength",
        "passed",
        "component_scores",
        "warnings",
        "warning_codes",
    }
    again = evaluate_hook_strength(analyze_shot_pacing([1.0 / 3.0] * 9, outro_silence_s=0.1))
    assert report.to_json() == again.to_json()


def test_floats_are_rounded() -> None:
    m = analyze_shot_pacing([1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0])
    assert m.to_dict()["avg_shot_duration_s"] == round(1.0 / 3.0, 6)


# ---------------------------------------------------------------- hygiene


def test_module_has_no_network_imports() -> None:
    import ast

    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"socket", "urllib", "http", "requests", "httpx", "aiohttp"}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    assert not (found & banned)


def test_module_and_test_have_no_private_or_host_literals() -> None:
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        assert "/" + "workspace" + "/" not in text
        assert "/" + "home" + "/" + "box" + "/" not in text
        lowered = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in lowered
