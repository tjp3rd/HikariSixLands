"""PostRecipe: deterministic shared finishing pass (ffmpeg + numpy + Pillow, no cv2).

Locked stage order:
  a. decode frames (strip AI audio when post.strip_ai_audio)
  b. duplicate-frame cleanup (leading/trailing accidental stuck frames only)
  c. temporal punch at native resolution (hit_stop, impact_flash)
  d. upscale pass (none | ffmpeg_lanczos)
  e. final unifying finish (camera_shake, grade, audio mux with loudnorm)
  f. automated ffprobe verification
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image

from animepipe.cache.dag_cache import hash_bytes, hash_file
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

GRADE_ELDEN = "eq=contrast=1.08:saturation=0.88:brightness=-0.03,colorbalance=rs=0.03:gs=0.01:bs=-0.04"
UPSCALE_LANCZOS = "scale=1920:1080:flags=lanczos,unsharp=5:5:0.5:5:5:0.0"
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
          "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
          "-fflags", "+bitexact", "-flags:v", "+bitexact", "-map_metadata", "-1"]


class PostRecipeError(RuntimeError):
    pass


_ABS_PATH_RE = re.compile(r"""(?<![\w.:])/(?:[^\s'"/]+/)*([^\s'"/:]*)""")


def _sanitize_paths(text: str) -> str:
    """Replace absolute host paths in tool output with their basenames."""
    return _ABS_PATH_RE.sub(lambda m: m.group(1) or (m.group(0).rstrip('/').rsplit('/', 1)[-1] or '/'), text)


def _ff_arg(path: Path | str) -> str:
    """Return an ffmpeg/ffprobe-safe path argument (dash-prefixed names get './')."""
    text = str(path)
    if text.startswith("-"):
        return "./" + text
    return text


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300)
    if proc.returncode != 0:
        detail = _sanitize_paths(" ".join(cmd)) + "\n" + _sanitize_paths(proc.stderr[-2000:])
        raise PostRecipeError(f"command failed ({proc.returncode}): {detail}")
    return proc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def probe(path: Path) -> dict:
    proc = _run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format",
                 "-of", "json", _ff_arg(path)])
    return json.loads(proc.stdout)


def _video_stream(info: dict) -> dict | None:
    for s in info.get("streams", []):
        if s.get("codec_type") == "video":
            return s
    return None


def _fps_of(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        val = stream.get(key, "0/0")
        try:
            num, den = val.split("/")
            if float(den) != 0 and float(num) != 0:
                return float(num) / float(den)
        except (ValueError, AttributeError):
            continue
    raise PostRecipeError("could not determine fps")


def _load(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def _save(arr: np.ndarray, path: Path) -> None:
    Image.fromarray(arr, mode="RGB").save(path, format="PNG", compress_level=6)


def _write_seq(frames: list[np.ndarray], d: Path) -> None:
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for i, f in enumerate(frames):
        _save(f, d / f"f_{i:06d}.png")


def _read_seq(d: Path) -> list[np.ndarray]:
    return [_load(p) for p in sorted(d.glob("f_*.png"))]


def _frame_index(timestamp_s: float, fps: float, n: int, label: str) -> int:
    idx = int(math.floor(timestamp_s * fps + 1e-6))
    if idx < 0 or idx >= n:
        raise PostRecipeError(f"{label}.timestamp_s={timestamp_s} maps to frame {idx}, outside 0..{n - 1}")
    return idx


# Lossy codecs (H.264) make "identical" source frames differ by a few levels, so
# duplicate detection uses a small fixed tolerance instead of exact equality.
DUP_MEAN_ABS_TOL = 0.5
DUP_MAX_ABS_TOL = 8


def _near_equal(a: np.ndarray, b: np.ndarray) -> bool:
    d = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return bool(d.mean() <= DUP_MEAN_ABS_TOL and d.max() <= DUP_MAX_ABS_TOL)


def _dedup_edges(frames: list[np.ndarray]) -> tuple[list[np.ndarray], dict]:
    """Drop accidental identical leading/trailing duplicates; keep one copy of each.

    Interior repeats (intentional cadence holds such as on_2s/on_3s) are never touched,
    and hit_stop is applied after this step, so intentional holds survive.
    """
    start, end = 0, len(frames)
    while end - start > 1 and _near_equal(frames[start], frames[start + 1]):
        start += 1
    while end - start > 1 and _near_equal(frames[end - 1], frames[end - 2]):
        end -= 1
    return frames[start:end], {"leading_dropped": start, "trailing_dropped": len(frames) - end}


def _silhouette(frame: np.ndarray) -> np.ndarray:
    lum = frame.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    thresh = float(np.median(lum))
    mask = lum < thresh  # dark shapes become the bright silhouette
    out = np.where(mask[..., None], 255, 0).astype(np.uint8)
    return np.repeat(out, 3, axis=2) if out.shape[2] == 1 else out


def _camera_shake(frames: list[np.ndarray], cfg: dict) -> list[np.ndarray]:
    max_shake = float(cfg["max_shake_px"])
    margin = float(cfg["crop_margin_px"])
    if margin < max_shake:
        raise PostRecipeError(f"camera_shake.crop_margin_px ({margin}) < max_shake_px ({max_shake})")
    m = int(math.ceil(margin))
    rng = np.random.default_rng(int(cfg["seed"]))
    angle = float(rng.uniform(0.0, 2.0 * math.pi))
    phase = float(rng.uniform(0.0, 2.0 * math.pi))
    freq = float(rng.uniform(1.5, 3.0))
    direction = np.array([math.cos(angle), math.sin(angle)])
    n = len(frames)
    h, w = frames[0].shape[:2]
    out = []
    for i, f in enumerate(frames):
        decay = math.exp(-3.0 * i / max(n - 1, 1))
        osc = math.sin(2.0 * math.pi * freq * i / max(n - 1, 1) * 2.0 + phase)
        mag = max_shake * decay * osc
        dx = int(round(mag * direction[0]))
        dy = int(round(mag * direction[1]))
        dx = max(-m, min(m, dx))
        dy = max(-m, min(m, dy))
        if m == 0:
            out.append(f)
            continue
        big = np.asarray(Image.fromarray(f).resize((w + 2 * m, h + 2 * m), Image.Resampling.LANCZOS))
        x0, y0 = m + dx, m + dy
        out.append(np.ascontiguousarray(big[y0:y0 + h, x0:x0 + w]))
    return out


def _encode(seq_dir: Path, fps: float, vf: str | None, audio: Path | None, audio_filter: str | None,
            keep_source_audio: Path | None, dest: Path, duration_s: float) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-framerate", f"{fps:.6f}", "-i", str(seq_dir / "f_%06d.png")]
    if audio is not None:
        cmd += ["-i", str(audio)]
    elif keep_source_audio is not None:
        cmd += ["-i", str(keep_source_audio)]
    cmd += ["-map", "0:v:0"]
    if vf:
        cmd += ["-vf", vf]
    if audio is not None or keep_source_audio is not None:
        cmd += ["-map", "1:a:0"]
        if audio_filter:
            cmd += ["-af", audio_filter]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{duration_s:.6f}"]
    else:
        cmd += ["-an"]
    cmd += ENCODE + [str(dest)]
    _run(cmd)


def _verify(path: Path, expected_w: int, expected_h: int, expect_audio: bool | None) -> dict:
    errors: list[str] = []
    if not path.exists() or path.stat().st_size == 0:
        return {"passed": False, "errors": [f"output missing or empty: {path}"]}
    info = probe(path)
    vs = _video_stream(info)
    duration = float(info.get("format", {}).get("duration", 0) or 0)
    frames = 0
    if vs is None:
        errors.append("no video stream")
    else:
        frames = int(vs.get("nb_read_frames", 0) or 0)
        if frames <= 0:
            errors.append("zero frames")
        if int(vs.get("width", 0)) != expected_w or int(vs.get("height", 0)) != expected_h:
            errors.append(f"resolution {vs.get('width')}x{vs.get('height')} != expected {expected_w}x{expected_h}")
    if duration <= 0:
        errors.append("duration <= 0")
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    if expect_audio is True and not has_audio:
        errors.append("expected audio stream missing")
    if expect_audio is False and has_audio:
        errors.append("unexpected audio stream present")
    return {"passed": not errors, "errors": errors, "duration_s": duration, "frames": frames,
            "width": vs.get("width") if vs else None, "height": vs.get("height") if vs else None,
            "has_audio": has_audio}



DEFAULT_HEAD_TRIM_PAD_S = 1.0


def _safe_name(path: Path | str) -> str:
    name = Path(str(path)).name
    return name if name else "<path>"


def _reject_unsafe_path(path: Path | str, label: str) -> Path:
    """Reject '..' segments and symlinks in the path or any parent component."""
    p = Path(path)
    if ".." in p.parts:
        raise PostRecipeError(f"{label} must not contain '..' segments: {_safe_name(p)}")
    probe_path = p if p.is_absolute() else Path.cwd() / p
    for component in (probe_path, *probe_path.parents):
        if component.is_symlink():
            raise PostRecipeError(f"{label} must not traverse a symlink ({_safe_name(component)})")
    return p


def _portable_output_path(path: Path | str) -> str:
    """Keep caller-relative output paths; reduce absolute host paths to the basename."""
    p = Path(path)
    return p.as_posix() if not p.is_absolute() else _safe_name(p)


def _positive_seconds(value: object, label: str) -> float:
    """Validate a finite seconds value > 0 (rejects bool, None, strings, NaN/Inf, overflow)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PostRecipeError(f"{label} must be a positive finite number, got {type(value).__name__}")
    try:
        num = float(value)
    except (OverflowError, ValueError) as exc:
        raise PostRecipeError(f"{label} is out of range") from exc
    if not math.isfinite(num) or num <= 0:
        raise PostRecipeError(f"{label} must be a positive finite number")
    return num


def _strict_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise PostRecipeError(f"{label} must be a boolean, got {type(value).__name__}")
    return value


def trim_reference_board_head(
    input_video: Path | str,
    output_video: Path | str,
    *,
    head_trim_required: bool = True,
    pad_s: float = DEFAULT_HEAD_TRIM_PAD_S,
    trim_s: float | None = None,
) -> dict:
    """Deterministically trim the padded Reference Board head before PostRecipe.

    * When ``head_trim_required`` is ``False``, copies ``input_video`` to
      ``output_video`` unchanged (no-op passthrough).
    * When ``head_trim_required`` is ``True``, cuts ``trim_s`` (or ``pad_s``,
      default ``+1.0s``) using a frame-accurate FFmpeg ``trim`` pass.
    * Fails closed on missing input, non-bool flags, invalid pad/trim, trim >=
      clip duration, and symlink / ``..`` traversal on input or output.
    """
    head_trim_required = _strict_bool(head_trim_required, "head_trim_required")
    src = _reject_unsafe_path(input_video, "input_video")
    dst = _reject_unsafe_path(output_video, "output_video")
    if not src.is_file():
        raise PostRecipeError(f"input video not found: {_safe_name(src)}")
    if dst.exists() and not dst.is_file():
        raise PostRecipeError(f"output_video is not a regular file: {_safe_name(dst)}")
    pad = _positive_seconds(pad_s, "pad_s")
    if trim_s is not None:
        _positive_seconds(trim_s, "trim_s")

    src = Path(_ff_arg(src))
    src_info = probe(src)
    vs = _video_stream(src_info)
    if vs is None:
        raise PostRecipeError("input has no video stream")
    fps = _fps_of(vs)
    src_dur = float(src_info.get("format", {}).get("duration", 0) or 0)
    total_frames = int(vs.get("nb_read_frames", 0) or 0)
    if src_dur <= 0 or total_frames <= 0:
        raise PostRecipeError("input video has zero duration or frames")

    portable_out = _portable_output_path(output_video)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not head_trim_required:
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        return {
            "trimmed": False,
            "head_trim_required": False,
            "pad_s": pad,
            "trim_s": 0.0,
            "cut_frames": 0,
            "input_duration_s": round(src_dur, 6),
            "output_duration_s": round(src_dur, 6),
            "output_frames": total_frames,
            "output_path": portable_out,
        }

    cut_s = pad if trim_s is None else float(trim_s)
    cut_frames = int(round(cut_s * fps))
    if cut_s >= src_dur or cut_frames >= total_frames:
        raise PostRecipeError(
            f"head trim {cut_s:.3f}s ({cut_frames} frames) >= clip duration {src_dur:.3f}s ({total_frames} frames)"
        )
    if cut_frames <= 0:
        raise PostRecipeError(f"head trim {cut_s:.6f}s rounds to 0 frames at {fps:.3f} fps")

    actual_cut_s = cut_frames / fps
    has_audio = any(s.get("codec_type") == "audio" for s in src_info.get("streams", []))
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", _ff_arg(src), "-map", "0:v:0",
           "-vf", f"trim=start_frame={cut_frames},setpts=PTS-STARTPTS"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", f"atrim=start={actual_cut_s:.6f},asetpts=PTS-STARTPTS",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-an"]
    cmd += ENCODE + [_ff_arg(dst)]
    _run(cmd)

    out_info = probe(dst)
    out_vs = _video_stream(out_info)
    out_dur = float(out_info.get("format", {}).get("duration", 0) or 0)
    out_frames = int(out_vs.get("nb_read_frames", 0) or 0) if out_vs else 0
    if out_frames <= 0 or out_dur <= 0:
        raise PostRecipeError("head-trimmed output has zero frames or duration")
    return {
        "trimmed": True,
        "head_trim_required": True,
        "pad_s": pad,
        "trim_s": round(actual_cut_s, 6),
        "cut_frames": cut_frames,
        "input_duration_s": round(src_dur, 6),
        "output_duration_s": round(out_dur, 6),
        "output_frames": out_frames,
        "output_path": portable_out,
    }


def is_music_video_shot(contract: dict) -> bool:
    """True for a song/music-video shot, using existing ShotContract lip_sync fields.

    A shot is a music-video shot when lip_sync.mode is "sing" or when
    lip_sync.song_sidecar_ref names its song. lip_sync.mode "dialogue" is never
    a music-video shot and keeps per-shot post.loudnorm. No loudness change is
    forced for a lip_sync block that marks neither. Song-assembly mode normalizes
    the assembled master once (integration note C6), so per-shot post.loudnorm is
    forced off for music-video shots, including story intercuts that reference
    the song sidecar with lip_sync.enabled false.
    """
    lip = contract.get("lip_sync")
    if not isinstance(lip, dict):
        return False
    if lip.get("mode") == "dialogue":
        return False
    sidecar = lip.get("song_sidecar_ref")
    return lip.get("mode") == "sing" or (isinstance(sidecar, str) and bool(sidecar))


def apply_post_recipe(input_video: Path, contract: dict, output_dir: Path) -> dict:
    input_video = Path(input_video)
    output_dir = Path(output_dir)
    post = contract.get("post") or {}
    shot_id = contract.get("shot_id", "unknown")
    stages: list[str] = []
    errors: list[str] = []
    audit: dict = {}

    _reject_unsafe_path(input_video, "input_video")
    _reject_unsafe_path(output_dir, "output_dir")
    if not input_video.is_file():
        raise PostRecipeError(f"input video not found: {_safe_name(input_video)}")
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="postrecipe_", dir=output_dir) as tmp:
        tmpd = Path(tmp)
        active_input = input_video
        bp_cfg = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
        rb_present = isinstance(bp_cfg.get("reference_board"), dict)
        rb_cfg = bp_cfg["reference_board"] if rb_present else {}
        # reference_board.head_trim_required defaults to true (shot_contract schema default).
        if rb_present:
            head_trim_req = _strict_bool(rb_cfg.get("head_trim_required", True), "head_trim_required")
        elif "head_trim_required" in post:
            head_trim_req = _strict_bool(post["head_trim_required"], "head_trim_required")
        else:
            head_trim_req = False
        if "head_trim_required" in post and rb_present:
            head_trim_req = head_trim_req or _strict_bool(post["head_trim_required"], "head_trim_required")
        if head_trim_req:
            pad_s = post.get("head_trim_pad_s", rb_cfg.get("head_trim_pad_s", DEFAULT_HEAD_TRIM_PAD_S))
            trimmed_path = tmpd / "head_trimmed.mp4"
            audit["reference_board_head_trim"] = trim_reference_board_head(
                input_video, trimmed_path, head_trim_required=True, pad_s=pad_s
            )
            # Keep the audit path portable: relative to output_dir, never a temp host path.
            audit["reference_board_head_trim"]["output_path"] = "head_trimmed.mp4"
            stages.append("a0_trim_reference_board_head")
            active_input = trimmed_path
        src_info = probe(active_input)
        vs = _video_stream(src_info)
        if vs is None:
            raise PostRecipeError("input has no video stream")
        fps = _fps_of(vs)
        src_has_audio = any(s.get("codec_type") == "audio" for s in src_info.get("streams", []))

        # a. decode frames; AI audio is never carried into the frame sequence.
        dec = tmpd / "decoded"
        dec.mkdir()
        _run(["ffmpeg", "-y", "-v", "error", "-i", str(active_input), "-map", "0:v:0",
              "-fps_mode", "passthrough", "-start_number", "0", str(dec / "f_%06d.png")])
        frames = _read_seq(dec)
        if not frames:
            raise PostRecipeError("decoded zero frames")
        strip = bool(post.get("strip_ai_audio", True))
        stages.append("a_decode_strip_ai_audio" if strip else "a_decode")
        native_h, native_w = frames[0].shape[:2]

        # b. duplicate-frame cleanup
        if post.get("dedup_frames", False):
            frames, audit["dedup"] = _dedup_edges(frames)
            stages.append("b_dedup_frames")

        # c. temporal punch at native resolution
        punch_frames = frames
        hit = post.get("hit_stop")
        hit_idx = None
        if hit:
            hold = int(hit["hold_frames"])
            if hold not in (2, 3):
                raise PostRecipeError(f"hit_stop.hold_frames must be 2 or 3, got {hold}")
            hit_idx = _frame_index(float(hit["timestamp_s"]), fps, len(punch_frames), "hit_stop")
            contact = punch_frames[hit_idx]
            punch_frames = punch_frames[: hit_idx + 1] + [contact.copy() for _ in range(hold)] + punch_frames[hit_idx + 1:]
            audit["hit_stop"] = {"frame": hit_idx, "hold_frames": hold}
        flash = post.get("impact_flash")
        if flash:
            f_idx = _frame_index(float(flash["timestamp_s"]), fps, len(frames), "impact_flash")
            if hit_idx is not None and f_idx > hit_idx:
                f_idx += int(hit["hold_frames"])
            punch_frames[f_idx] = _silhouette(punch_frames[f_idx])
            audit["impact_flash"] = {"frame": f_idx}
        frames = punch_frames
        if hit or flash:
            stages.append("c_temporal_punch")

        # d. upscale pass
        upscale = post.get("upscale", "none")
        seq = tmpd / "punch"
        _write_seq(frames, seq)
        vf_parts: list[str] = []
        if upscale == "none":
            target_w, target_h = native_w, native_h
        elif upscale == "ffmpeg_lanczos":
            vf_parts.append(UPSCALE_LANCZOS)
            target_w, target_h = 1920, 1080
            stages.append("d_upscale_ffmpeg_lanczos")
        else:
            raise PostRecipeError(f"upscale '{upscale}' is not supported in v0 (allowed: none, ffmpeg_lanczos)")

        # e. final unifying finish
        shake = post.get("camera_shake")
        if shake:
            if upscale == "ffmpeg_lanczos":
                up = tmpd / "upscaled"
                up.mkdir()
                _run(["ffmpeg", "-y", "-v", "error", "-framerate", f"{fps:.6f}", "-i", str(seq / "f_%06d.png"),
                      "-vf", UPSCALE_LANCZOS, "-start_number", "0", str(up / "f_%06d.png")])
                frames = _read_seq(up)
                vf_parts = []
            else:
                frames = _read_seq(seq)
            frames = _camera_shake(frames, shake)
            seq = tmpd / "shaken"
            _write_seq(frames, seq)
            stages.append("e_camera_shake")

        grade = post.get("grade", "none")
        if grade == "elden_dark_fantasy":
            vf_parts.append(GRADE_ELDEN)
            stages.append("e_grade_elden_dark_fantasy")
        elif grade != "none":
            raise PostRecipeError(f"unknown grade '{grade}'")

        audio_cfg = contract.get("audio") or {}
        audio_path = Path(audio_cfg["path"]) if audio_cfg.get("path") else None
        audio_in: Path | None = None
        keep_src: Path | None = None
        afilter: str | None = None
        if audio_path is not None:
            if not audio_path.exists():
                raise PostRecipeError(f"audio.path not found: {audio_path}")
            audio_in = audio_path
            if post.get("loudnorm", False) and not is_music_video_shot(contract):
                afilter = LOUDNORM
                stages.append("e_audio_mux_loudnorm")
            else:
                stages.append("e_audio_mux")
        elif not strip and src_has_audio:
            keep_src = active_input
            stages.append("e_keep_source_audio")
        else:
            stages.append("e_no_audio")

        out_path = output_dir / f"{shot_id}_post.mp4"
        duration_s = len(_read_seq(seq)) / fps
        _encode(seq, fps, ",".join(vf_parts) if vf_parts else None, audio_in, afilter, keep_src, out_path, duration_s)

    # f. automated verification
    expect_audio = True if (audio_in is not None or keep_src is not None) else (False if strip else None)
    verification = _verify(out_path, target_w, target_h, expect_audio)
    errors.extend(verification["errors"])
    stages.append("f_ffprobe_verify")

    out_hash = hash_file(out_path) if out_path.exists() else "0" * 64
    receipt = {
        "shot_id": shot_id,
        "stage": "post",
        "input_hash": hash_file(input_video),
        "output_paths": [str(out_path)],
        "output_hashes": [out_hash],
        "stochastic": False,
        "passed": not errors,
        "errors": errors,
        "cost_usd": 0.0,
        "timestamp_utc": _now(),
    }
    # Audit details are written beside the output rather than into the receipt,
    # because StageReceipt forbids additional properties.
    (output_dir / f"{shot_id}_post_audit.json").write_text(
        json.dumps({"shot_id": shot_id, "stages": stages, "audit": audit, "fps": fps,
                    "verification": verification}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def assemble_dailies_reel(shot_videos: list[Path], sequence_meta: list[dict], output_dir: Path) -> dict:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    shot_videos = [Path(p) for p in shot_videos]
    if not shot_videos:
        raise PostRecipeError("assemble_dailies_reel needs at least one shot video")
    if len(sequence_meta) != len(shot_videos):
        raise PostRecipeError("sequence_meta must have one entry per shot video")
    for p in shot_videos:
        if not p.exists():
            raise PostRecipeError(f"shot video not found: {p}")

    infos = [probe(p) for p in shot_videos]
    any_audio = any(any(s.get("codec_type") == "audio" for s in i.get("streams", [])) for i in infos)
    first_vs = _video_stream(infos[0])
    fps = _fps_of(first_vs)
    w, h = int(first_vs["width"]), int(first_vs["height"])

    entries = []
    cursor = 0.0
    for p, meta, info in zip(shot_videos, sequence_meta, infos):
        dur = float(info.get("format", {}).get("duration", 0) or 0)
        entries.append({"index": len(entries), "path": str(p), "sha256": hash_file(p),
                        "start_s": round(cursor, 6), "duration_s": round(dur, 6), "meta": meta})
        cursor += dur
    seq_path = output_dir / "sequence.json"
    seq_path.write_text(json.dumps({"sequence": entries, "fps": fps, "width": w, "height": h},
                                   indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Normalize each clip (same size/fps/pix_fmt, silent audio added when mixed) then concat.
    norm_dir = output_dir / "dailies_normalized"
    norm_dir.mkdir(exist_ok=True)
    norm_paths = []
    for i, (p, info) in enumerate(zip(shot_videos, infos)):
        dst = norm_dir / f"clip_{i:04d}.mp4"
        has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(p)]
        if any_audio and not has_audio:
            dur = float(info.get("format", {}).get("duration", 0) or 0)
            cmd += ["-f", "lavfi", "-t", f"{dur:.6f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        cmd += ["-map", "0:v:0"]
        if any_audio:
            cmd += ["-map", "0:a:0" if has_audio else "1:a:0", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-shortest"]
        else:
            cmd += ["-an"]
        cmd += ["-vf", f"scale={w}:{h}:flags=lanczos,fps={fps:.6f},format=yuv420p"] + ENCODE + [str(dst)]
        _run(cmd)
        norm_paths.append(dst)

    list_path = norm_dir / "concat_list.txt"
    list_path.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in norm_paths), encoding="utf-8")
    reel = output_dir / "dailies_reel.mp4"
    _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_path),
          "-c", "copy", "-map_metadata", "-1", str(reel)])

    verification = _verify(reel, w, h, True if any_audio else False)
    errors = list(verification["errors"])
    reel_dur = verification.get("duration_s", 0)
    if reel_dur + 0.25 < cursor * 0.9:
        errors.append(f"dailies duration {reel_dur} shorter than sequence sum {cursor}")

    h_in = hash_bytes(b"".join(hash_file(p).encode() for p in shot_videos))
    return {
        "shot_id": "dailies_reel",
        "stage": "dailies",
        "input_hash": h_in,
        "output_paths": [str(reel), str(seq_path)],
        "output_hashes": [hash_file(reel) if reel.exists() else "0" * 64, hash_file(seq_path)],
        "stochastic": False,
        "passed": not errors,
        "errors": errors,
        "cost_usd": 0.0,
        "timestamp_utc": _now(),
    }
