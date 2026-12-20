"""Screen-direction and 180-degree continuity checker for adjacent ShotContracts.

Pure standard-library module. It walks an ordered sequence of ShotContract
dictionaries (optionally with a nested or parallel BeatSheet for optional
per-beat staging metadata) and reports deterministic findings for:

- 180-degree axis crossings: a ShotContract whose `screen_direction`
  (`L_to_R` / `R_to_L` / `neutral`) flips from the previous non-neutral
  ShotContract without a `neutral` bridge shot, a `whip_pan` /
  `camera_cross` transition on the incoming shot, or an explicit
  `axis_crossing_motivated: true` flag. This mirrors the ValidationGate
  `axis_180` rule; `axis_side` / `camera_side` (`left` / `right`) are
  accepted as fallbacks when `screen_direction` is absent.
- Facing direction: `facing_direction` (or `facing`) of `left` / `right`
  (aliases `screen_left` / `screen_right`) flipping between adjacent shots.
- Eyeline match: `eyeline` (or `eyeline_direction`) of `left` / `right`.
  By default adjacent eyelines must match (`same` mode, one subject carrying
  its look across a cut). When the incoming shot declares
  `eyeline_match: "opposite"` (aliases `reverse`, `shot_reverse`,
  `reverse_shot: true`), the eyelines must be opposite, as in a
  shot/reverse-shot pair. `up`, `down`, `camera`, and `neutral` eyelines
  carry no horizontal direction and act as bridges.
- Key-light side: `key_light_side` (or `key_light`) of `left` / `right`
  flipping between adjacent shots.

Facing, eyeline, and key-light fields may sit on the ShotContract or on a
BeatSheet beat that names the same `shot_id` (beat values win when both are
present). They are optional: shots that do not declare a field are skipped for
that check. A `neutral` shot, a `whip_pan` / `camera_cross` transition, or
`axis_crossing_motivated: true` on the incoming shot bridges every flip; a
change of `scene_id` resets all tracks. Unrecognized values are reported as
warnings and skipped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "AXIS_BRIDGE_TRANSITIONS",
    "ContinuityFinding",
    "ContinuityReport",
    "ScreenDirectionError",
    "check_screen_direction",
    "normalize_axis_side",
]

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

AXIS_BRIDGE_TRANSITIONS: frozenset[str] = frozenset({"whip_pan", "camera_cross"})

CODE_AXIS_CROSSING = "axis_180_crossing"
CODE_FACING_FLIP = "facing_direction_flip"
CODE_EYELINE_MISMATCH = "eyeline_mismatch"
CODE_KEY_LIGHT_FLIP = "key_light_side_flip"
CODE_UNKNOWN_VALUE = "unknown_continuity_value"
CODE_UNKNOWN_EYELINE_MODE = "unknown_eyeline_match_mode"

_SIDE_LEFT = "left"
_SIDE_RIGHT = "right"
_SIDE_NEUTRAL = "neutral"

_AXIS_KEYS: tuple[str, ...] = ("screen_direction", "axis_side", "camera_side")
_AXIS_LEFT: frozenset[str] = frozenset({"l_to_r", "left", "l", "screen_left", "camera_left"})
_AXIS_RIGHT: frozenset[str] = frozenset({"r_to_l", "right", "r", "screen_right", "camera_right"})
_NEUTRAL_TOKENS: frozenset[str] = frozenset({"neutral", "none", "center", "front"})

_FACING_KEYS: tuple[str, ...] = ("facing_direction", "facing")
_EYELINE_KEYS: tuple[str, ...] = ("eyeline", "eyeline_direction")
_KEY_LIGHT_KEYS: tuple[str, ...] = ("key_light_side", "key_light")

_LATERAL_LEFT: frozenset[str] = frozenset({"left", "l", "screen_left", "l_to_r"})
_LATERAL_RIGHT: frozenset[str] = frozenset({"right", "r", "screen_right", "r_to_l"})
_EYELINE_NON_LATERAL: frozenset[str] = frozenset({"up", "down", "camera", "into_camera"})

_MOTIVATED_FLAG = "axis_crossing_motivated"
_EYELINE_MODE_KEY = "eyeline_match"
_REVERSE_SHOT_FLAG = "reverse_shot"
_EYELINE_SAME = "same"
_EYELINE_OPPOSITE = "opposite"
_EYELINE_SAME_TOKENS: frozenset[str] = frozenset({"same", "match", "continuous", "carry"})
_EYELINE_OPPOSITE_TOKENS: frozenset[str] = frozenset(
    {"opposite", "reverse", "shot_reverse", "reverse_shot", "complementary"}
)

_CHECK_AXIS = "axis"
_CHECK_FACING = "facing"
_CHECK_EYELINE = "eyeline"
_CHECK_KEY_LIGHT = "key_light"


class ScreenDirectionError(ValueError):
    """Raised when the input sequence is structurally unusable."""


def _norm(value: Any) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _as_id(value: Any) -> str | None:
    return None if value is None else str(value)


def normalize_axis_side(value: Any) -> str | None:
    """Return `left`, `right`, or `neutral` for an axis value, or None if unrecognized."""
    if value is None:
        return None
    token = _norm(value)
    if token in _AXIS_LEFT:
        return _SIDE_LEFT
    if token in _AXIS_RIGHT:
        return _SIDE_RIGHT
    if token in _NEUTRAL_TOKENS:
        return _SIDE_NEUTRAL
    return None


def _lateral_side(value: Any, *, eyeline: bool = False) -> str | None:
    """Normalize a facing / eyeline / key-light value to left, right, or neutral."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    token = _norm(value)
    if token in _LATERAL_LEFT:
        return _SIDE_LEFT
    if token in _LATERAL_RIGHT:
        return _SIDE_RIGHT
    if token in _NEUTRAL_TOKENS:
        return _SIDE_NEUTRAL
    if eyeline and token in _EYELINE_NON_LATERAL:
        return _SIDE_NEUTRAL
    return None


@dataclass(frozen=True)
class ContinuityFinding:
    """One screen-direction continuity finding at a boundary between two shots."""

    code: str
    severity: str
    check: str
    message: str
    index: int
    from_id: str | None = None
    to_id: str | None = None
    bridged_by: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "code": self.code,
            "severity": self.severity,
            "check": self.check,
            "message": self.message,
            "index": self.index,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "bridged_by": self.bridged_by,
            "details": {k: self.details[k] for k in sorted(self.details)},
        }


@dataclass(frozen=True)
class ContinuityReport:
    """Result of :func:`check_screen_direction`.

    `passed` is False only when at least one error-severity finding exists;
    warnings alone keep the report passing.
    """

    passed: bool
    findings: tuple[ContinuityFinding, ...]
    shots_checked: int
    boundaries_checked: int

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SEVERITY_ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == SEVERITY_WARNING)

    @property
    def issues(self) -> tuple[ContinuityFinding, ...]:
        """Alias for `findings`, matching the qa.continuity report vocabulary."""
        return self.findings

    def findings_for(self, check: str) -> tuple[ContinuityFinding, ...]:
        """Return the findings produced by one check (axis, facing, eyeline, key_light)."""
        return tuple(f for f in self.findings if f.check == check)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "passed": self.passed,
            "finding_count": len(self.findings),
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "shots_checked": self.shots_checked,
            "boundaries_checked": self.boundaries_checked,
            "findings": [f.to_dict() for f in self.findings],
        }


# --------------------------------------------------------------------------- input
@dataclass(frozen=True)
class _ShotView:
    index: int
    shot_id: str | None
    scene_id: str | None
    transition: str
    motivated: bool
    data: dict[str, Any]


def _is_mapping_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _beats_by_shot(beat_sheet: Any) -> dict[str, dict[str, Any]]:
    if beat_sheet is None:
        return {}
    beats: Any = beat_sheet
    if isinstance(beat_sheet, Mapping):
        beats = beat_sheet.get("beats")
    if beats is None:
        return {}
    if not _is_mapping_sequence(beats):
        raise ScreenDirectionError("beat_sheet beats must be a list of beat objects")
    merged: dict[str, dict[str, Any]] = {}
    for beat in beats:
        if not isinstance(beat, Mapping):
            raise ScreenDirectionError("beat_sheet beats must be a list of beat objects")
        sid = _as_id(beat.get("shot_id"))
        if sid is None:
            continue
        merged.setdefault(sid, {}).update(dict(beat))
    return merged


def _build_views(shots: Any, beat_sheet: Any) -> list[_ShotView]:
    nested_beats: Any = None
    if isinstance(shots, Mapping):
        container = shots
        nested_beats = container.get("beat_sheet", container.get("beats"))
        shots = container.get("shots")
        if shots is None:
            raise ScreenDirectionError("sequence mapping must contain a 'shots' list")
    if not _is_mapping_sequence(shots):
        raise ScreenDirectionError("shots must be a list of ShotContract objects")
    beat_map = _beats_by_shot(beat_sheet if beat_sheet is not None else nested_beats)

    views: list[_ShotView] = []
    for idx, shot in enumerate(shots):
        if not isinstance(shot, Mapping):
            raise ScreenDirectionError(f"shot at index {idx} is not a ShotContract object")
        data: dict[str, Any] = {}
        nested = shot.get("shot_contract")
        if isinstance(nested, Mapping):
            data.update(nested)
        data.update({k: v for k, v in shot.items() if k != "shot_contract"})
        shot_id = _as_id(data.get("shot_id"))
        if shot_id is not None and shot_id in beat_map:
            beat = beat_map[shot_id]
            for key, value in beat.items():
                if key not in data or data[key] is None:
                    data[key] = value
                elif key in _FACING_KEYS + _EYELINE_KEYS + _KEY_LIGHT_KEYS + (
                    _EYELINE_MODE_KEY,
                    _REVERSE_SHOT_FLAG,
                    _MOTIVATED_FLAG,
                ):
                    data[key] = value
        transition = _norm(data["transition"]) if data.get("transition") else ""
        views.append(
            _ShotView(
                index=idx,
                shot_id=shot_id,
                scene_id=_as_id(data.get("scene_id")),
                transition=transition,
                motivated=bool(data.get(_MOTIVATED_FLAG)),
                data=data,
            )
        )
    return views


def _first_present(data: Mapping[str, Any], keys: tuple[str, ...]) -> tuple[str | None, Any]:
    for key in keys:
        if key in data and data[key] is not None:
            return key, data[key]
    return None, None


def _scene_changed(prev: _ShotView | None, cur: _ShotView) -> bool:
    return (
        prev is not None
        and prev.scene_id is not None
        and cur.scene_id is not None
        and prev.scene_id != cur.scene_id
    )


def _bridge_reason(view: _ShotView, bridged: bool) -> str | None:
    if view.transition in AXIS_BRIDGE_TRANSITIONS:
        return view.transition
    if view.motivated:
        return _MOTIVATED_FLAG
    if bridged:
        return "neutral_bridge"
    return None


def _unknown(
    view: _ShotView, check: str, key: str, raw: Any
) -> ContinuityFinding:
    return ContinuityFinding(
        code=CODE_UNKNOWN_VALUE,
        severity=SEVERITY_WARNING,
        check=check,
        message=(
            f"shot {view.index} ({view.shot_id!r}) has unrecognized {key} value {raw!r}; "
            f"{check} check skipped for it"
        ),
        index=view.index,
        from_id=view.shot_id,
        details={"field": key, "value": str(raw)},
    )


# --------------------------------------------------------------------------- axis
def _axis_value(view: _ShotView) -> tuple[str | None, str | None, Any]:
    key, raw = _first_present(view.data, _AXIS_KEYS)
    if key is None:
        return None, None, None
    return normalize_axis_side(raw), key, raw


def _check_axis(views: list[_ShotView]) -> list[ContinuityFinding]:
    findings: list[ContinuityFinding] = []
    last_side: str | None = None
    last_view: _ShotView | None = None
    bridged = True
    prev: _ShotView | None = None
    for view in views:
        if _scene_changed(prev, view):
            last_side, last_view, bridged = None, None, True
        prev = view
        side, key, raw = _axis_value(view)
        if key is not None and side is None:
            findings.append(_unknown(view, _CHECK_AXIS, key, raw))
            continue
        if side is None:
            continue
        if side == _SIDE_NEUTRAL:
            bridged = True
            continue
        if last_side is not None and side != last_side and last_view is not None:
            bridge = _bridge_reason(view, bridged)
            if bridge is None:
                findings.append(
                    ContinuityFinding(
                        code=CODE_AXIS_CROSSING,
                        severity=SEVERITY_ERROR,
                        check=_CHECK_AXIS,
                        message=(
                            f"shot {view.index} ({view.shot_id!r}) crosses the 180-degree axis "
                            f"{last_side} -> {side} after shot {last_view.index} "
                            f"({last_view.shot_id!r}) without a neutral bridge shot, "
                            "whip_pan/camera_cross transition, or axis_crossing_motivated flag"
                        ),
                        index=view.index,
                        from_id=last_view.shot_id,
                        to_id=view.shot_id,
                        details={
                            "field": key,
                            "from_index": last_view.index,
                            "from_side": last_side,
                            "to_side": side,
                            "transition": view.transition or None,
                        },
                    )
                )
        last_side, last_view, bridged = side, view, False
    return findings


# --------------------------------------------------------------------------- lateral tracks
def _check_lateral(
    views: list[_ShotView],
    *,
    check: str,
    keys: tuple[str, ...],
    flip_code: str,
    label: str,
) -> list[ContinuityFinding]:
    """Track a left/right attribute; a flip is an error unless bridged."""
    findings: list[ContinuityFinding] = []
    last_side: str | None = None
    last_view: _ShotView | None = None
    bridged = False
    prev: _ShotView | None = None
    for view in views:
        if _scene_changed(prev, view):
            last_side, last_view, bridged = None, None, False
        prev = view
        axis_side, _, _ = _axis_value(view)
        if axis_side == _SIDE_NEUTRAL:
            bridged = True
        key, raw = _first_present(view.data, keys)
        if key is None:
            continue
        side = _lateral_side(raw)
        if side is None:
            findings.append(_unknown(view, check, key, raw))
            continue
        if side == _SIDE_NEUTRAL:
            bridged = True
            continue
        if last_side is not None and side != last_side and last_view is not None:
            bridge = _bridge_reason(view, bridged)
            if bridge is None:
                findings.append(
                    ContinuityFinding(
                        code=flip_code,
                        severity=SEVERITY_ERROR,
                        check=check,
                        message=(
                            f"shot {view.index} ({view.shot_id!r}) flips {label} "
                            f"{last_side} -> {side} after shot {last_view.index} "
                            f"({last_view.shot_id!r}) without motivation"
                        ),
                        index=view.index,
                        from_id=last_view.shot_id,
                        to_id=view.shot_id,
                        details={
                            "field": key,
                            "from_index": last_view.index,
                            "from_side": last_side,
                            "to_side": side,
                            "transition": view.transition or None,
                        },
                    )
                )
        last_side, last_view, bridged = side, view, False
    return findings


# --------------------------------------------------------------------------- eyeline
def _eyeline_mode(view: _ShotView) -> tuple[str, ContinuityFinding | None]:
    raw = view.data.get(_EYELINE_MODE_KEY)
    if raw is not None:
        if isinstance(raw, bool):
            return (_EYELINE_OPPOSITE if raw else _EYELINE_SAME), None
        token = _norm(raw)
        if token in _EYELINE_SAME_TOKENS:
            return _EYELINE_SAME, None
        if token in _EYELINE_OPPOSITE_TOKENS:
            return _EYELINE_OPPOSITE, None
        warning = ContinuityFinding(
            code=CODE_UNKNOWN_EYELINE_MODE,
            severity=SEVERITY_WARNING,
            check=_CHECK_EYELINE,
            message=(
                f"shot {view.index} ({view.shot_id!r}) has unrecognized "
                f"{_EYELINE_MODE_KEY} value {raw!r}; 'same' mode assumed"
            ),
            index=view.index,
            to_id=view.shot_id,
            details={"field": _EYELINE_MODE_KEY, "value": str(raw)},
        )
        return _EYELINE_SAME, warning
    if bool(view.data.get(_REVERSE_SHOT_FLAG)):
        return _EYELINE_OPPOSITE, None
    return _EYELINE_SAME, None


def _check_eyeline(views: list[_ShotView]) -> list[ContinuityFinding]:
    findings: list[ContinuityFinding] = []
    last_side: str | None = None
    last_view: _ShotView | None = None
    bridged = False
    prev: _ShotView | None = None
    for view in views:
        if _scene_changed(prev, view):
            last_side, last_view, bridged = None, None, False
        prev = view
        axis_side, _, _ = _axis_value(view)
        if axis_side == _SIDE_NEUTRAL:
            bridged = True
        mode, mode_warning = _eyeline_mode(view)
        if mode_warning is not None:
            findings.append(mode_warning)
        key, raw = _first_present(view.data, _EYELINE_KEYS)
        if key is None:
            continue
        side = _lateral_side(raw, eyeline=True)
        if side is None:
            findings.append(_unknown(view, _CHECK_EYELINE, key, raw))
            continue
        if side == _SIDE_NEUTRAL:
            bridged = True
            continue
        if last_side is not None and last_view is not None:
            bridge = _bridge_reason(view, bridged)
            mismatch = (side != last_side) if mode == _EYELINE_SAME else (side == last_side)
            if mismatch and bridge is None:
                expected = last_side if mode == _EYELINE_SAME else _opposite(last_side)
                findings.append(
                    ContinuityFinding(
                        code=CODE_EYELINE_MISMATCH,
                        severity=SEVERITY_ERROR,
                        check=_CHECK_EYELINE,
                        message=(
                            f"shot {view.index} ({view.shot_id!r}) eyeline {side} does not match "
                            f"shot {last_view.index} ({last_view.shot_id!r}) eyeline {last_side} "
                            f"in '{mode}' mode (expected {expected}) without motivation"
                        ),
                        index=view.index,
                        from_id=last_view.shot_id,
                        to_id=view.shot_id,
                        details={
                            "field": key,
                            "mode": mode,
                            "from_index": last_view.index,
                            "from_side": last_side,
                            "to_side": side,
                            "expected_side": expected,
                            "transition": view.transition or None,
                        },
                    )
                )
        last_side, last_view, bridged = side, view, False
    return findings


def _opposite(side: str) -> str:
    return _SIDE_RIGHT if side == _SIDE_LEFT else _SIDE_LEFT


# --------------------------------------------------------------------------- public API
def check_screen_direction(
    shots: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    beat_sheet: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
) -> ContinuityReport:
    """Check screen direction, facing, eyeline, and key-light continuity.

    `shots` is an ordered list of ShotContract mappings, or a mapping with a
    `shots` list (and optionally a nested `beat_sheet` / `beats`). `beat_sheet`
    may supply a BeatSheet mapping or beat list whose per-beat staging metadata
    is merged by `shot_id`. The input is never mutated.

    Raises :class:`ScreenDirectionError` for structurally unusable input.
    """
    views = _build_views(shots, beat_sheet)
    findings: list[ContinuityFinding] = []
    findings.extend(_check_axis(views))
    findings.extend(
        _check_lateral(
            views,
            check=_CHECK_FACING,
            keys=_FACING_KEYS,
            flip_code=CODE_FACING_FLIP,
            label="facing direction",
        )
    )
    findings.extend(_check_eyeline(views))
    findings.extend(
        _check_lateral(
            views,
            check=_CHECK_KEY_LIGHT,
            keys=_KEY_LIGHT_KEYS,
            flip_code=CODE_KEY_LIGHT_FLIP,
            label="key-light side",
        )
    )
    order = {_CHECK_AXIS: 0, _CHECK_FACING: 1, _CHECK_EYELINE: 2, _CHECK_KEY_LIGHT: 3}
    findings.sort(key=lambda f: (f.index, order[f.check], f.code))
    boundaries = max(len(views) - 1, 0)
    return ContinuityReport(
        passed=not any(f.severity == SEVERITY_ERROR for f in findings),
        findings=tuple(findings),
        shots_checked=len(views),
        boundaries_checked=boundaries,
    )
