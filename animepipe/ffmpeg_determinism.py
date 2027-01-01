"""Central FFmpeg determinism pins for animepipe.

Every FFmpeg invocation in animepipe and the golden test fixtures goes through
:func:`pin_ffmpeg_args` before the process starts, so encoded and decoded bytes
do not depend on the host CPU's SIMD level or core count.

Pins applied to an ``ffmpeg`` command (``ffprobe`` and other programs are
returned unchanged):

* global ``-filter_threads 1`` and ``-filter_complex_threads 1``;
* for every libx264/libx264rgb output: ``-threads 1`` and
  ``-x264-params threads=1:sliced-threads=0:cpu-independent=1``.

``cpu-independent=1`` makes x264 use its CPU-independent code paths. Without it
x264 selects SIMD kernels from the CPU it runs on, and AVX-512 hosts produce
different decoded pixels from AVX2/SSE hosts for the same input. That is the
PR #27 golden failure, reproduced locally by forcing ``asm=AVX2``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

ENCODER_THREADS = "1"
X264_PINS: tuple[tuple[str, str], ...] = (
    ("threads", "1"),
    ("sliced-threads", "0"),
    ("cpu-independent", "1"),
)
_X264_ENCODERS = frozenset({"libx264", "libx264rgb"})
_VIDEO_CODEC_FLAGS = frozenset({"-c:v", "-vcodec", "-codec:v"})
_INFO_FLAGS = frozenset({
    "-version", "-encoders", "-decoders", "-filters", "-pix_fmts", "-formats", "-codecs",
    "-layouts", "-sample_fmts", "-hwaccels", "-buildconf", "-L", "-license", "-h", "-help",
})


def is_ffmpeg(argv0: object) -> bool:
    name = os.path.basename(str(argv0)).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name == "ffmpeg"


def merge_x264_params(existing: str | None) -> str:
    """Return x264 params with the pinned keys forced and any ``asm=`` removed."""
    pinned = dict(X264_PINS)
    out: list[str] = []
    seen: set[str] = set()
    for item in (existing or "").split(":"):
        if not item:
            continue
        key, sep, value = item.partition("=")
        if key in pinned:
            if key not in seen:
                seen.add(key)
                out.append(f"{key}={pinned[key]}")
        elif key == "asm":
            continue
        else:
            out.append(f"{key}{sep}{value}")
    for key, value in X264_PINS:
        if key not in seen:
            out.append(f"{key}={value}")
    return ":".join(out)


def _set_global(args: list[str], flag: str, value: str) -> list[str]:
    """Force a global option to ``value`` (first occurrence wins, later duplicates dropped)."""
    out: list[str] = []
    found = False
    i = 0
    while i < len(args):
        if args[i] == flag and i + 1 < len(args):
            if not found:
                out += [flag, value]
                found = True
            i += 2
            continue
        out.append(args[i])
        i += 1
    if not found:
        out[1:1] = [flag, value]
    return out


def _input_positions(args: list[str]) -> list[int]:
    return [i for i in range(1, len(args) - 1) if args[i] == "-i"]


def pin_ffmpeg_args(cmd: Sequence[str]) -> list[str]:
    """Return ``cmd`` with the determinism pins applied (idempotent)."""
    args = [str(a) for a in cmd]
    if not args or not is_ffmpeg(args[0]):
        return args
    if any(a in _INFO_FLAGS or a.startswith("-h=") for a in args[1:]):
        return args
    args = _set_global(args, "-filter_threads", "1")
    args = _set_global(args, "-filter_complex_threads", "1")
    inputs = _input_positions(args)
    if not inputs:
        return args
    # Output sections start after the last input argument.
    start = inputs[-1] + 2
    head, tail = args[:start], args[start:]
    return head + _pin_outputs(tail)


def _pin_outputs(tail: list[str]) -> list[str]:
    """Pin every libx264 output section in the output region.

    An output section ends at its output file: the first non-option argument
    that is not the value of a preceding option. Output files in animepipe are
    paths or ``pipe:``/``-`` targets.
    """
    sections: list[list[str]] = []
    current: list[str] = []
    expect_value = False
    for tok in tail:
        current.append(tok)
        if expect_value:
            expect_value = False
            continue
        if tok.startswith("-") and tok != "-":
            expect_value = _takes_value(tok)
            continue
        sections.append(current)
        current = []
    if current:
        sections.append(current)
    out: list[str] = []
    for sec in sections:
        out += _pin_section(sec)
    return out


# Output options that are flags (no value). Everything else starting with '-'
# is assumed to take a value, which is true for the options animepipe uses.
_FLAG_OPTIONS = frozenset({
    "-y", "-n", "-nostdin", "-hide_banner", "-bitexact", "-an", "-vn", "-sn", "-dn",
    "-shortest", "-copyts", "-start_at_zero", "-benchmark", "-stats", "-nostats",
})


def _takes_value(opt: str) -> bool:
    return opt not in _FLAG_OPTIONS


def _pin_section(sec: list[str]) -> list[str]:
    is_x264 = any(
        sec[i] in _VIDEO_CODEC_FLAGS and i + 1 < len(sec) and sec[i + 1] in _X264_ENCODERS
        for i in range(len(sec))
    ) or any(sec[i] in ("-c", "-codec") and i + 1 < len(sec) and sec[i + 1] in _X264_ENCODERS for i in range(len(sec)))
    if not is_x264:
        return sec
    has_file = bool(sec) and not (sec[-1].startswith("-") and sec[-1] != "-")
    insert_at = len(sec) - 1 if has_file else len(sec)
    # x264-params
    if "-x264-params" in sec:
        j = sec.index("-x264-params")
        if j + 1 < len(sec):
            sec[j + 1] = merge_x264_params(sec[j + 1])
    else:
        sec[insert_at:insert_at] = ["-x264-params", merge_x264_params(None)]
        insert_at += 2
    found = False
    j = 0
    while j < len(sec):
        if sec[j] in ("-threads", "-threads:v") and j + 1 < len(sec):
            sec[j + 1] = ENCODER_THREADS
            found = True
            j += 2
            continue
        j += 1
    if not found:
        sec[insert_at:insert_at] = ["-threads", ENCODER_THREADS]
    return sec
