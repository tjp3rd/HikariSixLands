"""post/audio_stems_export: deterministic M&E (Music & Effects) + Dialogue stem packager.

Localization and dubbing deliveries usually ship two time-aligned audio stems:

  - Dialogue (DX): every stem whose role is ``dialogue``.
  - M&E: every stem whose role is ``music``, ``sfx`` or ``ambience``.

``validate_stem_set(stems)`` checks a list of :class:``StemSpec`` entries and returns a
tuple of human-readable problems (empty when the set is valid).
``export_me_and_dialogue_stems(stems, out_dir)`` renders both stems as 16-bit PCM WAV
files (48 kHz stereo by default) of identical length with FFmpeg, then writes
``stems_manifest.json`` with SHA-256 hashes, sample counts and portable relative input
labels. Every stem is converted to the output format, given its gain, delayed by its
start offset (whole samples), padded or trimmed to the common length, and summed
without normalisation.

The common length is ``duration_s`` when given, otherwise the latest stem end
(start offset plus source duration), rounded up to a whole sample.

Determinism: inputs are processed in a stable order (stem_id, then path), FFmpeg runs
with bitexact flags and a single thread, and metadata is stripped, so the same inputs
give byte-identical stems. Outputs are written to hidden temporary files in
``out_dir`` and moved into place with ``os.replace`` only after every render and check
succeeds, so a failed export never leaves a half-written stem.

The module is offline and free: it imports no network client and rejects
``allow_paid=True``. Every subprocess call passes an explicit timeout, and each call
also arms a daemon ``threading.Timer`` watchdog that kills a stuck child process and
is always cancelled in a ``finally`` block.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "DIALOGUE_FILENAME",
    "DIALOGUE_ROLES",
    "MANIFEST_FILENAME",
    "ME_FILENAME",
    "ME_ROLES",
    "SAMPLE_RATE_HZ",
    "STEM_ROLES",
    "AudioStemsExportError",
    "StemExportResult",
    "StemSpec",
    "export_me_and_dialogue_stems",
    "validate_stem_set",
]

SAMPLE_RATE_HZ = 48000
STEM_ROLES: tuple[str, ...] = ("dialogue", "music", "sfx", "ambience")
DIALOGUE_ROLES: tuple[str, ...] = ("dialogue",)
ME_ROLES: tuple[str, ...] = ("music", "sfx", "ambience")

DIALOGUE_FILENAME = "dialogue.wav"
ME_FILENAME = "me.wav"
MANIFEST_FILENAME = "stems_manifest.json"

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_PROBE_TIMEOUT_S = 60.0
_CHANNELS = 2
_SAMPLE_EPS = 1e-6

_DET_GLOBAL = ["-nostdin", "-hide_banner", "-v", "error", "-bitexact"]
_DET_OUT = ["-fflags", "+bitexact", "-flags:a", "+bitexact"]


class AudioStemsExportError(ValueError):
    """Raised when stems cannot be validated, rendered or packaged."""


@dataclass(frozen=True)
class StemSpec:
    """One source stem placed on the delivery timeline.

    - stem_id: unique non-empty identifier.
    - path: audio file with at least one audio stream.
    - role: one of ``dialogue``, ``music``, ``sfx``, ``ambience``.
    - gain_db: gain applied before summing (default 0 dB).
    - start_s: offset on the timeline in seconds (default 0).
    """

    stem_id: str
    path: str | os.PathLike[str]
    role: str
    gain_db: float = 0.0
    start_s: float = 0.0


@dataclass(frozen=True)
class StemExportResult:
    """Outcome of one stem export. File paths are portable labels relative to ``out_dir``."""

    out_dir: str
    dialogue_path: str
    me_path: str
    manifest_path: str
    sample_rate_hz: int
    channels: int
    sample_count: int
    duration_s: float
    dialogue_sha256: str
    me_sha256: str
    dialogue_stem_ids: tuple[str, ...]
    me_stem_ids: tuple[str, ...]
    manifest: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe dict with portable relative paths."""
        return {
            "out_dir": self.out_dir,
            "dialogue_path": self.dialogue_path,
            "me_path": self.me_path,
            "manifest_path": self.manifest_path,
            "sample_rate_hz": self.sample_rate_hz,
            "channels": self.channels,
            "sample_count": self.sample_count,
            "duration_s": self.duration_s,
            "dialogue_sha256": self.dialogue_sha256,
            "me_sha256": self.me_sha256,
            "dialogue_stem_ids": list(self.dialogue_stem_ids),
            "me_stem_ids": list(self.me_stem_ids),
        }


# --------------------------------------------------------------------------- validation


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _path_text(value: object) -> str | None:
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, os.PathLike):
        text = os.fspath(value)
        if isinstance(text, str) and text.strip():
            return text
    return None


def _stem_problems(idx: int, stem: object) -> list[str]:
    label = f"stems[{idx}]"
    if not isinstance(stem, StemSpec):
        return [f"{label}: expected a StemSpec, got {type(stem).__name__}"]
    problems: list[str] = []
    if not isinstance(stem.stem_id, str) or not stem.stem_id.strip():
        problems.append(f"{label}.stem_id: must be a non-empty string")
    if _path_text(stem.path) is None:
        problems.append(f"{label}.path: must be a non-empty path")
    if not isinstance(stem.role, str) or stem.role not in STEM_ROLES:
        problems.append(f"{label}.role: must be one of {STEM_ROLES}, got {stem.role!r}")
    if not _is_number(stem.gain_db):
        problems.append(f"{label}.gain_db: must be a finite number")
    if not _is_number(stem.start_s) or float(stem.start_s) < 0:
        problems.append(f"{label}.start_s: must be a finite number >= 0")
    return problems


def validate_stem_set(stems: Sequence[StemSpec], *, check_files: bool = False) -> tuple[str, ...]:
    """Return a tuple of problems with ``stems`` (empty tuple means the set is valid).

    Checks types, roles, numeric fields and unique stem ids. When ``check_files`` is
    true, every stem path must also be an existing file.
    """
    if isinstance(stems, (str, bytes)) or not isinstance(stems, Sequence):
        return ("stems: must be a sequence of StemSpec",)
    if len(stems) == 0:
        return ("stems: must contain at least one StemSpec",)
    if not isinstance(check_files, bool):
        return (f"check_files: must be a bool, got {check_files!r}",)
    problems: list[str] = []
    seen: dict[str, int] = {}
    for idx, stem in enumerate(stems):
        problems.extend(_stem_problems(idx, stem))
        if isinstance(stem, StemSpec) and isinstance(stem.stem_id, str) and stem.stem_id.strip():
            if stem.stem_id in seen:
                problems.append(
                    f"stems[{idx}].stem_id: duplicate of stems[{seen[stem.stem_id]}] ({stem.stem_id!r})"
                )
            else:
                seen[stem.stem_id] = idx
        if check_files and isinstance(stem, StemSpec):
            text = _path_text(stem.path)
            if text is not None and not Path(text).is_file():
                problems.append(f"stems[{idx}].path: file not found: {Path(text).name}")
    return tuple(problems)


def _check_timeout(value: object, name: str) -> float:
    if not _is_number(value):
        raise AudioStemsExportError(f"{name} must be a finite number > 0, got {value!r}")
    out = float(value)  # numbers only reach here
    if out <= 0:
        raise AudioStemsExportError(f"{name} must be a finite number > 0, got {value!r}")
    return out


def _portable_label(path: Path, base: Path) -> str:
    """Return ``path`` relative to ``base`` when possible, else its file name."""
    try:
        rel = os.path.relpath(path.resolve(), base.resolve())
    except (OSError, ValueError):
        return path.name
    if rel.startswith(".."):
        return path.name
    return Path(rel).as_posix()


def _source(stem: StemSpec) -> str:
    text = _path_text(stem.path)
    if text is None:
        raise AudioStemsExportError(f"stem {stem.stem_id!r} has no usable path")
    return text


# --------------------------------------------------------------------------- subprocess


class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s."""

    def __init__(self, proc: subprocess.Popen[bytes], timeout_s: float) -> None:
        self.proc = proc
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        try:
            self.proc.kill()
        except OSError:
            pass

    def start(self) -> _DeadlineWatchdog:
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _require_tool(tool: str) -> None:
    if shutil.which(tool) is None:
        raise AudioStemsExportError(f"{tool} is not available on PATH")


def _run(cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
    """Run ``cmd`` with an explicit timeout and a daemon deadline watchdog."""
    try:
        proc = subprocess.Popen(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise AudioStemsExportError(f"could not start {cmd[0]}: {exc}") from exc
    watchdog = _DeadlineWatchdog(proc, timeout_s).start()
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise AudioStemsExportError(
                f"command timed out after {timeout_s:g}s: {cmd[0]}"
            ) from exc
    finally:
        watchdog.cancel()
    if watchdog.expired:
        raise AudioStemsExportError(f"command timed out after {timeout_s:g}s: {cmd[0]}")
    if proc.returncode != 0:
        msg = stderr.decode("utf-8", "replace").strip()[-2000:]
        raise AudioStemsExportError(f"command failed ({proc.returncode}): {cmd[0]}\n{msg}")
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _probe_audio_duration(path: str, timeout_s: float) -> float:
    """Return the duration in seconds of the first audio stream in ``path``."""
    proc = _run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        timeout_s,
    )
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise AudioStemsExportError(f"ffprobe returned invalid JSON for {Path(path).name}") from exc
    if not isinstance(info, dict):
        raise AudioStemsExportError(f"ffprobe returned unexpected data for {Path(path).name}")
    streams = info.get("streams", []) or []
    audio = [
        s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"
    ] if isinstance(streams, list) else []
    if not audio:
        raise AudioStemsExportError(f"source has no audio stream: {Path(path).name}")
    fmt = info.get("format", {})
    raw = audio[0].get("duration") or (fmt.get("duration") if isinstance(fmt, dict) else None)
    try:
        duration = float(raw)
    except (TypeError, ValueError) as exc:
        raise AudioStemsExportError(f"could not read audio duration of {Path(path).name}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise AudioStemsExportError(f"source has no positive duration: {Path(path).name}")
    return duration


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wav_info(path: Path) -> tuple[int, int, int, int]:
    """Return ``(sample_rate_hz, channels, sample_width_bytes, frames)`` of a PCM WAV."""
    try:
        with wave.open(str(path), "rb") as wf:
            return wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes()
    except (wave.Error, EOFError, OSError) as exc:
        raise AudioStemsExportError(f"could not read rendered WAV {path.name}: {exc}") from exc


# --------------------------------------------------------------------------- rendering


def build_stem_render_args(
    placed: Sequence[tuple[str, float, int]],
    output_path: str,
    total_samples: int,
    *,
    sample_rate_hz: int = SAMPLE_RATE_HZ,
) -> list[str]:
    """Return the FFmpeg arguments that sum ``placed`` stems (not executed).

    Each placed entry is ``(source_path, gain_db, delay_samples)``. An empty list
    renders digital silence of ``total_samples`` samples.
    """
    cmd: list[str] = ["ffmpeg", *_DET_GLOBAL, "-y"]
    if not placed:
        cmd += [
            "-f", "lavfi",
            "-i", f"anullsrc=r={sample_rate_hz}:cl=stereo",
            "-af", f"atrim=end_sample={total_samples}",
        ]
    else:
        for src, _gain, _delay in placed:
            cmd += ["-i", src]
        chains: list[str] = []
        for i, (_src, gain, delay) in enumerate(placed):
            chain = (
                f"[{i}:a:0]aformat=sample_fmts=fltp:sample_rates={sample_rate_hz}:"
                f"channel_layouts=stereo,volume={gain:.6f}dB"
            )
            if delay > 0:
                chain += f",adelay={delay}S:all=1"
            chain += (
                f",apad=whole_len={total_samples},atrim=end_sample={total_samples},"
                f"asetpts=PTS-STARTPTS[s{i}]"
            )
            chains.append(chain)
        if len(placed) > 1:
            joined = "".join(f"[s{i}]" for i in range(len(placed)))
            chains.append(
                f"{joined}amix=inputs={len(placed)}:duration=longest:dropout_transition=0:"
                f"normalize=0,atrim=end_sample={total_samples},asetpts=PTS-STARTPTS[out]"
            )
        else:
            chains.append("[s0]anull[out]")
        cmd += ["-filter_complex", ";".join(chains), "-map", "[out]"]
    cmd += [
        "-c:a", "pcm_s16le",
        "-ar", str(sample_rate_hz),
        "-ac", str(_CHANNELS),
        "-threads", "1",
        "-map_metadata", "-1",
        *_DET_OUT,
        "-f", "wav",
        output_path,
    ]
    return cmd


def _ordered(stems: Sequence[StemSpec], roles: tuple[str, ...]) -> list[StemSpec]:
    group = [s for s in stems if s.role in roles]
    return sorted(group, key=lambda s: (s.stem_id, _source(s)))


def export_me_and_dialogue_stems(
    stems: Sequence[StemSpec],
    out_dir: str | os.PathLike[str],
    *,
    duration_s: float | None = None,
    sample_rate_hz: int = SAMPLE_RATE_HZ,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    overwrite: bool = True,
    allow_paid: bool = False,
) -> StemExportResult:
    """Render time-aligned Dialogue and M&E stems plus a manifest into ``out_dir``.

    Writes ``dialogue.wav``, ``me.wav`` and ``stems_manifest.json``. A stem group with
    no members is written as digital silence of the common length, so both files
    always exist and share one length.
    """
    if allow_paid is not False:
        raise AudioStemsExportError("allow_paid must be False: stem export is local and free")
    timeout = _check_timeout(timeout_s, "timeout_s")
    probe_timeout = _check_timeout(probe_timeout_s, "probe_timeout_s")
    if not isinstance(overwrite, bool):
        raise AudioStemsExportError(f"overwrite must be a bool, got {overwrite!r}")
    if (
        isinstance(sample_rate_hz, bool)
        or not isinstance(sample_rate_hz, int)
        or sample_rate_hz <= 0
    ):
        raise AudioStemsExportError(
            f"sample_rate_hz must be a positive integer, got {sample_rate_hz!r}"
        )
    if duration_s is not None and (not _is_number(duration_s) or float(duration_s) <= 0):
        raise AudioStemsExportError(
            f"duration_s must be None or a finite number > 0, got {duration_s!r}"
        )
    out_text = _path_text(out_dir)
    if out_text is None:
        raise AudioStemsExportError(f"out_dir must be a non-empty path, got {out_dir!r}")
    problems = validate_stem_set(stems, check_files=True)
    if problems:
        raise AudioStemsExportError("invalid stem set: " + "; ".join(problems))

    out_root = Path(out_text)
    if out_root.exists() and not out_root.is_dir():
        raise AudioStemsExportError(f"out_dir exists and is not a directory: {out_root.name}")
    targets = {
        "dialogue": out_root / DIALOGUE_FILENAME,
        "me": out_root / ME_FILENAME,
        "manifest": out_root / MANIFEST_FILENAME,
    }
    if not overwrite:
        for target in targets.values():
            if target.exists():
                raise AudioStemsExportError(
                    f"output already exists and overwrite is false: {target.name}"
                )
    sources = {Path(_source(s)).resolve() for s in stems}
    for target in targets.values():
        if target.resolve() in sources:
            raise AudioStemsExportError(f"output would overwrite a source stem: {target.name}")

    _require_tool("ffmpeg")
    _require_tool("ffprobe")

    probes: dict[str, float] = {}
    for stem in stems:
        src = _source(stem)
        if src not in probes:
            probes[src] = _probe_audio_duration(src, probe_timeout)

    if duration_s is not None:
        end_s = float(duration_s)
    else:
        end_s = max(float(s.start_s) + probes[_source(s)] for s in stems)
    total_samples = int(math.ceil(end_s * sample_rate_hz - _SAMPLE_EPS))
    if total_samples < 1:
        raise AudioStemsExportError("common stem length rounds to zero samples")

    groups: dict[str, list[StemSpec]] = {
        "dialogue": _ordered(stems, DIALOGUE_ROLES),
        "me": _ordered(stems, ME_ROLES),
    }
    placed: dict[str, list[tuple[str, float, int]]] = {}
    for name, group in groups.items():
        placed[name] = [
            (_source(s), float(s.gain_db), int(round(float(s.start_s) * sample_rate_hz)))
            for s in group
        ]

    out_root.mkdir(parents=True, exist_ok=True)
    tmp_paths: dict[str, Path] = {}
    hashes: dict[str, str] = {}
    manifest: dict[str, Any] = {}
    try:
        for name in ("dialogue", "me"):
            fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp.wav", dir=out_root)
            os.close(fd)
            tmp_paths[name] = Path(tmp_name)
            _run(
                build_stem_render_args(
                    placed[name], tmp_name, total_samples, sample_rate_hz=sample_rate_hz
                ),
                timeout,
            )
            tmp = tmp_paths[name]
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise AudioStemsExportError(f"ffmpeg produced no {name} stem")
            rate, channels, width, frames = _wav_info(tmp)
            if (rate, channels, width) != (sample_rate_hz, _CHANNELS, 2):
                raise AudioStemsExportError(
                    f"{name} stem has format {rate} Hz/{channels} ch/{width * 8}-bit, expected "
                    f"{sample_rate_hz} Hz/{_CHANNELS} ch/16-bit"
                )
            if frames != total_samples:
                raise AudioStemsExportError(
                    f"{name} stem has {frames} samples, expected {total_samples}"
                )

        hashes = {name: _sha256(tmp_paths[name]) for name in ("dialogue", "me")}
        manifest = {
            "kind": "me_dialogue_stem_pack",
            "sample_rate_hz": sample_rate_hz,
            "channels": _CHANNELS,
            "sample_format": "pcm_s16le",
            "sample_count": total_samples,
            "duration_s": round(total_samples / sample_rate_hz, 9),
            "allow_paid": False,
            "outputs": {
                "dialogue": {
                    "path": DIALOGUE_FILENAME,
                    "sha256": hashes["dialogue"],
                    "stem_ids": [s.stem_id for s in groups["dialogue"]],
                },
                "me": {
                    "path": ME_FILENAME,
                    "sha256": hashes["me"],
                    "stem_ids": [s.stem_id for s in groups["me"]],
                },
            },
            "inputs": [
                {
                    "stem_id": s.stem_id,
                    "role": s.role,
                    "group": "dialogue" if s.role in DIALOGUE_ROLES else "me",
                    "path": _portable_label(Path(_source(s)), out_root),
                    "gain_db": float(s.gain_db),
                    "start_s": float(s.start_s),
                }
                for s in sorted(stems, key=lambda s: s.stem_id)
            ],
        }
        fd, manifest_tmp = tempfile.mkstemp(prefix=".manifest.", suffix=".tmp.json", dir=out_root)
        tmp_paths["manifest"] = Path(manifest_tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n")

        for name in ("dialogue", "me", "manifest"):
            os.replace(tmp_paths[name], targets[name])
            tmp_paths.pop(name)
    finally:
        for leftover in tmp_paths.values():
            leftover.unlink(missing_ok=True)

    return StemExportResult(
        out_dir=".",
        dialogue_path=DIALOGUE_FILENAME,
        me_path=ME_FILENAME,
        manifest_path=MANIFEST_FILENAME,
        sample_rate_hz=sample_rate_hz,
        channels=_CHANNELS,
        sample_count=total_samples,
        duration_s=total_samples / sample_rate_hz,
        dialogue_sha256=hashes["dialogue"],
        me_sha256=hashes["me"],
        dialogue_stem_ids=tuple(s.stem_id for s in groups["dialogue"]),
        me_stem_ids=tuple(s.stem_id for s in groups["me"]),
        manifest=manifest,
    )
