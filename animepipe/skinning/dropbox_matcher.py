"""Manual-handoff drop-box matcher for Skinning (animepipe v1.2).

After a ``manual_handoff`` batch comes back from the external UI, the downloaded
clips usually land in one folder (the "drop box") with provider-chosen names.
``match_dropbox_clips`` scans that folder **read-only** and matches each clip
back to a ShotContract ``shot_id`` with a deterministic score built from:

* filename: the clip stem contains the ``shot_id`` token sequence (1.0), or the
  basename of ``blueprint.manual_clip_path`` (0.9);
* duration: probed duration within ``duration_tolerance_s`` of ``duration_s`` (0.4);
* resolution: probed frame size equals the ShotContract ``resolution`` (0.2);
* aspect ratio: probed aspect equals the ShotContract aspect (0.1).

A clip's best ShotContract is accepted when its score reaches ``min_score``
(default 0.4, i.e. at least a filename or a duration hit). Clips are flagged:

* ``matched``: exactly one clip claims one ShotContract with a unique best score;
* ``ambiguous``: the clip's best score ties (or nearly ties within
  ``ambiguity_margin``) across ShotContracts, or several clips claim the same
  ShotContract (a single strictly higher-scoring clip wins, the others are
  flagged ``competing_clip_for_shot``);
* ``unmatched``: no ShotContract reaches ``min_score``;
* ``unreadable``: ``ffprobe`` could not read the file.

The result is an :class:``IngestPlan`` whose JSON is byte-identical across re-runs
and carries portable drop-box-relative clip names only. Nothing in the drop box
is moved, renamed, copied, or modified. ``$0``, offline, stdlib + ``ffprobe``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from animepipe.skinning.ingest import probe_clip

PLAN_SCHEMA = "animepipe.dropbox_ingest_plan.v1"
CLIP_EXTENSIONS: tuple[str, ...] = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi")

WEIGHT_SHOT_ID_IN_NAME = 1.0
WEIGHT_MANUAL_CLIP_NAME = 0.9
WEIGHT_DURATION = 0.4
WEIGHT_RESOLUTION = 0.2
WEIGHT_ASPECT = 0.1

DEFAULT_MIN_SCORE = 0.4
DEFAULT_DURATION_TOLERANCE_S = 0.1
DEFAULT_AMBIGUITY_MARGIN = 0.05

STATUS_MATCHED = "matched"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_UNMATCHED = "unmatched"
STATUS_UNREADABLE = "unreadable"

REASON_TIE = "tie_between_shot_contracts"
REASON_NEAR_TIE = "near_tie_between_shot_contracts"
REASON_COMPETING = "competing_clip_for_shot"
REASON_BELOW_MIN = "no_shot_contract_reached_min_score"
REASON_PROBE = "clip_could_not_be_probed"

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_SCORE_DIGITS = 6


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ShotExpectation:
    """The ShotContract fields the matcher compares clips against."""

    shot_id: str
    route: str
    duration_s: float | None
    width: int | None
    height: int | None
    manual_clip_name: str | None = None
    contract_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "route": self.route,
            "duration_s": self.duration_s,
            "width": self.width,
            "height": self.height,
            "manual_clip_name": self.manual_clip_name,
            "contract_file": self.contract_file,
        }


@dataclass(frozen=True)
class ClipInfo:
    """Probed metadata of one file found in the drop box (drop-box-relative name)."""

    name: str
    sha256: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    fps: float | None = None
    codec: str | None = None
    probe_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "width": self.width,
            "height": self.height,
            "duration_s": self.duration_s,
            "fps": self.fps,
            "codec": self.codec,
            "probe_error": self.probe_error,
        }


@dataclass(frozen=True)
class CandidateScore:
    """Score of one clip against one ShotContract, with its components."""

    shot_id: str
    score: float
    filename_score: float
    duration_score: float
    resolution_score: float
    aspect_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "score": self.score,
            "filename_score": self.filename_score,
            "duration_score": self.duration_score,
            "resolution_score": self.resolution_score,
            "aspect_score": self.aspect_score,
        }


@dataclass
class ClipMatch:
    """Outcome for one drop-box clip."""

    clip: ClipInfo
    status: str
    shot_id: str | None = None
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    candidates: list[CandidateScore] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip": self.clip.to_dict(),
            "status": self.status,
            "shot_id": self.shot_id,
            "score": self.score,
            "reasons": list(self.reasons),
            "candidates": [c.to_dict() for c in self.candidates],
        }


@dataclass
class IngestPlan:
    """Deterministic, read-only plan mapping drop-box clips to ShotContract IDs."""

    dropbox_name: str
    matches: list[ClipMatch]
    shots: list[ShotExpectation]
    ignored_files: list[str] = field(default_factory=list)
    min_score: float = DEFAULT_MIN_SCORE
    duration_tolerance_s: float = DEFAULT_DURATION_TOLERANCE_S
    ambiguity_margin: float = DEFAULT_AMBIGUITY_MARGIN

    @property
    def matched(self) -> list[ClipMatch]:
        return [m for m in self.matches if m.status == STATUS_MATCHED]

    @property
    def ambiguous(self) -> list[ClipMatch]:
        return [m for m in self.matches if m.status == STATUS_AMBIGUOUS]

    @property
    def unmatched(self) -> list[ClipMatch]:
        return [m for m in self.matches if m.status in (STATUS_UNMATCHED, STATUS_UNREADABLE)]

    @property
    def missing_shot_ids(self) -> list[str]:
        claimed = {m.shot_id for m in self.matches if m.status == STATUS_MATCHED}
        return sorted(s.shot_id for s in self.shots if s.route == "BlueprintRoute" and s.shot_id not in claimed)

    @property
    def complete(self) -> bool:
        """True when every BlueprintRoute ShotContract has one matched clip and nothing is ambiguous or unmatched."""
        return not self.missing_shot_ids and not self.ambiguous and not self.unmatched

    def ingest_actions(self) -> list[dict[str, Any]]:
        """One ingest action per matched clip, sorted by ``shot_id`` (clip names are drop-box-relative)."""
        actions = [
            {"shot_id": m.shot_id, "clip": m.clip.name, "clip_sha256": m.clip.sha256, "score": m.score}
            for m in self.matched
        ]
        return sorted(actions, key=lambda a: (str(a["shot_id"]), str(a["clip"])))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PLAN_SCHEMA,
            "stage": "skinning_dropbox_match",
            "execution_mode": "manual_handoff",
            "read_only": True,
            "cost_usd": 0.0,
            "dropbox_name": self.dropbox_name,
            "parameters": {
                "min_score": self.min_score,
                "duration_tolerance_s": self.duration_tolerance_s,
                "ambiguity_margin": self.ambiguity_margin,
            },
            "complete": self.complete,
            "counts": {
                "clips": len(self.matches),
                "matched": len(self.matched),
                "ambiguous": len(self.ambiguous),
                "unmatched": len(self.unmatched),
                "ignored_files": len(self.ignored_files),
                "shots": len(self.shots),
                "missing_shots": len(self.missing_shot_ids),
            },
            "ingest_actions": self.ingest_actions(),
            "matches": [m.to_dict() for m in self.matches],
            "ambiguous_clips": [m.clip.name for m in self.ambiguous],
            "unmatched_clips": [m.clip.name for m in self.unmatched],
            "missing_shot_ids": self.missing_shot_ids,
            "ignored_files": list(self.ignored_files),
            "shots": [s.to_dict() for s in self.shots],
        }

    def to_json(self) -> str:
        """Return the plan as deterministic JSON text (sorted keys, trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in _TOKEN_SPLIT.split(text.lower()) if t)


def _contains_sequence(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    n = len(needle)
    return any(haystack[i:i + n] == needle for i in range(len(haystack) - n + 1))


def _round(value: float) -> float:
    return round(float(value), _SCORE_DIGITS)


def _positive_int(value: Any) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _positive_float(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def load_shot_expectation(contract: str | Path | Mapping[str, Any]) -> ShotExpectation:
    """Build a :class:``ShotExpectation`` from a ShotContract path or dict."""
    contract_file: str | None = None
    if isinstance(contract, (str, Path)):
        path = Path(contract)
        if not path.is_file():
            raise FileNotFoundError(f"ShotContract not found: {path.name}")
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"ShotContract {path.name} is not valid JSON: {exc}") from exc
        contract_file = path.name
    elif isinstance(contract, Mapping):
        doc = dict(contract)
    else:
        raise TypeError("each ShotContract must be a path or a mapping")
    if not isinstance(doc, dict):
        raise ValueError("ShotContract must be a JSON object")
    shot_id = doc.get("shot_id")
    if not isinstance(shot_id, str) or not shot_id.strip():
        raise ValueError("ShotContract is missing a non-empty shot_id")
    route = str(doc.get("route") or "")
    res_raw = doc.get("resolution")
    res: Mapping[str, Any] = res_raw if isinstance(res_raw, Mapping) else {}
    bp_raw = doc.get("blueprint")
    bp: Mapping[str, Any] = bp_raw if isinstance(bp_raw, Mapping) else {}
    manual = bp.get("manual_clip_path")
    manual_name = Path(manual).name if isinstance(manual, str) and manual.strip() else None
    return ShotExpectation(
        shot_id=shot_id.strip(),
        route=route,
        duration_s=_positive_float(doc.get("duration_s")),
        width=_positive_int(res.get("width")),
        height=_positive_int(res.get("height")),
        manual_clip_name=manual_name,
        contract_file=contract_file,
    )


def probe_dropbox_clip(path: Path, dropbox: Path) -> ClipInfo:
    """Read one clip's SHA-256 and ``ffprobe`` metadata without modifying it."""
    name = path.relative_to(dropbox).as_posix()
    digest = _sha256_file(path)
    size = path.stat().st_size
    try:
        info = probe_clip(path)
    except (ValueError, OSError) as exc:
        detail = str(exc).replace(str(path), name).replace(str(dropbox), dropbox.name)
        return ClipInfo(name=name, sha256=digest, size_bytes=size, probe_error=detail or "probe failed")
    return ClipInfo(
        name=name,
        sha256=digest,
        size_bytes=size,
        width=info.get("width"),
        height=info.get("height"),
        duration_s=info.get("duration_s"),
        fps=info.get("fps"),
        codec=info.get("codec"),
    )


def score_clip(
    clip: ClipInfo,
    shot: ShotExpectation,
    duration_tolerance_s: float = DEFAULT_DURATION_TOLERANCE_S,
) -> CandidateScore:
    """Score one probed clip against one ShotContract deterministically."""
    stem_tokens = _tokens(Path(clip.name).stem)
    filename = 0.0
    if _contains_sequence(stem_tokens, _tokens(shot.shot_id)):
        filename = WEIGHT_SHOT_ID_IN_NAME
    elif shot.manual_clip_name and _contains_sequence(stem_tokens, _tokens(Path(shot.manual_clip_name).stem)):
        filename = WEIGHT_MANUAL_CLIP_NAME

    duration = 0.0
    if clip.duration_s is not None and shot.duration_s is not None:
        if abs(float(clip.duration_s) - float(shot.duration_s)) <= duration_tolerance_s + 1e-9:
            duration = WEIGHT_DURATION

    resolution = 0.0
    aspect = 0.0
    if clip.width and clip.height and shot.width and shot.height:
        if (int(clip.width), int(clip.height)) == (shot.width, shot.height):
            resolution = WEIGHT_RESOLUTION
        if Fraction(int(clip.width), int(clip.height)) == Fraction(shot.width, shot.height):
            aspect = WEIGHT_ASPECT

    return CandidateScore(
        shot_id=shot.shot_id,
        score=_round(filename + duration + resolution + aspect),
        filename_score=filename,
        duration_score=duration,
        resolution_score=resolution,
        aspect_score=aspect,
    )


def _list_dropbox(dropbox: Path, extensions: Iterable[str], recursive: bool) -> tuple[list[Path], list[str]]:
    exts = {e.lower() for e in extensions}
    walker = dropbox.rglob("*") if recursive else dropbox.iterdir()
    clips: list[Path] = []
    ignored: list[str] = []
    for p in walker:
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(dropbox).as_posix()
        if p.suffix.lower() in exts:
            clips.append(p)
        else:
            ignored.append(rel)
    return (
        sorted(clips, key=lambda p: p.relative_to(dropbox).as_posix()),
        sorted(ignored),
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def match_dropbox_clips(
    dropbox: str | Path,
    contracts: Sequence[str | Path | Mapping[str, Any]],
    *,
    min_score: float = DEFAULT_MIN_SCORE,
    duration_tolerance_s: float = DEFAULT_DURATION_TOLERANCE_S,
    ambiguity_margin: float = DEFAULT_AMBIGUITY_MARGIN,
    recursive: bool = False,
    extensions: Iterable[str] = CLIP_EXTENSIONS,
) -> IngestPlan:
    """Match clips in ``dropbox`` to ShotContract IDs and return a read-only :class:``IngestPlan``.

    ``contracts`` is a sequence of ShotContract paths or dicts. Duplicate ``shot_id``
    values are rejected. The drop box is only read, never modified.
    """
    box = Path(dropbox)
    if not box.is_dir():
        raise NotADirectoryError(f"drop box is not a directory: {box.name}")
    if min_score <= 0:
        raise ValueError("min_score must be > 0")
    if duration_tolerance_s < 0 or ambiguity_margin < 0:
        raise ValueError("duration_tolerance_s and ambiguity_margin must be >= 0")

    shots = [load_shot_expectation(c) for c in contracts]
    seen: set[str] = set()
    for s in shots:
        if s.shot_id in seen:
            raise ValueError(f"duplicate shot_id in ShotContracts: {s.shot_id}")
        seen.add(s.shot_id)
    shots.sort(key=lambda s: s.shot_id)

    clip_paths, ignored = _list_dropbox(box, extensions, recursive)
    matches: list[ClipMatch] = []
    for path in clip_paths:
        clip = probe_dropbox_clip(path, box)
        if clip.probe_error is not None:
            matches.append(ClipMatch(clip=clip, status=STATUS_UNREADABLE, reasons=[REASON_PROBE]))
            continue
        scored = [score_clip(clip, s, duration_tolerance_s) for s in shots]
        scored = sorted((c for c in scored if c.score > 0), key=lambda c: (-c.score, c.shot_id))
        if not scored or scored[0].score < min_score:
            top = scored[0].score if scored else 0.0
            matches.append(ClipMatch(clip=clip, status=STATUS_UNMATCHED, score=top,
                                     reasons=[REASON_BELOW_MIN], candidates=scored))
            continue
        best = scored[0]
        rivals = [c for c in scored[1:] if c.score >= min_score and best.score - c.score <= ambiguity_margin + 1e-9]
        if rivals:
            exact = any(abs(c.score - best.score) <= 1e-9 for c in rivals)
            matches.append(ClipMatch(clip=clip, status=STATUS_AMBIGUOUS, score=best.score,
                                     reasons=[REASON_TIE if exact else REASON_NEAR_TIE], candidates=scored))
            continue
        matches.append(ClipMatch(clip=clip, status=STATUS_MATCHED, shot_id=best.shot_id,
                                 score=best.score, candidates=scored))

    # Resolve several clips claiming the same ShotContract.
    claims: dict[str, list[ClipMatch]] = {}
    for m in matches:
        if m.status == STATUS_MATCHED and m.shot_id is not None:
            claims.setdefault(m.shot_id, []).append(m)
    for group in claims.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda m: (-m.score, m.clip.name))
        winner_unique = group[0].score - group[1].score > 1e-9
        losers = group[1:] if winner_unique else group
        for m in losers:
            m.status = STATUS_AMBIGUOUS
            m.reasons.append(REASON_COMPETING)
            m.shot_id = None

    matches.sort(key=lambda m: m.clip.name)
    return IngestPlan(
        dropbox_name=box.resolve().name,
        matches=matches,
        shots=shots,
        ignored_files=ignored,
        min_score=float(min_score),
        duration_tolerance_s=float(duration_tolerance_s),
        ambiguity_margin=float(ambiguity_margin),
    )


def write_ingest_plan(plan: IngestPlan, out_path: str | Path) -> Path:
    """Write ``plan`` JSON to ``out_path`` (the only file this module ever writes)."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(plan.to_json().encode("utf-8"))
    return out


__all__ = [
    "CLIP_EXTENSIONS",
    "DEFAULT_AMBIGUITY_MARGIN",
    "DEFAULT_DURATION_TOLERANCE_S",
    "DEFAULT_MIN_SCORE",
    "PLAN_SCHEMA",
    "STATUS_AMBIGUOUS",
    "STATUS_MATCHED",
    "STATUS_UNMATCHED",
    "STATUS_UNREADABLE",
    "CandidateScore",
    "ClipInfo",
    "ClipMatch",
    "IngestPlan",
    "ShotExpectation",
    "load_shot_expectation",
    "match_dropbox_clips",
    "probe_dropbox_clip",
    "score_clip",
    "write_ingest_plan",
]
