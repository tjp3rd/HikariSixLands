"""Tests for animepipe.performance.dialogue_timing (Wave 6 Slice 7).

Offline and deterministic. No subprocesses, no network, $0.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
from pathlib import Path

import pytest

from animepipe.performance import dialogue_timing
from animepipe.performance.dialogue_timing import (
    DEFAULT_WORDS_PER_MINUTE,
    MIN_SPEECH_DURATION_S,
    DialogueLine,
    DialogueTimingError,
    TimedBeat,
    build_dialogue_timeline,
    estimate_line_duration_s,
)

MODULE_PATH = Path(dialogue_timing.__file__)


# --------------------------------------------------------------------------- api / models


def test_public_api() -> None:
    assert dialogue_timing.__all__ == [
        "DialogueLine",
        "TimedBeat",
        "estimate_line_duration_s",
        "build_dialogue_timeline",
    ]
    assert issubclass(DialogueTimingError, ValueError)
    assert DEFAULT_WORDS_PER_MINUTE == 150.0


def test_dialogue_line_defaults_and_frozen() -> None:
    line = DialogueLine(text="Hello.")
    assert (line.speaker, line.line_id, line.pace) == ("", "", "normal")
    assert line.pause_before_s == 0.0 and line.pause_after_s is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        line.text = "x"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"text": ""},
        {"text": "   "},
        {"text": 5},
        {"text": "ok", "speaker": None},
        {"text": "ok", "line_id": 3},
        {"text": "ok", "pace": "warp"},
        {"text": "ok", "pause_before_s": -0.1},
        {"text": "ok", "pause_before_s": True},
        {"text": "ok", "pause_after_s": float("nan")},
        {"text": "ok", "pause_after_s": "1"},
    ],
)
def test_dialogue_line_rejects_bad_fields(kwargs: dict) -> None:
    with pytest.raises(DialogueTimingError):
        DialogueLine(**kwargs)


def test_timed_beat_helpers() -> None:
    beat = build_dialogue_timeline([{"text": "Hello there, friend.", "speaker": "A"}])[0]
    assert isinstance(beat, TimedBeat)
    assert beat.duration_s == pytest.approx(beat.end_s - beat.start_s)
    assert beat.to_beat_dict() == {
        "dialogue": "Hello there, friend.",
        "speaker": "A",
        "start_s": beat.start_s,
        "end_s": beat.end_s,
    }
    data = beat.to_dict()
    assert data["duration_s"] == beat.duration_s and data["word_count"] == 3
    json.dumps(data)


def test_beat_dict_feeds_subtitle_extractor() -> None:
    from animepipe.post.subtitles import extract_dialogue_cues

    beats = build_dialogue_timeline(["One two.", "Three four five."])
    shot = {
        "shot_id": "s1",
        "duration_s": math.ceil(beats[-1].end_s + 1),
        "beats": [b.to_beat_dict() for b in beats],
    }
    cues = extract_dialogue_cues([shot])
    assert [c.text for c in cues] == ["One two.", "Three four five."]
    assert cues[0].start_sec == pytest.approx(beats[0].start_s)


# --------------------------------------------------------------------------- estimation


def test_estimate_word_rate() -> None:
    # five words at 150 wpm = 2.0 s, no punctuation pauses
    assert estimate_line_duration_s("one two three four five") == 2.0


def test_estimate_minimum_for_short_lines() -> None:
    assert estimate_line_duration_s("Hi") == MIN_SPEECH_DURATION_S


def test_estimate_internal_comma_pause() -> None:
    assert estimate_line_duration_s("Hello there, friend.") == pytest.approx(1.35)


def test_estimate_terminal_punctuation_not_internal() -> None:
    assert estimate_line_duration_s("one, two, three.") == pytest.approx(1.2 + 0.3)


def test_estimate_ellipsis_and_dash() -> None:
    assert estimate_line_duration_s("Wait… what?") == pytest.approx(1.25)
    assert estimate_line_duration_s("go — now") == pytest.approx(1.0)


def test_estimate_punctuation_only_line_gets_minimum() -> None:
    assert estimate_line_duration_s("...") == MIN_SPEECH_DURATION_S


def test_estimate_pace_scaling() -> None:
    text = "one two three four five six seven eight nine ten"
    normal = estimate_line_duration_s(text)
    assert estimate_line_duration_s(text, pace="slow") == pytest.approx(normal * 1.25)
    assert estimate_line_duration_s(text, pace="fast") == pytest.approx(normal * 0.8)
    assert estimate_line_duration_s(DialogueLine(text=text, pace="slow")) == pytest.approx(normal * 1.25)
    assert estimate_line_duration_s(DialogueLine(text=text, pace="slow"), pace="normal") == normal


def test_estimate_custom_rate() -> None:
    assert estimate_line_duration_s("one two three four five", words_per_minute=300) == 1.0


def test_estimate_accepts_mapping_and_normalizes_whitespace() -> None:
    assert estimate_line_duration_s({"text": "  one   two\nthree four five "}) == 2.0


@pytest.mark.parametrize("wpm", [0, -10, True, float("inf"), "150"])
def test_estimate_rejects_bad_rate(wpm: object) -> None:
    with pytest.raises(DialogueTimingError, match="words_per_minute"):
        estimate_line_duration_s("hello", words_per_minute=wpm)


def test_estimate_rejects_bad_pace_and_input() -> None:
    with pytest.raises(DialogueTimingError, match="pace"):
        estimate_line_duration_s("hello", pace="zoom")
    with pytest.raises(DialogueTimingError):
        estimate_line_duration_s(42)
    with pytest.raises(DialogueTimingError, match="unknown key"):
        estimate_line_duration_s({"text": "hi", "mood": "x"})
    with pytest.raises(DialogueTimingError, match="missing required key"):
        estimate_line_duration_s({"speaker": "A"})


# --------------------------------------------------------------------------- timeline


def test_timeline_sequential_placement() -> None:
    beats = build_dialogue_timeline(["Hi.", "Hello there, friend."])
    assert [b.index for b in beats] == [1, 2]
    assert [b.line_id for b in beats] == ["line_001", "line_002"]
    assert beats[0].start_s == 0.0 and beats[0].end_s == pytest.approx(0.4)
    assert beats[0].pause_after_s == pytest.approx(0.3)
    assert beats[1].start_s == pytest.approx(0.7)
    assert beats[1].end_s == pytest.approx(2.05)


def test_timeline_start_offset_and_gap() -> None:
    beats = build_dialogue_timeline(["Hi.", "Ok."], start_s=1.0, gap_s=0.5)
    assert beats[0].start_s == 1.0
    assert beats[1].start_s == pytest.approx(1.0 + 0.4 + 0.3 + 0.5)


def test_timeline_explicit_pauses() -> None:
    lines = [
        DialogueLine(text="Hi.", pause_before_s=0.5, pause_after_s=1.0),
        DialogueLine(text="Ok."),
    ]
    beats = build_dialogue_timeline(lines)
    assert beats[0].start_s == 0.5
    assert beats[0].pause_after_s == 1.0
    assert beats[1].start_s == pytest.approx(0.5 + 0.4 + 1.0)


@pytest.mark.parametrize(
    ("text", "pause"),
    [("End.", 0.3), ("What?", 0.35), ("Run!", 0.35), ("Well...", 0.5), ('"Stop."', 0.3), ("plain", 0.2)],
)
def test_timeline_terminal_pause_defaults(text: str, pause: float) -> None:
    assert build_dialogue_timeline([text])[0].pause_after_s == pytest.approx(pause)


def test_timeline_speaker_change_gap() -> None:
    lines = [
        {"text": "Hi.", "speaker": "A"},
        {"text": "Hi.", "speaker": "A"},
        {"text": "Hi.", "speaker": "B"},
    ]
    beats = build_dialogue_timeline(lines, speaker_change_gap_s=0.25)
    assert beats[1].start_s == pytest.approx(0.7)
    assert beats[2].start_s == pytest.approx(0.7 + 0.7 + 0.25)


def test_timeline_explicit_ids_and_duplicates() -> None:
    beats = build_dialogue_timeline([{"text": "a", "line_id": "intro"}, "b"])
    assert [b.line_id for b in beats] == ["intro", "line_002"]
    with pytest.raises(DialogueTimingError, match="duplicate line_id"):
        build_dialogue_timeline([{"text": "a", "line_id": "line_002"}, "b"])


def test_timeline_never_overlaps() -> None:
    lines = ["Short.", "A much longer line with several words, and a pause.", "Ok?"] * 5
    beats = build_dialogue_timeline(lines)
    for prev, nxt in zip(beats, beats[1:]):
        assert nxt.start_s >= prev.end_s
        assert nxt.end_s > nxt.start_s


def test_timeline_fps_snaps_to_frames() -> None:
    beats = build_dialogue_timeline(["Hi.", "Ok", "Three words here."], fps=24)
    for beat in beats:
        for t in (beat.start_s, beat.end_s):
            assert abs(t * 24 - round(t * 24)) < 1e-9
        assert beat.end_s - beat.start_s >= 1 / 24 - 1e-9
    for prev, nxt in zip(beats, beats[1:]):
        assert nxt.start_s >= prev.end_s - 1e-9


def test_timeline_empty() -> None:
    assert build_dialogue_timeline([]) == ()


def test_timeline_deterministic_and_pure() -> None:
    lines = [{"text": "Hello there.", "speaker": "A"}, "General line, with pause."]
    snapshot = json.dumps(lines)
    first = build_dialogue_timeline(lines, fps=30)
    second = build_dialogue_timeline(lines, fps=30)
    assert first == second
    assert json.dumps(lines) == snapshot


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_s": -1},
        {"gap_s": -0.1},
        {"speaker_change_gap_s": float("nan")},
        {"fps": 0},
        {"fps": -24},
        {"words_per_minute": 0},
    ],
)
def test_timeline_rejects_bad_options(kwargs: dict) -> None:
    with pytest.raises(DialogueTimingError):
        build_dialogue_timeline(["hi"], **kwargs)


@pytest.mark.parametrize("bad", ["a string", b"bytes", {"text": "x"}, 5])
def test_timeline_rejects_non_iterable_lines(bad: object) -> None:
    with pytest.raises(DialogueTimingError, match="iterable"):
        build_dialogue_timeline(bad)


def test_timeline_rejects_bad_line_entries() -> None:
    with pytest.raises(DialogueTimingError, match="line 2"):
        build_dialogue_timeline(["ok", 7])
    with pytest.raises(DialogueTimingError, match="line 1"):
        build_dialogue_timeline([""])


# --------------------------------------------------------------------------- guardrails


def test_module_has_no_network_or_subprocess_imports() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"urllib", "http", "requests", "httpx", "socket", "subprocess", "aiohttp"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned


def test_module_has_no_private_or_retired_terms() -> None:
    from private_term_hashes import private_term_hit_count

    text = MODULE_PATH.read_text(encoding="utf-8") + Path(__file__).read_text(encoding="utf-8")
    assert private_term_hit_count(text) == 0
    low = text.lower()
    for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
        assert term not in low
    assert ("/" + "workspace/") not in text and ("/" + "home/box") not in text
    for marker in ("no" + "qa", "type:" + " ignore", "prag" + "ma"):
        assert "# " + marker not in text and "#" + marker not in text
