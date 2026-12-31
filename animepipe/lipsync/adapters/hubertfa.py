"""Offline HubertFA timing adapter.

Real HubertFA runs are UNVERIFIED: this adapter is tested with fake executables
only. Nothing here installs a tool, downloads a model or contacts the network.

Discovery uses the component's own environment named by the registry's
`install_env`. The environment must contain either a `hubertfa` wrapper
executable (same arguments as HubertFA v0.0.7 `onnx_infer.py`, plus
`--version`), or a HubertFA checkout in `<env>/HubertFA`, which is run with
that environment's own Python. A checkout reports its version from
`<env>/hubertfa.version` or from its local Git tags.
Relative request paths are resolved against the caller's current directory.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import os
import re
import shutil
import stat
import tempfile
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from animepipe._mvm_subprocess import (
    DEFAULT_MAX_OUTPUT_BYTES,
    SubprocessTimeoutError,
    check_no_symlink_in_path,
    resolve_executable,
    run_bounded_subprocess,
    scrubbed_env,
)
from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters.base import (
    SAMPLE_RATE_HZ,
    AdapterStatus,
    TimingRequest,
    TimingResult,
)
from animepipe.lipsync.component_registry import (
    Component,
    ComponentRegistryError,
    ComponentUnavailableError,
    load_component_registry,
)
from animepipe.lipsync.track import ARPABET_TO_RHUBARB
from animepipe.lipsync.pronunciation import (
    LyricSegment,
    LyricSegments,
    PronunciationOverrides,
    load_lyric_segments,
    load_pronunciation_overrides,
    normalize_lyrics,
    parse_dictionary,
    render_aligner_label,
)

VERSION_TIMEOUT_S = 30.0
_MAX_TEXT_BYTES = 8 * 1024 * 1024
# Aligners resample audio and may extend a final boundary slightly.
_END_TOLERANCE_S = Fraction(1, 1000)
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
_VERSION_OUTPUT = re.compile(
    r"(?<![A-Za-z0-9_.])v?([0-9]+[.][0-9]+[.][0-9]+(?:[.][0-9]+)?"
    r"(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?(?:[+][A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?)"
    r"(?![A-Za-z0-9_.])"
)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SPEAKER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class AlignerError(j.LipsyncDataError):
    """An external aligner failed or produced invalid output."""


# ARPAbet -> Rhubarb shapes come from the shared LipSyncTrack mapping
# (animepipe.lipsync.track.ARPABET_TO_RHUBARB), the single source of truth.
# MFA's English model uses its own IPA-like phone set.
_ARPABET_TO_MFA: dict[str, str] = {
    "_r": "ɹ",
    "aa": "ɑ",
    "ae": "æ",
    "ah": "ɐ",
    "ao": "ɔ",
    "aw": "aw",
    "ax": "ə",
    "ay": "aj",
    "b": "b",
    "ch": "tʃ",
    "d": "d",
    "dh": "ð",
    "dx": "ɾ",
    "eh": "ɛ",
    "er": "ɚ",
    "ey": "ej",
    "f": "f",
    "g": "ɡ",
    "hh": "h",
    "ih": "ɪ",
    "iy": "i",
    "jh": "dʒ",
    "k": "k",
    "l": "l",
    "m": "m",
    "n": "n",
    "ng": "ŋ",
    "ow": "ow",
    "oy": "ɔj",
    "p": "p",
    "r": "ɹ",
    "s": "s",
    "sh": "ʃ",
    "t": "t",
    "th": "θ",
    "uh": "ʊ",
    "uw": "u",
    "v": "v",
    "w": "w",
    "y": "j",
    "z": "z",
    "zh": "ʒ",
}
# Extra MFA IPA variants derived from the shared ARPABET_TO_RHUBARB map so
# every alias stays synchronized with the canonical phoneme table (e.g. əw -> ow -> F).
_MFA_EXTRA_IPA_TO_ARPABET: dict[str, str] = {
    "kp": "p",
    "c": "k",
    "ʈ": "t",
    "ɖ": "d",
    "ɟ": "g",
    "ç": "sh",
    "ɲ": "n",
    "a": "ae",
    "aː": "ae",
    "e": "ey",
    "eː": "ey",
    "ɛː": "eh",
    "ɑː": "aa",
    "o": "ao",
    "oː": "ao",
    "ɒ": "ao",
    "ɒː": "ao",
    "əw": "ow",
    "ɜ": "er",
    "ɜː": "er",
    "ɝ": "er",
    "uː": "uw",
    "ʉ": "uw",
    "ʉː": "uw",
    "ʋ": "v",
    "ɫ": "l",
    "ʎ": "l",
}
_MFA_IPA_TO_ARPABET: dict[str, str] = {
    **{ipa: arpa for arpa, ipa in _ARPABET_TO_MFA.items()},
    **_MFA_EXTRA_IPA_TO_ARPABET,
}
_MFA_TO_RHUBARB: dict[str, str] = {
    ipa: ARPABET_TO_RHUBARB[arpa] for ipa, arpa in _MFA_IPA_TO_ARPABET.items()
}
_SILENCE = frozenset({"", "sp", "sil", "silence", "<eps>", "pau"})


def _phone_event(
    label: str, start: int, end: int, *, mfa: bool = False
) -> dict[str, Any]:
    """Map one aligner phone label to a LipSyncTrack event; fail on unknown labels."""
    phone = label.strip()
    if "/" in phone:
        language, phone = phone.split("/", 1)
        if language != "en":
            raise AlignerError(f"Aligner returned a non-English phone {label!r}")
    event: dict[str, Any] = {"start_sample": start, "end_sample": end}
    low = phone.lower()
    if low in _SILENCE:
        event.update(rhubarb_shape="X", rest=True)
        return event
    if low == "ap":
        event.update(rhubarb_shape="C", phoneme=phone, breath=True)
        return event
    shape = None
    if mfa:
        arpa = _MFA_IPA_TO_ARPABET.get(phone)
        shape = ARPABET_TO_RHUBARB.get(arpa) if arpa is not None else None
        if shape is None:
            shape = _MFA_TO_RHUBARB.get(phone.rstrip("ʲʰʷ̪̩"))
    if shape is None:
        arpa = (
            re.sub(r"[0-2]$", "", low) if re.fullmatch(r"[a-z_]+[0-2]?", low) else low
        )
        shape = ARPABET_TO_RHUBARB.get(arpa)
    if shape is None:
        raise AlignerError(f"Aligner returned an unknown phone {label!r}")
    event.update(rhubarb_shape=shape, phoneme=phone)
    return event


def _abs(path: str | Path, where: str) -> Path:
    try:
        value = os.fspath(path)
        if not isinstance(value, str) or not value or chr(0) in value:
            raise ValueError("expected a non-empty path without NUL characters")
        return Path(os.path.abspath(value))
    except (TypeError, ValueError, OSError) as exc:
        raise AlignerError(f"{where}: invalid path: {exc}") from exc


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _read_bounded_bytes(path: str | Path, *, max_bytes: int = _MAX_TEXT_BYTES) -> bytes:
    """Read a bounded regular file; reject symbolic links, FIFOs and devices."""
    source = _abs(path, "alignment data")
    fd: int | None = None
    try:
        if not stat.S_ISREG(source.lstat().st_mode):
            raise AlignerError(
                f"{source.name}: expected a regular file, not a link or special file"
            )
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_CLOEXEC", "O_NOCTTY", "O_NOFOLLOW", "O_NONBLOCK"):
            flags |= getattr(os, flag, 0)
        fd = os.open(source, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AlignerError(f"{source.name}: expected a regular file")
        if info.st_size > max_bytes:
            raise AlignerError(f"{source.name}: file exceeds {max_bytes} bytes")
        with os.fdopen(fd, "rb") as stream:
            fd = None
            data = stream.read(max_bytes + 1)
    except OSError as exc:
        raise AlignerError(
            f"{source.name}: cannot read file: {exc.strerror or exc}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > max_bytes:
        raise AlignerError(f"{source.name}: file exceeds {max_bytes} bytes")
    return data


def _read_text(path: str | Path, *, max_bytes: int = _MAX_TEXT_BYTES) -> str:
    """Read a bounded regular text file; reject symbolic links, FIFOs and devices."""
    source = _abs(path, "alignment data")
    data = _read_bounded_bytes(source, max_bytes=max_bytes)
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AlignerError(f"{source.name}: file is not valid UTF-8 or UTF-16") from exc


def _seconds(value: str, where: str) -> Fraction:
    text = value.strip()
    if len(text) > 64 or not _NUMBER.fullmatch(text):
        raise AlignerError(f"{where}: invalid time {value!r}")
    result = Fraction(text)
    if result < 0:
        raise AlignerError(f"{where}: time {value!r} is negative")
    return result


Interval = tuple[Fraction, Fraction, str]


def _rest(start: int, end: int) -> dict[str, Any]:
    return {
        "start_sample": start,
        "end_sample": end,
        "rhubarb_shape": "X",
        "rest": True,
    }


def _events(
    intervals: Sequence[Interval],
    *,
    start_sample: int,
    end_sample: int | None,
    mfa: bool = False,
) -> tuple[dict[str, Any], ...]:
    if type(start_sample) is not int or start_sample < 0:
        raise AlignerError("start_sample must be an integer >= 0")
    if end_sample is not None and (
        type(end_sample) is not int or end_sample <= start_sample
    ):
        raise AlignerError("end_sample must be an integer greater than start_sample")
    if not intervals:
        raise AlignerError("Aligner output contains no phone intervals")
    events: list[dict[str, Any]] = []
    previous_time = Fraction(0)
    cursor = start_sample
    limit = (
        None
        if end_sample is None
        else Fraction(end_sample - start_sample, SAMPLE_RATE_HZ)
    )

    def convert(value: Fraction) -> int:
        if limit is not None and value > limit and end_sample is not None:
            return end_sample
        return start_sample + round(value * SAMPLE_RATE_HZ)

    for idx, (begin, finish, label) in enumerate(intervals):
        where = f"phone interval {idx + 1}"
        if finish < begin:
            raise AlignerError(f"{where}: end time is before start time")
        if begin < previous_time:
            raise AlignerError(f"{where}: overlaps or precedes the previous interval")
        if limit is not None and (finish > limit + _END_TOLERANCE_S or begin > limit):
            raise AlignerError(f"{where}: extends beyond the end of the audio segment")
        previous_time = finish
        start = convert(begin)
        end = convert(finish)
        event = _phone_event(label, start, end, mfa=mfa)
        if end == start:
            continue
        if start > cursor:
            events.append(_rest(cursor, start))
        events.append(event)
        cursor = end
    if end_sample is not None and cursor < end_sample:
        events.append(_rest(cursor, end_sample))
    return tuple(events)


_LEX = re.compile(
    r'\s+|(?P<q>"(?:[^"]|"")*")|(?P<eq>=)|(?P<w>[^\s"=]+)|(?P<bad>.)', re.S
)


def _textgrid_intervals(text: str) -> list[Interval]:
    lines = text.replace(chr(13) + chr(10), chr(10)).split(chr(10), 2)
    if len(lines) < 3:
        raise AlignerError("TextGrid: missing header")
    if not re.fullmatch(r'File type\s*=\s*"ooTextFile(?: short)?"', lines[0].strip()):
        raise AlignerError("TextGrid: expected a Praat text file")
    if not re.fullmatch(r'Object class\s*=\s*"TextGrid"', lines[1].strip()):
        raise AlignerError("TextGrid: object class is not TextGrid")
    tokens: list[tuple[str, str]] = []
    for match in _LEX.finditer(lines[2]):
        kind = match.lastgroup
        if kind is None:
            continue
        if kind == "bad":
            raise AlignerError("TextGrid: unterminated quoted string")
        value = match.group(kind)
        tokens.append((kind, value[1:-1].replace('""', '"') if kind == "q" else value))

    values: list[tuple[str, str]] = []
    if any(kind == "eq" for kind, _ in tokens):
        idx = 0
        while idx < len(tokens):
            kind, value = tokens[idx]
            if kind == "eq":
                if idx + 1 >= len(tokens) or tokens[idx + 1][0] == "eq":
                    raise AlignerError("TextGrid: missing value after '='")
                values.append(tokens[idx + 1])
                idx += 2
                continue
            if kind == "w" and value in ("<exists>", "<absent>"):
                values.append((kind, value))
            idx += 1
    else:
        values = tokens

    pos = 0

    def take(quoted: bool = False) -> str:
        nonlocal pos
        if pos >= len(values):
            raise AlignerError("TextGrid: unexpected end of file")
        kind, value = values[pos]
        pos += 1
        if (kind == "q") != quoted:
            raise AlignerError(f"TextGrid: unexpected value {value!r}")
        return value

    def count() -> int:
        value = take()
        if not re.fullmatch(r"[0-9]{1,7}", value):
            raise AlignerError(f"TextGrid: invalid count {value!r}")
        number = int(value)
        if number > len(values):
            raise AlignerError("TextGrid: count exceeds the available data")
        return number

    _seconds(take(), "TextGrid xmin")
    _seconds(take(), "TextGrid xmax")
    if take() != "<exists>":
        raise AlignerError("TextGrid: no tiers are present")
    phones: list[list[Interval]] = []
    for _ in range(count()):
        tier_class = take(True)
        name = take(True)
        _seconds(take(), "TextGrid tier xmin")
        _seconds(take(), "TextGrid tier xmax")
        intervals: list[Interval] = []
        tier_count = count()
        if tier_class == "IntervalTier":
            for idx in range(tier_count):
                where = f"TextGrid tier {name!r} interval {idx + 1}"
                begin = _seconds(take(), where)
                finish = _seconds(take(), where)
                intervals.append((begin, finish, take(True)))
            low = name.strip().lower()
            if low in ("phones", "phone", "phonemes", "phoneme") or low.endswith(
                " - phones"
            ):
                phones.append(intervals)
        elif tier_class == "TextTier":
            for _ in range(tier_count):
                _seconds(take(), "TextGrid point")
                take(True)
        else:
            raise AlignerError(f"TextGrid: unsupported tier class {tier_class!r}")
    if pos != len(values):
        raise AlignerError("TextGrid: unexpected data after the last tier")
    if len(phones) != 1:
        raise AlignerError(f"TextGrid: expected one phones tier, found {len(phones)}")
    return phones[0]


def _csv_intervals(text: str) -> list[Interval]:
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise AlignerError(f"CSV: {exc}") from exc
    rows = [row for row in rows if row]
    if not rows:
        raise AlignerError("CSV: empty file")
    header = [name.strip().lower() for name in rows[0]]
    if len(set(header)) != len(header):
        raise AlignerError("CSV: duplicate column names")

    def find(*names: str) -> int | None:
        found = [header.index(name) for name in names if name in header]
        if len(found) > 1:
            raise AlignerError(f"CSV: ambiguous columns {', '.join(names)}")
        return found[0] if found else None

    def column(*names: str) -> int:
        found = find(*names)
        if found is None:
            raise AlignerError(f"CSV: missing column {names[0]!r}")
        return found

    begin_col = column("begin", "start", "xmin", "start_s")
    end_col = column("end", "xmax", "end_s")
    label_col = column("label", "phoneme", "phone", "text")
    type_col = find("type")
    speaker_col = find("speaker")

    intervals: list[Interval] = []
    speakers: set[str] = set()
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            raise AlignerError(
                f"CSV row {idx}: expected {len(header)} columns, got {len(row)}"
            )
        if type_col is not None:
            kind = row[type_col].strip().lower()
            if kind in ("words", "word"):
                continue
            if kind not in ("phones", "phone", "phonemes", "phoneme"):
                raise AlignerError(
                    f"CSV row {idx}: unknown interval type {row[type_col]!r}"
                )
        if speaker_col is not None:
            speakers.add(row[speaker_col])
        where = f"CSV row {idx}"
        intervals.append(
            (
                _seconds(row[begin_col], where),
                _seconds(row[end_col], where),
                row[label_col],
            )
        )
    if len(speakers) > 1:
        raise AlignerError("CSV: expected one speaker's phone intervals")
    return intervals


def _parse_alignment(
    path: str | Path,
    *,
    start_sample: int = 0,
    end_sample: int | None = None,
    mfa: bool = False,
) -> tuple[dict[str, Any], ...]:
    source = _abs(path, "alignment output")
    text = _read_text(source)
    suffix = source.suffix.lower()
    if suffix == ".textgrid":
        intervals = _textgrid_intervals(text)
    elif suffix == ".csv":
        intervals = _csv_intervals(text)
    else:
        raise AlignerError(f"{source.name}: expected a .TextGrid or .csv file")
    return _events(intervals, start_sample=start_sample, end_sample=end_sample, mfa=mfa)


def parse_alignment(
    path: str | Path, *, start_sample: int = 0, end_sample: int | None = None
) -> tuple[dict[str, Any], ...]:
    """Convert HubertFA TextGrid/CSV phones to absolute 48 kHz half-open events."""
    return _parse_alignment(path, start_sample=start_sample, end_sample=end_sample)


@dataclass(frozen=True)
class _Install:
    root: Path
    bindir: Path
    command: tuple[str, ...]
    source: Path | None = None


@dataclass(frozen=True)
class _Ready:
    component: Component
    install: _Install
    model: Path
    version: str


@dataclass
class _Piece:
    name: str
    segment: LyricSegment
    lab: str
    dictionary: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _tail(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace").strip()[-4000:]


def _run(
    name: str,
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> tuple[str, str]:
    try:
        result = run_bounded_subprocess(
            command,
            cwd=cwd,
            env=env,
            timeout_s=timeout,
            max_output_bytes=max_output_bytes,
        )
    except SubprocessTimeoutError as exc:
        raise AlignerError(
            f"{name}: timed out after {timeout:g} s; stderr: {_tail(exc.stderr_bytes)}"
        ) from exc
    except OSError as exc:
        raise AlignerError(f"{name}: could not start {command[0]!r}: {exc}") from exc
    if result.returncode != 0:
        raise AlignerError(
            f"{name}: exited with code {result.returncode}; stderr: {_tail(result.stderr_bytes)}"
        )
    return result.stdout, result.stderr


def _executable(bindir: Path, names: Sequence[str]) -> Path | None:
    for name in names:
        candidate = bindir / (name + ".exe" if os.name == "nt" else name)
        if _is_file(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _bins(root: Path) -> list[Path]:
    if os.name == "nt":
        return [root / "Scripts", root, root / "Library" / "bin", root / "bin"]
    return [root / "bin"]


def _normalized_version(version: str) -> str:
    if _COMMIT.fullmatch(version):
        return version
    return version[1:] if version.startswith("v") else version


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline=chr(10)) as stream:
        stream.write(text)


def _dictionary_text(entries: Mapping[str, Sequence[str]]) -> str:
    return "".join(
        f"{word}{chr(9)}{' '.join(entries[word])}{chr(10)}" for word in sorted(entries)
    )


class _ExternalAligner:
    """Shared execution flow for the two external English aligners."""

    aligner_id: str = ""
    registry_component_id: str | None = None

    def __init__(
        self,
        *,
        registry_path: str | Path | None = None,
        envs_root: str | Path | None = None,
        model_path: str | Path | None = None,
        dictionary_path: str | Path | None = None,
        timeout_s: float = 300.0,
    ) -> None:
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s <= 0
        ):
            raise ValueError("timeout_s must be a positive finite number")
        self.registry_path = (
            None if registry_path is None else _abs(registry_path, "registry_path")
        )
        self.envs_root = None if envs_root is None else _abs(envs_root, "envs_root")
        self.model_path = None if model_path is None else _abs(model_path, "model_path")
        self.dictionary_path = (
            None
            if dictionary_path is None
            else _abs(dictionary_path, "dictionary_path")
        )
        self.timeout_s = float(timeout_s)

    def _unavailable(self, reason: str, detail: str) -> ComponentUnavailableError:
        return ComponentUnavailableError(self.registry_component_id, reason, detail)

    def _environment_roots(self, name: str) -> list[Path]:
        if self.envs_root is not None:
            return [self.envs_root / name]
        roots: list[Path] = []
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            if not entry or not os.path.isabs(entry):
                continue
            path = Path(os.path.abspath(entry))
            if path.name in ("bin", "Scripts") and path.parent.name == name:
                roots.append(path.parent)
        for key in ("CONDA_PREFIX", "VIRTUAL_ENV"):
            active = os.environ.get(key)
            if active and os.path.isabs(active):
                prefix = Path(os.path.abspath(active))
                if prefix.name == name:
                    roots.append(prefix)
                if key == "CONDA_PREFIX":
                    roots.append(prefix / "envs" / name)
                    if prefix.parent.name == "envs":
                        roots.append(prefix.parent / name)
        try:
            home: Path | None = Path.home()
        except RuntimeError:
            home = None
        if home is not None:
            roots.extend(
                [home / ".animepipe" / "envs" / name, home / ".virtualenvs" / name]
            )
            for conda in (
                "miniconda3",
                "miniforge3",
                "anaconda3",
                "mambaforge3",
                "mambaforge",
            ):
                roots.append(home / conda / "envs" / name)
        local = os.environ.get("LOCALAPPDATA")
        if os.name == "nt" and local and os.path.isabs(local):
            for conda in ("miniconda3", "miniforge3", "anaconda3"):
                roots.append(Path(local) / conda / "envs" / name)
        unique: list[Path] = []
        for root in roots:
            if root not in unique:
                unique.append(root)
        return unique

    def _find_in(self, root: Path) -> _Install | None:
        for bindir in _bins(root):
            exe = _executable(bindir, (self.aligner_id,))
            if exe is not None:
                return _Install(root, bindir, (str(exe),))
        return None

    def _locate(self, component: Component) -> _Install:
        name = component.install_env
        for root in self._environment_roots(name):
            found = self._find_in(root)
            if found is not None:
                return found
        detail = (
            f"{self.aligner_id} executable not found in its install environment {name!r}; "
            f"add {name}/bin to PATH or pass envs_root"
        )
        if self.envs_root is None:
            other = shutil.which(self.aligner_id)
            if other:
                detail += f"; ignored {other!r} because it is outside that environment"
        raise self._unavailable("not_found", detail)

    def _child_env(self, install: _Install) -> dict[str, str]:
        paths = [str(install.bindir)]
        for bindir in _bins(install.root):
            if str(bindir) not in paths:
                paths.append(str(bindir))
        extra = ("MFA_ROOT_DIR",) if self.aligner_id == "mfa" else ()
        return scrubbed_env(
            extra_allowed=extra,
            prepend_path=paths,
            overrides={
                "PYTHONDONTWRITEBYTECODE": "1",
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "PYTHONIOENCODING": "utf-8",
            },
        )

    def _version(self, install: _Install, pinned: str, cwd: Path) -> str | None:
        args = ["version"] if self.aligner_id == "mfa" else ["--version"]
        out, err = _run(
            self.aligner_id + " version check",
            [*install.command, *args],
            cwd=cwd,
            env=self._child_env(install),
            timeout=min(self.timeout_s, VERSION_TIMEOUT_S),
        )
        for stream in (out, err):
            if _COMMIT.fullmatch(pinned):
                match = re.search(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", stream)
            else:
                match = _VERSION_OUTPUT.search(stream)
            if match:
                return match.group(0) if _COMMIT.fullmatch(pinned) else match.group(1)
        return None

    def _model(self, install: _Install) -> Path:
        raise NotImplementedError

    def _ready(self, cwd: Path | None = None) -> _Ready:
        cid = self.registry_component_id
        assert cid is not None
        try:
            component = load_component_registry(self.registry_path).require(cid)
        except ComponentUnavailableError:
            raise
        except ComponentRegistryError as exc:
            raise self._unavailable("registry_error", str(exc)) from exc
        if component.kind != "aligner":
            raise self._unavailable(
                "wrong_kind", f"registry kind is {component.kind!r}, expected 'aligner'"
            )
        install = self._locate(component)
        pinned = component.version
        if pinned is None:
            raise self._unavailable("unpinned", "no version is pinned")
        try:
            version = self._version(install, pinned, cwd or install.root)
        except AlignerError as exc:
            raise self._unavailable("version_check_failed", str(exc)) from exc
        if version is None:
            raise self._unavailable(
                "version_unknown",
                f"could not determine the installed version; expected {pinned}",
            )
        if _normalized_version(version) != _normalized_version(pinned):
            raise self._unavailable(
                "version_mismatch",
                f"version mismatch: expected {pinned}, got {version}",
            )
        model = self._model(install)
        return _Ready(component, install, model, _normalized_version(version))

    def status(self) -> AdapterStatus:
        try:
            ready = self._ready()
        except ComponentUnavailableError as exc:
            return AdapterStatus(False, str(exc))
        return AdapterStatus(True, "", ready.version)

    def _default_dictionary(self, ready: _Ready) -> Path:
        raise NotImplementedError

    def _command(
        self,
        ready: _Ready,
        corpus: Path,
        output: Path,
        dictionary: Path,
        mode: str,
    ) -> list[str]:
        raise NotImplementedError

    def _output(self, output: Path, name: str) -> Path:
        return output / "TextGrid" / (name + ".TextGrid")

    def _pieces_labels(
        self,
        segments: LyricSegments,
        segment: LyricSegment,
        overrides: PronunciationOverrides,
        base: Mapping[str, Sequence[str]] | None,
    ) -> tuple[str, dict[str, tuple[str, ...]]]:
        label = render_aligner_label(segments, segment.segment_id, overrides, base)
        entries = (
            parse_dictionary(label.dictionary) if label.dictionary is not None else {}
        )
        return label.lab, entries

    def align(self, request: TimingRequest) -> TimingResult:
        work = _abs(request.work_dir, "work_dir")
        if not work.is_dir():
            # Report an unavailable component before a request error.
            self._ready()
            raise AlignerError(
                f"work_dir does not exist or is not a directory: {str(work)!r}"
            )
        ready = self._ready(work)
        if request.language != "en":
            raise AlignerError(
                f"{self.aligner_id}: language must be 'en', got {request.language!r}"
            )
        if not isinstance(request.speaker_id, str) or not _SPEAKER.fullmatch(
            request.speaker_id
        ):
            raise AlignerError(f"invalid speaker_id {request.speaker_id!r}")
        if request.mode not in ("sing", "dialogue"):
            raise AlignerError(
                f"invalid mode {request.mode!r}; expected 'sing' or 'dialogue'"
            )
        try:
            with tempfile.TemporaryDirectory(
                prefix=self.aligner_id + "-", dir=work
            ) as tmp:
                return self._align(request, ready, work, Path(tmp))
        except AlignerError:
            raise
        except (OSError, wave.Error, EOFError) as exc:
            raise AlignerError(f"{self.aligner_id}: {exc}") from exc

    def _dictionary_for(
        self, ready: _Ready
    ) -> tuple[dict[str, tuple[str, ...]] | None, str | None]:
        if self.dictionary_path is not None:
            path = self.dictionary_path
        else:
            path = self._default_dictionary(ready)
            if not _is_file(path) and not path.is_symlink():
                return None, None
        raw = _read_bounded_bytes(path)
        try:
            text = (
                raw.decode("utf-16")
                if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
                else raw.decode("utf-8-sig")
            )
        except UnicodeDecodeError as exc:
            raise AlignerError(
                f"{path.name}: file is not valid UTF-8 or UTF-16"
            ) from exc
        return parse_dictionary(text), hashlib.sha256(raw).hexdigest()

    def _align(
        self, request: TimingRequest, ready: _Ready, work: Path, tmp: Path
    ) -> TimingResult:
        audio_path = _abs(request.audio_path, "audio_path")
        if not _is_file(audio_path):
            raise AlignerError(f"audio_path is not a regular file: {str(audio_path)!r}")
        if not isinstance(request.audio_sha256, str) or not _SHA256.fullmatch(
            request.audio_sha256
        ):
            raise AlignerError(
                "audio_sha256 must be 64 lowercase hexadecimal characters"
            )
        with audio_path.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            if digest.hexdigest() != request.audio_sha256:
                raise AlignerError("audio_sha256 does not match the audio file")
            stream.seek(0)
            with wave.open(stream, "rb") as audio:
                if audio.getframerate() != SAMPLE_RATE_HZ:
                    raise AlignerError(
                        f"audio sample rate is {audio.getframerate()} Hz; expected "
                        f"{SAMPLE_RATE_HZ} Hz (resample on intake)"
                    )
                total = audio.getnframes()
                if total <= 0:
                    raise AlignerError("audio file contains no samples")
                return self._align_wave(
                    request, ready, work, tmp, audio_path, audio, total
                )

    def _align_wave(
        self,
        request: TimingRequest,
        ready: _Ready,
        work: Path,
        tmp: Path,
        audio_path: Path,
        audio: wave.Wave_read,
        total: int,
    ) -> TimingResult:
        if request.segments_path is not None:
            segments = load_lyric_segments(_abs(request.segments_path, "segments_path"))
            if segments.total_samples != total:
                raise AlignerError(
                    f"segments total_samples is {segments.total_samples}, "
                    f"but audio has {total} samples"
                )
            selected = [
                s for s in segments.segments if s.speaker_id == request.speaker_id
            ]
            if not selected:
                raise AlignerError(f"no segments for speaker {request.speaker_id!r}")
            if request.text and request.text.strip():
                words = tuple(_normalize_lyrics_lines(request.text))
                own = tuple(w for s in selected for w in s.words)
                every = tuple(w for s in segments.segments for w in s.words)
                if words != own and words != every:
                    raise AlignerError("request text does not match the lyric segments")
        else:
            words = tuple(_normalize_lyrics_lines(request.text))
            segment = LyricSegment(
                "segment-0", request.speaker_id, 0, total, " ".join(words)
            )
            segments = LyricSegments(total, (segment,))
            selected = [segment]

        if request.overrides_path is not None:
            overrides = load_pronunciation_overrides(
                _abs(request.overrides_path, "overrides_path")
            )
        else:
            overrides = PronunciationOverrides(mode="dictionary", overrides=())
        base, dictionary_hash = self._dictionary_for(ready)
        pieces: list[_Piece] = []
        for idx, segment in enumerate(selected):
            lab, entries = self._pieces_labels(segments, segment, overrides, base)
            pieces.append(_Piece(f"part-{idx:05d}", segment, lab, entries))

        # One invocation for all segments whose dictionary entries agree.
        groups: list[tuple[list[_Piece], dict[str, tuple[str, ...]]]] = []
        for piece in pieces:
            for group, merged in groups:
                if all(
                    word not in merged or merged[word] == ph
                    for word, ph in piece.dictionary.items()
                ):
                    group.append(piece)
                    merged.update(piece.dictionary)
                    break
            else:
                groups.append(([piece], dict(piece.dictionary)))

        by_name: dict[str, tuple[dict[str, Any], ...]] = {}
        params = audio.getparams()
        for group_idx, (group, merged) in enumerate(groups):
            folder = tmp / f"group-{group_idx:05d}"
            corpus = folder / "corpus"
            output = folder / "output"
            corpus.mkdir(parents=True)
            output.mkdir()
            for piece in group:
                seg = piece.segment
                length = seg.end_sample - seg.start_sample
                with wave.open(str(corpus / (piece.name + ".wav")), "wb") as target:
                    target.setnchannels(params.nchannels)
                    target.setsampwidth(params.sampwidth)
                    target.setframerate(SAMPLE_RATE_HZ)
                    audio.setpos(seg.start_sample)
                    remaining = length
                    while remaining:
                        amount = min(remaining, SAMPLE_RATE_HZ * 10)
                        frames = audio.readframes(amount)
                        frame_size = params.nchannels * params.sampwidth
                        if len(frames) != amount * frame_size:
                            raise AlignerError(
                                f"audio is truncated in segment {seg.segment_id!r}"
                            )
                        target.writeframes(frames)
                        remaining -= amount
                _write(corpus / (piece.name + ".lab"), piece.lab)
            dictionary = folder / "dictionary.txt"
            _write(dictionary, _dictionary_text(merged))
            command = self._command(ready, corpus, output, dictionary, overrides.mode)
            _run(
                self.aligner_id,
                command,
                cwd=work,
                env=self._child_env(ready.install),
                timeout=self.timeout_s,
            )
            for piece in group:
                result_path = self._output(output, piece.name)
                if not result_path.exists() and not result_path.is_symlink():
                    raise AlignerError(
                        f"{self.aligner_id}: no alignment output for segment "
                        f"{piece.segment.segment_id!r}"
                    )
                # Do not follow any symlink between the temp root and the result.
                try:
                    check_no_symlink_in_path(tmp, result_path, check_target=True)
                except ValueError as exc:
                    raise AlignerError(
                        f"{self.aligner_id}: output path contains a symbolic link: {exc}"
                    ) from exc
                try:
                    events = _parse_alignment(
                        result_path,
                        start_sample=piece.segment.start_sample,
                        end_sample=piece.segment.end_sample,
                        mfa=self.aligner_id == "mfa",
                    )
                except AlignerError as exc:
                    raise AlignerError(
                        f"{self.aligner_id}: segment {piece.segment.segment_id!r}: {exc}"
                    ) from exc
                by_name[piece.name] = events

        if _hash_file(audio_path) != request.audio_sha256:
            raise AlignerError("audio file changed during alignment")

        events_all: list[dict[str, Any]] = []
        cursor = 0
        for piece in pieces:
            start = piece.segment.start_sample
            if start > cursor:
                events_all.append(_rest(cursor, start))
            events_all.extend(by_name[piece.name])
            cursor = piece.segment.end_sample
        if cursor < total:
            events_all.append(_rest(cursor, total))

        receipt: dict[str, Any] = {
            "aligner_id": self.aligner_id,
            "aligner_version": ready.version,
            "registry_component_id": ready.component.id,
            "install_env": ready.component.install_env,
            "language": "en",
            "g2p_mode": overrides.mode,
            "sample_rate_hz": SAMPLE_RATE_HZ,
            "audio_sha256": request.audio_sha256,
            "audio_sample_count": total,
            "speaker_id": request.speaker_id,
            "mode": request.mode,
            "model_sha256": _hash_file(ready.model) if ready.model.is_file() else None,
            "dictionary_sha256": dictionary_hash,
            "segments": [
                {
                    "segment_id": p.segment.segment_id,
                    "start_sample": p.segment.start_sample,
                    "end_sample": p.segment.end_sample,
                    "lab_sha256": hashlib.sha256(p.lab.encode("utf-8")).hexdigest(),
                }
                for p in pieces
            ],
        }
        return TimingResult(self.aligner_id, ready.version, tuple(events_all), receipt)


def _normalize_lyrics_lines(text: str) -> tuple[str, ...]:
    """Normalize lyric text, allowing line breaks between words."""
    if not isinstance(text, str):
        raise AlignerError("request text must be a string")
    words: list[str] = []
    for line in (
        text.replace(chr(13) + chr(10), chr(10))
        .replace(chr(13), chr(10))
        .split(chr(10))
    ):
        if line.strip():
            try:
                words.extend(normalize_lyrics(line, "request text"))
            except j.LipsyncDataError as exc:
                # A line containing only punctuation contributes no words.
                if all(ch in '.,!?;:"()[]{}…“”–—-' or ch.isspace() for ch in line):
                    continue
                raise exc
    if not words:
        raise AlignerError("request text contains no words")
    return tuple(words)


class HubertFAAdapter(_ExternalAligner):
    """HubertFA v0.0.7 ONNX alignment in its dedicated environment."""

    aligner_id = "hubertfa"
    registry_component_id: str | None = "hubertfa"

    def _find_in(self, root: Path) -> _Install | None:
        found = super()._find_in(root)
        if found is not None:
            return found
        for name in ("HubertFA", "hubertfa"):
            source = root / name
            script = source / "onnx_infer.py"
            if not _is_file(script):
                continue
            for bindir in _bins(root):
                python = _executable(bindir, ("python", "python3", "python3.10"))
                if python is not None:
                    return _Install(
                        root, bindir, (str(python), "-B", str(script)), source
                    )
        return None

    def _version(self, install: _Install, pinned: str, cwd: Path) -> str | None:
        if install.source is None:
            return super()._version(install, pinned, cwd)
        env = self._child_env(install)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_OPTIONAL_LOCKS"] = "0"
        versions: list[str] = []
        version_file = install.root / "hubertfa.version"
        if version_file.exists() or version_file.is_symlink():
            versions.append(_read_text(version_file).strip())
        if (install.source / ".git").exists():
            git = resolve_executable("git", env=env)
            if git is None:
                raise AlignerError(
                    "hubertfa: Git is needed to read the checkout version"
                )
            prefix = [str(git), "--no-optional-locks", "-C", str(install.source)]
            timeout = min(self.timeout_s, VERSION_TIMEOUT_S)
            changes, _ = _run(
                "hubertfa Git status",
                [*prefix, "status", "--porcelain", "--untracked-files=no"],
                cwd=cwd,
                env=env,
                timeout=timeout,
            )
            if changes.strip():
                raise AlignerError("hubertfa: checkout has modified tracked files")
            if _COMMIT.fullmatch(pinned):
                out, _ = _run(
                    "hubertfa Git version",
                    [*prefix, "rev-parse", "HEAD"],
                    cwd=cwd,
                    env=env,
                    timeout=timeout,
                )
            else:
                out, _ = _run(
                    "hubertfa Git version",
                    [*prefix, "describe", "--tags", "--exact-match", "HEAD"],
                    cwd=cwd,
                    env=env,
                    timeout=timeout,
                )
            versions.append(out.strip())
        if not versions:
            return None
        if len({_normalized_version(v) for v in versions}) > 1:
            raise AlignerError(
                f"hubertfa: conflicting installed versions: {', '.join(versions)}"
            )
        version = versions[0]
        if _COMMIT.fullmatch(version) or _VERSION_OUTPUT.fullmatch(version):
            return _normalized_version(version)
        return None

    def _model(self, install: _Install) -> Path:
        if self.model_path is not None:
            candidates = [self.model_path]
        else:
            candidates = [install.root / "models" / "model.onnx"]
            if install.source is not None:
                candidates.extend(
                    [
                        install.source / "pretrained" / "model.onnx",
                        install.source / "checkpoints" / "model.onnx",
                        install.source / "model.onnx",
                    ]
                )
        for candidate in candidates:
            if _is_file(candidate) and candidate.suffix == ".onnx":
                return candidate
        raise self._unavailable(
            "model_not_found",
            "HubertFA ONNX model not found; expected "
            + " or ".join(str(p) for p in candidates),
        )

    def _default_dictionary(self, ready: _Ready) -> Path:
        folder = ready.model.parent
        vocab_path = folder / "vocab.json"
        if _is_file(vocab_path):
            try:
                vocab = j.parse_json(
                    _read_text(vocab_path, max_bytes=j.DEFAULT_MAX_BYTES), "vocab.json"
                )
            except (OSError, UnicodeDecodeError) as exc:
                raise AlignerError(f"cannot read HubertFA vocab.json: {exc}") from exc
            dictionaries = (
                vocab.get("dictionaries", {}) if isinstance(vocab, dict) else {}
            )
            name = dictionaries.get("en") if isinstance(dictionaries, dict) else None
            if isinstance(name, str) and name:
                candidate = Path(os.path.abspath(folder / name))
                if folder != candidate.parent and folder not in candidate.parents:
                    raise AlignerError(
                        "HubertFA vocab.json English dictionary is outside the model folder"
                    )
                return candidate
        return ready.install.root / "dictionaries" / "en.txt"

    def _command(
        self, ready: _Ready, corpus: Path, output: Path, dictionary: Path, mode: str
    ) -> list[str]:
        command = [
            *ready.install.command,
            "-m",
            str(ready.model),
            "-wf",
            str(corpus),
            "-o",
            str(output),
            "-l",
            "en",
            "--g2p",
            mode,
            "-np",
            "AP",
        ]
        if mode == "dictionary":
            command.extend(["--dictionary", str(dictionary)])
        return command


__all__ = ["AlignerError", "HubertFAAdapter", "parse_alignment"]
