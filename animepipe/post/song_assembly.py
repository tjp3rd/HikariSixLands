"""Song-assembly mode for music videos (BUILD-WAVES section 3.4 W2-C; integration note C6).

``assemble_song`` builds one music-video assembly from shot clips, the master WAV
and the song sidecar:

  1. video-only concat: every clip's own audio is dropped; each cut is trimmed
     frame-exactly on the song's sample clock;
  2. the master WAV is laid once, from sample 0, as the only audio;
  3. one loudness pass on that master to -14 LUFS / -1.5 dBTP with the existing
     FFmpeg ``loudnorm`` filter (processor.LOUDNORM uses the same filter at -16);
  4. a cut list (``song_cut_list.json``) for Send to Filmora (W2-D), a
     StageReceipt-shaped receipt and an audit file.

Time authority is the absolute integer sample of the 48 kHz master. Cut
boundaries become frames once, with ``animepipe.lipsync.track.sample_to_frame``
(``round(sample / 48000 * fps)``).

The cut-list format (animepipe.song_cut_list, version 1) is a DRAFT contract,
pending the 3-way architecture lock at integration, before W2-F.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import wave
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from animepipe.cache.dag_cache import hash_bytes, hash_file
from animepipe.lipsync.animatic import AnimaticError, plan_animatic_cuts
from animepipe.lipsync.song_sidecar import load_song_sidecar
from animepipe.lipsync.stem_check import SAMPLE_RATE_HZ, SongSidecarError, inspect_wav
from animepipe.lipsync.track import sample_to_frame
from animepipe.lipsync.song_cuts import (
    CUT_KINDS as CUT_KINDS,
    SONG_FPS as SONG_FPS,
    SongAssemblyError as SongAssemblyError,
    _CUT_KEYS as _CUT_KEYS,
    _int as _int,
    validate_cuts as validate_cuts,
)
from animepipe.post.audio_mix import (
    LOUDNESS_TOLERANCE_LU,
    LUFS_FLOOR,
    MAX_PEAK_CORRECTIONS,
    TRUE_PEAK_SAFETY_DB,
)
from animepipe.post.loudness_presets import check_loudness_compliance, get_loudness_preset
from animepipe.post.processor import ENCODE, PostRecipeError, _now, _reject_unsafe_path, probe

SAMPLES_PER_FRAME = SAMPLE_RATE_HZ // SONG_FPS  # 2,000 at 48 kHz / 24 fps (PLAN-v3 section 4.11)
TARGET_LUFS = -14.0
TRUE_PEAK_CEILING_DBTP = -1.5
LOUDNESS_PRESET = "youtube"  # target_lufs -14.0, tolerance_lu 1.0 (loudness_presets.py:84-88)
CUT_LIST_FORMAT = "animepipe.song_cut_list"
CUT_LIST_VERSION = 1

CUT_LIST_NAME = "song_cut_list.json"
OUTPUT_NAME = "song_assembly.mp4"
MASTER_OUT_NAME = "song_master_normalized.wav"
RECEIPT_NAME = "song_assembly_receipt.json"
AUDIT_NAME = "song_assembly_audit.json"

_DET_AUDIO = ["-fflags", "+bitexact", "-flags:a", "+bitexact", "-map_metadata", "-1"]


def _rate(text: object) -> Fraction | None:
    try:
        num, den = str(text).split("/")
        if int(den) == 0:
            return None
        return Fraction(int(num), int(den))
    except (ValueError, AttributeError):
        return None


def _video_info(path: Path, label: str) -> dict[str, Any]:
    info = probe(path)
    streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not streams:
        raise SongAssemblyError(f"{label}: no video stream in {path.name}")
    vs = streams[0]
    r = _rate(vs.get("r_frame_rate"))
    a = _rate(vs.get("avg_frame_rate"))
    if r != Fraction(SONG_FPS) or a != Fraction(SONG_FPS):
        raise SongAssemblyError(
            f"{label}: {path.name} is not constant {SONG_FPS} fps "
            f"(r_frame_rate={vs.get('r_frame_rate')}, avg_frame_rate={vs.get('avg_frame_rate')})"
        )
    frames = vs.get("nb_read_frames")
    if frames is None or not str(frames).isdigit():
        raise SongAssemblyError(f"{label}: could not count frames in {path.name}")
    return {
        "width": int(vs["width"]),
        "height": int(vs["height"]),
        "frames": int(frames),
        "has_audio": any(s.get("codec_type") == "audio" for s in info.get("streams", [])),
    }


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=600)
    if proc.returncode != 0:
        raise SongAssemblyError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-2000:]}")


def measure_loudness(path: Path) -> tuple[float, float]:
    """Return ``(integrated_lufs, true_peak_dbtp)`` from the loudnorm analysis pass.

    Same measurement as ``animepipe.post.audio_mix._measure`` (audio_mix.py:175-205).
    """
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "loudnorm=print_format=json",
         "-f", "null", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, check=False,
    )
    text = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise SongAssemblyError(f"loudness measurement failed for {path.name}: {text.strip()[-2000:]}")
    start, end = text.rfind("{"), text.rfind("}")
    if start < 0 or end < start:
        raise SongAssemblyError(f"loudness measurement produced no JSON for {path.name}")
    try:
        data = json.loads(text[start:end + 1])
        raw_i, raw_tp = str(data["input_i"]), str(data["input_tp"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise SongAssemblyError(f"loudness measurement JSON unreadable for {path.name}") from exc

    def parse(raw: str) -> float:
        if "inf" in raw.lower() or "nan" in raw.lower():
            return LUFS_FLOOR
        return float(raw)

    return parse(raw_i), parse(raw_tp)


LOUDNORM_SONG = "loudnorm=I=-14:TP=-1.5:LRA=11"  # processor.LOUDNORM with I=-14 (processor.py:30)


def normalize_master_loudness(master: Path, dest: Path) -> dict[str, Any]:
    """One loudness pass on the master to TARGET_LUFS / TRUE_PEAK_CEILING_DBTP.

    Uses the existing FFmpeg ``loudnorm`` filter, the same filter PostRecipe uses
    per shot (processor.py:30, :510-511), with I=-14. loudnorm works internally at
    192 kHz, so the result is resampled back to 48 kHz. If resampling lifts the true
    peak above the ceiling, the peak correction of ``mix_audio_stems``
    (audio_mix.py:439-443) trims the gain, at most MAX_PEAK_CORRECTIONS times.
    Sample rate, channel count and sample count are preserved.
    """
    master, dest = Path(master), Path(dest)
    src = inspect_wav(master, "master_audio")
    pre_i, pre_tp = measure_loudness(master)
    common = ["-map", "0:a:0", "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE_HZ), "-ac", str(src.channels),
              *_DET_AUDIO, "-bitexact"]
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(master),
          "-af", f"{LOUDNORM_SONG},aresample={SAMPLE_RATE_HZ}", *common, str(dest)])
    renders = 1
    trim_db = 0.0
    out_i, out_tp = measure_loudness(dest)
    for _ in range(MAX_PEAK_CORRECTIONS):
        if out_tp <= TRUE_PEAK_CEILING_DBTP or out_tp <= LUFS_FLOOR:
            break
        step = (out_tp - TRUE_PEAK_CEILING_DBTP) + TRUE_PEAK_SAFETY_DB
        trim_db -= step
        _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(dest),
              "-af", f"volume={-step:.6f}dB", *common, str(dest) + ".trim.wav"])
        Path(str(dest) + ".trim.wav").replace(dest)
        renders += 1
        out_i, out_tp = measure_loudness(dest)
    out = inspect_wav(dest, "normalized_master")
    if out.sample_count != src.sample_count or out.channels != src.channels:
        raise SongAssemblyError(
            f"loudness pass changed the master: {src.sample_count} samples/{src.channels} ch -> "
            f"{out.sample_count} samples/{out.channels} ch"
        )
    preset = get_loudness_preset(LOUDNESS_PRESET)
    compliance = check_loudness_compliance(LOUDNESS_PRESET, integrated_lufs=out_i, true_peak_dbtp=out_tp)
    return {
        "method": f"ffmpeg {LOUDNORM_SONG} + aresample={SAMPLE_RATE_HZ}, then true-peak trim if needed",
        "target_lufs": TARGET_LUFS,
        "true_peak_ceiling_dbtp": TRUE_PEAK_CEILING_DBTP,
        "tolerance_lu": preset.tolerance_lu,
        "tolerance_source": (
            f"loudness_presets preset '{LOUDNESS_PRESET}' tolerance_lu; "
            f"audio_mix.LOUDNESS_TOLERANCE_LU={LOUDNESS_TOLERANCE_LU}"
        ),
        "input_integrated_lufs": pre_i,
        "input_true_peak_dbtp": pre_tp,
        "peak_trim_db": round(trim_db, 6),
        "renders": renders,
        "output_integrated_lufs": out_i,
        "output_true_peak_dbtp": out_tp,
        "passed_loudness": bool(abs(out_i - TARGET_LUFS) <= preset.tolerance_lu),
        "passed_true_peak": bool(out_tp <= TRUE_PEAK_CEILING_DBTP),
        "preset_compliance": compliance.to_dict(),
        "sample_count": out.sample_count,
        "channels": out.channels,
    }


def _decode_pcm(path: Path, channels: int) -> np.ndarray:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s16le",
         "-acodec", "pcm_s16le", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600,
    )
    if proc.returncode != 0:
        raise SongAssemblyError(f"could not decode audio of {path.name}")
    data = np.frombuffer(proc.stdout, dtype="<i2")
    if data.size % channels:
        raise SongAssemblyError(f"decoded audio of {path.name} is not aligned to {channels} channels")
    return data.reshape(-1, channels)


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        if w.getsampwidth() != 2:
            raise SongAssemblyError(f"{path.name}: expected 16-bit PCM for the sample comparison")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.reshape(-1, ch)


def _resolve(base: Path, value: object, label: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value):
        raise SongAssemblyError(f"{label}: expected a non-empty path")
    p = Path(value)
    return p if p.is_absolute() else base / p


def _rel(path: Path, base: Path) -> str:
    return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()


def assemble_song(
    cuts: Sequence[Mapping[str, Any]],
    master_wav: str | Path,
    sidecar_path: str | Path,
    output_dir: str | Path,
    *,
    base_dir: str | Path | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    """Assemble a music video: video-only concat, master WAV from sample 0, one loudness pass.

    ``cuts`` lists every cut in song order. Relative clip paths resolve against
    ``base_dir`` (default: the sidecar's directory). Returns the StageReceipt-shaped
    receipt (also written to ``song_assembly_receipt.json``).
    """
    sidecar_path = Path(sidecar_path)
    master_wav = Path(master_wav)
    output_dir = Path(output_dir)
    for p, label in ((sidecar_path, "sidecar_path"), (master_wav, "master_wav"), (output_dir, "output_dir")):
        try:
            _reject_unsafe_path(p, label)
        except PostRecipeError as exc:
            raise SongAssemblyError(str(exc)) from exc
    base = Path(base_dir) if base_dir is not None else sidecar_path.parent

    try:
        sidecar = load_song_sidecar(sidecar_path)
        master = inspect_wav(master_wav, "master_audio")
    except SongSidecarError as exc:
        raise SongAssemblyError(str(exc)) from exc
    sidecar_master = _resolve(sidecar_path.parent, sidecar["master_audio"]["path"], "sidecar master_audio.path")
    master_sha = hash_file(master_wav)
    if sidecar["master_audio"]["sha256"] != master_sha:
        raise SongAssemblyError("master WAV sha256 does not match sidecar master_audio.sha256")
    if not sidecar_master.is_file() or hash_file(sidecar_master) != master_sha:
        raise SongAssemblyError("sidecar master_audio.path does not point to the same master audio")
    total = master.sample_count
    declared = sidecar["master_audio"].get("sample_count")
    if declared is not None and declared != total:
        raise SongAssemblyError(f"sidecar master_audio.sample_count {declared} != master samples {total}")
    if master.sample_width != 2:
        raise SongAssemblyError("master WAV must be 16-bit PCM for song assembly")

    checked = validate_cuts(cuts, total)
    story = {c["clip_id"]: c for c in sidecar.get("story_clips", [])}

    resolved: list[dict[str, Any]] = []
    for cut in checked:
        clip = _resolve(base, cut["clip"], f"{cut['cut_id']}.clip")
        try:
            _reject_unsafe_path(clip, f"{cut['cut_id']}.clip")
        except PostRecipeError as exc:
            raise SongAssemblyError(str(exc)) from exc
        if not clip.is_file():
            raise SongAssemblyError(f"{cut['cut_id']}: clip not found: {clip.name}")
        sha = hash_file(clip)
        if cut["kind"] == "story_intercut":
            rec = story.get(cut["cut_id"])
            if rec is None:
                raise SongAssemblyError(f"{cut['cut_id']}: story intercut is not listed in sidecar story_clips")
            if rec["sha256"] != sha:
                raise SongAssemblyError(f"{cut['cut_id']}: story clip sha256 does not match sidecar story_clips")
        start_f = sample_to_frame(cut["start_sample"], SONG_FPS)
        end_f = sample_to_frame(cut["end_sample"], SONG_FPS)
        n = end_f - start_f
        if n < 1:
            raise SongAssemblyError(f"{cut['cut_id']}: cut is shorter than one frame after rounding")
        info = _video_info(clip, cut["cut_id"])
        if info["frames"] - cut["source_in_frame"] < n:
            raise SongAssemblyError(
                f"{cut['cut_id']}: clip too short ({info['frames'] - cut['source_in_frame']} frames "
                f"available from source_in_frame {cut['source_in_frame']}, {n} needed)"
            )
        resolved.append({**cut, "clip_path": clip, "sha256": sha, "start_frame": start_f,
                         "end_frame": end_f, "frames": n, "info": info})

    out_w = _int(width, "width", 2) if width is not None else resolved[0]["info"]["width"]
    out_h = _int(height, "height", 2) if height is not None else resolved[0]["info"]["height"]
    if out_w % 2 or out_h % 2:
        raise SongAssemblyError("output width and height must be even for yuv420p")

    output_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = output_dir / "song_parts"
    if parts_dir.exists():
        shutil.rmtree(parts_dir)
    parts_dir.mkdir()

    parts: list[Path] = []
    for i, cut in enumerate(resolved):
        dst = parts_dir / f"cut_{i:04d}.mp4"
        src_in = cut["source_in_frame"]
        vf = (f"scale={out_w}:{out_h}:flags=lanczos,setsar=1,format=yuv420p,"
              f"trim=start_frame={src_in}:end_frame={src_in + cut['frames']},setpts=PTS-STARTPTS")
        _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(cut["clip_path"]), "-map", "0:v:0", "-an",
              "-vf", vf, "-frames:v", str(cut["frames"]), "-r", str(SONG_FPS), "-fps_mode", "cfr",
              *ENCODE, str(dst)])
        got = _video_info(dst, cut["cut_id"])
        if got["frames"] != cut["frames"] or got["has_audio"]:
            raise SongAssemblyError(
                f"{cut['cut_id']}: normalized part has {got['frames']} frames, expected {cut['frames']}"
            )
        parts.append(dst)

    list_path = parts_dir / "concat_list.txt"
    list_path.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    video_only = parts_dir / "video_only.mp4"
    _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_path),
          "-map", "0:v:0", "-an", "-c", "copy", "-map_metadata", "-1", str(video_only)])

    normalized = output_dir / MASTER_OUT_NAME
    loudness = normalize_master_loudness(master_wav, normalized)

    output = output_dir / OUTPUT_NAME
    _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(video_only), "-i", str(normalized),
          "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "pcm_s16le",
          "-fflags", "+bitexact", "-map_metadata", "-1", str(output)])

    errors: list[str] = []
    total_frames = sample_to_frame(total, SONG_FPS)
    out_info = _video_info(output, "song_assembly")
    if out_info["frames"] != total_frames:
        errors.append(f"output has {out_info['frames']} frames, timeline has {total_frames}")
    decoded = _decode_pcm(output, master.channels)
    if decoded.shape[0] != total:
        errors.append(f"output audio has {decoded.shape[0]} samples, master has {total}")
    frames_samples = out_info["frames"] * SAMPLES_PER_FRAME
    if not (frames_samples - SAMPLES_PER_FRAME < total <= frames_samples + SAMPLES_PER_FRAME):
        errors.append(
            f"master {total} samples is not {SAMPLES_PER_FRAME} samples per frame for {out_info['frames']} frames"
        )
    norm_pcm = _read_wav(normalized)
    same = decoded.shape == norm_pcm.shape and bool(np.array_equal(decoded, norm_pcm))
    if not same:
        errors.append("output audio samples differ from the normalized master")
    if not loudness["passed_loudness"]:
        errors.append(
            f"loudness {loudness['output_integrated_lufs']} LUFS is outside "
            f"{TARGET_LUFS} +/- {loudness['tolerance_lu']} LU"
        )
    if not loudness["passed_true_peak"]:
        errors.append(f"true peak {loudness['output_true_peak_dbtp']} dBTP exceeds {TRUE_PEAK_CEILING_DBTP} dBTP")

    cut_list = {
        "format": CUT_LIST_FORMAT,
        "format_version": CUT_LIST_VERSION,
        "fps": SONG_FPS,
        "sample_rate_hz": SAMPLE_RATE_HZ,
        "samples_per_frame": SAMPLES_PER_FRAME,
        "rounding": "frame = round(sample / sample_rate_hz * fps), ties to even (lipsync.track.sample_to_frame)",
        "width": out_w,
        "height": out_h,
        "total_samples": total,
        "total_frames": total_frames,
        "master_audio": {"path": _rel(master_wav, output_dir), "sha256": master_sha,
                         "sample_count": total, "channels": master.channels},
        "normalized_master": {"path": MASTER_OUT_NAME, "sha256": hash_file(normalized)},
        "sidecar": {"path": _rel(sidecar_path, output_dir), "sha256": hash_file(sidecar_path),
                    "sidecar_id": sidecar["sidecar_id"]},
        "cuts": [
            {
                "index": i,
                "cut_id": c["cut_id"],
                "kind": c["kind"],
                "clip": _rel(c["clip_path"], output_dir),
                "clip_sha256": c["sha256"],
                "source_in_frame": c["source_in_frame"],
                "source_out_frame": c["source_in_frame"] + c["frames"],
                "start_sample": c["start_sample"],
                "end_sample": c["end_sample"],
                "record_start_frame": c["start_frame"],
                "record_end_frame": c["end_frame"],
                "frames": c["frames"],
                "lip_sync_enabled": c["lip_sync_enabled"],
                "clip_audio": "dropped",
            }
            for i, c in enumerate(resolved)
        ],
    }
    cut_list_path = output_dir / CUT_LIST_NAME
    cut_list_path.write_text(json.dumps(cut_list, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    audit = {
        "loudness": loudness,
        "checks": {
            "output_frames": out_info["frames"],
            "timeline_frames": total_frames,
            "output_audio_samples": int(decoded.shape[0]),
            "master_samples": total,
            "samples_per_frame": SAMPLES_PER_FRAME,
            "output_audio_equals_normalized_master": same,
        },
        "post_loudnorm_forced_off": True,
        "errors": errors,
    }
    audit_path = output_dir / AUDIT_NAME
    audit_path.write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    receipt = {
        "shot_id": "song_assembly",
        "stage": "song_assembly",
        "input_hash": hash_bytes(b"".join(
            [master_sha.encode(), hash_file(sidecar_path).encode(), *(c["sha256"].encode() for c in resolved)]
        )),
        "output_paths": [str(output), str(cut_list_path), str(normalized), str(audit_path)],
        "output_hashes": [hash_file(p) for p in (output, cut_list_path, normalized, audit_path)],
        "stochastic": False,
        "passed": not errors,
        "errors": errors,
        "cost_usd": 0.0,
        "timestamp_utc": _now(),
    }
    (output_dir / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def build_song_animatic(
    shots: Sequence[Mapping[str, Any]],
    intercuts: Sequence[Mapping[str, Any]],
    master_wav: str | Path,
    sidecar_path: str | Path,
    output_dir: str | Path,
    *,
    base_dir: str | Path | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    """Plan and render the full-song animatic; returns the song-assembly receipt.

    Shot clip paths resolve against ``base_dir`` (default: the sidecar directory).
    Story clip paths come from the sidecar and resolve against its directory.
    """
    sidecar_path = Path(sidecar_path)
    try:
        sidecar = load_song_sidecar(sidecar_path)
        master = inspect_wav(Path(master_wav), "master_audio")
    except SongSidecarError as exc:
        raise AnimaticError(str(exc)) from exc
    story = {c["clip_id"]: c for c in sidecar.get("story_clips", [])}
    base = Path(base_dir) if base_dir is not None else sidecar_path.parent
    shots_abs = []
    for shot in shots:
        s = dict(shot)
        if isinstance(s.get("clip"), (str, Path)) and not Path(s["clip"]).is_absolute():
            s["clip"] = str(base / s["clip"])
        shots_abs.append(s)
    story_abs = {
        cid: {**rec, "path": str(rec["path"] if Path(rec["path"]).is_absolute() else sidecar_path.parent / rec["path"])}
        for cid, rec in story.items()
    }
    cuts = plan_animatic_cuts(shots_abs, intercuts, story_abs, master.sample_count)
    return assemble_song(cuts, master_wav, sidecar_path, output_dir, width=width, height=height)


__all__ = [
    "build_song_animatic",
    "CUT_LIST_FORMAT",
    "CUT_LIST_VERSION",
    "SAMPLES_PER_FRAME",
    "SONG_FPS",
    "TARGET_LUFS",
    "TRUE_PEAK_CEILING_DBTP",
    "SongAssemblyError",
    "assemble_song",
    "measure_loudness",
    "normalize_master_loudness",
    "validate_cuts",
]
