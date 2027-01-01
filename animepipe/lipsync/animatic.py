"""Full-song animatic with story intercuts (BUILD-WAVES section 3.4 W2-C; integration notes Q6, Q21).

``build_song_animatic`` lays placeholder/performance shot clips over the whole
song, then inserts finished story clips at given sample ranges. Each story
intercut goes in as a finished clip with lip sync disabled
(``lip_sync_enabled`` false, kind ``story_intercut``); it is never re-timed and
its own audio is dropped, because the master WAV is the only audio. Shots that
an intercut covers are split or shortened; the kept part keeps its position on
the song clock, so its source_in_frame advances by the frames removed from its
head.

The full-song animatic builder is animepipe.post.song_assembly.build_song_animatic.
The resulting cut list is rendered by ``animepipe.post.song_assembly.assemble_song``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from animepipe.lipsync.track import sample_to_frame
from animepipe.lipsync.song_cuts import SONG_FPS, SongAssemblyError, validate_cuts

_SHOT_KEYS = frozenset({"cut_id", "clip", "start_sample", "end_sample", "source_in_frame"})
_INTERCUT_KEYS = frozenset({"clip_id", "start_sample", "end_sample", "source_in_frame"})


class AnimaticError(SongAssemblyError):
    """The animatic shot list or intercut list is invalid."""


def _check_keys(item: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    if not isinstance(item, Mapping):
        raise AnimaticError(f"{where}: expected an object")
    unknown = sorted(set(item) - allowed)
    if unknown:
        raise AnimaticError(f"{where}: unknown keys {unknown}")


def plan_animatic_cuts(
    shots: Sequence[Mapping[str, Any]],
    intercuts: Sequence[Mapping[str, Any]],
    story_clips: Mapping[str, Mapping[str, Any]],
    total_samples: int,
) -> list[dict[str, Any]]:
    """Return song-order cuts: shots with story intercuts inserted as finished clips."""
    base: list[dict[str, Any]] = []
    for i, shot in enumerate(shots):
        _check_keys(shot, _SHOT_KEYS, f"shots[{i}]")
        base.append({**shot, "kind": "shot"})
    try:
        base = validate_cuts(base, total_samples)
    except SongAssemblyError as exc:
        raise AnimaticError(str(exc)) from exc

    inserts: list[dict[str, Any]] = []
    for i, ic in enumerate(intercuts):
        where = f"intercuts[{i}]"
        _check_keys(ic, _INTERCUT_KEYS, where)
        clip_id = ic.get("clip_id")
        if not isinstance(clip_id, str) or clip_id not in story_clips:
            raise AnimaticError(f"{where}.clip_id: {clip_id!r} is not listed in sidecar story_clips")
        start, end = ic.get("start_sample"), ic.get("end_sample")
        if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > total_samples:
            raise AnimaticError(f"{where}: expected 0 <= start_sample < end_sample <= {total_samples}")
        inserts.append({"clip_id": clip_id, "start_sample": start, "end_sample": end,
                        "source_in_frame": ic.get("source_in_frame", 0),
                        "clip": story_clips[clip_id]["path"]})
    inserts.sort(key=lambda x: x["start_sample"])
    for a, b in zip(inserts, inserts[1:]):
        if b["start_sample"] < a["end_sample"]:
            raise AnimaticError(f"intercuts {a['clip_id']!r} and {b['clip_id']!r} overlap")
    if len({x["clip_id"] for x in inserts}) != len(inserts):
        raise AnimaticError("each story clip may be inserted only once")

    out: list[dict[str, Any]] = []
    pieces: dict[str, int] = {}

    def keep(shot: dict[str, Any], start: int, end: int) -> None:
        if end <= start:
            return
        advance = sample_to_frame(start, SONG_FPS) - sample_to_frame(shot["start_sample"], SONG_FPS)
        n = pieces.get(shot["cut_id"], 0)
        pieces[shot["cut_id"]] = n + 1
        out.append({
            "cut_id": shot["cut_id"] if n == 0 and start == shot["start_sample"] and end == shot["end_sample"]
            else f"{shot['cut_id']}__part{n + 1}",
            "kind": "shot",
            "clip": shot["clip"],
            "start_sample": start,
            "end_sample": end,
            "source_in_frame": shot["source_in_frame"] + advance,
            "lip_sync_enabled": shot["lip_sync_enabled"],
        })

    k = 0
    for shot in base:
        cursor = shot["start_sample"]
        while k < len(inserts) and inserts[k]["start_sample"] < shot["end_sample"]:
            ic = inserts[k]
            if ic["end_sample"] <= cursor:
                k += 1
                continue
            keep(shot, cursor, min(ic["start_sample"], shot["end_sample"]))
            if ic["start_sample"] >= shot["start_sample"]:
                out.append({
                    "cut_id": ic["clip_id"],
                    "kind": "story_intercut",
                    "clip": ic["clip"],
                    "start_sample": ic["start_sample"],
                    "end_sample": ic["end_sample"],
                    "source_in_frame": ic["source_in_frame"],
                    "lip_sync_enabled": False,
                })
            cursor = max(cursor, ic["end_sample"])
            if ic["end_sample"] <= shot["end_sample"]:
                k += 1
            else:
                break
        keep(shot, cursor, shot["end_sample"])
    try:
        return validate_cuts(out, total_samples)
    except SongAssemblyError as exc:
        raise AnimaticError(str(exc)) from exc


__all__ = ["AnimaticError", "plan_animatic_cuts"]
