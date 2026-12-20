"""Sequence continuity QA: 180-degree axis side, cut-boundary look, and emotional PAD jumps.

Pure local module built on the standard library, NumPy, and Pillow. It inspects an
ordered sequence of shot/beat dictionaries and optional cut-boundary frame pairs,
and returns a deterministic ContinuityReport.

Accepted per-entry fields (all optional):

- Axis side: screen_direction (L_to_R / R_to_L / neutral), or axis_side /
  camera_side (left / right / neutral). The incoming entry's transition of
  whip_pan or camera_cross bridges a flip, as does a neutral entry in between,
  matching the validation gate's axis rule.
- Emotion: performance_recipe (recipe id), or a nested beats list of beat
  dictionaries each carrying performance_recipe. A beat flagged with
  transition_beat / pause_beat / ma_hold / allow_snap / include_ma (truthy), or
  with beat_type or kind in transition / pause / ma / ma_hold / snap, bridges the
  emotional jump that passes through it.
- Nested shot_contract / beat_sheet dictionaries are read transparently.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, UnidentifiedImageError

from animepipe.performance.enrich import arc_transition
from animepipe.performance.registry import load_recipes_data, validate_recipe_id

__all__ = ["ContinuityIssue", "ContinuityReport", "check_sequence_continuity"]

_AXIS_KEYS: tuple[str, ...] = ("screen_direction", "axis_side", "camera_side")
_AXIS_LEFT: frozenset[str] = frozenset({"l_to_r", "left", "l", "camera_left"})
_AXIS_RIGHT: frozenset[str] = frozenset({"r_to_l", "right", "r", "camera_right"})
_AXIS_NEUTRAL: frozenset[str] = frozenset({"neutral", "none", "center"})
_AXIS_BRIDGE_TRANSITIONS: frozenset[str] = frozenset({"whip_pan", "camera_cross"})

_EMOTION_BRIDGE_FLAGS: tuple[str, ...] = (
    "transition_beat",
    "pause_beat",
    "ma_hold",
    "allow_snap",
    "include_ma",
)
_EMOTION_BRIDGE_TYPES: frozenset[str] = frozenset(
    {"transition", "pause", "ma", "ma_hold", "snap"}
)
_DEFAULT_PAD_JUMP_THRESHOLD: float = 0.9

LUMINANCE_JUMP_THRESHOLD: float = 0.25
PALETTE_JUMP_THRESHOLD: float = 0.30
_HIST_BINS: int = 16
_LUMA_WEIGHTS: tuple[float, float, float] = (0.2126, 0.7152, 0.0722)

_SEVERITY_ERROR = "error"
_SEVERITY_WARNING = "warning"


@dataclass(frozen=True)
class ContinuityIssue:
    """One continuity finding at a boundary between two sequence positions."""

    code: str
    severity: str
    message: str
    index: int | None = None
    from_id: str | None = None
    to_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "index": self.index,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "details": {k: self.details[k] for k in sorted(self.details)},
        }


@dataclass(frozen=True)
class ContinuityReport:
    """Result of check_sequence_continuity."""

    passed: bool
    issues: tuple[ContinuityIssue, ...]
    shots_checked: int
    beats_checked: int
    frame_pairs_checked: int
    frame_pair_metrics: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "passed": self.passed,
            "issue_count": len(self.issues),
            "error_count": sum(1 for i in self.issues if i.severity == _SEVERITY_ERROR),
            "warning_count": sum(1 for i in self.issues if i.severity == _SEVERITY_WARNING),
            "shots_checked": self.shots_checked,
            "beats_checked": self.beats_checked,
            "frame_pairs_checked": self.frame_pairs_checked,
            "issues": [i.to_dict() for i in self.issues],
            "frame_pair_metrics": [
                {k: m[k] for k in sorted(m)} for m in self.frame_pair_metrics
            ],
        }


# --------------------------------------------------------------------------- helpers
def _merged(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten an optional nested shot_contract underneath the entry's own keys."""
    merged: dict[str, Any] = {}
    nested = entry.get("shot_contract")
    if isinstance(nested, Mapping):
        merged.update(nested)
    merged.update({k: v for k, v in entry.items() if k != "shot_contract"})
    return merged


def _as_id(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _norm(value: Any) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _axis_side(entry: Mapping[str, Any]) -> tuple[str | None, str | None, Any]:
    """Return (normalized side, source key, raw value); side is None if absent or unknown."""
    for key in _AXIS_KEYS:
        if key in entry and entry[key] is not None:
            raw = entry[key]
            token = _norm(raw)
            if token in _AXIS_LEFT:
                return "left", key, raw
            if token in _AXIS_RIGHT:
                return "right", key, raw
            if token in _AXIS_NEUTRAL:
                return "neutral", key, raw
            return None, key, raw
    return None, None, None


def _beats_of(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    beats = entry.get("beats")
    if beats is None:
        sheet = entry.get("beat_sheet")
        if isinstance(sheet, Mapping):
            beats = sheet.get("beats")
    if isinstance(beats, Sequence) and not isinstance(beats, (str, bytes)):
        return [b for b in beats if isinstance(b, Mapping)]
    return []


def _is_emotion_bridge(beat: Mapping[str, Any]) -> bool:
    if any(bool(beat.get(flag)) for flag in _EMOTION_BRIDGE_FLAGS):
        return True
    return any(
        key in beat and _norm(beat[key]) in _EMOTION_BRIDGE_TYPES
        for key in ("beat_type", "kind")
    )


def _pad_threshold() -> float:
    return float(load_recipes_data().get("pad_jump_threshold", _DEFAULT_PAD_JUMP_THRESHOLD))


# --------------------------------------------------------------------------- axis
def _check_axis(entries: list[dict[str, Any]]) -> list[ContinuityIssue]:
    issues: list[ContinuityIssue] = []
    last_side: str | None = None
    last_id: str | None = None
    last_index: int | None = None
    bridged = True
    for idx, entry in enumerate(entries):
        side, key, raw = _axis_side(entry)
        shot_id = _as_id(entry.get("shot_id"))
        if key is not None and side is None:
            issues.append(
                ContinuityIssue(
                    code="axis_side_unknown",
                    severity=_SEVERITY_WARNING,
                    message=(
                        f"entry {idx} has unrecognized {key} value {raw!r}; "
                        "axis check skipped for it"
                    ),
                    index=idx,
                    from_id=shot_id,
                    details={"field": key, "value": str(raw)},
                )
            )
            continue
        if side is None:
            continue
        if side == "neutral":
            bridged = True
            continue
        transition = _norm(entry["transition"]) if entry.get("transition") else ""
        if (
            last_side is not None
            and side != last_side
            and not bridged
            and transition not in _AXIS_BRIDGE_TRANSITIONS
        ):
            issues.append(
                ContinuityIssue(
                    code="axis_180_flip",
                    severity=_SEVERITY_ERROR,
                    message=(
                        f"entry {idx} ({shot_id!r}) crosses the 180-degree axis "
                        f"{last_side} -> {side} after entry {last_index} ({last_id!r}) "
                        "without a neutral bridge or whip_pan/camera_cross transition"
                    ),
                    index=idx,
                    from_id=last_id,
                    to_id=shot_id,
                    details={
                        "from_index": last_index,
                        "from_side": last_side,
                        "to_side": side,
                        "field": key,
                        "transition": transition or None,
                    },
                )
            )
        last_side, last_id, last_index, bridged = side, shot_id, idx, False
    return issues


# --------------------------------------------------------------------------- emotion
def _check_emotion(entries: list[dict[str, Any]]) -> tuple[list[ContinuityIssue], int]:
    issues: list[ContinuityIssue] = []
    threshold = _pad_threshold()

    nodes: list[tuple[int, str | None, Mapping[str, Any]]] = []
    for idx, entry in enumerate(entries):
        beats = _beats_of(entry)
        if beats:
            for beat in beats:
                nodes.append((idx, _as_id(beat.get("beat_id") or beat.get("shot_id")), beat))
        else:
            nodes.append((idx, _as_id(entry.get("beat_id") or entry.get("shot_id")), entry))

    checked = 0
    last_recipe: str | None = None
    last_id: str | None = None
    last_pos: int | None = None
    bridged = False
    for pos, (idx, node_id, node) in enumerate(nodes):
        node_bridge = _is_emotion_bridge(node)
        if node_bridge:
            bridged = True
        recipe = node.get("performance_recipe")
        if recipe is None:
            continue
        recipe_id = str(recipe)
        if not validate_recipe_id(recipe_id):
            issues.append(
                ContinuityIssue(
                    code="unknown_performance_recipe",
                    severity=_SEVERITY_WARNING,
                    message=f"beat {node_id!r} uses unknown performance_recipe {recipe_id!r}",
                    index=idx,
                    from_id=node_id,
                    details={"performance_recipe": recipe_id},
                )
            )
            continue
        checked += 1
        if last_recipe is not None:
            distance = float(arc_transition(last_recipe, recipe_id)["distance"])
            if distance > threshold and not bridged:
                issues.append(
                    ContinuityIssue(
                        code="pad_emotional_jump",
                        severity=_SEVERITY_ERROR,
                        message=(
                            f"emotional jump {last_recipe!r} -> {recipe_id!r} "
                            f"(PAD distance {distance:.4f} > {threshold}) at beat {node_id!r} "
                            "without a transition or pause beat bridging them"
                        ),
                        index=idx,
                        from_id=last_id,
                        to_id=node_id,
                        details={
                            "from_recipe": last_recipe,
                            "to_recipe": recipe_id,
                            "pad_distance": round(distance, 4),
                            "threshold": threshold,
                            "from_position": last_pos,
                            "to_position": pos,
                        },
                    )
                )
        bridged = node_bridge
        last_recipe, last_id, last_pos = recipe_id, node_id, pos
    return issues, checked


# --------------------------------------------------------------------------- frames
def _load_rgb(path: str | Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.float64) / 255.0


def _palette_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Mean per-channel 1D Wasserstein (earth mover) distance between color histograms, in 0..1.

    Unlike a raw bin-count difference, small color shifts move only a small distance.
    """
    total = 0.0
    for ch in range(3):
        ha = np.histogram(a[..., ch], bins=_HIST_BINS, range=(0.0, 1.0))[0].astype(np.float64)
        hb = np.histogram(b[..., ch], bins=_HIST_BINS, range=(0.0, 1.0))[0].astype(np.float64)
        if ha.sum() > 0:
            ha /= ha.sum()
        if hb.sum() > 0:
            hb /= hb.sum()
        total += float(np.abs(np.cumsum(ha) - np.cumsum(hb)).sum()) / (_HIST_BINS - 1)
    return total / 3.0


def _check_frames(
    frame_pairs: Sequence[tuple[str | Path, str | Path]],
) -> tuple[list[ContinuityIssue], list[dict[str, Any]]]:
    issues: list[ContinuityIssue] = []
    metrics: list[dict[str, Any]] = []
    weights = np.asarray(_LUMA_WEIGHTS, dtype=np.float64)
    for idx, pair in enumerate(frame_pairs):
        if (
            not isinstance(pair, Sequence)
            or isinstance(pair, (str, bytes))
            or len(pair) != 2
        ):
            raise ValueError(f"frame_pairs[{idx}] must be a (outgoing, incoming) pair")
        out_path, in_path = pair
        label_a, label_b = Path(out_path).name, Path(in_path).name
        try:
            a = _load_rgb(out_path)
            b = _load_rgb(in_path)
        except (OSError, UnidentifiedImageError) as exc:
            issues.append(
                ContinuityIssue(
                    code="frame_unreadable",
                    severity=_SEVERITY_ERROR,
                    message=f"frame pair {idx} could not be read ({type(exc).__name__}): {label_a!r} -> {label_b!r}",
                    index=idx,
                    from_id=label_a,
                    to_id=label_b,
                )
            )
            continue

        luma_a = float(np.mean(a @ weights))
        luma_b = float(np.mean(b @ weights))
        luma_jump = abs(luma_b - luma_a)
        mean_rgb_dist = (
            float(np.linalg.norm(a.mean(axis=(0, 1)) - b.mean(axis=(0, 1)))) / math.sqrt(3.0)
        )
        hist_dist = _palette_distance(a, b)
        palette_jump = max(mean_rgb_dist, hist_dist)

        metrics.append(
            {
                "index": idx,
                "from_frame": label_a,
                "to_frame": label_b,
                "luminance_from": round(luma_a, 6),
                "luminance_to": round(luma_b, 6),
                "luminance_jump": round(luma_jump, 6),
                "mean_rgb_distance": round(mean_rgb_dist, 6),
                "histogram_distance": round(hist_dist, 6),
                "palette_jump": round(palette_jump, 6),
            }
        )
        if luma_jump > LUMINANCE_JUMP_THRESHOLD:
            issues.append(
                ContinuityIssue(
                    code="cut_luminance_jump",
                    severity=_SEVERITY_WARNING,
                    message=(
                        f"cut {idx} luminance jumps {luma_jump:.4f} "
                        f"(> {LUMINANCE_JUMP_THRESHOLD}) between {label_a!r} and {label_b!r}"
                    ),
                    index=idx,
                    from_id=label_a,
                    to_id=label_b,
                    details={
                        "luminance_jump": round(luma_jump, 6),
                        "threshold": LUMINANCE_JUMP_THRESHOLD,
                    },
                )
            )
        if palette_jump > PALETTE_JUMP_THRESHOLD:
            issues.append(
                ContinuityIssue(
                    code="cut_palette_jump",
                    severity=_SEVERITY_WARNING,
                    message=(
                        f"cut {idx} RGB palette jumps {palette_jump:.4f} "
                        f"(> {PALETTE_JUMP_THRESHOLD}) between {label_a!r} and {label_b!r}"
                    ),
                    index=idx,
                    from_id=label_a,
                    to_id=label_b,
                    details={
                        "palette_jump": round(palette_jump, 6),
                        "mean_rgb_distance": round(mean_rgb_dist, 6),
                        "histogram_distance": round(hist_dist, 6),
                        "threshold": PALETTE_JUMP_THRESHOLD,
                    },
                )
            )
    return issues, metrics


# --------------------------------------------------------------------------- public
def check_sequence_continuity(
    contracts: Sequence[dict[str, Any]],
    frame_pairs: Sequence[tuple[str | Path, str | Path]] | None = None,
) -> ContinuityReport:
    """Check axis-side, cut-boundary look, and emotional continuity across a sequence.

    passed is False only when an error issue is found (axis flip, unbridged
    emotional jump, unreadable frame). Cut-boundary look jumps and unknown field
    values are reported as warning issues.
    """
    if isinstance(contracts, (str, bytes)) or not isinstance(contracts, Sequence):
        raise TypeError("contracts must be a sequence of dictionaries")
    for i, c in enumerate(contracts):
        if not isinstance(c, Mapping):
            raise TypeError(f"contracts[{i}] must be a dictionary, got {type(c).__name__}")
    if frame_pairs is not None and (
        isinstance(frame_pairs, (str, bytes)) or not isinstance(frame_pairs, Sequence)
    ):
        raise TypeError("frame_pairs must be a sequence of (outgoing, incoming) pairs or None")

    entries = [_merged(c) for c in contracts]
    issues: list[ContinuityIssue] = []
    issues.extend(_check_axis(entries))
    emotion_issues, beats_checked = _check_emotion(entries)
    issues.extend(emotion_issues)

    metrics: list[dict[str, Any]] = []
    pairs_checked = 0
    if frame_pairs is not None:
        frame_issues, metrics = _check_frames(frame_pairs)
        issues.extend(frame_issues)
        pairs_checked = len(frame_pairs)

    passed = not any(i.severity == _SEVERITY_ERROR for i in issues)
    return ContinuityReport(
        passed=passed,
        issues=tuple(issues),
        shots_checked=len(entries),
        beats_checked=beats_checked,
        frame_pairs_checked=pairs_checked,
        frame_pair_metrics=tuple(metrics),
    )
