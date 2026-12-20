"""Tests for animepipe.puppet_2d.viseme_timeline (offline, synthetic inputs only)."""

from __future__ import annotations

import dataclasses
import json
import math
import wave
from pathlib import Path

import numpy as np
import pytest

from animepipe.performance import viseme_to_puppet
from animepipe.puppet_2d import lip_sync, viseme_timeline as vt
from animepipe.puppet_2d.renderer import mouth_shapes_from_wav
from animepipe.puppet_2d.viseme_timeline import (
    VisemeFrame,
    VisemeTimeline,
    load_or_fallback_visemes,
)


def _doc(cues: list[dict], metadata: dict | None = None) -> dict:
    doc: dict = {"mouthCues": cues}
    if metadata is not None:
        doc["metadata"] = metadata
    return doc


def _write_json(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


SAMPLE_CUES = [
    {"start": 0.0, "end": 0.25, "value": "X"},
    {"start": 0.25, "end": 0.5, "value": "B"},
    {"start": 0.5, "end": 0.75, "value": "D"},
    {"start": 0.75, "end": 1.0, "value": "A"},
]


def _write_wav(path: Path, seconds: float = 1.0, rate: int = 48000) -> Path:
    n = int(round(seconds * rate))
    t = np.arange(n) / rate
    env = np.where(t < seconds / 3, 0.02, np.where(t < 2 * seconds / 3, 0.3, 0.9))
    samples = (env * np.sin(2 * np.pi * 220.0 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return path


# --------------------------------------------------------------------------- #
# Valid parsing
# --------------------------------------------------------------------------- #
def test_parse_valid_document_with_metadata() -> None:
    cues = vt.parse_rhubarb_json(
        _doc(SAMPLE_CUES, {"soundFile": "voice.wav", "duration": 1.0})
    )
    assert [c.viseme for c in cues] == ["X", "B", "D", "A"]
    assert [(c.start_s, c.end_s) for c in cues] == [(0.0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 1.0)]
    assert all(isinstance(c, lip_sync.MouthCue) for c in cues)


def test_parse_all_valid_cue_values_case_insensitive() -> None:
    codes = ["A", "B", "C", "D", "E", "F", "G", "H", "X", "d", " x "]
    cues = vt.parse_rhubarb_json(
        _doc([{"start": i, "end": i + 1, "value": v} for i, v in enumerate(codes)])
    )
    assert [c.viseme for c in cues] == [v.strip().upper() for v in codes]


def test_parse_empty_cue_list_and_zero_length_cue() -> None:
    assert vt.parse_rhubarb_json(_doc([])) == []
    cues = vt.parse_rhubarb_json(_doc([{"start": 0.5, "end": 0.5, "value": "C"}]))
    assert cues[0].start_s == cues[0].end_s == 0.5


def test_load_rhubarb_json_file_with_bom(tmp_path: Path) -> None:
    path = tmp_path / "cues.json"
    path.write_text("\ufeff" + json.dumps(_doc(SAMPLE_CUES)), encoding="utf-8")
    assert [c.viseme for c in vt.load_rhubarb_json(path)] == ["X", "B", "D", "A"]


def test_load_rhubarb_json_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        vt.load_rhubarb_json(tmp_path / "nope.json")


# --------------------------------------------------------------------------- #
# Invalid input rejection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("doc", "match"),
    [
        ([], "object"),
        ({}, "mouthCues"),
        ({"mouthCues": {}}, "mouthCues"),
        ({"mouthCues": [], "metadata": "x"}, "metadata"),
        ({"mouthCues": ["A"]}, "must be an object"),
        ({"mouthCues": [{"start": 0, "end": 1}]}, "missing 'value'"),
        ({"mouthCues": [{"start": 0, "value": "A"}]}, "missing 'end'"),
        ({"mouthCues": [{"start": 0, "end": 1, "value": "I"}]}, "unknown viseme"),
        ({"mouthCues": [{"start": 0, "end": 1, "value": "Z"}]}, "unknown viseme"),
        ({"mouthCues": [{"start": 0, "end": 1, "value": ""}]}, "unknown viseme"),
        ({"mouthCues": [{"start": 0, "end": 1, "value": 3}]}, "viseme string"),
        ({"mouthCues": [{"start": -0.1, "end": 1, "value": "A"}]}, "non-negative"),
        ({"mouthCues": [{"start": 0, "end": -1, "value": "A"}]}, "non-negative"),
        ({"mouthCues": [{"start": 1, "end": 0.5, "value": "A"}]}, "before"),
        ({"mouthCues": [{"start": "nan", "end": 1, "value": "A"}]}, "finite"),
        ({"mouthCues": [{"start": True, "end": 1, "value": "A"}]}, "number"),
        ({"mouthCues": [{"start": None, "end": 1, "value": "A"}]}, "number"),
        (
            {
                "mouthCues": [
                    {"start": 0.5, "end": 0.8, "value": "A"},
                    {"start": 0.1, "end": 0.3, "value": "B"},
                ]
            },
            "non-decreasing",
        ),
        (
            {
                "mouthCues": [
                    {"start": 0.0, "end": 0.6, "value": "A"},
                    {"start": 0.4, "end": 0.8, "value": "B"},
                ]
            },
            "overlap",
        ),
    ],
)
def test_invalid_documents_rejected(doc: object, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        vt.parse_rhubarb_json(doc)


def test_malformed_json_file_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid Rhubarb JSON"):
        vt.load_rhubarb_json(path)


def test_supplied_invalid_rhubarb_never_falls_back(tmp_path: Path) -> None:
    bad = _write_json(
        tmp_path / "bad.json", _doc([{"start": 0, "end": 1, "value": "Q"}])
    )
    wav = _write_wav(tmp_path / "voice.wav")
    with pytest.raises(ValueError, match="unknown viseme"):
        load_or_fallback_visemes(bad, wav)
    with pytest.raises(FileNotFoundError):
        load_or_fallback_visemes(tmp_path / "missing.json", wav)


# --------------------------------------------------------------------------- #
# 24fps quantization
# --------------------------------------------------------------------------- #
def test_quantize_24fps_default(tmp_path: Path) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    tl = vt.rhubarb_json_to_timeline(path)
    assert tl.fps == 24.0
    assert tl.source == "rhubarb"
    assert tl.total_frames == 24
    assert tl.visemes == tuple("X" * 6 + "B" * 6 + "D" * 6 + "A" * 6)
    assert tl.mouth_shapes == tuple(viseme_to_puppet(v) for v in tl.visemes)
    assert [f.frame for f in tl.frames] == list(range(24))
    assert tl.frames[6].time_s == pytest.approx(6 / 24)
    # Boundary: cue ending exactly at 0.25 does not leak into frame 6 (t = 0.25).
    assert tl.frames[5].viseme == "X" and tl.frames[6].viseme == "B"


def test_quantize_configurable_fps_and_total_frames(tmp_path: Path) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    tl12 = vt.rhubarb_json_to_timeline(path, fps=12)
    assert tl12.total_frames == 12
    assert tl12.visemes == tuple("X" * 3 + "B" * 3 + "D" * 3 + "A" * 3)
    padded = vt.rhubarb_json_to_timeline(path, total_frames=30)
    assert padded.total_frames == 30
    assert padded.visemes[24:] == ("X",) * 6
    trimmed = vt.rhubarb_json_to_timeline(path, total_frames=0)
    assert trimmed.total_frames == 0


def test_quantize_matches_lip_sync_frame_shapes(tmp_path: Path) -> None:
    cues = [
        {"start": 0.03, "end": 0.11, "value": "F"},
        {"start": 0.11, "end": 0.37, "value": "G"},
        {"start": 0.5, "end": 0.9, "value": "H"},
    ]
    path = _write_json(tmp_path / "cues.json", _doc(cues))
    tl = vt.rhubarb_json_to_timeline(path, total_frames=26)
    expected = lip_sync.cues_to_frame_shapes(
        lip_sync.load_rhubarb_cues(path), 24, 26, collapse_to_3shape=False
    )
    assert list(tl.visemes) == expected
    # Gap between 0.37 and 0.5 uses rest viseme.
    assert tl.frames[10].viseme == "X"


def test_quantize_partial_frame_rounds_up() -> None:
    cue = lip_sync.MouthCue(0.0, 0.51, "C")
    assert vt.cues_to_timeline([cue]).total_frames == 13  # 12.24 frames -> 13
    exact = lip_sync.MouthCue(0.0, 0.5, "C")
    assert vt.cues_to_timeline([exact]).total_frames == 12


@pytest.mark.parametrize(
    ("kwargs", "exc"),
    [
        ({"fps": 0}, ValueError),
        ({"fps": -24}, ValueError),
        ({"fps": math.inf}, ValueError),
        ({"fps": "24"}, TypeError),
        ({"fps": True}, TypeError),
        ({"total_frames": -1}, ValueError),
        ({"total_frames": 2.5}, TypeError),
        ({"total_frames": True}, TypeError),
    ],
)
def test_invalid_fps_or_total_frames(tmp_path: Path, kwargs: dict, exc: type) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    with pytest.raises(exc):
        load_or_fallback_visemes(path, **kwargs)
    with pytest.raises(exc):
        load_or_fallback_visemes(None, None, **kwargs)


# --------------------------------------------------------------------------- #
# Fallback
# --------------------------------------------------------------------------- #
def test_fallback_to_wav_amplitude(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "voice.wav", seconds=1.0)
    tl = load_or_fallback_visemes(None, wav)
    assert tl.source == "amplitude"
    assert tl.total_frames == 24
    assert list(tl.mouth_shapes) == mouth_shapes_from_wav(wav, 24, 24, 1)
    assert set(tl.mouth_shapes) == {"closed", "half", "open"}
    for frame in tl.frames:
        assert viseme_to_puppet(frame.viseme) == frame.mouth_shape


def test_fallback_with_explicit_total_frames(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "voice.wav", seconds=0.5)
    tl = load_or_fallback_visemes(wav_path=wav, fps=24, total_frames=40)
    assert tl.total_frames == 40
    assert list(tl.mouth_shapes) == mouth_shapes_from_wav(wav, 40, 24, 1)


def test_fallback_without_any_input_is_rest_track() -> None:
    tl = load_or_fallback_visemes(total_frames=5)
    assert tl.source == "rest"
    assert tl.visemes == ("X",) * 5
    assert tl.mouth_shapes == ("closed",) * 5
    assert load_or_fallback_visemes().total_frames == 0


def test_fallback_missing_wav_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_or_fallback_visemes(None, tmp_path / "missing.wav", total_frames=4)


def test_rhubarb_takes_precedence_over_wav(tmp_path: Path) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    wav = _write_wav(tmp_path / "voice.wav")
    tl = load_or_fallback_visemes(path, wav)
    assert tl.source == "rhubarb"
    assert tl.visemes == tuple("X" * 6 + "B" * 6 + "D" * 6 + "A" * 6)


# --------------------------------------------------------------------------- #
# Dataclasses, serialization, determinism
# --------------------------------------------------------------------------- #
def test_dataclasses_are_frozen_and_validated() -> None:
    frame = VisemeFrame(0, 0.0, "X", "closed")
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(frame, "viseme", "A")
    tl = VisemeTimeline(24, (frame,), "rest")
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(tl, "fps", 12)
    with pytest.raises(ValueError):
        VisemeFrame(0, 0.0, "Q", "closed")
    with pytest.raises(ValueError):
        VisemeFrame(0, 0.0, "X", "wide")
    with pytest.raises(ValueError):
        VisemeFrame(-1, 0.0, "X", "closed")
    with pytest.raises(ValueError):
        VisemeTimeline(24, (VisemeFrame(1, 0.0, "X", "closed"),), "rest")
    with pytest.raises(ValueError):
        VisemeTimeline(24, (frame,), "other")


def test_to_dict_is_json_serialisable(tmp_path: Path) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    tl = load_or_fallback_visemes(path)
    data = json.loads(json.dumps(tl.to_dict()))
    assert data["total_frames"] == 24
    assert data["frames"][12]["viseme"] == "D"
    assert data["frames"][12]["mouth_shape"] == "open"


def test_determinism_rhubarb_and_fallback(tmp_path: Path) -> None:
    path = _write_json(tmp_path / "cues.json", _doc(SAMPLE_CUES))
    wav = _write_wav(tmp_path / "voice.wav")
    assert load_or_fallback_visemes(path) == load_or_fallback_visemes(path)
    first = load_or_fallback_visemes(None, wav)
    second = load_or_fallback_visemes(None, wav)
    assert first == second
    assert json.dumps(first.to_dict(), sort_keys=True) == json.dumps(
        second.to_dict(), sort_keys=True
    )
