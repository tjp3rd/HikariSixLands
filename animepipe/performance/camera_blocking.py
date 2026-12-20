"""performance/camera_blocking: 180-degree line-of-action and shot/reverse-shot planner.

Pure standard library, offline ($0) and deterministic. Given the stage positions
of the actors in a dialogue scene, the planner draws the line of action between
the two primary speakers, keeps every camera on one chosen side of that line
(the 180-degree rule), and lays out master, over-the-shoulder and single setups
for shot/reverse-shot coverage with matching, opposed eyelines.

Stage coordinates are a top-down floor plan in arbitrary units (x to the right,
y upward). Each actor's screen_x runs from 0.0 (left frame edge) to 1.0 (right
frame edge).

Side convention: the line of action is directed from primary actor A to primary
actor B. Standing at A and looking toward B, "left" is the left-hand side of
that directed line. With A on stage left and B on stage right, cameras on the
"left" side put A on screen right, looking screen left toward B, and B on
screen left, looking screen right toward A; the "right" side mirrors this. The plan's
screen_direction names the on-screen direction from A to B ("L_to_R" or
"R_to_L"), matching the axis vocabulary of the screen-direction QA checker.

plan_dialogue_blocking never crosses the line. A deliberate crossing can be
described by hand-editing a setup to carry a "neutral" screen_direction, a
"whip_pan" or "camera_cross" transition, or axis_crossing_motivated=True;
validate_blocking_plan then accepts the crossing as bridged, exactly like the
existing axis rules.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "StageActor",
    "CameraSetup",
    "BlockingPlan",
    "plan_dialogue_blocking",
    "validate_blocking_plan",
]

PLAN_SCHEMA = "camera_blocking_plan"
PLAN_VERSION = "1.0"

AXIS_SIDES: tuple[str, ...] = ("left", "right")
COVERAGE_STYLES: tuple[str, ...] = ("over_the_shoulder", "single")
SHOT_TYPES: tuple[str, ...] = (
    "master",
    "over_the_shoulder",
    "single",
    "insert",
    "neutral",
)
SCREEN_DIRECTIONS: tuple[str, ...] = ("L_to_R", "R_to_L", "neutral")
SCREEN_SIDES: tuple[str, ...] = ("left", "center", "right")
EYELINES: tuple[str, ...] = ("left", "right", "camera", "away")
AXIS_BRIDGE_TRANSITIONS: frozenset[str] = frozenset({"whip_pan", "camera_cross"})

DEFAULT_LENS_FOV_DEG = 40.0
DEFAULT_MASTER_MARGIN = 1.25
MASTER_DISTANCE_FACTOR = 1.6
COVERAGE_BACK_FACTOR = 1.2
COVERAGE_SIDE_OFFSET_FACTOR = 0.5
SINGLE_DISTANCE_FACTOR = 1.2

_SIDE_EPS = 1e-9
_SCREEN_EPS = 1e-6
_ROUND = 6
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_ACTOR_KEYS = frozenset({"actor_id", "x", "y", "facing_deg"})
_SETUP_KEYS = frozenset({
    "setup_id", "shot_type", "subject_ids", "foreground_id", "x", "y", "look_at_x",
    "look_at_y", "axis_side", "side_offset", "screen_direction", "screen_positions",
    "eyelines", "lens_fov_deg", "transition", "axis_crossing_motivated",
})
_PLAN_KEYS = frozenset({
    "schema", "version", "scene_id", "actors", "primary_pair", "axis_side",
    "line_of_action", "screen_direction", "coverage_style", "setups", "shot_order",
    "allow_paid",
})


class CameraBlockingError(ValueError):
    """Raised when a blocking request or plan is structurally invalid."""


# --------------------------------------------------------------------------- #
# Small validators
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_number(value: object, name: str) -> float:
    if not _is_number(value):
        raise CameraBlockingError(f"{name} must be a finite number, got {value!r}")
    assert isinstance(value, (int, float))
    return float(value)


def _check_id(value: object, name: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise CameraBlockingError(
            f"{name} must be a non-empty id of letters, digits, '.', '_' or '-', got {value!r}"
        )
    return value


def _check_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise CameraBlockingError(f"{name} must be a boolean, got {value!r}")
    return value


def _check_choice(value: object, name: str, choices: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise CameraBlockingError(f"{name} must be one of {list(choices)}, got {value!r}")
    return value


def _round(value: float) -> float:
    rounded = round(float(value), _ROUND)
    return 0.0 if rounded == 0 else rounded


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class StageActor:
    """One actor standing on the stage floor plan."""

    actor_id: str
    x: float
    y: float
    facing_deg: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "actor_id", _check_id(self.actor_id, "actor_id"))
        object.__setattr__(self, "x", _round(_check_number(self.x, "x")))
        object.__setattr__(self, "y", _round(_check_number(self.y, "y")))
        if self.facing_deg is not None:
            facing = _check_number(self.facing_deg, "facing_deg") % 360.0
            object.__setattr__(self, "facing_deg", _round(facing))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StageActor:
        """Build a StageActor from a mapping; unknown keys are rejected."""
        if isinstance(data, StageActor):
            return data
        if not isinstance(data, Mapping):
            raise CameraBlockingError(f"actor must be an object, got {type(data).__name__}")
        unknown = sorted(set(data) - _ACTOR_KEYS)
        if unknown:
            raise CameraBlockingError(f"actor has unknown keys: {unknown}")
        for key in ("actor_id", "x", "y"):
            if key not in data:
                raise CameraBlockingError(f"actor is missing required key {key!r}")
        return cls(
            actor_id=data["actor_id"],
            x=data["x"],
            y=data["y"],
            facing_deg=data.get("facing_deg"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "actor_id": self.actor_id,
            "x": _round(self.x),
            "y": _round(self.y),
            "facing_deg": None if self.facing_deg is None else _round(self.facing_deg),
        }


@dataclass(frozen=True)
class CameraSetup:
    """One planned camera position and what it frames."""

    setup_id: str
    shot_type: str
    subject_ids: tuple[str, ...]
    x: float
    y: float
    look_at_x: float
    look_at_y: float
    axis_side: str
    side_offset: float
    screen_direction: str
    screen_positions: tuple[Mapping[str, Any], ...] = ()
    eyelines: tuple[Mapping[str, Any], ...] = ()
    foreground_id: str | None = None
    lens_fov_deg: float = DEFAULT_LENS_FOV_DEG
    transition: str | None = None
    axis_crossing_motivated: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "setup_id", _check_id(self.setup_id, "setup_id"))
        _check_choice(self.shot_type, "shot_type", SHOT_TYPES)
        if isinstance(self.subject_ids, str) or not isinstance(self.subject_ids, Sequence):
            raise CameraBlockingError("subject_ids must be a list of actor ids")
        subjects = tuple(_check_id(s, "subject_ids item") for s in self.subject_ids)
        if len(set(subjects)) != len(subjects):
            raise CameraBlockingError(f"subject_ids has duplicates: {list(subjects)}")
        object.__setattr__(self, "subject_ids", subjects)
        for name in ("x", "y", "look_at_x", "look_at_y", "side_offset"):
            object.__setattr__(self, name, _round(_check_number(getattr(self, name), name)))
        _check_choice(self.axis_side, "axis_side", (*AXIS_SIDES, "on_axis"))
        _check_choice(self.screen_direction, "screen_direction", SCREEN_DIRECTIONS)
        fov = _check_number(self.lens_fov_deg, "lens_fov_deg")
        if not 0.0 < fov < 180.0:
            raise CameraBlockingError(f"lens_fov_deg must be between 0 and 180, got {fov!r}")
        object.__setattr__(self, "lens_fov_deg", _round(fov))
        if self.foreground_id is not None:
            object.__setattr__(
                self, "foreground_id", _check_id(self.foreground_id, "foreground_id")
            )
        if self.transition is not None and (
            not isinstance(self.transition, str) or not self.transition.strip()
        ):
            raise CameraBlockingError(
                f"transition must be a non-empty string or None, got {self.transition!r}"
            )
        _check_bool(self.axis_crossing_motivated, "axis_crossing_motivated")
        object.__setattr__(
            self, "screen_positions", _mapping_tuple(self.screen_positions, "screen_positions")
        )
        object.__setattr__(self, "eyelines", _mapping_tuple(self.eyelines, "eyelines"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CameraSetup:
        """Build a CameraSetup from a mapping; unknown keys are rejected."""
        if isinstance(data, CameraSetup):
            return data
        if not isinstance(data, Mapping):
            raise CameraBlockingError(f"setup must be an object, got {type(data).__name__}")
        unknown = sorted(set(data) - _SETUP_KEYS)
        if unknown:
            raise CameraBlockingError(f"setup has unknown keys: {unknown}")
        required = (
            "setup_id", "shot_type", "x", "y", "look_at_x", "look_at_y", "axis_side",
            "side_offset", "screen_direction",
        )
        for key in required:
            if key not in data:
                raise CameraBlockingError(f"setup is missing required key {key!r}")
        return cls(
            setup_id=data["setup_id"],
            shot_type=data["shot_type"],
            subject_ids=tuple(data.get("subject_ids", ())),
            x=data["x"],
            y=data["y"],
            look_at_x=data["look_at_x"],
            look_at_y=data["look_at_y"],
            axis_side=data["axis_side"],
            side_offset=data["side_offset"],
            screen_direction=data["screen_direction"],
            screen_positions=tuple(data.get("screen_positions", ())),
            eyelines=tuple(data.get("eyelines", ())),
            foreground_id=data.get("foreground_id"),
            lens_fov_deg=data.get("lens_fov_deg", DEFAULT_LENS_FOV_DEG),
            transition=data.get("transition"),
            axis_crossing_motivated=data.get("axis_crossing_motivated", False),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "setup_id": self.setup_id,
            "shot_type": self.shot_type,
            "subject_ids": list(self.subject_ids),
            "foreground_id": self.foreground_id,
            "x": _round(self.x),
            "y": _round(self.y),
            "look_at_x": _round(self.look_at_x),
            "look_at_y": _round(self.look_at_y),
            "axis_side": self.axis_side,
            "side_offset": _round(self.side_offset),
            "screen_direction": self.screen_direction,
            "screen_positions": [
                {k: p[k] for k in sorted(p)} for p in self.screen_positions
            ],
            "eyelines": [{k: e[k] for k in sorted(e)} for e in self.eyelines],
            "lens_fov_deg": _round(self.lens_fov_deg),
            "transition": self.transition,
            "axis_crossing_motivated": self.axis_crossing_motivated,
        }


def _mapping_tuple(value: object, name: str) -> tuple[Mapping[str, Any], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise CameraBlockingError(f"{name} must be a list of objects")
    out: list[Mapping[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise CameraBlockingError(f"{name} items must be objects, got {item!r}")
        out.append(dict(item))
    return tuple(out)


@dataclass(frozen=True)
class BlockingPlan:
    """A complete dialogue blocking plan for one scene."""

    scene_id: str
    actors: tuple[StageActor, ...]
    primary_pair: tuple[str, str]
    axis_side: str
    line_of_action: Mapping[str, Any]
    screen_direction: str
    coverage_style: str
    setups: tuple[CameraSetup, ...]
    shot_order: tuple[str, ...]
    allow_paid: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "schema": PLAN_SCHEMA,
            "version": PLAN_VERSION,
            "scene_id": self.scene_id,
            "actors": [a.to_dict() for a in self.actors],
            "primary_pair": list(self.primary_pair),
            "axis_side": self.axis_side,
            "line_of_action": {k: self.line_of_action[k] for k in sorted(self.line_of_action)},
            "screen_direction": self.screen_direction,
            "coverage_style": self.coverage_style,
            "setups": [s.to_dict() for s in self.setups],
            "shot_order": list(self.shot_order),
            "allow_paid": self.allow_paid,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BlockingPlan:
        """Build a BlockingPlan from a mapping produced by to_dict."""
        if isinstance(data, BlockingPlan):
            return data
        if not isinstance(data, Mapping):
            raise CameraBlockingError(f"plan must be an object, got {type(data).__name__}")
        unknown = sorted(set(data) - _PLAN_KEYS)
        if unknown:
            raise CameraBlockingError(f"plan has unknown keys: {unknown}")
        for key in ("scene_id", "actors", "primary_pair", "axis_side", "setups"):
            if key not in data:
                raise CameraBlockingError(f"plan is missing required key {key!r}")
        if not isinstance(data["actors"], Sequence) or isinstance(data["actors"], str):
            raise CameraBlockingError("plan actors must be a list")
        if not isinstance(data["setups"], Sequence) or isinstance(data["setups"], str):
            raise CameraBlockingError("plan setups must be a list")
        pair = data["primary_pair"]
        if isinstance(pair, str) or not isinstance(pair, Sequence) or len(pair) != 2:
            raise CameraBlockingError("plan primary_pair must be a list of two actor ids")
        line = data.get("line_of_action", {})
        if not isinstance(line, Mapping):
            raise CameraBlockingError("plan line_of_action must be an object")
        return cls(
            scene_id=data["scene_id"],
            actors=tuple(StageActor.from_dict(a) for a in data["actors"]),
            primary_pair=(pair[0], pair[1]),
            axis_side=data["axis_side"],
            line_of_action=dict(line),
            screen_direction=data.get("screen_direction", "neutral"),
            coverage_style=data.get("coverage_style", COVERAGE_STYLES[0]),
            setups=tuple(CameraSetup.from_dict(s) for s in data["setups"]),
            shot_order=tuple(data.get("shot_order", ())),
            allow_paid=data.get("allow_paid", False),
        )


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def _side_offset(a: StageActor, b: StageActor, px: float, py: float) -> float:
    """Signed perpendicular offset of a point from directed line A->B (>0 = left)."""
    dx, dy = b.x - a.x, b.y - a.y
    length = math.hypot(dx, dy)
    return (dx * (py - a.y) - dy * (px - a.x)) / length


def _side_of(offset: float, scale: float) -> str:
    if abs(offset) <= _SIDE_EPS * max(scale, 1.0):
        return "on_axis"
    return "left" if offset > 0 else "right"


def _view(
    cx: float, cy: float, tx: float, ty: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return (forward, right) unit vectors for a camera at C looking at T."""
    fx, fy = tx - cx, ty - cy
    norm = math.hypot(fx, fy)
    if norm <= 0.0:
        raise CameraBlockingError("camera position and look-at point must differ")
    fx, fy = fx / norm, fy / norm
    return (fx, fy), (fy, -fx)


def _lateral(
    cx: float,
    cy: float,
    right: tuple[float, float],
    forward: tuple[float, float],
    px: float,
    py: float,
) -> tuple[float, float]:
    vx, vy = px - cx, py - cy
    depth = vx * forward[0] + vy * forward[1]
    lat = vx * right[0] + vy * right[1]
    return lat, depth


def _frame(
    cx: float,
    cy: float,
    tx: float,
    ty: float,
    actors: Sequence[StageActor],
    fov_deg: float,
) -> tuple[list[dict[str, Any]], dict[str, tuple[float, float]]]:
    forward, right = _view(cx, cy, tx, ty)
    half_tan = math.tan(math.radians(fov_deg) / 2.0)
    positions: list[dict[str, Any]] = []
    raw: dict[str, tuple[float, float]] = {}
    for actor in actors:
        lat, depth = _lateral(cx, cy, right, forward, actor.x, actor.y)
        raw[actor.actor_id] = (lat, depth)
        if depth > _SIDE_EPS:
            ndc = lat / (depth * half_tan)
            screen_x = 0.5 + 0.5 * ndc
            in_frame = abs(ndc) <= 1.0 + _SCREEN_EPS
        else:
            screen_x = None
            in_frame = False
        if screen_x is None:
            side = "behind_camera"
        elif abs(screen_x - 0.5) <= 0.02:
            side = "center"
        else:
            side = "left" if screen_x < 0.5 else "right"
        positions.append({
            "actor_id": actor.actor_id,
            "screen_x": None if screen_x is None else _round(screen_x),
            "screen_side": side,
            "depth": _round(depth),
            "in_frame": in_frame,
        })
    return positions, raw


def _eyeline_for(
    actor: StageActor,
    target: tuple[float, float],
    cx: float,
    cy: float,
    right: tuple[float, float],
    forward: tuple[float, float],
) -> str:
    if actor.facing_deg is None:
        gx, gy = target[0] - actor.x, target[1] - actor.y
    else:
        rad = math.radians(actor.facing_deg)
        gx, gy = math.cos(rad), math.sin(rad)
    norm = math.hypot(gx, gy)
    if norm <= _SIDE_EPS:
        return "camera"
    gx, gy = gx / norm, gy / norm
    lat = gx * right[0] + gy * right[1]
    depth = gx * forward[0] + gy * forward[1]
    if abs(lat) <= 0.05:
        return "camera" if depth < 0 else "away"
    return "right" if lat > 0 else "left"


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #
def _coerce_actors(actors: Sequence[StageActor | Mapping[str, Any]]) -> tuple[StageActor, ...]:
    if isinstance(actors, (str, bytes)) or not isinstance(actors, Sequence):
        raise CameraBlockingError("actors must be a list of StageActor or actor objects")
    out = tuple(StageActor.from_dict(a) if isinstance(a, Mapping) else a for a in actors)
    for actor in out:
        if not isinstance(actor, StageActor):
            raise CameraBlockingError(f"actor must be a StageActor or object, got {actor!r}")
    if len(out) < 2:
        raise CameraBlockingError("dialogue blocking needs at least two actors")
    ids = [a.actor_id for a in out]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise CameraBlockingError(f"duplicate actor ids: {dupes}")
    return out


def plan_dialogue_blocking(
    actors: Sequence[StageActor | Mapping[str, Any]],
    *,
    scene_id: str = "scene",
    primary_pair: Sequence[str] | None = None,
    axis_side: str = "left",
    coverage_style: str = "over_the_shoulder",
    lens_fov_deg: float = DEFAULT_LENS_FOV_DEG,
    master_margin: float = DEFAULT_MASTER_MARGIN,
    allow_paid: bool = False,
) -> BlockingPlan:
    """Plan master and shot/reverse-shot coverage that stays on one side of the line.

    actors: StageActor objects or dicts (actor_id, x, y, optional facing_deg).
    primary_pair: the two speakers whose eye-line is the line of action; defaults
    to the first two actors in input order.
    axis_side: "left" or "right" of the directed line from the first to the second
    primary actor; every planned camera is placed on this side.
    coverage_style: "over_the_shoulder" (default) or "single".
    allow_paid: must stay False; this planner is local and never calls a service.
    """
    if _check_bool(allow_paid, "allow_paid"):
        raise CameraBlockingError("allow_paid must be False: camera blocking is local and $0")
    scene = _check_id(scene_id, "scene_id")
    side = _check_choice(axis_side, "axis_side", AXIS_SIDES)
    style = _check_choice(coverage_style, "coverage_style", COVERAGE_STYLES)
    fov = _check_number(lens_fov_deg, "lens_fov_deg")
    if not 0.0 < fov < 180.0:
        raise CameraBlockingError(f"lens_fov_deg must be between 0 and 180, got {fov!r}")
    margin = _check_number(master_margin, "master_margin")
    if margin < 1.0:
        raise CameraBlockingError(f"master_margin must be >= 1.0, got {margin!r}")

    cast = _coerce_actors(actors)
    by_id = {a.actor_id: a for a in cast}
    if primary_pair is None:
        pair = (cast[0].actor_id, cast[1].actor_id)
    else:
        if (
            isinstance(primary_pair, str)
            or not isinstance(primary_pair, Sequence)
            or len(primary_pair) != 2
        ):
            raise CameraBlockingError("primary_pair must be a list of two actor ids")
        pair = (_check_id(primary_pair[0], "primary_pair"), _check_id(primary_pair[1], "primary_pair"))
    if pair[0] == pair[1]:
        raise CameraBlockingError("primary_pair must name two different actors")
    for pid in pair:
        if pid not in by_id:
            raise CameraBlockingError(f"primary_pair names unknown actor {pid!r}")
    a, b = by_id[pair[0]], by_id[pair[1]]
    dx, dy = b.x - a.x, b.y - a.y
    span = math.hypot(dx, dy)
    if span <= _SIDE_EPS:
        raise CameraBlockingError(
            f"primary actors {pair[0]!r} and {pair[1]!r} share a position; no line of action"
        )
    ux, uy = dx / span, dy / span
    nx, ny = -uy, ux  # left normal of A->B
    sign = 1.0 if side == "left" else -1.0
    sx, sy = sign * nx, sign * ny
    mx, my = (a.x + b.x) / 2.0, (a.y + b.y) / 2.0

    half_tan = math.tan(math.radians(fov) / 2.0)
    # Master distance: far enough that every actor fits across the frame width.
    _, master_right = _view(mx + sx, my + sy, mx, my)
    spread = 0.0
    for actor in cast:
        lat = (actor.x - mx) * master_right[0] + (actor.y - my) * master_right[1]
        toward = -((actor.x - mx) * sx + (actor.y - my) * sy)  # depth relative to midpoint plane
        spread = max(spread, abs(lat) * margin - toward * half_tan)
    master_dist = max(spread / half_tan, MASTER_DISTANCE_FACTOR * span)

    setups: list[CameraSetup] = []

    def build(
        setup_id: str,
        shot_type: str,
        subjects: tuple[str, ...],
        cx: float,
        cy: float,
        tx: float,
        ty: float,
        foreground: str | None,
    ) -> CameraSetup:
        positions, _ = _frame(cx, cy, tx, ty, cast, fov)
        forward, right = _view(cx, cy, tx, ty)
        eyelines: list[dict[str, Any]] = []
        for pid, other in ((pair[0], b), (pair[1], a)):
            actor = by_id[pid]
            eyelines.append({
                "actor_id": pid,
                "eyeline": _eyeline_for(actor, (other.x, other.y), cx, cy, right, forward),
            })
        offset = _side_offset(a, b, cx, cy)
        cam_side = _side_of(offset, span)
        lat_a, _ = _lateral(cx, cy, right, forward, a.x, a.y)
        lat_b, _ = _lateral(cx, cy, right, forward, b.x, b.y)
        if abs(lat_b - lat_a) <= _SCREEN_EPS * span:
            direction = "neutral"
        else:
            direction = "L_to_R" if lat_b > lat_a else "R_to_L"
        return CameraSetup(
            setup_id=setup_id,
            shot_type=shot_type,
            subject_ids=subjects,
            x=cx,
            y=cy,
            look_at_x=tx,
            look_at_y=ty,
            axis_side=cam_side,
            side_offset=offset,
            screen_direction=direction,
            screen_positions=tuple(positions),
            eyelines=tuple(eyelines),
            foreground_id=foreground,
            lens_fov_deg=fov,
        )

    all_ids = tuple(x.actor_id for x in cast)
    setups.append(build(
        "master", "master", all_ids,
        mx + sx * master_dist, my + sy * master_dist, mx, my, None,
    ))

    back = COVERAGE_BACK_FACTOR * span
    lateral = COVERAGE_SIDE_OFFSET_FACTOR * span
    for subject, partner, label in ((a, b, "a"), (b, a, "b")):
        if style == "over_the_shoulder":
            # Behind the partner, looking past the partner's shoulder at the subject.
            ox = 1.0 if partner is b else -1.0
            cx = partner.x + ox * ux * back + sx * lateral
            cy = partner.y + ox * uy * back + sy * lateral
            setups.append(build(
                f"ots_{label}_{subject.actor_id}", "over_the_shoulder", (subject.actor_id,),
                cx, cy, subject.x, subject.y, partner.actor_id,
            ))
        else:
            dist = SINGLE_DISTANCE_FACTOR * span
            setups.append(build(
                f"single_{label}_{subject.actor_id}", "single", (subject.actor_id,),
                subject.x + sx * dist, subject.y + sy * dist, subject.x, subject.y, None,
            ))

    master_dir = setups[0].screen_direction
    line = {
        "from_actor": pair[0],
        "to_actor": pair[1],
        "start_x": _round(a.x),
        "start_y": _round(a.y),
        "end_x": _round(b.x),
        "end_y": _round(b.y),
        "length": _round(span),
        "angle_deg": _round(math.degrees(math.atan2(dy, dx)) % 360.0),
    }
    return BlockingPlan(
        scene_id=scene,
        actors=cast,
        primary_pair=pair,
        axis_side=side,
        line_of_action=line,
        screen_direction=master_dir,
        coverage_style=style,
        setups=tuple(setups),
        shot_order=tuple(s.setup_id for s in setups),
        allow_paid=False,
    )


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def _finding(code: str, severity: str, message: str, setup_id: str | None = None) -> dict[str, Any]:
    return {"code": code, "severity": severity, "setup_id": setup_id, "message": message}


def validate_blocking_plan(plan: BlockingPlan | Mapping[str, Any]) -> dict[str, Any]:
    """Check a blocking plan against the 180-degree rule and reverse-shot eyelines.

    Returns a deterministic report dict: passed (False only on errors), errors,
    warnings, findings, setups_checked. Raises CameraBlockingError only when the
    plan cannot be read at all.
    """
    parsed = BlockingPlan.from_dict(plan)
    findings: list[dict[str, Any]] = []
    def err(code: str, msg: str, sid: str | None = None) -> None:
        findings.append(_finding(code, "error", msg, sid))

    def warn(code: str, msg: str, sid: str | None = None) -> None:
        findings.append(_finding(code, "warning", msg, sid))

    if parsed.allow_paid is not False:
        err("paid_not_allowed", "allow_paid must be False for local camera blocking")
    if parsed.axis_side not in AXIS_SIDES:
        err("invalid_axis_side", f"axis_side must be left or right, got {parsed.axis_side!r}")

    ids = [x.actor_id for x in parsed.actors]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        err("duplicate_actor", f"duplicate actor id {dup!r}")
    by_id = {x.actor_id: x for x in parsed.actors}
    pair = parsed.primary_pair
    geometry_ok = True
    if pair[0] == pair[1] or pair[0] not in by_id or pair[1] not in by_id:
        err("invalid_primary_pair", f"primary_pair {list(pair)} must name two known actors")
        geometry_ok = False
    if geometry_ok:
        a, b = by_id[pair[0]], by_id[pair[1]]
        span = math.hypot(b.x - a.x, b.y - a.y)
        if span <= _SIDE_EPS:
            err("coincident_primary_pair", "primary actors share a position; no line of action")
            geometry_ok = False

    setup_ids = [s.setup_id for s in parsed.setups]
    for dup in sorted({i for i in setup_ids if setup_ids.count(i) > 1}):
        err("duplicate_setup", f"duplicate setup id {dup!r}")
    if not parsed.setups:
        err("no_setups", "plan has no camera setups")
    for sid in parsed.shot_order:
        if sid not in setup_ids:
            err("unknown_shot_order", f"shot_order names unknown setup {sid!r}")

    if geometry_ok:
        _check_setups(parsed, a, b, span, by_id, err, warn)

    errors = [f["message"] for f in findings if f["severity"] == "error"]
    warnings = [f["message"] for f in findings if f["severity"] == "warning"]
    return {
        "passed": not errors,
        "errors": errors,
        "warnings": warnings,
        "findings": findings,
        "setups_checked": len(parsed.setups),
    }


def _check_setups(parsed, a, b, span, by_id, err, warn) -> None:
    order = list(parsed.shot_order)
    by_setup = {s.setup_id: s for s in parsed.setups}
    complete = (
        len(order) == len(parsed.setups)
        and len(set(order)) == len(order)
        and set(order) == {s.setup_id for s in parsed.setups}
    )
    if complete:
        ordered = [by_setup[s] for s in order]
    else:
        ordered = list(parsed.setups)

    previous: CameraSetup | None = None
    previous_side: str | None = None
    bridged_since = False
    coverage: dict[str, CameraSetup] = {}
    master: CameraSetup | None = None

    for setup in ordered:
        for sid in setup.subject_ids:
            if sid not in by_id:
                err("unknown_actor", f"setup {setup.setup_id!r} names unknown subject {sid!r}",
                    setup.setup_id)
        if setup.foreground_id is not None and setup.foreground_id not in by_id:
            err("unknown_actor",
                f"setup {setup.setup_id!r} names unknown foreground {setup.foreground_id!r}",
                setup.setup_id)
        offset = _side_offset(a, b, setup.x, setup.y)
        side = _side_of(offset, span)
        if side != setup.axis_side:
            warn("stale_axis_side",
                 f"setup {setup.setup_id!r} records axis_side {setup.axis_side!r} but geometry "
                 f"puts it on {side!r}", setup.setup_id)
        if math.hypot(setup.look_at_x - setup.x, setup.look_at_y - setup.y) <= _SIDE_EPS:
            err("degenerate_camera", f"setup {setup.setup_id!r} looks at its own position",
                setup.setup_id)
            continue

        is_neutral = setup.screen_direction == "neutral" or setup.shot_type == "neutral"
        if side == "on_axis":
            if not is_neutral:
                warn("camera_on_axis",
                     f"setup {setup.setup_id!r} sits on the line of action", setup.setup_id)
            bridged_since = True
        elif previous_side in AXIS_SIDES and side != previous_side:
            bridge = None
            if bridged_since or is_neutral or (
                previous is not None and previous.screen_direction == "neutral"
            ):
                bridge = "neutral"
            elif setup.transition in AXIS_BRIDGE_TRANSITIONS:
                bridge = setup.transition
            elif setup.axis_crossing_motivated:
                bridge = "motivated"
            if bridge is None:
                err("axis_180_crossing",
                    f"setup {setup.setup_id!r} crosses the 180-degree line of action from "
                    f"{previous_side!r} to {side!r} without a neutral bridge, whip_pan/"
                    "camera_cross transition, or axis_crossing_motivated",
                    setup.setup_id)
            bridged_since = False
        else:
            bridged_since = False
        if side in AXIS_SIDES and side != parsed.axis_side and previous_side is None:
            warn("off_declared_side",
                 f"setup {setup.setup_id!r} is on {side!r}, not the declared axis_side "
                 f"{parsed.axis_side!r}", setup.setup_id)

        if side in AXIS_SIDES:
            if not is_neutral:
                forward, right = _view(setup.x, setup.y, setup.look_at_x, setup.look_at_y)
                lat_a, _ = _lateral(setup.x, setup.y, right, forward, a.x, a.y)
                lat_b, _ = _lateral(setup.x, setup.y, right, forward, b.x, b.y)
                if abs(lat_b - lat_a) > _SCREEN_EPS * span:
                    geo = "L_to_R" if lat_b > lat_a else "R_to_L"
                    if setup.screen_direction != geo:
                        warn("stale_screen_direction",
                             f"setup {setup.setup_id!r} records screen_direction "
                             f"{setup.screen_direction!r} but geometry gives {geo!r}",
                             setup.setup_id)
            previous_side = side
        previous = setup

        if setup.shot_type == "master" and master is None:
            master = setup
        if setup.shot_type in COVERAGE_STYLES and len(setup.subject_ids) == 1:
            coverage.setdefault(setup.subject_ids[0], setup)

    _check_reverse(parsed, coverage, master, a, b, err)


def _eyeline_of(setup: CameraSetup, actor_id: str) -> str | None:
    for item in setup.eyelines:
        if item.get("actor_id") == actor_id:
            value = item.get("eyeline")
            return value if isinstance(value, str) else None
    return None


def _screen_side_of(setup: CameraSetup, actor_id: str) -> str | None:
    for item in setup.screen_positions:
        if item.get("actor_id") == actor_id:
            value = item.get("screen_side")
            return value if isinstance(value, str) else None
    return None


def _check_reverse(parsed, coverage, master, a, b, err) -> None:
    pair = parsed.primary_pair
    sa, sb = coverage.get(pair[0]), coverage.get(pair[1])
    if sa is None or sb is None:
        return
    ea, eb = _eyeline_of(sa, pair[0]), _eyeline_of(sb, pair[1])
    if ea in ("left", "right") and eb in ("left", "right") and ea == eb:
        err("eyeline_not_opposite",
            f"reverse-shot eyelines match ({ea!r}); {pair[0]!r} and {pair[1]!r} must look "
            "toward opposite screen sides", sa.setup_id)
    if master is not None:
        for subject, partner, setup, eye in ((pair[0], pair[1], sa, ea), (pair[1], pair[0], sb, eb)):
            p_side = _screen_side_of(master, partner)
            s_side = _screen_side_of(master, subject)
            if p_side in ("left", "right") and s_side in ("left", "right") and p_side != s_side:
                if eye in ("left", "right") and eye != p_side:
                    err("eyeline_geography_mismatch",
                        f"{subject!r} looks {eye!r} in {setup.setup_id!r} but {partner!r} is "
                        f"screen {p_side} of {subject!r} in master {master.setup_id!r}",
                        setup.setup_id)

