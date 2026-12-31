"""Timing adapters and the LipSyncTiming core (W1-A)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.lipsync.adapters.base import AdapterStatus, TimingAdapter, TimingResult
from animepipe.lipsync.adapters.rhubarb_file import RhubarbFileAdapter
from animepipe.lipsync.adapters.timing_sheet import TimingSheetAdapter
from animepipe.lipsync.component_registry import parse_component_registry
from animepipe.lipsync.coverage_gate import CoverageError
from animepipe.lipsync.timing import run_timing, select_adapter
from animepipe.lipsync.track import LipSyncTrackError, load_lipsync_track

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "synthetic_song"
SPEAKER = "placeholder_singer_a"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def song(tmp_path_factory):
    out = tmp_path_factory.mktemp("song") / "synthetic_song"
    subprocess.run(
        [sys.executable, "-B", str(ROOT / "tests/fixtures/make_synthetic_song.py"),
         "--output-dir", str(out)],
        check=True, cwd=ROOT, capture_output=True,
    )
    return out


def run(song, tmp_path, **kw):
    args = dict(
        audio_path=song / "master.wav",
        speaker_id=SPEAKER,
        mode="sing",
        track_id="track_a",
        source_path=song / "timing_sheet.json",
        track_path=tmp_path / "track.json",
        receipt_path=tmp_path / "receipt.json",
    )
    args.update(kw)
    return run_timing(**args)


def segments(tmp_path, text="la mo bi"):
    path = tmp_path / "segments.json"
    path.write_text(json.dumps({
        "schema_version": 1, "language": "en", "sample_rate_hz": 48000,
        "total_samples": 1152000,
        "segments": [{"segment_id": "seg_01", "speaker_id": SPEAKER,
                      "start_sample": 120000, "end_sample": 186000, "text": text}],
    }), encoding="utf-8")
    return path


def dictionary(tmp_path, words=("la", "mo", "bi")):
    phones = {"la": "l aa", "mo": "m ow", "bi": "b iy"}
    path = tmp_path / "dict.txt"
    path.write_text("".join(f"{w}\t{phones.get(w, 'z')}\n" for w in words), encoding="utf-8")
    return path


def rhubarb_json(tmp_path):
    path = tmp_path / "cues.json"
    path.write_text(json.dumps({"mouthCues": [
        {"start": 0.0, "end": 0.5, "value": "X"},
        {"start": 0.5, "end": 1.0, "value": "D"},
        {"start": 1.0, "end": 2.0, "value": "B"},
    ]}), encoding="utf-8")
    return path


class FakeAligner:
    aligner_id = "hubertfa"
    registry_component_id = "hubertfa"

    def __init__(self, available=True):
        self.available = available
        self.called = False

    def status(self):
        return AdapterStatus(self.available, "" if self.available else "not installed")

    def align(self, request):
        self.called = True
        return TimingResult("hubertfa", "0.0.7", (
            {"start_sample": 0, "end_sample": 100, "rhubarb_shape": "A"},), {"audio_sample_count": 1152000})


def registry(status="unreviewed", enabled=False, record=None, version="0.0.7"):
    return parse_component_registry({
        "schema_version": 1,
        "components": [{
            "id": "hubertfa", "kind": "aligner", "version": version,
            "license": "Apache-2.0", "weights_license": "Apache-2.0",
            "license_status": status, "rights_record_id": record,
            "install_env": "mvm-hubertfa", "enabled": enabled,
        }],
    })


def test_builtin_adapters_follow_protocol():
    for adapter in (TimingSheetAdapter(), RhubarbFileAdapter()):
        assert isinstance(adapter, TimingAdapter)
        assert adapter.registry_component_id is None
        assert adapter.status().available is True


def test_timing_sheet_run_writes_valid_track_and_receipt(song, tmp_path):
    result = run(song, tmp_path)
    track = load_lipsync_track(tmp_path / "track.json")
    assert track.language == "en"
    assert track.audio_sha256 == sha(song / "master.wav")
    assert track.audio_sample_count == 1152000
    starts = [e["start_sample"] for e in track.events]
    assert starts == sorted(starts)
    for a, b in zip(track.events, track.events[1:]):
        assert a["end_sample"] <= b["start_sample"]
    assert track.events[-1]["end_sample"] <= 1152000
    sheet = json.loads((song / "timing_sheet.json").read_text())
    assert len(track.events) == len(sheet["mouth_cues"])
    receipt = json.loads((tmp_path / "receipt.json").read_text())
    assert receipt == result.receipt
    assert receipt["stage"] == "lipsync_timing"
    assert receipt["language"] == "en"
    assert receipt["adapter_used"] == "timing_sheet"
    assert receipt["fallback_reason"] is None
    assert receipt["deterministic"] is True
    assert receipt["output_sha256"] == sha(tmp_path / "track.json")
    assert receipt["input_sha256"]["audio"] == sha(song / "master.wav")
    assert receipt["input_sha256"]["source"] == sha(song / "timing_sheet.json")
    assert not any("time" in k or "utc" in k for k in receipt)


def test_two_runs_are_byte_identical(song, tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    run(song, a)
    run(song, b)
    assert (a / "track.json").read_bytes() == (b / "track.json").read_bytes()
    assert (a / "receipt.json").read_bytes() == (b / "receipt.json").read_bytes()


def test_dialogue_mode_without_sidecar_uses_rhubarb_file(song, tmp_path):
    result = run(song, tmp_path, mode="dialogue", source_path=rhubarb_json(tmp_path))
    track = load_lipsync_track(tmp_path / "track.json")
    assert track.mode == "dialogue"
    assert track.aligner_id == "rhubarb_file"
    assert [(e["start_sample"], e["end_sample"], e["rhubarb_shape"]) for e in track.events] == [
        (0, 24000, "X"), (24000, 48000, "D"), (48000, 96000, "B"),
    ]
    assert result.receipt["adapter_used"] == "rhubarb_file"
    assert result.receipt["language"] == "en"


def test_rhubarb_tsv_last_cue_ends_at_audio_end(song, tmp_path):
    tsv = tmp_path / "cues.tsv"
    tsv.write_text("0.00\tX\n0.50\tD\n1.00\tX\n", encoding="utf-8")
    run(song, tmp_path, mode="dialogue", source_path=tsv)
    track = load_lipsync_track(tmp_path / "track.json")
    assert track.events[-1]["end_sample"] == 1152000
    assert track.events[1]["end_sample"] == 48000


def test_rhubarb_overlap_is_rejected(song, tmp_path):
    path = tmp_path / "cues.json"
    path.write_text(json.dumps({"mouthCues": [
        {"start": 0.0, "end": 1.0, "value": "D"},
        {"start": 0.5, "end": 1.5, "value": "B"},
    ]}), encoding="utf-8")
    with pytest.raises(LipSyncTrackError, match="overlap"):
        run(song, tmp_path, mode="dialogue", source_path=path)
    assert not (tmp_path / "track.json").exists()


def test_rhubarb_cue_past_audio_end_is_rejected(song, tmp_path):
    path = tmp_path / "cues.json"
    path.write_text(json.dumps({"mouthCues": [
        {"start": 0.0, "end": 30.0, "value": "D"},
    ]}), encoding="utf-8")
    with pytest.raises(LipSyncTrackError, match="past the end"):
        run(song, tmp_path, mode="dialogue", source_path=path)


def test_timing_sheet_for_other_speaker_is_rejected(song, tmp_path):
    with pytest.raises(LipSyncTrackError, match="speaker"):
        run(song, tmp_path, speaker_id="placeholder_singer_b")


def test_timing_sheet_length_mismatch_is_rejected(song, tmp_path):
    sheet = json.loads((song / "timing_sheet.json").read_text())
    sheet["total_samples"] = 1200000
    path = tmp_path / "sheet.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    with pytest.raises(LipSyncTrackError, match="total_samples"):
        run(song, tmp_path, source_path=path)
    sheet["total_samples"] = 1000000
    path.write_text(json.dumps(sheet), encoding="utf-8")
    with pytest.raises(LipSyncTrackError, match="past the end"):
        run(song, tmp_path, source_path=path)


def test_missing_dictionary_word_stops_run(song, tmp_path):
    with pytest.raises(CoverageError, match="zzorp"):
        run(song, tmp_path, segments_path=segments(tmp_path, "la zzorp"),
            dictionary=dictionary(tmp_path))
    assert not (tmp_path / "track.json").exists()
    assert not (tmp_path / "receipt.json").exists()


def test_covered_segments_pass_and_are_hashed(song, tmp_path):
    seg = segments(tmp_path)
    dic = dictionary(tmp_path)
    result = run(song, tmp_path, segments_path=seg, dictionary=dic)
    assert result.receipt["coverage_gate"] == {"checked": True, "words": 3, "segments": 1}
    assert result.receipt["input_sha256"]["segments"] == sha(seg)
    assert result.receipt["input_sha256"]["dictionary"] == sha(dic)


def test_language_other_than_english_is_rejected(song, tmp_path):
    with pytest.raises(LipSyncTrackError, match="pinned to 'en'"):
        run(song, tmp_path, language="fr")


def test_uncleared_external_aligner_falls_back_with_reason(song, tmp_path):
    fake = FakeAligner()
    result = run(song, tmp_path, adapter=fake, registry=registry())
    assert fake.called is False
    assert result.receipt["adapter_requested"] == "hubertfa"
    assert result.receipt["adapter_used"] == "timing_sheet"
    assert result.receipt["fallback"] is True
    assert "hubertfa" in result.receipt["fallback_reason"]
    assert "unreviewed" in result.receipt["fallback_reason"]


def test_default_registry_leaves_hubertfa_uncleared(song, tmp_path):
    result = run(song, tmp_path, adapter=FakeAligner())
    assert result.receipt["adapter_used"] == "timing_sheet"
    assert result.receipt["fallback"] is True


def test_cleared_external_aligner_is_used(song, tmp_path):
    fake = FakeAligner()
    result = run(song, tmp_path, adapter=fake,
                 registry=registry("cleared", True, "R1"))
    assert fake.called is True
    assert result.receipt["adapter_used"] == "hubertfa"
    assert result.receipt["registry_component_id"] == "hubertfa"
    assert result.receipt["fallback"] is False
    assert result.track.aligner_version == "0.0.7"


def test_cleared_but_unavailable_aligner_falls_back(song, tmp_path):
    result = run(song, tmp_path, adapter=FakeAligner(available=False),
                 registry=registry("cleared", True, "R1"))
    assert result.receipt["adapter_used"] == "timing_sheet"
    assert "not installed" in result.receipt["fallback_reason"]


def test_dialogue_fallback_uses_rhubarb_file(song, tmp_path):
    result = run(song, tmp_path, mode="dialogue", adapter="hubertfa",
                 adapters={"hubertfa": FakeAligner()},
                 source_path=rhubarb_json(tmp_path))
    assert result.receipt["adapter_used"] == "rhubarb_file"


def test_disabled_cleared_component_falls_back():
    adapter, requested, reason = select_adapter(
        FakeAligner(), "sing", None, registry("cleared", False, "R1")
    )
    assert adapter.aligner_id == "timing_sheet"
    assert requested == "hubertfa"
    assert "disabled" in reason


def test_unknown_adapter_name_is_rejected(song, tmp_path):
    with pytest.raises(LipSyncTrackError, match="unknown timing adapter"):
        run(song, tmp_path, adapter="nope")


def test_committed_timing_sheet_matches_generated(song):
    assert sha(FIXTURES / "timing_sheet.json") == sha(song / "timing_sheet.json")


class AbsoluteAligner(FakeAligner):
    """External-style adapter returning absolute, gap-filled master samples."""

    def __init__(self):
        super().__init__()
        self.seen_segments = None
        self.seen_segments_doc = None

    def align(self, request):
        self.called = True
        self.seen_segments = request.segments_path
        if request.segments_path is not None:
            self.seen_segments_doc = json.loads(request.segments_path.read_text(encoding="utf-8"))
        return TimingResult("hubertfa", "0.0.7", (
            {"start_sample": 0, "end_sample": 124800, "rhubarb_shape": "X", "rest": True},
            {"start_sample": 124800, "end_sample": 190800, "rhubarb_shape": "D"},
            {"start_sample": 190800, "end_sample": 1152000, "rhubarb_shape": "X", "rest": True},
        ), {"audio_sample_count": 1152000})


def test_adapter_events_are_not_shifted_again_by_segment_offset(song, tmp_path):
    fake = AbsoluteAligner()
    seg = segments(tmp_path)
    orig_doc = json.loads(seg.read_text(encoding="utf-8"))
    result = run(
        song, tmp_path, adapter=fake, registry=registry("cleared", True, "R1"),
        segments_path=seg, dictionary=dictionary(tmp_path),
        segments_offset_samples=4800,
    )
    assert fake.called is True
    assert fake.seen_segments != seg
    assert fake.seen_segments_doc is not None
    assert fake.seen_segments_doc["segments"][0]["start_sample"] == orig_doc["segments"][0]["start_sample"] + 4800
    assert fake.seen_segments_doc["segments"][0]["end_sample"] == orig_doc["segments"][0]["end_sample"] + 4800
    track = load_lipsync_track(tmp_path / "track.json")
    assert [(e["start_sample"], e["end_sample"]) for e in track.events] == [
        (0, 124800), (124800, 190800), (190800, 1152000),
    ]
    assert result.receipt["segments_offset_samples"] == 4800


def test_file_adapter_events_keep_absolute_samples_with_segment_offset(song, tmp_path):
    plain = run(song, tmp_path)
    shifted_dir = tmp_path / "shifted"
    shifted_dir.mkdir()
    shifted = run(
        song, shifted_dir, segments_path=segments(tmp_path),
        dictionary=dictionary(tmp_path), segments_offset_samples=4800,
    )
    assert [dict(e) for e in shifted.track.events] == [dict(e) for e in plain.track.events]
    sheet = json.loads((song / "timing_sheet.json").read_text())
    assert shifted.track.events[1]["start_sample"] == sheet["mouth_cues"][1]["start_sample"]
