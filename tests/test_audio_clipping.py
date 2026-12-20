"""Tests for animepipe.qa.audio_clipping (Wave 6 slice 16)."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from animepipe.ops import hygiene
from animepipe.qa import audio_clipping as ac
from animepipe.qa.audio_clipping import (
    ClippingReport,
    analyze_pcm_clipping,
    audit_audio_clipping,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(ac.__file__)
TEST_PATH = Path(__file__)
HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/" + "box" + "/"
SR = 48000


def _tone(amp: float = 0.5, freq: float = 440.0, seconds: float = 1.0, sr: int = SR) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / float(sr)
    return amp * np.sin(2.0 * np.pi * freq * t)


def _write_wav(path: Path, samples: np.ndarray, sr: int = SR) -> Path:
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    pcm = np.clip(np.round(arr * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(arr.shape[1])
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_exports_are_explicit() -> None:
    assert ac.__all__ == ["ClippingReport", "analyze_pcm_clipping", "audit_audio_clipping"]
    for name in ac.__all__:
        assert hasattr(ac, name)


def test_clean_tone_passes() -> None:
    r = analyze_pcm_clipping(_tone(), SR)
    assert isinstance(r, ClippingReport)
    assert r.passed and r.findings == []
    assert r.channels == 1 and r.frame_count == SR and r.duration_s == pytest.approx(1.0)
    assert r.sample_peak_dbfs == pytest.approx(-6.0206, abs=1e-3)
    assert r.true_peak_dbtp >= r.sample_peak_dbfs - 1e-6
    assert r.audio_path == "<pcm>" and r.decoder == "pcm"


def test_stereo_input_and_channel_dc() -> None:
    left = _tone()
    right = _tone() + 0.02
    r = analyze_pcm_clipping(np.stack([left, right], axis=1), SR)
    assert r.channels == 2
    assert r.dc_offset_per_channel[1] == pytest.approx(0.02, abs=1e-4)
    assert not r.passed
    assert any("DC offset" in f for f in r.findings)


def test_hard_clipping_detected_with_runs() -> None:
    y = np.clip(_tone() * 4.0, -1.0, 1.0)
    r = analyze_pcm_clipping(y, SR)
    assert not r.passed
    assert r.clipped_sample_count > 0
    assert r.clipped_run_count > 0
    assert r.longest_clipped_run >= 2
    assert any("clipped sample" in f for f in r.findings)


def test_intersample_true_peak_without_sample_clipping() -> None:
    t = np.arange(SR) / float(SR)
    z = 1.05 * np.sin(2.0 * np.pi * (SR / 4.0) * t + np.pi / 4.0)
    r = analyze_pcm_clipping(z, SR)
    assert r.clipped_sample_count == 0
    assert r.sample_peak_dbfs < 0.0
    assert r.true_peak_dbtp == pytest.approx(20 * np.log10(1.05), abs=0.3)
    assert not r.passed
    assert any("true peak" in f for f in r.findings)


def test_dc_offset_detected() -> None:
    r = analyze_pcm_clipping(_tone() + 0.05, SR)
    assert r.max_abs_dc_offset == pytest.approx(0.05, abs=1e-4)
    assert not r.passed
    ok = analyze_pcm_clipping(_tone() + 0.05, SR, dc_offset_limit=0.1)
    assert ok.passed


def test_interior_dropout_detected_but_edges_ignored() -> None:
    x = _tone()
    x[10000:11000] = 0.0
    r = analyze_pcm_clipping(x, SR)
    assert r.dropout_count == 1
    d = r.dropouts[0]
    assert d["start_s"] == pytest.approx(10000 / SR)
    assert d["end_s"] == pytest.approx(11000 / SR)
    assert r.dropout_total_s == pytest.approx(1000 / SR)
    assert not r.passed
    edges = _tone()
    edges[:5000] = 0.0
    edges[-5000:] = 0.0
    assert analyze_pcm_clipping(edges, SR).dropout_count == 0
    assert analyze_pcm_clipping(edges, SR).passed


def test_dropout_length_bounds() -> None:
    x = _tone()
    x[10000:10100] = 0.0  # ~2 ms, below default 10 ms minimum
    assert analyze_pcm_clipping(x, SR).dropout_count == 0
    y = _tone(seconds=4.0)
    y[SR : SR * 3] = 0.0  # 2 s gap... check long gap above max is not a dropout
    y[SR : SR * 3 + 100] = 0.0
    r = analyze_pcm_clipping(y, SR)
    assert r.dropout_count == 0


def test_silent_and_empty_fail() -> None:
    r = analyze_pcm_clipping(np.zeros(1000), SR)
    assert not r.passed and "audio is entirely silent" in r.findings
    e = analyze_pcm_clipping(np.zeros(0), SR)
    assert not e.passed and e.frame_count == 0 and e.findings == ["audio has zero frames"]


@pytest.mark.parametrize(
    "samples, sr",
    [
        ([0.1, float("nan")], SR),
        (np.zeros((2, 2, 2)), SR),
        ([["a"]], SR),
        (_tone(), 0),
        (_tone(), 1.5),
        (_tone(), True),
    ],
)
def test_invalid_inputs_raise(samples: object, sr: object) -> None:
    with pytest.raises(ac.AudioClippingError):
        analyze_pcm_clipping(samples, sr)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"clip_level": 0},
        {"dc_offset_limit": -1},
        {"min_dropout_s": 3.0, "max_dropout_s": 1.0},
        {"true_peak_ceiling_dbtp": float("inf")},
        {"silence_threshold_dbfs": "x"},
    ],
)
def test_invalid_thresholds_raise(kwargs: dict) -> None:
    with pytest.raises(ac.AudioClippingError):
        analyze_pcm_clipping(_tone(), SR, **kwargs)


def test_report_dict_is_deterministic_and_json() -> None:
    x = _tone()
    x[10000:11000] = 0.0
    a = analyze_pcm_clipping(x, SR).to_dict()
    b = analyze_pcm_clipping(x, SR).to_dict()
    assert a == b
    assert json.loads(json.dumps(a)) == a
    assert list(a)[:3] == ["audio_path", "decoder", "sample_rate_hz"]


def test_audit_pcm_wav(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "clean.wav", _tone())
    r = audit_audio_clipping(wav)
    assert r.decoder == "wave" and r.passed
    assert r.sample_rate_hz == SR
    clipped = _write_wav(tmp_path / "clip.wav", np.clip(_tone() * 4.0, -1.0, 1.0))
    assert not audit_audio_clipping(clipped).passed


def test_audit_stereo_wav(tmp_path: Path) -> None:
    stereo = np.stack([_tone(), _tone(0.3)], axis=1)
    r = audit_audio_clipping(_write_wav(tmp_path / "st.wav", stereo))
    assert r.channels == 2 and r.passed


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_audit_non_wav_via_ffmpeg_pipe(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "src.wav", np.clip(_tone() * 4.0, -1.0, 1.0))
    flac = tmp_path / "src.flac"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(wav), str(flac)],
        timeout=60, check=True,
    )
    r = audit_audio_clipping(flac)
    assert r.decoder == "ffmpeg"
    assert r.clipped_sample_count > 0 and not r.passed
    clean = _write_wav(tmp_path / "clean.wav", _tone())
    flac2 = tmp_path / "clean.flac"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(clean), str(flac2)],
        timeout=60, check=True,
    )
    r2 = audit_audio_clipping(flac2)
    assert r2.decoder == "ffmpeg" and r2.passed


def test_audit_float_wav_via_ffmpeg(tmp_path: Path) -> None:
    src = _write_wav(tmp_path / "s.wav", _tone())
    flt = tmp_path / "f.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-c:a", "pcm_f32le", str(flt)],
        timeout=60, check=True,
    )
    r = audit_audio_clipping(flt)
    assert r.decoder == "ffmpeg" and r.passed


def test_audit_missing_and_bad_files(tmp_path: Path) -> None:
    with pytest.raises(ac.AudioClippingError, match="not found"):
        audit_audio_clipping(tmp_path / "missing.wav")
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"not audio at all")
    with pytest.raises(ac.AudioClippingError):
        audit_audio_clipping(bad)
    noaudio = tmp_path / "v.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
         "color=c=black:s=32x32:d=0.2", str(noaudio)],
        timeout=60, check=True,
    )
    with pytest.raises(ac.AudioClippingError, match="no audio stream"):
        audit_audio_clipping(noaudio)


@pytest.mark.parametrize("kwargs", [{"decode_timeout_s": None}, {"probe_timeout_s": None},
                                    {"decode_timeout_s": 0}, {"probe_timeout_s": -5}])
def test_audit_rejects_bad_timeouts(tmp_path: Path, kwargs: dict) -> None:
    wav = _write_wav(tmp_path / "a.wav", _tone())
    with pytest.raises(ac.AudioClippingError):
        audit_audio_clipping(wav, **kwargs)


def test_audit_rejects_reserved_kwargs(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "a.wav", _tone())
    with pytest.raises(ac.AudioClippingError, match="cannot be overridden"):
        audit_audio_clipping(wav, decoder="x")


def test_report_paths_are_portable(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "abs.wav", _tone())
    r = audit_audio_clipping(wav.resolve())
    assert not Path(r.audio_path).is_absolute()
    assert r.audio_path.endswith("abs.wav")
    r2 = analyze_pcm_clipping(_tone(), SR, audio_path="clips/rel.wav")
    assert r2.audio_path == "clips/rel.wav"
    with pytest.raises(ac.AudioClippingError) as exc:
        audit_audio_clipping((tmp_path / "nope.wav").resolve())
    assert HOST not in str(exc.value)


def test_watchdog_and_timeout_structure() -> None:
    src = MODULE_PATH.read_text(encoding="utf-8")
    assert "threading.Timer" in src
    assert ".daemon = True" in src
    assert "finally:" in src and "watchdog.cancel()" in src
    assert "if proc.stdout is None:" in src
    tree = ast.parse(src)
    reap: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and "TimeoutExpired" in ast.dump(node.type or ast.Pass()):
            for stmt in node.body:
                for inner in ast.walk(stmt):
                    reap.add(id(inner))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("run", "wait", "communicate") and id(node) not in reap:
                kws = {k.arg: k.value for k in node.keywords}
                assert "timeout" in kws, ast.dump(node)
                v = kws["timeout"]
                assert not (isinstance(v, ast.Constant) and v.value is None)


def test_watchdog_kills_slow_child() -> None:
    proc = subprocess.Popen(["sleep", "30"])
    wd = ac._DeadlineWatchdog(proc, 0.2).start()
    try:
        rc = proc.wait(timeout=10)
    finally:
        wd.cancel()
    assert wd.expired and rc != 0


def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
        assert HOST not in text and HOME not in text


def test_no_private_or_retired_terms() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for term in hygiene.RETIRED_TERMS:
            assert term.lower() not in text.lower()


def test_module_imports_without_bytecode_side_effects() -> None:
    import sys

    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.qa.audio_clipping as m; print(len(m.__all__))"],
        capture_output=True, text=True, timeout=60, check=True, encoding="utf-8",
    )
    assert proc.stdout.strip() == "3"


def test_audio_path_outside_cwd_is_cwd_independent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav_dir = tmp_path / "media"
    wav_dir.mkdir()
    wav_file = wav_dir / "voice.wav"
    _write_wav(wav_file, _tone(), SR)

    cwd_a = tmp_path / "cwd_a"
    cwd_b = tmp_path / "cwd_b" / "nested"
    cwd_a.mkdir()
    cwd_b.mkdir(parents=True)

    monkeypatch.chdir(cwd_a)
    r_a = audit_audio_clipping(wav_file)
    monkeypatch.chdir(cwd_b)
    r_b = audit_audio_clipping(wav_file)

    assert r_a.audio_path == "voice.wav"
    assert r_b.audio_path == "voice.wav"
    assert r_a.to_dict() == r_b.to_dict()


def test_relative_parent_paths_normalize_to_file_name() -> None:
    assert ac._portable_path(Path("../../clip.wav")) == "clip.wav"
    assert ac._portable_path(Path("../clips/clip.wav")) == "clip.wav"
    r = analyze_pcm_clipping(_tone(), SR, audio_path="../../clip.wav")
    assert r.audio_path == "clip.wav"
