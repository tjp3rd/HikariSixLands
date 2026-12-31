"""Regression tests for W1-G fix round Commit 2 (lipsync timing, track, segments, coverage, WAV, phonemes)."""

from __future__ import annotations

import json
import os
import wave
from pathlib import Path

import pytest

from animepipe.lipsync.adapters import hubertfa, rhubarb_file, timing_sheet
from animepipe.lipsync.adapters._wav import read_audio
from animepipe.lipsync.adapters.base import AdapterStatus, TimingResult
from animepipe.lipsync.component_registry import parse_component_registry
from animepipe.lipsync.coverage_gate import check_coverage
from animepipe.lipsync.pronunciation import load_lyric_segments
from animepipe.lipsync.segments import map_segments
from animepipe.lipsync.timing import run_timing
from animepipe.lipsync.track import (
    ARPABET_TO_RHUBARB,
    LipSyncTrackError,
    sample_to_frame,
    sample_to_seconds,
    validate_event,
    write_bytes_atomic,
)


def _make_wav(path: Path, *, frames: int = 48000, rate: int = 48000) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * frames)
    return path


def _make_segments(path: Path, *, start: int = 4800, end: int = 9600, total: int = 48000, speaker: str = "lead_a") -> Path:
    doc = {
        "schema_version": 1,
        "language": "en",
        "sample_rate_hz": 48000,
        "total_samples": total,
        "segments": [
            {
                "segment_id": "seg_01",
                "speaker_id": speaker,
                "start_sample": start,
                "end_sample": end,
                "text": "la",
            }
        ],
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _cleared_registry(comp_id: str = "hubertfa"):
    return parse_component_registry({
        "schema_version": 1,
        "components": [{
            "id": comp_id,
            "kind": "aligner",
            "version": "0.0.7",
            "license": "Apache-2.0",
            "weights_license": "Apache-2.0",
            "license_status": "cleared",
            "rights_record_id": "R1",
            "install_env": f"mvm-{comp_id}",
            "enabled": True,
        }],
    })


class _SegmentReadingAligner:
    """Fake external aligner that computes event spans directly from request.segments_path."""

    aligner_id = "hubertfa"
    registry_component_id = "hubertfa"

    def status(self) -> AdapterStatus:
        return AdapterStatus(True)

    def align(self, request) -> TimingResult:
        assert request.segments_path is not None
        doc = json.loads(request.segments_path.read_text(encoding="utf-8"))
        seg = doc["segments"][0]
        total = doc["total_samples"]
        events = []
        if seg["start_sample"] > 0:
            events.append({"start_sample": 0, "end_sample": seg["start_sample"], "rhubarb_shape": "X", "rest": True})
        events.append({"start_sample": seg["start_sample"], "end_sample": seg["end_sample"], "rhubarb_shape": "D"})
        if seg["end_sample"] < total:
            events.append({"start_sample": seg["end_sample"], "end_sample": total, "rhubarb_shape": "X", "rest": True})
        return TimingResult(
            "hubertfa",
            "0.0.7",
            tuple(events),
            {"audio_sample_count": total},
        )


def test_nonzero_segment_offset_changes_external_aligner_output(tmp_path: Path):
    wav = _make_wav(tmp_path / "audio.wav", frames=48000)
    seg = _make_segments(tmp_path / "segments.json", start=4800, end=9600, total=48000)
    reg = _cleared_registry("hubertfa")
    adapter = _SegmentReadingAligner()

    r0 = run_timing(
        audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t0",
        source_path=None, adapter=adapter, registry=reg,
        segments_path=seg, dictionary={"la": ("l", "aa")},
        segments_offset_samples=0, work_dir=tmp_path,
    )
    r_plus = run_timing(
        audio_path=wav, speaker_id="lead_a", mode="sing", track_id="tp",
        source_path=None, adapter=adapter, registry=reg,
        segments_path=seg, dictionary={"la": ("l", "aa")},
        segments_offset_samples=2400, work_dir=tmp_path,
    )
    r_minus = run_timing(
        audio_path=wav, speaker_id="lead_a", mode="sing", track_id="tm",
        source_path=None, adapter=adapter, registry=reg,
        segments_path=seg, dictionary={"la": ("l", "aa")},
        segments_offset_samples=-2400, work_dir=tmp_path,
    )
    d0 = [e for e in r0.track.events if e["rhubarb_shape"] == "D"][0]
    dp = [e for e in r_plus.track.events if e["rhubarb_shape"] == "D"][0]
    dm = [e for e in r_minus.track.events if e["rhubarb_shape"] == "D"][0]
    assert (d0["start_sample"], d0["end_sample"]) == (4800, 9600)
    assert (dp["start_sample"], dp["end_sample"]) == (7200, 12000)
    assert (dm["start_sample"], dm["end_sample"]) == (2400, 7200)


def test_timing_checks_segments_against_real_audio_length(tmp_path: Path):
    wav = _make_wav(tmp_path / "short.wav", frames=10000)
    seg = _make_segments(tmp_path / "seg.json", start=4800, end=12000, total=20000)
    with pytest.raises(LipSyncTrackError, match="past the audio end"):
        run_timing(
            audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t1",
            source_path=None, adapter=_SegmentReadingAligner(),
            registry=_cleared_registry("hubertfa"),
            segments_path=seg, dictionary={"la": ("l", "aa")}, work_dir=tmp_path,
        )


def test_timing_refuses_output_path_collisions(tmp_path: Path):
    wav = _make_wav(tmp_path / "audio.wav", frames=48000)
    with pytest.raises(LipSyncTrackError, match="must not overwrite input audio_path"):
        run_timing(
            audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t1",
            source_path=None, adapter=_SegmentReadingAligner(),
            registry=_cleared_registry("hubertfa"),
            track_path=wav, work_dir=tmp_path,
        )
    out = tmp_path / "same.json"
    with pytest.raises(LipSyncTrackError, match="same file"):
        run_timing(
            audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t1",
            source_path=None, adapter=_SegmentReadingAligner(),
            registry=_cleared_registry("hubertfa"),
            track_path=out, receipt_path=out, work_dir=tmp_path,
        )


def test_timing_rejects_missing_audio_sample_count_and_mismatched_aligner_id(tmp_path: Path):
    wav = _make_wav(tmp_path / "audio.wav", frames=48000)

    class _NoLen:
        aligner_id = "hubertfa"
        registry_component_id = "hubertfa"
        def status(self): return AdapterStatus(True)
        def align(self, request):
            return TimingResult("hubertfa", "0.0.7", ({"start_sample": 0, "end_sample": 100, "rhubarb_shape": "A"},), {})

    with pytest.raises(LipSyncTrackError, match="audio_sample_count"):
        run_timing(
            audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t1",
            source_path=None, adapter=_NoLen(), registry=_cleared_registry("hubertfa"), work_dir=tmp_path,
        )

    class _WrongId:
        aligner_id = "hubertfa"
        registry_component_id = "hubertfa"
        def status(self): return AdapterStatus(True)
        def align(self, request):
            return TimingResult("mfa", "0.0.7", ({"start_sample": 0, "end_sample": 100, "rhubarb_shape": "A"},), {"audio_sample_count": 48000})

    with pytest.raises(LipSyncTrackError, match="mismatched aligner_id"):
        run_timing(
            audio_path=wav, speaker_id="lead_a", mode="sing", track_id="t1",
            source_path=None, adapter=_WrongId(), registry=_cleared_registry("hubertfa"), work_dir=tmp_path,
        )


def test_track_write_bytes_atomic_preserves_other_temp_file_and_overflow_and_derived_frames(tmp_path: Path):
    target = tmp_path / "out.json"
    bystander = tmp_path / f".{target.name}.{os.getpid()}.tmp"
    bystander.write_bytes(b"do-not-delete")
    write_bytes_atomic(target, b"{}")
    assert bystander.read_bytes() == b"do-not-delete"

    with pytest.raises(LipSyncTrackError, match="too large"):
        sample_to_seconds(10**400)

    # Incomplete derived frames rejected
    with pytest.raises(LipSyncTrackError, match="incomplete derived frame"):
        validate_event({"start_sample": 0, "end_sample": 2000, "rhubarb_shape": "A", "derived_start_frame": 0})
    # Inconsistent derived frames rejected
    with pytest.raises(LipSyncTrackError, match="do not match expected"):
        validate_event({
            "start_sample": 0, "end_sample": 2000, "rhubarb_shape": "A",
            "derived_start_frame": 0, "derived_end_frame": 99, "derived_fps": 24,
        })
    # Consistent derived frames accepted
    ok = validate_event({
        "start_sample": 0, "end_sample": 2000, "rhubarb_shape": "A",
        "derived_start_frame": sample_to_frame(0, 24),
        "derived_end_frame": sample_to_frame(2000, 24),
        "derived_fps": 24,
    })
    assert ok["derived_end_frame"] == 1


def test_segments_positive_offset_without_master_length_and_coverage_empty_speaker(tmp_path: Path):
    seg = load_lyric_segments(_make_segments(tmp_path / "seg.json", start=0, end=48000, total=48000, speaker="lead_a"))
    mapped = map_segments(seg, None, {"la": ("l", "aa")}, offset_samples=4800)
    assert (mapped[0].start_sample, mapped[0].end_sample) == (4800, 52800)

    with pytest.raises(LipSyncTrackError, match="no matching lyric words"):
        check_coverage(seg, None, {"la": ("l", "aa")}, speaker_id="unknown_speaker")


def test_timing_sheet_full_syllable_validation():
    base_doc = {
        "schema_version": "1.0",
        "sample_rate_hz": 48000,
        "total_samples": 48000,
        "interval": "half_open",
        "speaker_id": "lead_a",
        "syllables": [
            {"syllable_id": "s1", "start_sample": 1000, "end_sample": 500, "rhubarb_shape": "A"}
        ],
        "mouth_cues": [],
    }
    with pytest.raises(LipSyncTrackError, match="end_sample"):
        timing_sheet.parse_timing_sheet(base_doc)

    bad_shape = dict(base_doc, syllables=[{"syllable_id": "s1", "start_sample": 0, "end_sample": 500, "rhubarb_shape": "Z"}])
    with pytest.raises(LipSyncTrackError, match="rhubarb_shape"):
        timing_sheet.parse_timing_sheet(bad_shape)

    outside_cue = dict(
        base_doc,
        syllables=[{"syllable_id": "s1", "start_sample": 1000, "end_sample": 2000, "rhubarb_shape": "A"}],
        mouth_cues=[{"start_sample": 0, "end_sample": 2500, "rhubarb_shape": "A", "syllable_id": "s1"}],
    )
    with pytest.raises(LipSyncTrackError, match="falls outside syllable"):
        timing_sheet.parse_timing_sheet(outside_cue)


def test_shared_wav_helper_rejects_truncated_wav(tmp_path: Path, monkeypatch):
    import ast
    import hashlib

    from animepipe.lipsync.adapters import _wav
    from animepipe.lipsync.adapters.base import TimingRequest

    shared = _make_wav(tmp_path / "shared.wav", frames=4800)
    truncated = tmp_path / "shared-truncated.wav"
    truncated.write_bytes(shared.read_bytes()[:-100])
    tsv = tmp_path / "cues.tsv"
    tsv.write_text("0.00\tX\n", encoding="utf-8")
    sheet = tmp_path / "sheet.json"
    sheet.write_text(
        json.dumps({
            "schema_version": 1,
            "sample_rate_hz": 48000,
            "interval": "half_open",
            "total_samples": 4800,
            "speaker_id": "lead_a",
            "syllables": [],
            "mouth_cues": [{"start_sample": 0, "end_sample": 4800, "rhubarb_shape": "X"}],
        }),
        encoding="utf-8",
    )

    calls: list[Path] = []

    def tracked(path):
        calls.append(Path(path))
        return read_audio(path)

    monkeypatch.setattr(_wav, "read_audio", tracked)
    for module, adapter, source in (
        (rhubarb_file, rhubarb_file.RhubarbFileAdapter(), tsv),
        (timing_sheet, timing_sheet.TimingSheetAdapter(), sheet),
    ):
        # Identify shared helpers by object identity, not by the import's local name.
        bound = [v for v in vars(module).values() if v is _wav.audio_length_48k]
        assert len(bound) == 1, module.__name__
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        imported_wave = [
            n
            for n in ast.walk(tree)
            if (isinstance(n, ast.Import) and any(a.name == "wave" for a in n.names))
            or (isinstance(n, ast.ImportFrom) and n.module == "wave")
        ]
        assert imported_wave == [], f"{module.__name__} must use the shared WAV reader"

        for audio in (shared, truncated):
            request = TimingRequest(
                audio_path=audio,
                audio_sha256=hashlib.sha256(audio.read_bytes()).hexdigest(),
                speaker_id="lead_a",
                mode="sing",
                text="la",
                work_dir=tmp_path,
                source_path=source,
            )
            calls.clear()
            if audio == truncated:
                with pytest.raises(LipSyncTrackError, match="truncated"):
                    adapter.align(request)
            else:
                result = adapter.align(request)
                assert result.receipt["audio_sample_count"] == 4800
            assert calls == [audio], module.__name__
    monkeypatch.setattr(_wav, "read_audio", read_audio)
    wav = _make_wav(tmp_path / "good.wav", frames=4800)
    raw = wav.read_bytes()
    trunc = tmp_path / "truncated.wav"
    trunc.write_bytes(raw[:-100])
    with pytest.raises(LipSyncTrackError, match="truncated"):
        read_audio(trunc)


def test_phoneme_literal_pins_and_mfa_ipa_derivation():
    # Pin literal expected values for DH, TH, AY, R, OW in both HubertFA and MFA.
    expected = {"dh": "C", "th": "C", "ay": "C", "r": "E", "ow": "F"}
    for arpa, shape in expected.items():
        assert ARPABET_TO_RHUBARB[arpa] == shape
        assert hubertfa._phone_event(arpa, 0, 100, mfa=False)["rhubarb_shape"] == shape
        ipa = hubertfa._ARPABET_TO_MFA[arpa]
        assert hubertfa._phone_event(ipa, 0, 100, mfa=True)["rhubarb_shape"] == shape
    # əw is an OW variant and must map identically to OW -> F
    assert hubertfa._MFA_TO_RHUBARB["əw"] == ARPABET_TO_RHUBARB["ow"] == "F"
    assert hubertfa._phone_event("əw", 0, 100, mfa=True)["rhubarb_shape"] == "F"
