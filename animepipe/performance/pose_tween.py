"""Deterministic eased 2D rig pose and transform keyframe interpolator.

Pure standard library, offline ($0) and deterministic. Given pose keyframes
(joint angles in degrees plus root translation and scale), the interpolator
produces in-between poses with a selectable easing curve, taking the shortest
angular arc (wrapping across -180..180 degrees) when requested.

Conventions:
- The curve stored on a keyframe governs the segment that STARTS at that
  keyframe (the outgoing segment).
- Angles are degrees. With shortest_angle=True, each joint angle travels the
  shortest arc and the result is normalized to [-180, 180). An exactly
  180-degree difference travels in the negative direction.
- A joint value is either a bare number (an angle in degrees) or a mapping of
  channel name -> number. Channels named "angle", "rotation", "rot", or ending
  in "_deg" are angular; every other channel (for example "x", "y", "scale")
  is interpolated linearly.
- "hold" keeps the start pose until the end keyframe is reached; "step" jumps
  to the end pose at the segment midpoint (t >= 0.5).
- Numeric outputs are rounded to 6 decimal places; -0.0 is normalized to 0.0.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any

__all__ = [
    "PoseTweenError",
    "TweenCurveKind",
    "TweenCurve",
    "PoseKeyframe",
    "evaluate_curve",
    "interpolate_pose",
    "sample_pose_track",
]

CURVE_KINDS: tuple[str, ...] = (
    "linear",
    "ease_in",
    "ease_out",
    "ease_in_out",
    "step",
    "hold",
    "power",
    "cubic_bezier",
)

DEFAULT_BEZIER: tuple[float, float, float, float] = (0.25, 0.1, 0.25, 1.0)
DEFAULT_POWER: float = 2.0

_ROUND = 6
_BEZIER_ITERATIONS = 60
_ANGULAR_NAMES = frozenset({"angle", "rotation", "rot"})
_JOINT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CURVE_KEYS = frozenset({"kind", "power", "bezier"})
_KEYFRAME_KEYS = frozenset(
    {"frame", "joints", "root_x", "root_y", "scale_x", "scale_y", "curve"}
)


class PoseTweenError(ValueError):
    """Raised when pose tweening input is malformed."""


class TweenCurveKind(str, Enum):
    """Supported easing curve kinds."""

    LINEAR = "linear"
    EASE_IN = "ease_in"
    EASE_OUT = "ease_out"
    EASE_IN_OUT = "ease_in_out"
    STEP = "step"
    HOLD = "hold"
    POWER = "power"
    CUBIC_BEZIER = "cubic_bezier"


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _check_number(value: object, name: str) -> float:
    if not _is_number(value):
        raise PoseTweenError(f"{name} must be a finite number, got {value!r}")
    if isinstance(value, int):
        return float(value)
    assert isinstance(value, float)
    return value


def _check_int(value: object, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise PoseTweenError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _check_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise PoseTweenError(f"{name} must be a boolean, got {value!r}")
    return value


def _round(value: float) -> float:
    rounded = round(float(value), _ROUND)
    return 0.0 if rounded == 0 else rounded


def _wrap_deg(value: float) -> float:
    return (value + 180.0) % 360.0 - 180.0


def _is_angular_channel(name: str) -> bool:
    return name in _ANGULAR_NAMES or name.endswith("_deg")


# --------------------------------------------------------------------------- #
# Curves
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TweenCurve:
    """A validated easing curve specification.

    kind is one of CURVE_KINDS (or a TweenCurveKind). power applies only to
    "power" (ease-in power, t ** power) and bezier only to "cubic_bezier"
    as (x1, y1, x2, y2) with x1 and x2 in [0, 1].
    """

    kind: str = "linear"
    power: float = DEFAULT_POWER
    bezier: tuple[float, float, float, float] = DEFAULT_BEZIER

    def __post_init__(self) -> None:
        kind: object = self.kind
        if isinstance(kind, TweenCurveKind):
            kind = kind.value
        if not isinstance(kind, str) or kind not in CURVE_KINDS:
            raise PoseTweenError(f"curve kind must be one of {list(CURVE_KINDS)}, got {kind!r}")
        object.__setattr__(self, "kind", kind)
        power = _check_number(self.power, "power")
        if power <= 0:
            raise PoseTweenError(f"power must be > 0, got {self.power!r}")
        object.__setattr__(self, "power", power)
        if isinstance(self.bezier, (str, bytes)) or not isinstance(self.bezier, Sequence):
            raise PoseTweenError("bezier must be a sequence of 4 finite numbers")
        if len(self.bezier) != 4:
            raise PoseTweenError("bezier must contain exactly 4 numbers (x1, y1, x2, y2)")
        pts = tuple(_check_number(v, f"bezier[{i}]") for i, v in enumerate(self.bezier))
        for idx in (0, 2):
            if not 0.0 <= pts[idx] <= 1.0:
                raise PoseTweenError(f"bezier x control points must be within [0, 1], got {pts}")
        object.__setattr__(self, "bezier", pts)

    @classmethod
    def from_value(cls, value: object) -> TweenCurve:
        """Coerce a TweenCurve, curve name string, TweenCurveKind, or mapping."""
        if isinstance(value, TweenCurve):
            return value
        if isinstance(value, (str, TweenCurveKind)):
            return cls(kind=value)
        if isinstance(value, Mapping):
            unknown = sorted(str(k) for k in value if k not in _CURVE_KEYS)
            if unknown:
                raise PoseTweenError(f"curve has unknown keys: {unknown}")
            if "kind" not in value:
                raise PoseTweenError("curve is missing required key 'kind'")
            kwargs: dict[str, Any] = {"kind": value["kind"]}
            if "power" in value:
                kwargs["power"] = value["power"]
            if "bezier" in value:
                bz = value["bezier"]
                kwargs["bezier"] = tuple(bz) if isinstance(bz, Sequence) else bz
            return cls(**kwargs)
        raise PoseTweenError(
            f"curve must be a TweenCurve, curve name, or mapping, got {type(value).__name__}"
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {"kind": self.kind, "power": self.power, "bezier": list(self.bezier)}


def _bezier_coord(u: float, p1: float, p2: float) -> float:
    omu = 1.0 - u
    return 3.0 * omu * omu * u * p1 + 3.0 * omu * u * u * p2 + u * u * u


def _cubic_bezier(t: float, pts: Sequence[float]) -> float:
    x1, y1, x2, y2 = pts
    lo, hi = 0.0, 1.0
    for _ in range(_BEZIER_ITERATIONS):
        mid = (lo + hi) / 2.0
        if _bezier_coord(mid, x1, x2) < t:
            lo = mid
        else:
            hi = mid
    return _bezier_coord((lo + hi) / 2.0, y1, y2)


def evaluate_curve(curve: object, t: float) -> float:
    """Evaluate an easing curve at progress t (clamped to [0, 1]).

    Returns eased progress. Endpoints map to 0.0 and 1.0 for every curve.
    """
    spec = TweenCurve.from_value(curve)
    x = _check_number(t, "t")
    x = min(1.0, max(0.0, x))
    kind = spec.kind
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if kind == "linear":
        return x
    if kind == "ease_in":
        return x * x
    if kind == "ease_out":
        return x * (2.0 - x)
    if kind == "ease_in_out":
        return x * x * (3.0 - 2.0 * x)
    if kind == "step":
        return 0.0 if x < 0.5 else 1.0
    if kind == "hold":
        return 0.0
    if kind == "power":
        return math.pow(x, spec.power)
    return _cubic_bezier(x, spec.bezier)


# --------------------------------------------------------------------------- #
# Keyframes
# --------------------------------------------------------------------------- #
def _freeze_joint_value(value: object, where: str) -> Any:
    if _is_number(value):
        assert isinstance(value, (int, float))
        return _round(float(value))
    if isinstance(value, Mapping):
        if not value:
            raise PoseTweenError(f"{where} mapping must not be empty")
        channels: dict[str, float] = {}
        for key in value:
            if not isinstance(key, str) or not _JOINT_RE.match(key):
                raise PoseTweenError(f"{where} has an invalid channel name {key!r}")
        for key in sorted(value):
            channel = value[key]
            if not _is_number(channel):
                raise PoseTweenError(f"{where}.{key} must be a finite number, got {channel!r}")
            channels[key] = _round(float(channel))
        return MappingProxyType(channels)
    raise PoseTweenError(
        f"{where} must be a finite number or a mapping of channels, got {value!r}"
    )


def _freeze_joints(joints: object, where: str) -> Mapping[str, Any]:
    if not isinstance(joints, Mapping):
        raise PoseTweenError(f"{where} must be a mapping of joint name -> value")
    for key in joints:
        if not isinstance(key, str) or not _JOINT_RE.match(key):
            raise PoseTweenError(
                f"{where} has an invalid joint name {key!r}; use letters, digits, '.', '_' or '-'"
            )
    frozen = {key: _freeze_joint_value(joints[key], f"{where}[{key!r}]") for key in sorted(joints)}
    return MappingProxyType(frozen)


def _joint_to_plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: value[key] for key in sorted(value)}
    return value


@dataclass(frozen=True)
class PoseKeyframe:
    """One keyed 2D rig pose at an integer frame (>= 0).

    joints maps joint names to an angle in degrees or to a mapping of channel
    values. curve is the outgoing easing curve for the segment starting here.
    """

    frame: int
    joints: Mapping[str, Any] = field(default_factory=dict)
    root_x: float = 0.0
    root_y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    curve: Any = "linear"

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame", _check_int(self.frame, "frame", 0))
        object.__setattr__(self, "joints", _freeze_joints(self.joints, "joints"))
        for name in ("root_x", "root_y", "scale_x", "scale_y"):
            object.__setattr__(self, name, _round(_check_number(getattr(self, name), name)))
        object.__setattr__(self, "curve", TweenCurve.from_value(self.curve))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PoseKeyframe:
        """Build a PoseKeyframe from a mapping; unknown keys are rejected."""
        if isinstance(data, PoseKeyframe):
            return data
        if not isinstance(data, Mapping):
            raise PoseTweenError(f"keyframe must be an object, got {type(data).__name__}")
        unknown = sorted(str(k) for k in data if k not in _KEYFRAME_KEYS)
        if unknown:
            raise PoseTweenError(f"keyframe has unknown keys: {unknown}")
        if "frame" not in data:
            raise PoseTweenError("keyframe is missing required key 'frame'")
        return cls(
            frame=data["frame"],
            joints=data.get("joints", {}),
            root_x=data.get("root_x", 0.0),
            root_y=data.get("root_y", 0.0),
            scale_x=data.get("scale_x", 1.0),
            scale_y=data.get("scale_y", 1.0),
            curve=data.get("curve", "linear"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        curve = self.curve
        assert isinstance(curve, TweenCurve)
        return {
            "frame": self.frame,
            "joints": {key: _joint_to_plain(self.joints[key]) for key in sorted(self.joints)},
            "root_x": self.root_x,
            "root_y": self.root_y,
            "scale_x": self.scale_x,
            "scale_y": self.scale_y,
            "curve": curve.to_dict(),
        }


def _coerce_keyframe(value: object, where: str) -> PoseKeyframe:
    if isinstance(value, PoseKeyframe):
        return value
    if isinstance(value, Mapping):
        try:
            return PoseKeyframe.from_dict(value)
        except PoseTweenError as exc:
            raise PoseTweenError(f"{where}: {exc}") from exc
    raise PoseTweenError(
        f"{where}: expected a PoseKeyframe or mapping, got {type(value).__name__}"
    )


# --------------------------------------------------------------------------- #
# Interpolation
# --------------------------------------------------------------------------- #
def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_angle(a: float, b: float, t: float, shortest: bool) -> float:
    if not shortest:
        return _lerp(a, b, t)
    delta = _wrap_deg(b - a)
    return _wrap_deg(_wrap_deg(a) + delta * t)


def _interp_joint(a: Any, b: Any, t: float, shortest: bool, where: str) -> Any:
    if isinstance(a, Mapping) != isinstance(b, Mapping):
        raise PoseTweenError(f"{where}: joint value kinds differ between keyframes")
    if not isinstance(a, Mapping):
        return _round(_lerp_angle(float(a), float(b), t, shortest))
    if set(a) != set(b):
        raise PoseTweenError(f"{where}: joint channels differ between keyframes")
    out: dict[str, float] = {}
    for key in sorted(a):
        if _is_angular_channel(key):
            out[key] = _round(_lerp_angle(a[key], b[key], t, shortest))
        else:
            out[key] = _round(_lerp(a[key], b[key], t))
    return out


def _pose_at(kf: PoseKeyframe, frame: int) -> PoseKeyframe:
    return PoseKeyframe(
        frame=frame,
        joints={key: _joint_to_plain(kf.joints[key]) for key in kf.joints},
        root_x=kf.root_x,
        root_y=kf.root_y,
        scale_x=kf.scale_x,
        scale_y=kf.scale_y,
        curve=kf.curve,
    )


def interpolate_pose(
    kf_a: PoseKeyframe | Mapping[str, Any],
    kf_b: PoseKeyframe | Mapping[str, Any],
    frame: int,
    *,
    shortest_angle: bool = True,
) -> PoseKeyframe:
    """Interpolate between kf_a and kf_b at frame.

    Requires kf_a.frame < kf_b.frame. Frames at or before kf_a return kf_a's
    pose and frames at or after kf_b return kf_b's pose (boundary clamping).
    The eased progress uses kf_a's outgoing curve. Both keyframes must share
    the same joint names and channel layouts. The returned keyframe is stamped
    with the requested frame and kf_a's curve.
    """
    a = _coerce_keyframe(kf_a, "kf_a")
    b = _coerce_keyframe(kf_b, "kf_b")
    at = _check_int(frame, "frame", 0)
    shortest = _check_bool(shortest_angle, "shortest_angle")
    if b.frame <= a.frame:
        raise PoseTweenError(
            f"kf_b.frame ({b.frame}) must be greater than kf_a.frame ({a.frame})"
        )
    if at <= a.frame:
        return _pose_at(a, at)
    if at >= b.frame:
        return _pose_at(b, at)
    if set(a.joints) != set(b.joints):
        raise PoseTweenError("kf_a and kf_b must have the same joint names")
    t = (at - a.frame) / (b.frame - a.frame)
    eased = evaluate_curve(a.curve, t)
    joints = {
        key: _interp_joint(a.joints[key], b.joints[key], eased, shortest, f"joint {key!r}")
        for key in sorted(a.joints)
    }
    return PoseKeyframe(
        frame=at,
        joints=joints,
        root_x=_round(_lerp(a.root_x, b.root_x, eased)),
        root_y=_round(_lerp(a.root_y, b.root_y, eased)),
        scale_x=_round(_lerp(a.scale_x, b.scale_x, eased)),
        scale_y=_round(_lerp(a.scale_y, b.scale_y, eased)),
        curve=a.curve,
    )


def sample_pose_track(
    keyframes: Iterable[PoseKeyframe | Mapping[str, Any]],
    start_frame: int,
    end_frame: int,
    *,
    step: int = 1,
    shortest_angle: bool = True,
) -> tuple[PoseKeyframe, ...]:
    """Sample a keyframe track across [start_frame, end_frame] every step frames.

    Keyframes must be a non-empty sequence (not a string/mapping) ordered by
    strictly increasing frame; duplicates and unsorted input are rejected.
    Samples before the first keyframe clamp to it and samples after the last
    keyframe clamp to it. end_frame is included only when it lands on the step
    grid.
    """
    start = _check_int(start_frame, "start_frame", 0)
    end = _check_int(end_frame, "end_frame", 0)
    stride = _check_int(step, "step", 1)
    shortest = _check_bool(shortest_angle, "shortest_angle")
    if end < start:
        raise PoseTweenError(f"end_frame ({end}) must be >= start_frame ({start})")
    if isinstance(keyframes, (str, bytes, Mapping)) or not isinstance(keyframes, Sequence):
        raise PoseTweenError("keyframes must be a sequence of keyframes")
    if not keyframes:
        raise PoseTweenError("keyframes must not be empty")
    track = [_coerce_keyframe(kf, f"keyframe {i}") for i, kf in enumerate(keyframes)]
    for i in range(1, len(track)):
        if track[i].frame == track[i - 1].frame:
            raise PoseTweenError(f"duplicate keyframe frame {track[i].frame}")
        if track[i].frame < track[i - 1].frame:
            raise PoseTweenError(
                f"keyframes must be sorted by increasing frame; keyframe {i} is out of order"
            )

    samples: list[PoseKeyframe] = []
    for at in range(start, end + 1, stride):
        if at <= track[0].frame:
            samples.append(_pose_at(track[0], at))
            continue
        if at >= track[-1].frame:
            samples.append(_pose_at(track[-1], at))
            continue
        idx = 0
        while track[idx + 1].frame < at:
            idx += 1
        if track[idx].frame == at:
            samples.append(_pose_at(track[idx], at))
        elif track[idx + 1].frame == at:
            samples.append(_pose_at(track[idx + 1], at))
        else:
            samples.append(
                interpolate_pose(track[idx], track[idx + 1], at, shortest_angle=shortest)
            )
    return tuple(samples)
