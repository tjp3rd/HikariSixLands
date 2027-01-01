"""LipSyncTrack mouth driver and dialogue rules for PuppetRoute (W2-A).

Drives PuppetRoute dialogue mouths deterministically from 48 kHz LipSyncTrack
files (PLAN-v3 §4.6, BUILD-WAVES §3.4 W2-A):
- Single-speaker or per-speaker tracks for two-shots.
- Exact type-and-value handling of speakers[].visible (true / false / "partial").
  When a speaker has visible: false, every visible face keeps a rest mouth
  while that off-screen speaker's line plays (or for the entire shot if no
  visible speaker is present).
- 3-shape default via existing viseme_to_puppet mapping; extended Rhubarb
  A-H+X set only when its optional paths exist (with LEO approval enforced for
  mouth packs).
- 15-second split-join mouth-continuity check.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from animepipe.lipsync.track import (
    LipSyncTrack,
    LipSyncTrackError,
    frame_to_sample,
    load_lipsync_track,
    sha256_file,
)
from animepipe.puppet_2d.extended_mouths import (
    VerifiedMouthPack,
    load_mouth_sprites,
    rest_mouth_shape,
    rhubarb_to_mouth_shape,
)

PUPPET_MAX_SEGMENT_S = 15.0


class TrackDriverError(ValueError):
    """Raised when a LipSyncTrack contract or dialogue rule fails closed."""


@dataclass(frozen=True)
class SpeakerDrivePlan:
    """Resolved per-frame mouth plan for one speaker in a PuppetRoute shot."""

    speaker_id: str
    visible: bool | str
    mouth_box: Any | None
    mouth_target: str | None
    mouth_occluded: bool
    shapes: tuple[str, ...]
    rhubarb_shapes: tuple[str, ...]


@dataclass(frozen=True)
class TrackDriveResult:
    """Complete LipSyncTrack drive result for PuppetRoute."""

    mouth_driver: str
    use_extended: bool
    speakers: tuple[SpeakerDrivePlan, ...]
    primary_mouths: tuple[str, ...]
    sprites: dict[str, np.ndarray]
    verified_pack: VerifiedMouthPack | None


def _validate_visible(value: Any, where: str) -> bool | str:
    """Compare visible strictly by type and value, never truthiness."""
    if value is None:
        return True
    if type(value) is bool:
        return value
    if type(value) is str and value == "partial":
        return "partial"
    raise TrackDriverError(
        f"{where}: visible must be boolean true, boolean false, or 'partial', got {value!r}"
    )


def _strict_int(value: Any, where: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TrackDriverError(f"{where}: expected an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise TrackDriverError(f"{where}: expected >= {minimum}, got {value}")
    return value


def _resolve_path(raw: str, base_dir: Path | None) -> Path:
    p = Path(raw)
    if p.is_absolute() or base_dir is None:
        return p
    return base_dir / p


def _load_verified_track(
    track_ref: Any,
    track_sha256: Any,
    base_dir: Path | None,
    where: str,
) -> LipSyncTrack:
    if not isinstance(track_ref, str) or not track_ref.strip():
        raise TrackDriverError(f"{where}: track_ref must be a non-empty string")
    path = _resolve_path(track_ref, base_dir)
    try:
        if track_sha256 is not None:
            if not isinstance(track_sha256, str) or len(track_sha256) != 64:
                raise TrackDriverError(f"{where}: invalid track_sha256 {track_sha256!r}")
            actual = sha256_file(path)
            if actual != track_sha256:
                raise TrackDriverError(
                    f"{where}: track_sha256 mismatch: expected {track_sha256}, got {actual}"
                )
        return load_lipsync_track(path)
    except LipSyncTrackError as exc:
        raise TrackDriverError(f"{where}: {exc}") from exc


def sample_track_rhubarb(
    track: LipSyncTrack,
    frame_count: int,
    fps: int,
    hold: int,
    *,
    start_sample: int = 0,
    offset_samples: int = 0,
) -> list[str]:
    """Sample Rhubarb mouth shapes (A-H or X) for frame_count frames at 48 kHz.

    Sign rule (shot_contract.schema.json:929, :971):
    Positive offset_samples means the track starts that many samples AFTER
    the shot audio start, so track_sample = shot_sample - offset_samples.
    """
    starts = [int(e["start_sample"]) for e in track.events]
    events = track.events
    out: list[str] = []
    for k in range(frame_count):
        src = k - (k % hold)
        shot_sample = start_sample + frame_to_sample(src, fps)
        track_sample = shot_sample - offset_samples
        if track_sample < 0 or not events:
            out.append("X")
            continue
        idx = bisect.bisect_right(starts, track_sample) - 1
        if idx >= 0:
            ev = events[idx]
            if int(ev["start_sample"]) <= track_sample < int(ev["end_sample"]):
                out.append("X" if ev.get("rest") is True else str(ev["rhubarb_shape"]))
                continue
        out.append("X")
    return out


def drive_mouths_from_contract(
    contract: Mapping[str, Any],
    cfg: Mapping[str, Any],
    base_dir: Path | None,
    frame_count: int,
    fps: int,
    hold: int,
) -> TrackDriveResult:
    """Resolve tracks, speakers, visibility rules, and mouth sprites for a shot."""
    lip_sync = contract.get("lip_sync")
    if not isinstance(lip_sync, Mapping):
        raise TrackDriverError("lip_sync block is required for track driver")

    start_sample = _strict_int(lip_sync.get("start_sample", 0), "lip_sync.start_sample", minimum=0)
    top_offset = _strict_int(lip_sync.get("offset_samples", 0), "lip_sync.offset_samples")
    top_occluded = bool(lip_sync.get("mouth_occluded", False))
    top_track_ref = lip_sync.get("track_ref")
    top_track_sha = lip_sync.get("track_sha256")
    raw_speakers = lip_sync.get("speakers")

    sprites, use_extended, verified_pack = load_mouth_sprites(cfg, lip_sync, base_dir)
    rest_rhubarb = "X"
    rest_shape = rest_mouth_shape(use_extended=use_extended)

    speaker_entries: list[Mapping[str, Any]]
    if raw_speakers is None:
        speaker_entries = []
    else:
        if not isinstance(raw_speakers, Sequence) or isinstance(raw_speakers, (str, bytes)):
            raise TrackDriverError("lip_sync.speakers must be a list")
        speaker_entries = list(raw_speakers)

    has_speaker_tracks = any(
        isinstance(sp, Mapping) and sp.get("track_ref") is not None for sp in speaker_entries
    )
    if top_track_ref is not None and has_speaker_tracks:
        raise TrackDriverError(
            "lip_sync.track_ref and lip_sync.speakers[].track_ref are mutually exclusive"
        )

    if not speaker_entries:
        if top_track_ref is None:
            raise TrackDriverError(
                "lip_sync.driver == 'track' requires lip_sync.track_ref or speakers[].track_ref"
            )
        track = _load_verified_track(top_track_ref, top_track_sha, base_dir, "lip_sync")
        raw_rhubarb = (
            [rest_rhubarb] * frame_count
            if top_occluded
            else sample_track_rhubarb(
                track, frame_count, fps, hold, start_sample=start_sample, offset_samples=top_offset
            )
        )
        mapped = tuple(rhubarb_to_mouth_shape(s, use_extended=use_extended) for s in raw_rhubarb)
        plan = SpeakerDrivePlan(
            speaker_id=track.speaker_id,
            visible=True,
            mouth_box=cfg.get("mouth_box"),
            mouth_target=None,
            mouth_occluded=top_occluded,
            shapes=mapped,
            rhubarb_shapes=tuple(raw_rhubarb),
        )
        return TrackDriveResult(
            mouth_driver="lipsync_track",
            use_extended=use_extended,
            speakers=(plan,),
            primary_mouths=mapped,
            sprites=sprites,
            verified_pack=verified_pack,
        )

    top_track: LipSyncTrack | None = None
    if top_track_ref is not None:
        top_track = _load_verified_track(top_track_ref, top_track_sha, base_dir, "lip_sync")

    # First pass: validate speakers and sample each speaker's raw Rhubarb shapes.
    parsed: list[dict[str, Any]] = []
    offscreen_active = [False] * frame_count
    any_visible = False

    for idx, sp in enumerate(speaker_entries):
        if not isinstance(sp, Mapping):
            raise TrackDriverError(f"lip_sync.speakers[{idx}] must be an object")
        sid = sp.get("speaker_id")
        if not isinstance(sid, str) or not sid.strip():
            raise TrackDriverError(f"lip_sync.speakers[{idx}].speaker_id is required")
        vis = _validate_visible(sp.get("visible"), f"lip_sync.speakers[{idx}].visible")
        sp_offset = _strict_int(
            sp.get("offset_samples", 0), f"lip_sync.speakers[{idx}].offset_samples"
        )
        total_offset = top_offset + sp_offset
        sp_occluded = top_occluded or bool(sp.get("mouth_occluded", False))

        sp_track_ref = sp.get("track_ref")
        track: LipSyncTrack | None = None
        if sp_track_ref is not None:
            track = _load_verified_track(
                sp_track_ref,
                sp.get("track_sha256"),
                base_dir,
                f"lip_sync.speakers[{idx}] ({sid})",
            )
        elif top_track is not None:
            track = top_track
        elif vis is not False:
            raise TrackDriverError(
                f"lip_sync.speakers[{idx}] ({sid}): visible speaker requires track_ref"
            )

        if track is not None:
            sampled = sample_track_rhubarb(
                track,
                frame_count,
                fps,
                hold,
                start_sample=start_sample,
                offset_samples=total_offset,
            )
        else:
            sampled = [rest_rhubarb] * frame_count

        if vis is False:
            for k in range(frame_count):
                if sampled[k] != rest_rhubarb:
                    offscreen_active[k] = True
        else:
            any_visible = True

        parsed.append(
            {
                "speaker_id": sid,
                "visible": vis,
                "mouth_box": sp.get("mouth_box"),
                "mouth_target": sp.get("mouth_target"),
                "mouth_occluded": sp_occluded,
                "sampled": sampled,
            }
        )

    # Second pass: apply visibility & occlusion rules (PLAN-v3 §4.6).
    plans: list[SpeakerDrivePlan] = []
    for item in parsed:
        vis = item["visible"]
        if vis is False or item["mouth_occluded"]:
            rhubarb = tuple(rest_rhubarb for _ in range(frame_count))
            shapes = tuple(rest_shape for _ in range(frame_count))
        else:
            rhubarb_list: list[str] = []
            shapes_list: list[str] = []
            for k in range(frame_count):
                if offscreen_active[k]:
                    rhubarb_list.append(rest_rhubarb)
                    shapes_list.append(rest_shape)
                else:
                    r = item["sampled"][k]
                    rhubarb_list.append(r)
                    shapes_list.append(rhubarb_to_mouth_shape(r, use_extended=use_extended))
            rhubarb = tuple(rhubarb_list)
            shapes = tuple(shapes_list)
        plans.append(
            SpeakerDrivePlan(
                speaker_id=item["speaker_id"],
                visible=vis,
                mouth_box=item["mouth_box"],
                mouth_target=item["mouth_target"],
                mouth_occluded=item["mouth_occluded"],
                shapes=shapes,
                rhubarb_shapes=rhubarb,
            )
        )

    if any_visible:
        first_vis = next(p for p in plans if p.visible is not False)
        primary_mouths = first_vis.shapes
    else:
        primary_mouths = tuple(rest_shape for _ in range(frame_count))

    return TrackDriveResult(
        mouth_driver="lipsync_track",
        use_extended=use_extended,
        speakers=tuple(plans),
        primary_mouths=primary_mouths,
        sprites=sprites,
        verified_pack=verified_pack,
    )


@dataclass(frozen=True)
class SplitSegment:
    """One PuppetRoute segment in a split-join sequence (<= 15 s cap)."""

    shot_id: str
    duration_s: float
    fps: int
    start_sample: int
    end_sample: int
    speaker_shapes: Mapping[str, Sequence[str]]


def _track_shape_at_sample(track: LipSyncTrack, sample: int) -> str:
    if sample < 0 or not track.events:
        return "X"
    starts = [int(e["start_sample"]) for e in track.events]
    idx = bisect.bisect_right(starts, sample) - 1
    if idx >= 0:
        ev = track.events[idx]
        if int(ev["start_sample"]) <= sample < int(ev["end_sample"]):
            return "X" if ev.get("rest") is True else str(ev["rhubarb_shape"])
    return "X"


def check_split_join_mouths(
    segments: Sequence[SplitSegment],
    *,
    max_segment_s: float = PUPPET_MAX_SEGMENT_S,
    expected_tracks: Mapping[str, LipSyncTrack] | None = None,
    use_extended: bool = False,
) -> dict[str, Any]:
    """Verify PuppetRoute 15-second segment cap and split-join mouth continuity (PLAN-v3:143).

    Checks:
    1. Every segment has 0 < duration_s <= max_segment_s (default 15.0 s).
    2. Every join has exact sample continuity (next.start_sample == prev.end_sample).
    3. For every speaker present on both sides of a join, compares the last frame's
       mouth shape of segment i against the first frame's mouth shape of segment
       i + 1. Flags any jump that is not explained by an actual track transition
       at the join boundary (or any jump when expected_tracks is not supplied).
    """
    violations: list[dict[str, Any]] = []
    joins: list[dict[str, Any]] = []

    for seg in segments:
        if seg.duration_s <= 0 or seg.duration_s > max_segment_s:
            violations.append(
                {
                    "kind": "segment_duration_exceeds_cap",
                    "shot_id": seg.shot_id,
                    "duration_s": seg.duration_s,
                    "max_segment_s": max_segment_s,
                }
            )
        if seg.end_sample <= seg.start_sample:
            violations.append(
                {
                    "kind": "invalid_sample_range",
                    "shot_id": seg.shot_id,
                    "start_sample": seg.start_sample,
                    "end_sample": seg.end_sample,
                }
            )

    for idx in range(len(segments) - 1):
        left = segments[idx]
        right = segments[idx + 1]
        sample_gap = right.start_sample - left.end_sample
        if sample_gap != 0:
            violations.append(
                {
                    "kind": "sample_discontinuity",
                    "left_shot_id": left.shot_id,
                    "right_shot_id": right.shot_id,
                    "left_end_sample": left.end_sample,
                    "right_start_sample": right.start_sample,
                    "gap_samples": sample_gap,
                }
            )
        shared = sorted(set(left.speaker_shapes) & set(right.speaker_shapes))
        join_speakers: list[dict[str, Any]] = []
        for sid in shared:
            l_seq = left.speaker_shapes[sid]
            r_seq = right.speaker_shapes[sid]
            if not l_seq or not r_seq:
                violations.append(
                    {
                        "kind": "empty_speaker_shapes",
                        "speaker_id": sid,
                        "left_shot_id": left.shot_id,
                        "right_shot_id": right.shot_id,
                    }
                )
                continue
            prev_shape = l_seq[-1]
            next_shape = r_seq[0]
            jumped = prev_shape != next_shape
            expected_transition = False
            if jumped and expected_tracks is not None and sid in expected_tracks:
                trk = expected_tracks[sid]
                frame_samples = frame_to_sample(1, left.fps)
                exp_prev = rhubarb_to_mouth_shape(
                    _track_shape_at_sample(trk, max(0, left.end_sample - frame_samples)),
                    use_extended=use_extended,
                )
                exp_next = rhubarb_to_mouth_shape(
                    _track_shape_at_sample(trk, right.start_sample),
                    use_extended=use_extended,
                )
                expected_transition = (exp_prev == prev_shape and exp_next == next_shape)
            flagged = jumped and not expected_transition
            if flagged:
                violations.append(
                    {
                        "kind": "mouth_shape_jump",
                        "speaker_id": sid,
                        "left_shot_id": left.shot_id,
                        "right_shot_id": right.shot_id,
                        "join_sample": right.start_sample,
                        "left_shape": prev_shape,
                        "right_shape": next_shape,
                    }
                )
            join_speakers.append(
                {
                    "speaker_id": sid,
                    "left_shape": prev_shape,
                    "right_shape": next_shape,
                    "jumped": jumped,
                    "expected_transition": expected_transition,
                    "flagged": flagged,
                }
            )
        joins.append(
            {
                "left_shot_id": left.shot_id,
                "right_shot_id": right.shot_id,
                "join_sample": right.start_sample,
                "sample_gap": sample_gap,
                "speakers": join_speakers,
            }
        )

    return {
        "passed": len(violations) == 0,
        "max_segment_s": max_segment_s,
        "segment_count": len(segments),
        "joins": joins,
        "violations": violations,
    }
