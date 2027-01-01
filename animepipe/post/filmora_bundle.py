"""Send to Filmora, box side (BUILD-WAVES section 3.4 row W2-D; PLAN-v3 section 4.11).

Turns a song assembly (``song_cut_list.json``; DRAFT contract, pending
architecture lock at integration) or an episode assembly (``sequence.json`` from
``assemble_dailies_reel``) into a verified editing bundle:

    <output_dir>/<project>/<revision>/      bundle folder
        cut_list.json                      bundle cut list (bundle-relative paths)
        timeline_relative.xml              FCP7 XML with bundle-relative paths
        clips/clip_NNNN.mp4                video-only delivery copies of the cut clips
        audio/...                          masters (and stems, when available)
        captions/captions.srt              UTF-8 subtitles, timing from zero
        reference/reference.mp4            rendered rough cut for comparison
        manifest.json                      file list, hashes, conversions, sources
        README.txt                         short import instructions
    <output_dir>/<project>_<revision>.zip
    <output_dir>/<project>_<revision>_parts/<zip>.partNNN   parts of at most 90 MiB
    <output_dir>/<project>_<revision>.transfer_request.json
    <output_dir>/<project>_<revision>.filmora_bundle_receipt.json

The pipeline only writes the transfer request; the coordinator performs the
approved copy (PLAN-v3 section 4.11, integration notes). Nothing here
touches the laptop or the network. Any failed check stops the send.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import wave
from collections.abc import Mapping, Sequence
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from animepipe.cache.dag_cache import hash_bytes, hash_file, validate_receipt, write_receipt
from animepipe.lipsync.song_sidecar import load_song_sidecar
from animepipe.lipsync.stem_check import SongSidecarError
from animepipe.lipsync.track import sample_to_frame
from animepipe.post.filmora_verify import (
    MAX_PART_BYTES,
    FilmoraBundleError,
    check_name_set,
    check_relative_path,
    name_problem,
    reject_symlink,
    split_archive,
    verify_delivery,
    write_deterministic_zip,
)
from animepipe.post.filmora_xml import build_fcp7_xml, parse_fcp7_xml
from animepipe.post.processor import probe

FPS = 24
SAMPLE_RATE_HZ = 48000
SAMPLES_PER_FRAME = SAMPLE_RATE_HZ // FPS  # 2,000 (PLAN-v3 section 4.11)
STAGE = "filmora_bundle"  # proposed name, pending terminology consensus (PLAN-v3 section 4.11)
SONG_CUT_LIST_FORMAT = "animepipe.song_cut_list"  # DRAFT contract, pending architecture lock at integration
BUNDLE_CUT_LIST_FORMAT = "animepipe.filmora_cut_list"
SONG_MASTER_ORIGINAL = "audio/song_master_original.wav"
SONG_MASTER_NORMALIZED = "audio/song_master_-14LUFS.wav"
EPISODE_MASTER = "audio/master.wav"
DESTINATION = "<Windows Videos folder>\\<project folder named in PLAN-v3 section 4.11>\\FilmoraInbox\\<project>\\<revision>\\"
_REVISION = re.compile(r"^v[0-9]{3,}$")
_DET_AUDIO = ["-fflags", "+bitexact", "-flags:a", "+bitexact", "-map_metadata", "-1"]


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=900)
    if proc.returncode != 0:
        raise FilmoraBundleError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-2000:]}")


def _rate(text: object) -> Fraction | None:
    try:
        num, den = str(text).split("/")
        return Fraction(int(num), int(den)) if int(den) else None
    except (ValueError, AttributeError):
        return None


def _streams(path: Path) -> dict[str, Any]:
    return probe(path)


def check_video_24fps(path: Path, label: str) -> dict[str, Any]:
    """Require constant 24 fps; reject 23.976 and variable frame rates (PLAN-v3 section 4.11)."""
    info = _streams(path)
    vs = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not vs:
        raise FilmoraBundleError(f"{label}: no video stream in {path.name}")
    v = vs[0]
    r, a = _rate(v.get("r_frame_rate")), _rate(v.get("avg_frame_rate"))
    if r != Fraction(FPS) or a != Fraction(FPS):
        raise FilmoraBundleError(
            f"{label}: {path.name} is not constant {FPS} fps (r_frame_rate={v.get('r_frame_rate')}, "
            f"avg_frame_rate={v.get('avg_frame_rate')}); 23.976 and variable frame rates are rejected "
            "unless converted first"
        )
    frames = v.get("nb_read_frames")
    if frames is None or not str(frames).isdigit():
        raise FilmoraBundleError(f"{label}: could not count frames in {path.name}")
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    return {"frames": int(frames), "width": int(v["width"]), "height": int(v["height"]),
            "codec": v.get("codec_name"), "has_audio": bool(audio),
            "audio_codec": audio[0].get("codec_name") if audio else None}


def _audio_stream(path: Path) -> dict[str, Any] | None:
    for s in _streams(path).get("streams", []):
        if s.get("codec_type") == "audio":
            return s
    return None


def _wav_info(path: Path) -> dict[str, int]:
    with wave.open(str(path), "rb") as w:
        return {"sample_rate_hz": w.getframerate(), "channels": w.getnchannels(),
                "sample_count": w.getnframes(), "sample_width": w.getsampwidth()}


def _source_file(base: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise FilmoraBundleError(f"{label}: expected a non-empty path")
    p = Path(value)
    p = p if p.is_absolute() else base / p
    reject_symlink(p, label)
    if not p.is_file():
        raise FilmoraBundleError(f"{label}: file not found: {p.name}")
    return p


def _int(value: object, label: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise FilmoraBundleError(f"{label}: expected an integer >= {minimum}, got {value!r}")
    return value


def _check_label(value: str, label: str) -> str:
    problem = name_problem(value)
    if problem:
        raise FilmoraBundleError(f"{label} {value!r}: {problem}")
    return value


def _deliver_audio(src: Path, dst: Path, label: str, conversions: list[dict[str, Any]]) -> dict[str, int]:
    """Copy a 48 kHz PCM WAV, or write a 48 kHz PCM WAV delivery copy and record the conversion."""
    stream = _audio_stream(src)
    if stream is None:
        raise FilmoraBundleError(f"{label}: no audio stream in {src.name}")
    rate = int(stream.get("sample_rate", 0))
    dst.parent.mkdir(parents=True, exist_ok=True)
    is_wav_pcm16 = (src.suffix.lower() == ".wav" and stream.get("codec_name") == "pcm_s16le")
    if rate == SAMPLE_RATE_HZ and is_wav_pcm16:
        shutil.copyfile(src, dst)
    else:
        _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-map", "0:a:0", "-vn",
              "-ar", str(SAMPLE_RATE_HZ), "-c:a", "pcm_s16le", *_DET_AUDIO, str(dst)])
        conversions.append({
            "file": dst.name, "source": src.name, "source_sha256": hash_file(src),
            "source_sample_rate_hz": rate, "source_codec": stream.get("codec_name"),
            "delivery_sample_rate_hz": SAMPLE_RATE_HZ, "delivery_codec": "pcm_s16le",
            "reason": "master audio and stems are WAV at 48,000 Hz (PLAN-v3 section 4.11)",
        })
    info = _wav_info(dst)
    if info["sample_rate_hz"] != SAMPLE_RATE_HZ:
        raise FilmoraBundleError(f"{label}: delivery copy is not {SAMPLE_RATE_HZ} Hz")
    if info["channels"] not in (1, 2):
        raise FilmoraBundleError(f"{label}: expected 1 or 2 channels, got {info['channels']}")
    return info


def _deliver_clip(src: Path, dst: Path, label: str, conversions: list[dict[str, Any]]) -> dict[str, Any]:
    """Video-only MP4 delivery copy: clip audio removed (PLAN-v3 section 4.11, Audio)."""
    if src.suffix.lower() != ".mp4":
        raise FilmoraBundleError(f"{label}: delivered clips are MP4; got {src.suffix or 'no suffix'}")
    info = check_video_24fps(src, label)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if info["has_audio"]:
        _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-an",
              "-c:v", "copy", "-map_metadata", "-1", str(dst)])
        conversions.append({"file": dst.name, "source": src.name, "source_sha256": hash_file(src),
                            "change": "audio removed from video clip"})
    else:
        shutil.copyfile(src, dst)
    out = check_video_24fps(dst, label)
    if out["has_audio"] or out["frames"] != info["frames"]:
        raise FilmoraBundleError(f"{label}: delivery copy changed the clip")
    return out


def _srt_time(sample: int) -> str:
    ms = (sample * 1000 + SAMPLE_RATE_HZ // 2) // SAMPLE_RATE_HZ
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def render_srt(cues: Sequence[Mapping[str, Any]], total_samples: int) -> str:
    """SRT from cues with start_sample/end_sample; ordered, from zero, ending within the timeline."""
    lines: list[str] = []
    prev_start = -1
    for i, cue in enumerate(cues):
        start = _int(cue.get("start_sample"), f"captions[{i}].start_sample")
        end = _int(cue.get("end_sample"), f"captions[{i}].end_sample", 1)
        text = cue.get("text")
        if not isinstance(text, str) or not text.strip():
            raise FilmoraBundleError(f"captions[{i}].text: expected non-empty text")
        if end <= start:
            raise FilmoraBundleError(f"captions[{i}]: end_sample must be after start_sample")
        if start < prev_start:
            raise FilmoraBundleError(f"captions[{i}]: captions are not ordered")
        if end > total_samples:
            raise FilmoraBundleError(f"captions[{i}]: ends after the timeline")
        prev_start = start
        lines += [str(len(lines) // 4 + 1), f"{_srt_time(start)} --> {_srt_time(end)}", text.strip(), ""]
    return "\n".join(lines) + ("\n" if lines else "")


# --------------------------------------------------------------------------- #
# Input readers
# --------------------------------------------------------------------------- #
def _read_song(cut_list_path: Path) -> dict[str, Any]:
    base = cut_list_path.parent
    doc = json.loads(cut_list_path.read_text(encoding="utf-8"))
    if doc.get("format") != SONG_CUT_LIST_FORMAT or doc.get("format_version") != 1:
        raise FilmoraBundleError("song cut list: unexpected format or format_version")
    if doc.get("fps") != FPS:
        raise FilmoraBundleError(f"song cut list: fps {doc.get('fps')!r} is not {FPS}")
    if doc.get("sample_rate_hz") != SAMPLE_RATE_HZ or doc.get("samples_per_frame") != SAMPLES_PER_FRAME:
        raise FilmoraBundleError("song cut list: sample rate is not 48000 Hz / 2000 samples per frame")
    total = _int(doc.get("total_samples"), "total_samples", 1)
    total_frames = _int(doc.get("total_frames"), "total_frames", 1)
    if sample_to_frame(total, FPS) != total_frames:
        raise FilmoraBundleError("song cut list: total_frames does not match total_samples")
    cuts_in = doc.get("cuts")
    if not isinstance(cuts_in, list) or not cuts_in:
        raise FilmoraBundleError("song cut list: cuts must be a non-empty list")
    cuts = []
    cursor_s, cursor_f = 0, 0
    for i, c in enumerate(cuts_in):
        w = f"cuts[{i}]"
        start, end = _int(c.get("start_sample"), f"{w}.start_sample"), _int(c.get("end_sample"), f"{w}.end_sample", 1)
        if start != cursor_s:
            raise FilmoraBundleError(f"{w}: gap or overlap; start_sample {start} != {cursor_s}")
        rs, re_ = sample_to_frame(start, FPS), sample_to_frame(end, FPS)
        if c.get("record_start_frame") != rs or c.get("record_end_frame") != re_:
            raise FilmoraBundleError(f"{w}: record frames do not match the sample boundaries")
        if rs != cursor_f or re_ <= rs:
            raise FilmoraBundleError(f"{w}: record frames are not contiguous")
        src_in = _int(c.get("source_in_frame"), f"{w}.source_in_frame")
        if c.get("source_out_frame") != src_in + (re_ - rs):
            raise FilmoraBundleError(f"{w}: source_out_frame does not match source_in_frame + frames")
        clip = _source_file(base, c.get("clip"), f"{w}.clip")
        if hash_file(clip) != c.get("clip_sha256"):
            raise FilmoraBundleError(f"{w}: clip sha256 does not match the cut list")
        cuts.append({"cut_id": str(c.get("cut_id")), "kind": c.get("kind", "shot"), "clip_path": clip,
                     "source_in_frame": src_in, "start_sample": start, "end_sample": end,
                     "record_start_frame": rs, "record_end_frame": re_,
                     "lip_sync_enabled": c.get("lip_sync_enabled")})
        cursor_s, cursor_f = end, re_
    if cursor_s != total or cursor_f != total_frames:
        raise FilmoraBundleError("song cut list: cuts do not cover the master")
    master = _source_file(base, doc["master_audio"]["path"], "master_audio.path")
    if hash_file(master) != doc["master_audio"].get("sha256"):
        raise FilmoraBundleError("master_audio sha256 does not match the cut list")
    norm = _source_file(base, doc["normalized_master"]["path"], "normalized_master.path")
    if hash_file(norm) != doc["normalized_master"].get("sha256"):
        raise FilmoraBundleError("normalized_master sha256 does not match the cut list")
    reference = base / "song_assembly.mp4"
    if not reference.is_file():
        raise FilmoraBundleError("song assembly rough cut song_assembly.mp4 not found beside the cut list")
    sidecar_path, sidecar = None, None
    if isinstance(doc.get("sidecar"), Mapping):
        sidecar_path = _source_file(base, doc["sidecar"]["path"], "sidecar.path")
        if hash_file(sidecar_path) != doc["sidecar"].get("sha256"):
            raise FilmoraBundleError("sidecar sha256 does not match the cut list")
        try:
            sidecar = load_song_sidecar(sidecar_path)
        except SongSidecarError as exc:
            raise FilmoraBundleError(f"sidecar: {exc}") from exc
    return {"doc": doc, "cuts": cuts, "total_samples": total, "total_frames": total_frames,
            "width": _int(doc.get("width"), "width", 2), "height": _int(doc.get("height"), "height", 2),
            "master": master, "normalized": norm, "reference": reference,
            "sidecar_path": sidecar_path, "sidecar": sidecar}


def _read_episode(sequence_path: Path) -> dict[str, Any]:
    base = sequence_path.parent
    doc = json.loads(sequence_path.read_text(encoding="utf-8"))
    entries = doc.get("sequence")
    if not isinstance(entries, list) or not entries:
        raise FilmoraBundleError("sequence.json: sequence must be a non-empty list")
    fps = doc.get("fps")
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or Fraction(str(fps)) != Fraction(FPS):
        raise FilmoraBundleError(f"sequence.json: fps {fps!r} is not {FPS}; 23.976 is rejected")
    cuts, cursor = [], 0
    for i, e in enumerate(entries):
        clip = _source_file(base, e.get("path"), f"sequence[{i}].path")
        if hash_file(clip) != e.get("sha256"):
            raise FilmoraBundleError(f"sequence[{i}]: sha256 does not match sequence.json")
        info = check_video_24fps(clip, f"sequence[{i}]")
        n = info["frames"]
        shot = (e.get("meta") or {}).get("shot_id") or f"clip_{i:04d}"
        cuts.append({"cut_id": str(shot), "kind": "episode_clip", "clip_path": clip, "source_in_frame": 0,
                     "record_start_frame": cursor, "record_end_frame": cursor + n,
                     "start_sample": cursor * SAMPLES_PER_FRAME, "end_sample": (cursor + n) * SAMPLES_PER_FRAME,
                     "lip_sync_enabled": None})
        cursor += n
    reel = base / "dailies_reel.mp4"
    if not reel.is_file():
        raise FilmoraBundleError("episode assembly dailies_reel.mp4 not found beside sequence.json")
    reel_info = check_video_24fps(reel, "dailies_reel")
    if reel_info["frames"] != cursor:
        raise FilmoraBundleError(f"dailies reel has {reel_info['frames']} frames, sequence has {cursor}")
    return {"doc": doc, "cuts": cuts, "total_frames": cursor, "total_samples": cursor * SAMPLES_PER_FRAME,
            "width": reel_info["width"], "height": reel_info["height"], "reference": reel,
            "reel_has_audio": reel_info["has_audio"]}


# --------------------------------------------------------------------------- #
# Bundle builder
# --------------------------------------------------------------------------- #
def _next_revision(project_dir: Path) -> str:
    n = 1
    if project_dir.is_dir():
        used = [int(p.name[1:]) for p in project_dir.iterdir() if _REVISION.match(p.name)]
        n = max(used, default=0) + 1
    return f"v{n:03d}"


def _readme(project: str, revision: str, content_type: str, masters: list[dict[str, Any]],
            stems: list[str], captions_count: int) -> str:
    lines = [
        f"Send to Filmora bundle: {project} / {revision} ({content_type})",
        "",
        "This is an internal editing handoff, not a publication.",
        "",
        "Import",
        "1. Open Filmora and start a new project.",
        "2. File > Import Media > Import Timeline XML (or the Timeline Exchange Format XML filter).",
        "   Import timeline_windows.xml if the laptop verification wrote it; otherwise timeline_relative.xml.",
        "3. If media is missing: in Project Media, right-click the file, Relink Media, select this folder.",
        "4. Captions: import captions/captions.srt, then drag it onto the timeline.",
        "5. Check the project is 24 fps and compare the timeline with reference/reference.mp4.",
        "",
        "Audio",
    ]
    for m in masters:
        lines.append(f"- {m['file']}: {m['role']}; timeline: {m['timeline']}")
    if content_type == "music_video":
        lines.append("  Both masters are included so the editor can pick one in Filmora. Do not play both at once.")
    if stems:
        lines.append("- Stems (not on the timeline, add only if needed): " + ", ".join(stems))
    else:
        lines.append("- No stems were available for this bundle.")
    lines += [
        "",
        f"Captions in this bundle: {captions_count}.",
        "",
        "Grade: clips are already graded once. Do not apply the same grade again.",
        "",
        "Files are listed with sha256 and byte size in manifest.json.",
    ]
    return "\n".join(lines) + "\n"


def build_filmora_bundle(
    *,
    output_dir: str | Path,
    project: str,
    song_cut_list: str | Path | None = None,
    episode_sequence: str | Path | None = None,
    revision: str | None = None,
    captions: Sequence[Mapping[str, Any]] | None = None,
    stems: Sequence[str | Path] | None = None,
    episode_master_audio: str | Path | None = None,
    blocked_clip_ids: Sequence[str] = (),
    internal_test: bool = True,
    scene_offset_samples: int | None = None,
    max_part_bytes: int = MAX_PART_BYTES,
) -> dict[str, Any]:
    """Build one Send to Filmora bundle. Returns the StageReceipt-shaped ``filmora_bundle`` receipt."""
    if (song_cut_list is None) == (episode_sequence is None):
        raise FilmoraBundleError("give exactly one of song_cut_list or episode_sequence")
    _check_label(project, "project")
    output_dir = Path(output_dir)
    project_dir = output_dir / project
    if revision is None:
        revision = _next_revision(project_dir)
    if not _REVISION.match(revision):
        raise FilmoraBundleError(f"revision {revision!r}: expected v001, v002, ...")
    bundle_dir = project_dir / revision
    zip_path = output_dir / f"{project}_{revision}.zip"
    parts_dir = output_dir / f"{project}_{revision}_parts"
    request_path = output_dir / f"{project}_{revision}.transfer_request.json"
    receipt_path = output_dir / f"{project}_{revision}.filmora_bundle_receipt.json"
    for p in (bundle_dir, zip_path, parts_dir, request_path, receipt_path):
        if p.exists() or p.is_symlink():
            raise FilmoraBundleError(f"revision {revision} already exists ({p.name}); refusing to overwrite")

    conversions: list[dict[str, Any]] = []
    content_type = "music_video" if song_cut_list is not None else "episode"
    if song_cut_list is not None:
        src_doc_path = Path(song_cut_list)
        reject_symlink(src_doc_path, "song_cut_list")
        src = _read_song(src_doc_path)
    else:
        if episode_sequence is None:  # unreachable: exactly one input is required above
            raise FilmoraBundleError("give exactly one of song_cut_list or episode_sequence")
        src_doc_path = Path(episode_sequence)
        reject_symlink(src_doc_path, "episode_sequence")
        src = _read_episode(src_doc_path)
    blocked = set(blocked_clip_ids)
    for c in src["cuts"]:
        if c["cut_id"] in blocked:
            raise FilmoraBundleError(f"clip {c['cut_id']!r} is blocked; refusing to bundle it")

    bundle_dir.mkdir(parents=True)
    try:
        # Clips: one delivery copy per distinct source file.
        clip_files: dict[Path, str] = {}
        clip_frames: dict[str, int] = {}
        for c in src["cuts"]:
            key = c["clip_path"].resolve()
            if key not in clip_files:
                rel = f"clips/clip_{len(clip_files) + 1:04d}.mp4"
                info = _deliver_clip(key, bundle_dir / rel, c["cut_id"], conversions)
                clip_files[key] = rel
                clip_frames[rel] = info["frames"]
            c["file"] = clip_files[key]
            c["file_frames"] = clip_frames[c["file"]]
            if c["source_in_frame"] + (c["record_end_frame"] - c["record_start_frame"]) > c["file_frames"]:
                raise FilmoraBundleError(f"{c['cut_id']}: source is too short for its in and out points")

        total_frames, total_samples = src["total_frames"], src["total_samples"]
        masters: list[dict[str, Any]] = []
        audio_tracks: list[dict[str, Any]] = []
        rights: dict[str, Any] = {}
        stem_files: list[str] = []
        source_records: list[dict[str, Any]] = [{"role": "input_document", "name": src_doc_path.name,
                                                 "sha256": hash_file(src_doc_path)}]

        if content_type == "music_video":
            # W2-D decision: ship both masters; the editor picks one in Filmora.
            o = _deliver_audio(src["master"], bundle_dir / SONG_MASTER_ORIGINAL, "original master", conversions)
            n = _deliver_audio(src["normalized"], bundle_dir / SONG_MASTER_NORMALIZED, "normalized master", conversions)
            for label, info in (("original master", o), ("normalized master", n)):
                if info["sample_count"] != total_samples:
                    raise FilmoraBundleError(
                        f"{label} has {info['sample_count']} samples, cut list total_samples is {total_samples}")
            masters = [
                {"file": SONG_MASTER_NORMALIZED, "role": "loudness-adjusted master (-14 LUFS / -1.5 dBTP pass)",
                 "timeline": "enabled (matches the audio in reference/reference.mp4)", **n},
                {"file": SONG_MASTER_ORIGINAL, "role": "original master before the loudness pass",
                 "timeline": "disabled (enable it and disable the other master to use it)", **o},
            ]
            audio_tracks = [
                {"track_id": "master_14lufs", "file": SONG_MASTER_NORMALIZED, "channels": n["channels"],
                 "sample_rate_hz": SAMPLE_RATE_HZ, "enabled": True},
                {"track_id": "master_original", "file": SONG_MASTER_ORIGINAL, "channels": o["channels"],
                 "sample_rate_hz": SAMPLE_RATE_HZ, "enabled": False},
            ]
            source_records += [
                {"role": "original_master", "name": src["master"].name, "sha256": hash_file(src["master"])},
                {"role": "normalized_master", "name": src["normalized"].name, "sha256": hash_file(src["normalized"])},
            ]
            sidecar = src["sidecar"]
            if sidecar is not None:
                rights["master_license_ref"] = sidecar["master_audio"].get("license_ref")
                source_records.append({"role": "song_sidecar", "name": src["sidecar_path"].name,
                                       "sha256": hash_file(src["sidecar_path"])})
                if captions is None:
                    captions = [ln for ln in sidecar.get("lines", []) if isinstance(ln.get("text"), str)]
                for st in sidecar.get("stems", []):
                    sp = _source_file(src["sidecar_path"].parent, st["path"], f"stem {st['stem_id']}")
                    if hash_file(sp) != st["sha256"]:
                        raise FilmoraBundleError(f"stem {st['stem_id']}: sha256 does not match the sidecar")
                    rel = f"audio/stems/{_check_label(str(st['stem_id']), 'stem_id')}.wav"
                    _deliver_audio(sp, bundle_dir / rel, f"stem {st['stem_id']}", conversions)
                    stem_files.append(rel)
                    if st.get("license_ref"):
                        rights.setdefault("stem_license_refs", {})[st["stem_id"]] = st["license_ref"]
            ref_info = check_video_24fps(src["reference"], "reference")
            if ref_info["frames"] != total_frames:
                raise FilmoraBundleError("reference rough cut frame count does not match the timeline")
        else:
            master_src = Path(episode_master_audio) if episode_master_audio is not None else src["reference"]
            if episode_master_audio is None and not src["reel_has_audio"]:
                raise FilmoraBundleError("episode assembly has no audio; supply episode_master_audio")
            m = _deliver_audio(master_src, bundle_dir / EPISODE_MASTER, "episode master", conversions)
            # OPEN: no source sets how far lossy episode audio may differ from the timeline
            # before it is rejected instead of fitted. Two frames is this implementation's bound.
            if abs(m["sample_count"] - total_samples) > 2 * SAMPLES_PER_FRAME:
                raise FilmoraBundleError(
                    f"episode master has {m['sample_count']} samples, timeline has {total_samples}")
            if m["sample_count"] != total_samples:
                # Lossy episode audio (AAC in the dailies reel) decodes with codec padding.
                # Fit the delivery copy to the timeline sample count and record it.
                before = m["sample_count"]
                dst = bundle_dir / EPISODE_MASTER
                tmp = dst.with_name("master.fit.wav")
                _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(dst), "-map", "0:a:0",
                      "-af", f"apad=whole_len={total_samples},atrim=end_sample={total_samples}",
                      "-c:a", "pcm_s16le", *_DET_AUDIO, str(tmp)])
                tmp.replace(dst)
                m = _wav_info(dst)
                conversions.append({"file": EPISODE_MASTER, "source": master_src.name,
                                    "change": "delivery copy fitted to the timeline sample count",
                                    "samples_before": before, "samples_after": m["sample_count"],
                                    "reason": "2,000 samples per frame at 48 kHz and 24 fps (PLAN-v3 section 4.11)"})
            masters = [{"file": EPISODE_MASTER, "role": "episode master audio", "timeline": "enabled", **m}]
            audio_tracks = [{"track_id": "master", "file": EPISODE_MASTER, "channels": m["channels"],
                             "sample_rate_hz": SAMPLE_RATE_HZ, "enabled": True}]
            source_records.append({"role": "episode_master", "name": master_src.name,
                                   "sha256": hash_file(master_src)})

        for s in stems or ():
            sp = Path(s)
            reject_symlink(sp, "stem")
            rel = f"audio/stems/{_check_label(sp.stem, 'stem name')}.wav"
            if rel in stem_files:
                raise FilmoraBundleError(f"duplicate stem name {rel}")
            _deliver_audio(sp, bundle_dir / rel, f"stem {sp.name}", conversions)
            stem_files.append(rel)

        # Reference rough cut (MP4).
        ref_dst = bundle_dir / "reference" / "reference.mp4"
        ref_dst.parent.mkdir()
        shutil.copyfile(src["reference"], ref_dst)
        ref_info = check_video_24fps(ref_dst, "reference")
        source_records.append({"role": "reference", "name": src["reference"].name,
                               "sha256": hash_file(src["reference"])})

        # Captions.
        cues = list(captions or [])
        srt = render_srt(cues, total_samples)
        (bundle_dir / "captions").mkdir()
        (bundle_dir / "captions" / "captions.srt").write_text(srt, encoding="utf-8")

        # Bundle cut list.
        cut_list = {
            "format": BUNDLE_CUT_LIST_FORMAT,
            "format_version": 1,
            "content_type": content_type,
            "input_contract": ("song_cut_list.json (DRAFT contract, pending architecture lock at integration)"
                                if content_type == "music_video" else "sequence.json (assemble_dailies_reel)"),
            "fps": FPS, "sample_rate_hz": SAMPLE_RATE_HZ, "samples_per_frame": SAMPLES_PER_FRAME,
            "width": src["width"], "height": src["height"],
            "total_frames": total_frames, "total_samples": total_samples,
            "masters": [{k: m[k] for k in ("file", "role", "timeline")} for m in masters],
            "stems": stem_files,
            "cuts": [{
                "index": i, "cut_id": c["cut_id"], "kind": c["kind"], "file": c["file"],
                "source_in_frame": c["source_in_frame"],
                "source_out_frame": c["source_in_frame"] + c["record_end_frame"] - c["record_start_frame"],
                "start_sample": c["start_sample"], "end_sample": c["end_sample"],
                "record_start_frame": c["record_start_frame"], "record_end_frame": c["record_end_frame"],
                "clip_audio": "dropped",
            } for i, c in enumerate(src["cuts"])],
        }
        if scene_offset_samples is not None:
            cut_list["scene_offset_samples"] = _int(scene_offset_samples, "scene_offset_samples")
        (bundle_dir / "cut_list.json").write_text(json.dumps(cut_list, indent=2, sort_keys=True) + "\n",
                                                 encoding="utf-8")

        # Portable XML.
        xml = build_fcp7_xml(
            sequence_name=f"{project}_{revision}", cuts=src["cuts"], width=src["width"], height=src["height"],
            total_frames=total_frames, audio_tracks=audio_tracks)
        (bundle_dir / "timeline_relative.xml").write_text(xml, encoding="utf-8")
        parsed = parse_fcp7_xml(xml)
        if parsed["timebase"] != FPS or parsed["ntsc"] != "FALSE":
            raise FilmoraBundleError("XML timeline is not 24 fps ntsc FALSE")

        (bundle_dir / "README.txt").write_text(
            _readme(project, revision, content_type, masters, stem_files, len(cues)), encoding="utf-8")

        # Pre-send path checks over every bundle path.
        rels = sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*") if p.is_file())
        for rel in rels:
            check_relative_path(rel, "bundle path")
        check_name_set(rels, "bundle")

        files = [{"path": rel, "sha256": hash_file(bundle_dir / rel), "bytes": (bundle_dir / rel).stat().st_size}
                 for rel in rels]
        manifest = {
            "format": "animepipe.filmora_bundle_manifest",
            "format_version": 1,
            "project": project,
            "revision": revision,
            "bundle_id": f"{project}_{revision}",
            "created_et": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds"),
            "content_type": content_type,
            "files": files,
            "sources": source_records,
            "conversions": conversions,
            "rights": rights,
            "approval": {"status": "internal_test" if internal_test else "not_recorded",
                          "note": "internal-test asset" if internal_test else "approval reference not supplied"},
            "fps": FPS, "width": src["width"], "height": src["height"],
            "audio_sample_rate_hz": SAMPLE_RATE_HZ,
            "audio_channels": masters[0]["channels"],
            "total_frames": total_frames, "total_samples": total_samples,
            "masters": masters,
            "stems": stem_files,
            "captions": {"file": "captions/captions.srt", "count": len(cues)},
            "reference": {"file": "reference/reference.mp4", "audio_codec": ref_info["audio_codec"],
                           "video_codec": ref_info["codec"]},
            "source_assembly_sha256": hash_file(src["reference"]),
            "grade_already_applied": None,
            "scene_offset_samples": scene_offset_samples,
        }
        manifest_path = bundle_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        manifest_sha = hash_file(manifest_path)

        root_name = f"{project}_{revision}"
        write_deterministic_zip(bundle_dir, zip_path, root_name)
        zip_sha = hash_file(zip_path)
        parts = split_archive(zip_path, parts_dir, max_part_bytes)
        verify_delivery([parts_dir / p["name"] for p in parts], output_dir / f".verify_{root_name}",
                        expected_zip_sha256=zip_sha, expected_manifest_sha256=manifest_sha,
                        expected_parts=parts)
        shutil.rmtree(output_dir / f".verify_{root_name}")
    except BaseException:
        for p in (bundle_dir, zip_path, parts_dir, output_dir / f".verify_{project}_{revision}"):
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
        if project_dir.is_dir() and not any(project_dir.iterdir()):
            project_dir.rmdir()
        raise

    request = {
        "format": "animepipe.filmora_transfer_request",
        "format_version": 1,
        "status": "ready_to_send",
        "automatic_transfer": False,
        "performed_by": "coordinator, after approval of each copy",
        "destination": DESTINATION.replace("<project>", project).replace("<revision>", revision),
        "project": project,
        "revision": revision,
        "zip": {"name": zip_path.name, "sha256": zip_sha, "bytes": zip_path.stat().st_size},
        "manifest_sha256": manifest_sha,
        "parts": parts,
        "part_count": len(parts),
        "max_part_bytes": max_part_bytes,
        "copy_limit_bytes_per_file": 100 * 1024 * 1024,
    }
    request_path.write_text(json.dumps(request, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    outs = [bundle_dir, zip_path, *[parts_dir / p["name"] for p in parts], request_path, manifest_path]
    receipt = {
        "shot_id": f"{project}_{revision}",
        "stage": STAGE,
        "input_hash": hash_bytes(b"".join(r["sha256"].encode() for r in source_records)),
        "output_paths": [str(p) for p in outs],
        "output_hashes": [hash_file(p) if p.is_file() else hash_bytes(json.dumps(
            sorted((q.relative_to(p).as_posix(), hash_file(q)) for q in p.rglob("*") if q.is_file())
        ).encode()) for p in outs],
        "stochastic": False,
        "passed": True,
        "errors": [],
        "cost_usd": 0.0,
        "timestamp_utc": datetime.now(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"),
    }
    validate_receipt(receipt)
    write_receipt(receipt_path, receipt)
    return receipt


__all__ = [
    "BUNDLE_CUT_LIST_FORMAT",
    "EPISODE_MASTER",
    "SONG_MASTER_NORMALIZED",
    "SONG_MASTER_ORIGINAL",
    "STAGE",
    "FilmoraBundleError",
    "build_filmora_bundle",
    "check_video_24fps",
    "render_srt",
]
