"""Dictionary-coverage gate and lyric segment mapping (W1-A)."""

from __future__ import annotations

import json

import pytest

from animepipe.lipsync.coverage_gate import (
    CoverageError,
    check_coverage,
    check_text_coverage,
)
from animepipe.lipsync.pronunciation import (
    load_lyric_segments,
    load_pronunciation_overrides,
)
from animepipe.lipsync.segments import map_segments
from animepipe.lipsync.track import LipSyncTrackError


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def segments_doc(words=("la", "mo", "bi")):
    return {
        "schema_version": 1,
        "language": "en",
        "sample_rate_hz": 48000,
        "total_samples": 480000,
        "segments": [
            {
                "segment_id": "seg_01",
                "speaker_id": "placeholder_singer_a",
                "start_sample": 120000,
                "end_sample": 186000,
                "text": " ".join(words),
            },
            {
                "segment_id": "seg_02",
                "speaker_id": "placeholder_singer_b",
                "start_sample": 200000,
                "end_sample": 240000,
                "text": "oo",
            },
        ],
    }


def overrides_doc(entries, mode="dictionary"):
    return {
        "schema_version": 1,
        "language": "en",
        "phoneme_set": "arpabet",
        "mode": mode,
        "overrides": entries,
    }


DICT = {"la": ("l", "aa"), "mo": ("m", "ow"), "bi": ("b", "iy"), "oo": ("uw",)}


def load(tmp_path, seg=None, ovr=None):
    s = load_lyric_segments(write(tmp_path / "segments.json", seg or segments_doc()))
    o = None
    if ovr is not None:
        o = load_pronunciation_overrides(write(tmp_path / "overrides.json", ovr))
    return s, o


def test_all_words_covered_passes(tmp_path):
    s, _ = load(tmp_path)
    words = check_coverage(s, None, DICT)
    assert [w.word for w in words] == ["la", "mo", "bi", "oo"]
    assert {w.source for w in words} == {"dictionary"}


def test_missing_word_stops_and_names_it(tmp_path):
    s, _ = load(tmp_path, segments_doc(("la", "mo", "bi", "zzorp")))
    with pytest.raises(CoverageError) as info:
        check_coverage(s, None, DICT)
    assert "zzorp" in str(info.value)
    assert info.value.missing == ("zzorp",)


def test_every_missing_word_is_named(tmp_path):
    s, _ = load(tmp_path, segments_doc(("zzorp", "la", "quib")))
    with pytest.raises(CoverageError) as info:
        check_coverage(s, None, DICT)
    assert set(info.value.missing) == {"zzorp", "quib"}


def test_global_override_covers_missing_word(tmp_path):
    s, o = load(
        tmp_path,
        segments_doc(("la", "zzorp")),
        overrides_doc([{"word": "zzorp", "phonemes": ["z", "ao"]}]),
    )
    words = check_coverage(s, o, DICT)
    assert [(w.word, w.source) for w in words] == [
        ("la", "dictionary"),
        ("zzorp", "override_global"),
        ("oo", "dictionary"),
    ]


def test_occurrence_override_covers_one_occurrence(tmp_path):
    s, o = load(
        tmp_path,
        segments_doc(("la", "zzorp")),
        overrides_doc(
            [{"word": "zzorp", "phonemes": ["z"], "segment_id": "seg_01", "word_index": 1}]
        ),
    )
    words = check_coverage(s, o, DICT)
    assert words[1].source == "override_occurrence"


def test_override_pointing_at_wrong_word_is_rejected(tmp_path):
    s, o = load(
        tmp_path,
        ovr=overrides_doc(
            [{"word": "mo", "phonemes": ["m"], "segment_id": "seg_01", "word_index": 0}]
        ),
    )
    with pytest.raises(LipSyncTrackError):
        check_coverage(s, o, DICT)


def test_digit_word_needs_override(tmp_path):
    s, _ = load(tmp_path, segments_doc(("la", "b2")))
    with pytest.raises(CoverageError, match="b2"):
        check_coverage(s, None, {**DICT, "b2": ("b",)})


def test_no_dictionary_and_no_overrides_stops(tmp_path):
    s, _ = load(tmp_path)
    with pytest.raises(CoverageError):
        check_coverage(s, None, None)


def test_speaker_filter_ignores_other_speakers(tmp_path):
    s, _ = load(tmp_path)
    words = check_coverage(s, None, {k: v for k, v in DICT.items() if k != "oo"},
                           speaker_id="placeholder_singer_a")
    assert [w.word for w in words] == ["la", "mo", "bi"]
    with pytest.raises(CoverageError, match="oo"):
        check_coverage(s, None, {k: v for k, v in DICT.items() if k != "oo"})


def test_paths_are_accepted(tmp_path):
    load(tmp_path)
    dic = tmp_path / "dict.txt"
    dic.write_text("".join(f"{w}\t{' '.join(p)}\n" for w, p in DICT.items()), encoding="utf-8")
    assert len(check_coverage(tmp_path / "segments.json", None, dic)) == 4


def test_text_coverage():
    assert check_text_coverage("La, mo bi!", None, DICT) == ("la", "mo", "bi")
    with pytest.raises(CoverageError, match="zzorp"):
        check_text_coverage("la zzorp", None, DICT)


def test_segments_map_to_absolute_master_samples(tmp_path):
    s, _ = load(tmp_path)
    mapped = map_segments(s, None, DICT)
    assert [(m.segment_id, m.start_sample, m.end_sample) for m in mapped] == [
        ("seg_01", 120000, 186000),
        ("seg_02", 200000, 240000),
    ]
    assert mapped[0].absolute_sample(6000) == 126000
    assert [w.shapes for w in mapped[0].words] == [("H", "D"), ("A", "F"), ("A", "B")]


def test_segment_offset_shifts_to_master(tmp_path):
    s, _ = load(tmp_path)
    mapped = map_segments(s, None, DICT, offset_samples=4800)
    assert (mapped[0].start_sample, mapped[0].end_sample) == (124800, 190800)
    mapped = map_segments(s, None, DICT, offset_samples=-120000)
    assert mapped[0].start_sample == 0
    with pytest.raises(LipSyncTrackError, match="before master sample 0"):
        map_segments(s, None, DICT, offset_samples=-120001)
    with pytest.raises(LipSyncTrackError, match="past the audio end"):
        map_segments(s, None, DICT, offset_samples=1, audio_sample_count=240000)


def test_mapping_runs_coverage_gate(tmp_path):
    s, _ = load(tmp_path, segments_doc(("la", "zzorp")))
    with pytest.raises(CoverageError, match="zzorp"):
        map_segments(s, None, DICT)


def test_mapping_applies_override_phonemes(tmp_path):
    s, o = load(
        tmp_path,
        ovr=overrides_doc([{"word": "la", "phonemes": ["l", "iy"]}]),
    )
    mapped = map_segments(s, o, DICT)
    assert mapped[0].words[0].phonemes == ("l", "iy")
    assert mapped[0].words[0].shapes == ("H", "B")
    assert mapped[0].words[0].source == "override_global"
