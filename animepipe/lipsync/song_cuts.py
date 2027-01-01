"""Shared song cut-list checks for song assembly and the full-song animatic.

These definitions moved here from animepipe/post/song_assembly.py unchanged, so
animepipe/lipsync/animatic.py can use them without importing animepipe.post
(tests/test_mvm_component_registry.py keeps animepipe/lipsync/ on offline
imports). animepipe.post.song_assembly re-exports them under the same names.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

SONG_FPS = 24

CUT_KINDS = ("shot", "story_intercut")

_CUT_KEYS = frozenset(
    {"cut_id", "kind", "clip", "start_sample", "end_sample", "source_in_frame", "lip_sync_enabled"}
)


class SongAssemblyError(RuntimeError):
    """The song assembly inputs are invalid or an assembly check failed."""


def _int(value: object, label: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise SongAssemblyError(f"{label}: expected an integer >= {minimum}, got {value!r}")
    return value


def validate_cuts(cuts: Sequence[Mapping[str, Any]], total_samples: int) -> list[dict[str, Any]]:
    """Check the caller's cuts: contiguous from sample 0 to the master end, no gaps or overlaps."""
    if not isinstance(cuts, Sequence) or isinstance(cuts, (str, bytes)) or not cuts:
        raise SongAssemblyError("cuts: expected a non-empty list of cuts")
    out: list[dict[str, Any]] = []
    ids: set[str] = set()
    cursor = 0
    for i, cut in enumerate(cuts):
        where = f"cuts[{i}]"
        if not isinstance(cut, Mapping):
            raise SongAssemblyError(f"{where}: expected an object")
        unknown = sorted(set(cut) - _CUT_KEYS)
        if unknown:
            raise SongAssemblyError(f"{where}: unknown keys {unknown}")
        cut_id = cut.get("cut_id")
        if not isinstance(cut_id, str) or not cut_id:
            raise SongAssemblyError(f"{where}.cut_id: expected a non-empty string")
        if cut_id in ids:
            raise SongAssemblyError(f"{where}.cut_id: duplicate {cut_id!r}")
        ids.add(cut_id)
        kind = cut.get("kind", "shot")
        if kind not in CUT_KINDS:
            raise SongAssemblyError(f"{where}.kind: expected one of {list(CUT_KINDS)}, got {kind!r}")
        lip = cut.get("lip_sync_enabled", kind != "story_intercut")
        if type(lip) is not bool:
            raise SongAssemblyError(f"{where}.lip_sync_enabled: expected a boolean")
        if kind == "story_intercut" and lip:
            raise SongAssemblyError(
                f"{where}: story intercut {cut_id!r} must be inserted as a finished clip with lip sync disabled"
            )
        start = _int(cut.get("start_sample"), f"{where}.start_sample")
        end = _int(cut.get("end_sample"), f"{where}.end_sample", 1)
        if start != cursor:
            raise SongAssemblyError(f"{where}: gap or overlap; start_sample {start} != previous end {cursor}")
        if end <= start:
            raise SongAssemblyError(f"{where}: end_sample {end} must be greater than start_sample {start}")
        if "clip" not in cut:
            raise SongAssemblyError(f"{where}.clip: missing")
        cursor = end
        out.append({
            "cut_id": cut_id, "kind": kind, "clip": cut["clip"], "start_sample": start, "end_sample": end,
            "source_in_frame": _int(cut.get("source_in_frame", 0), f"{where}.source_in_frame"),
            "lip_sync_enabled": lip,
        })
    if cursor != total_samples:
        raise SongAssemblyError(f"cuts end at sample {cursor}, master ends at sample {total_samples}")
    return out

