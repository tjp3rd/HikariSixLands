"""Offline WAV inspection and stem alignment checks on the 48 kHz master clock.

A stem occupies [offset_samples, offset_samples + sample_count) on the master
clock. Positive offsets start after the master; negative offsets mean pre-roll
before master sample 0. The stem must overlap the master and must not run past
its end. Partial stems are allowed unless the caller asks for full-length stems.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
import wave
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from animepipe.lipsync import _json_io as j

SAMPLE_RATE_HZ = 48000
_CHUNK = 1024 * 1024
_VALID_SAMPLE_WIDTHS = (1, 2, 3, 4)
MAX_WAV_BYTES = 512 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_DRIVE = re.compile(r"^[A-Za-z]:")
STEM_KINDS = ("vocal", "music", "dialogue", "sfx", "other")


class SongSidecarError(j.LipsyncDataError):
    """A song sidecar or one of its inputs is invalid."""


class StemCheckError(SongSidecarError):
    """A stem does not agree with the master audio."""


class SliceCheckError(SongSidecarError):
    """A requested sample range or a referenced file failed verification."""


@dataclass(frozen=True)
class WavInfo:
    path: Path
    sha256: str
    sample_rate_hz: int
    sample_count: int
    channels: int
    sample_width: int


def as_path(
    value: Any, where: str = "path", error: type[SongSidecarError] = SongSidecarError
) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise error(f"{where}: expected a file path, got {value!r}")
    try:
        text = os.fspath(value)
    except TypeError as exc:
        raise error(f"{where}: expected a file path, got {value!r}") from exc
    if not isinstance(text, str) or not text.strip():
        raise error(f"{where}: expected a non-empty file path, got {text!r}")
    if "\x00" in text:
        raise error(f"{where}: path contains a NUL character")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise error(f"{where}: path is not valid Unicode") from exc
    if any(
        ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch in "\u2028\u2029" for ch in text
    ):
        raise error(f"{where}: path contains control characters")
    return Path(text)


def absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def store_path(path: Path, base: Path, where: str) -> str:
    base_abs = absolute(base)
    if base_abs.is_symlink():
        raise SongSidecarError(f"{where}: base directory is a symbolic link: {str(base_abs)!r}")
    target_abs = absolute(path)
    try:
        relative = os.path.relpath(target_abs, base_abs)
    except ValueError as exc:
        raise SongSidecarError(
            f"{where}: cannot store {str(path)!r} relative to {str(base)!r}"
        ) from exc
    rel_path = Path(relative)
    if ".." in rel_path.parts:
        raise SongSidecarError(
            f"{where}: parent traversal ('..') is not allowed in stored sidecar path: {rel_path.as_posix()!r}"
        )
    cur = base_abs
    for part in rel_path.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            raise SongSidecarError(f"{where}: symbolic link not allowed in path: {str(cur)!r}")
    text = rel_path.as_posix()
    if "\\" in text or _DRIVE.match(text):
        raise SongSidecarError(f"{where}: path is not portable: {text!r}")
    return text


def resolve_path(
    value: Any,
    base: str | Path,
    where: str = "path",
    error: type[SongSidecarError] = SongSidecarError,
) -> Path:
    path = as_path(value, where, error)
    text = os.fspath(value)
    if "\\" in text or _DRIVE.match(text) or "://" in text:
        raise error(f"{where}: expected a local portable path, got {text!r}")
    if path.is_absolute() or text.startswith("/"):
        raise error(f"{where}: absolute paths are not allowed in saved sidecars: {text!r}")
    if ".." in path.parts:
        raise error(f"{where}: parent traversal ('..') is not allowed in saved sidecars: {text!r}")
    base_path = absolute(as_path(base, "base_dir", error))
    if base_path.is_symlink():
        raise error(f"{where}: base directory is a symbolic link: {str(base_path)!r}")
    cur = base_path
    for part in path.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            raise error(f"{where}: symbolic link not allowed in path: {str(cur)!r}")
    return absolute(cur)


@contextmanager
def open_regular(
    path: str | Path,
    where: str,
    error: type[SongSidecarError] = SongSidecarError,
) -> Iterator[BinaryIO]:
    source = as_path(path, where, error)
    fd: int | None = None
    try:
        info = source.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise error(
                f"{where}: expected a regular file, not a symlink or special file: {source}"
            )
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_CLOEXEC", "O_NOCTTY", "O_NOFOLLOW", "O_NONBLOCK"):
            flags |= getattr(os, flag, 0)
        fd = os.open(source, flags)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise error(f"{where}: expected a regular file: {source}")
        stream = os.fdopen(fd, "rb")
        fd = None
    except OSError as exc:
        raise error(f"{where}: cannot read {source}: {exc.strerror or exc}") from exc
    finally:
        if fd is not None:
            os.close(fd)
    try:
        with stream:
            yield stream
    except OSError as exc:
        raise error(f"{where}: cannot read {source}: {exc.strerror or exc}") from exc


def read_bytes(
    path: str | Path,
    where: str,
    *,
    limit: int = j.DEFAULT_MAX_BYTES,
    error: type[SongSidecarError] = SongSidecarError,
) -> bytes:
    with open_regular(path, where, error) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise error(f"{where}: file exceeds the {limit}-byte limit: {path}")
    return data


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(
    path: str | Path,
    where: str,
    error: type[SongSidecarError] = SongSidecarError,
) -> str:
    digest = hashlib.sha256()
    with open_regular(path, where, error) as stream:
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def decode_text(
    data: bytes, where: str, error: type[SongSidecarError] = SongSidecarError
) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise error(f"{where}: file is not valid UTF-8") from exc


def parse_json_bytes(
    data: bytes, where: str, error: type[SongSidecarError] = SongSidecarError
) -> Any:
    try:
        return j.parse_json(decode_text(data, where, error), where)
    except SongSidecarError as exc:
        raise error(str(exc)) from exc
    except j.LipsyncDataError as exc:
        raise error(str(exc)) from exc


def inspect_wav(
    path: str | Path,
    where: str = "audio",
    *,
    error: type[SongSidecarError] = SongSidecarError,
) -> WavInfo:
    """Read and hash one 48 kHz PCM WAV, rejecting truncated audio data."""
    source = as_path(path, where, error)
    if source.suffix.lower() != ".wav":
        raise error(f"{where}: expected a .wav file, got {str(source)!r}")
    with open_regular(source, where, error) as stream:
        file_size = os.fstat(stream.fileno()).st_size
        if file_size > MAX_WAV_BYTES:
            raise error(
                f"{where}: WAV file exceeds the {MAX_WAV_BYTES}-byte limit ({file_size} bytes)"
            )
        try:
            with wave.open(stream, "rb") as wav:
                rate = wav.getframerate()
                channels = wav.getnchannels()
                width = wav.getsampwidth()
                count = wav.getnframes()
                compression = wav.getcomptype()
                if rate != SAMPLE_RATE_HZ:
                    raise error(
                        f"{where}: sample rate is {rate} Hz, expected {SAMPLE_RATE_HZ} Hz; "
                        "resample the audio before building the sidecar"
                    )
                if channels not in (1, 2):
                    raise error(f"{where}: expected 1 or 2 channels, got {channels}")
                if compression != "NONE":
                    raise error(
                        f"{where}: expected uncompressed PCM, got {compression!r}"
                    )
                if count < 1:
                    raise error(f"{where}: audio contains no samples")
                if width not in _VALID_SAMPLE_WIDTHS:
                    raise error(
                        f"{where}: unsupported sample width {width}; expected one of {_VALID_SAMPLE_WIDTHS}"
                    )
                frame_size = channels * width
                block = max(1, _CHUNK // frame_size)
                read = 0
                while read < count:
                    wanted = min(block, count - read)
                    frames = wav.readframes(wanted)
                    if len(frames) != wanted * frame_size:
                        raise error(
                            f"{where}: truncated WAV; header declares {count} samples, "
                            f"audio ends after {read + len(frames) // frame_size} complete samples"
                        )
                    read += wanted
            # Inspect the RIFF data chunk size directly so a partial trailing
            # sample frame (data_size % frame_size != 0) is never silently ignored.
            stream.seek(0)
            riff_header = stream.read(12)
            if len(riff_header) == 12 and riff_header[:4] == b"RIFF" and riff_header[8:12] == b"WAVE":
                data_chunk_size: int | None = None
                while True:
                    hdr = stream.read(8)
                    if len(hdr) < 8:
                        break
                    chunk_id, chunk_size = struct.unpack("<4sI", hdr)
                    if chunk_id == b"data":
                        data_chunk_size = chunk_size
                        break
                    stream.seek(chunk_size + (chunk_size & 1), os.SEEK_CUR)
                if data_chunk_size is not None and data_chunk_size % frame_size != 0:
                    raise error(
                        f"{where}: WAV data chunk has a partial trailing sample frame "
                        f"({data_chunk_size} bytes is not a multiple of frame size {frame_size})"
                    )
        except SongSidecarError:
            raise
        except (wave.Error, EOFError, RuntimeError) as exc:
            raise error(
                f"{where}: cannot read WAV {source}: {str(exc) or type(exc).__name__}"
            ) from exc
        stream.seek(0)
        digest = hashlib.sha256()
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return WavInfo(source, digest.hexdigest(), rate, count, channels, width)


def signed_integer(
    value: Any, where: str, error: type[SongSidecarError] = SongSidecarError
) -> int:
    if type(value) is not int:
        raise error(f"{where}: expected an integer number of samples, got {value!r}")
    return value


def sequence(
    value: Any, where: str, error: type[SongSidecarError] = SongSidecarError
) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise error(f"{where}: expected a list, got {type(value).__name__}")
    return value


def check_stem_bounds(
    master_count: int,
    stem_count: int,
    offset_samples: int,
    where: str,
    *,
    require_full_length: bool = False,
    error: type[SongSidecarError] = StemCheckError,
) -> None:
    offset = signed_integer(offset_samples, f"{where}.offset_samples", error)
    end = offset + stem_count
    placement = f"stem covers master samples [{offset}, {end})"
    if end > master_count:
        raise error(
            f"{where}: length/offset mismatch: {stem_count} samples at "
            f"offset_samples={offset}; {placement}, beyond master length {master_count}"
        )
    if offset >= master_count or end <= 0:
        raise error(
            f"{where}: offset mismatch: {placement}, which does not overlap "
            f"master samples [0, {master_count})"
        )
    if require_full_length and (offset > 0 or end != master_count):
        raise error(
            f"{where}: length/offset mismatch: {placement}; full-length stem must cover "
            f"master samples [0, {master_count})"
        )


def check_stem(
    master: WavInfo,
    stem: Mapping[str, Any],
    *,
    base_dir: str | Path | None = None,
    require_full_length: bool = False,
) -> dict[str, Any]:
    """Check one stem against the master and return its sidecar record.

    Relative stem paths resolve against base_dir when given, otherwise against
    the current working directory. Declared hashes, rates and sample counts must
    match the file. expected_offset_samples is an optional assertion that is not
    copied into the result.
    """
    if not isinstance(master, WavInfo):
        raise StemCheckError("master: expected WavInfo from inspect_wav")
    try:
        data = j.obj(
            stem,
            "stem",
            ("stem_id", "kind", "path"),
            (
                "sha256",
                "speaker_id",
                "sample_rate_hz",
                "sample_count",
                "offset_samples",
                "license_ref",
                "expected_offset_samples",
            ),
        )
    except j.LipsyncDataError as exc:
        raise StemCheckError(str(exc)) from exc
    stem_id = data["stem_id"]
    if not isinstance(stem_id, str) or not _ID.fullmatch(stem_id):
        raise StemCheckError(f"stem.stem_id: invalid id {stem_id!r}")
    where = f"stem {stem_id!r}"
    if data["kind"] not in STEM_KINDS:
        raise StemCheckError(
            f"{where}.kind: expected one of {', '.join(STEM_KINDS)}, got {data['kind']!r}"
        )
    if type(require_full_length) is not bool:
        raise StemCheckError("require_full_length: expected a boolean")
    offset = signed_integer(
        data.get("offset_samples", 0), f"{where}.offset_samples", StemCheckError
    )
    if "expected_offset_samples" in data:
        expected = signed_integer(
            data["expected_offset_samples"],
            f"{where}.expected_offset_samples",
            StemCheckError,
        )
        if offset != expected:
            raise StemCheckError(
                f"{where}: offset mismatch: offset_samples={offset}, expected {expected}"
            )
    path = as_path(data["path"], f"{where}.path", StemCheckError)
    if base_dir is not None:
        path = resolve_path(data["path"], base_dir, f"{where}.path", StemCheckError)
    info = inspect_wav(path, where, error=StemCheckError)
    if master.sample_rate_hz != SAMPLE_RATE_HZ:
        raise StemCheckError(
            f"master_audio: sample rate is {master.sample_rate_hz} Hz, "
            f"expected {SAMPLE_RATE_HZ} Hz"
        )
    for key, actual in (
        ("sample_rate_hz", info.sample_rate_hz),
        ("sample_count", info.sample_count),
        ("sha256", info.sha256),
    ):
        if key in data:
            declared = data[key]
            if type(declared) is not type(actual) or declared != actual:
                label = {
                    "sha256": "hash",
                    "sample_count": "length",
                    "sample_rate_hz": "sample rate",
                }[key]
                raise StemCheckError(
                    f"{where}: {label} mismatch: declared {key}={declared!r}, "
                    f"file has {actual!r}"
                )
    check_stem_bounds(
        master.sample_count,
        info.sample_count,
        offset,
        where,
        require_full_length=require_full_length,
    )
    result: dict[str, Any] = {
        "kind": data["kind"],
        "offset_samples": offset,
        "path": os.fspath(data["path"]),
        "sample_count": info.sample_count,
        "sample_rate_hz": info.sample_rate_hz,
        "sha256": info.sha256,
        "stem_id": stem_id,
    }
    if "speaker_id" in data:
        speaker = data["speaker_id"]
        if not isinstance(speaker, str) or not _ID.fullmatch(speaker):
            raise StemCheckError(f"{where}.speaker_id: invalid id {speaker!r}")
        result["speaker_id"] = speaker
    if "license_ref" in data:
        license_ref = data["license_ref"]
        if not isinstance(license_ref, str) or not license_ref.strip():
            raise StemCheckError(
                f"{where}.license_ref: expected a non-empty license reference"
            )
        result["license_ref"] = license_ref
    return {key: result[key] for key in sorted(result)}


def check_stems(
    master: WavInfo | str | Path,
    stems: Sequence[Mapping[str, Any]],
    *,
    base_dir: str | Path | None = None,
    require_full_length: bool = False,
) -> list[dict[str, Any]]:
    """Check every stem; stop at the first mismatch with a StemCheckError."""
    if isinstance(master, WavInfo):
        info = master
    else:
        master_path = as_path(master, "master_audio", StemCheckError)
        if base_dir is not None:
            master_path = resolve_path(master, base_dir, "master_audio", StemCheckError)
        info = inspect_wav(master_path, "master_audio", error=StemCheckError)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for stem in sequence(stems, "stems", StemCheckError):
        result = check_stem(
            info, stem, base_dir=base_dir, require_full_length=require_full_length
        )
        if result["stem_id"] in seen:
            raise StemCheckError(f"stems: duplicate stem_id {result['stem_id']!r}")
        seen.add(result["stem_id"])
        results.append(result)
    return results


__all__ = [
    "SAMPLE_RATE_HZ",
    "SliceCheckError",
    "SongSidecarError",
    "StemCheckError",
    "WavInfo",
    "check_stem",
    "check_stems",
    "inspect_wav",
]
