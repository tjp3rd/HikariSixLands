"""Deterministic dramatic camera blocking compiler for PuppetRoute.

Compiles dialogue, tension, and reveal blocking presets into tracks that are
compatible with the ``camera_curves`` module: every track carries a
``camera_curve`` block built from the existing ``CameraCurve`` fields
(``mode``, ``easing``, ``zoom``, ``pan_x``, ``pan_y``), and every per-frame
sample carries the crop box produced by ``CameraCurve.crop_box``.

Extra dramatic channels that ``camera_curves`` does not model are carried as
separate per-frame channels so the crop track stays compatible:

* ``roll_deg`` - Dutch-angle ramp (roll about the optical axis, degrees).
* ``focus`` - rack-focus cue (``focus_from``, ``focus_to``, eased ``progress``).

The 180-degree line-of-action guard mirrors the axis rule used by the
validation gate and sequence continuity QA: ``screen_direction``
(``L_to_R`` / ``R_to_L`` / ``neutral``) may only flip after a ``neutral``
bridge or through a ``whip_pan`` / ``camera_cross`` transition.

Guarantees: deterministic pure arithmetic, no I/O, no network, no randomness.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from animepipe.puppet_2d.camera_curves import CAMERA_EASINGS, CAMERA_MODES, CameraCurve, ease_progress

__all__ = [
    "AXIS_BRIDGE_TRANSITIONS",
    "DRAMATIC_PRESETS",
    "FOCUS_PLANES",
    "SCREEN_DIRECTIONS",
    "DramaticCameraError",
    "DramaticCameraPreset",
    "DramaticCameraTrack",
    "LineOfActionViolation",
    "RackFocusCue",
    "check_line_of_action",
    "compile_dramatic_camera",
    "compile_dramatic_sequence",
    "get_preset",
]


class DramaticCameraError(ValueError):
    """Raised when a dramatic camera request is invalid."""


class LineOfActionViolation(DramaticCameraError):
    """Raised when a shot crosses the 180-degree line of action without a bridge."""


SCREEN_DIRECTIONS: tuple[str, ...] = ("L_to_R", "R_to_L", "neutral")
FOCUS_PLANES: tuple[str, ...] = ("foreground", "subject", "background")
AXIS_BRIDGE_TRANSITIONS: tuple[str, ...] = ("whip_pan", "camera_cross")

_MAX_DUTCH_DEG = 15.0


# --------------------------------------------------------------------------- validation
def _as_int(name: str, value: Any, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise DramaticCameraError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum or (maximum is not None and ivalue > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise DramaticCameraError(f"{name} must be {bound}, got {ivalue}")
    return ivalue


def _as_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise DramaticCameraError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise DramaticCameraError(f"{name} must be finite, got {value!r}")
    return fvalue


def _as_choice(name: str, value: Any, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise DramaticCameraError(f"unsupported {name} {value!r}; expected one of {list(choices)}")
    return value


def _round(value: float, digits: int = 6) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0.0 else rounded


# --------------------------------------------------------------------------- presets
@dataclass(frozen=True)
class DramaticCameraPreset:
    """Default blocking parameters for one dramatic beat type."""

    name: str
    mode: str
    easing: str
    zoom: float
    dutch_start_deg: float = 0.0
    dutch_end_deg: float = 0.0
    dutch_easing: str = "ease_in_out"
    rack_focus: bool = False
    focus_from: str = "foreground"
    focus_to: str = "background"
    rack_start: float = 0.4
    rack_end: float = 0.6
    rack_easing: str = "ease_in_out"

    def __post_init__(self) -> None:
        CameraCurve(mode=self.mode, easing=self.easing, zoom=self.zoom)
        _as_choice("dutch_easing", self.dutch_easing, CAMERA_EASINGS)
        _as_choice("rack_easing", self.rack_easing, CAMERA_EASINGS)
        for label, angle in (
            ("dutch_start_deg", self.dutch_start_deg),
            ("dutch_end_deg", self.dutch_end_deg),
        ):
            if abs(_as_float(label, angle)) > _MAX_DUTCH_DEG:
                raise DramaticCameraError(f"{label} must be within +/-{_MAX_DUTCH_DEG} degrees")
        _as_choice("focus_from", self.focus_from, FOCUS_PLANES)
        _as_choice("focus_to", self.focus_to, FOCUS_PLANES)
        start = _as_float("rack_start", self.rack_start)
        end = _as_float("rack_end", self.rack_end)
        if not 0.0 <= start < end <= 1.0:
            raise DramaticCameraError("rack focus window must satisfy 0 <= rack_start < rack_end <= 1")
        if self.rack_focus and self.focus_from == self.focus_to:
            raise DramaticCameraError("rack focus requires focus_from != focus_to")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "camera_curve": {
                "mode": self.mode,
                "easing": self.easing,
                "zoom": self.zoom,
                "pan_x": 0.0,
                "pan_y": 0.0,
            },
            "dutch_angle": {
                "start_deg": self.dutch_start_deg,
                "end_deg": self.dutch_end_deg,
                "easing": self.dutch_easing,
            },
            "rack_focus": {
                "enabled": self.rack_focus,
                "focus_from": self.focus_from,
                "focus_to": self.focus_to,
                "start": self.rack_start,
                "end": self.rack_end,
                "easing": self.rack_easing,
            },
        }


# Preset intent:
# * dialogue - ultra-slow push-in, level horizon, no focus change.
# * tension  - slow push-in with a Dutch-angle ramp that builds unease.
# * reveal   - slow push-in with a rack-focus cue from foreground to background.
DRAMATIC_PRESETS: dict[str, DramaticCameraPreset] = {
    "dialogue": DramaticCameraPreset(name="dialogue", mode="slow_push", easing="ease_in_out", zoom=1.04),
    "tension": DramaticCameraPreset(
        name="tension",
        mode="slow_push",
        easing="ease_in_out",
        zoom=1.08,
        dutch_start_deg=0.0,
        dutch_end_deg=6.0,
    ),
    "reveal": DramaticCameraPreset(
        name="reveal",
        mode="slow_push",
        easing="ease_in_out",
        zoom=1.10,
        rack_focus=True,
        focus_from="foreground",
        focus_to="background",
        rack_start=0.35,
        rack_end=0.65,
    ),
}


def get_preset(name: str) -> DramaticCameraPreset:
    """Return the named dramatic preset."""
    _as_choice("preset", name, tuple(DRAMATIC_PRESETS))
    return DRAMATIC_PRESETS[name]


@dataclass(frozen=True)
class RackFocusCue:
    """A rack-focus cue in frame indices; progress is 0 before start and 1 from end on."""

    focus_from: str
    focus_to: str
    start_frame: int
    end_frame: int
    easing: str = "ease_in_out"

    def to_dict(self) -> dict[str, Any]:
        return {
            "focus_from": self.focus_from,
            "focus_to": self.focus_to,
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "easing": self.easing,
        }

    def progress_at(self, frame_idx: int) -> float:
        if frame_idx <= self.start_frame:
            return 0.0
        if frame_idx >= self.end_frame:
            return 1.0
        span = self.end_frame - self.start_frame
        return ease_progress((frame_idx - self.start_frame) / span, self.easing)


# --------------------------------------------------------------------------- line of action
def _side(direction: str) -> str:
    if direction == "L_to_R":
        return "left"
    if direction == "R_to_L":
        return "right"
    return "neutral"


def check_line_of_action(
    screen_direction: str,
    previous_screen_direction: str | None = None,
    transition: str | None = None,
    *,
    bridged: bool = False,
) -> dict[str, Any]:
    """Validate one shot against the 180-degree line of action.

    Returns a JSON-safe report. Raises LineOfActionViolation when the shot
    flips side from the previous non-neutral side without a neutral bridge
    (bridged=True) or a whip_pan / camera_cross transition.
    """
    current = _as_choice("screen_direction", screen_direction, SCREEN_DIRECTIONS)
    previous: str | None = None
    if previous_screen_direction is not None:
        previous = _as_choice(
            "previous_screen_direction", previous_screen_direction, SCREEN_DIRECTIONS
        )
    if transition is not None and not isinstance(transition, str):
        raise DramaticCameraError(f"transition must be a string or None, got {transition!r}")
    if not isinstance(bridged, bool):
        raise DramaticCameraError(f"bridged must be a boolean, got {bridged!r}")
    cur_side = _side(current)
    prev_side = _side(previous) if previous is not None else None
    bridge: str | None = None
    crossed = False
    if prev_side in ("left", "right") and cur_side in ("left", "right") and cur_side != prev_side:
        crossed = True
        if bridged:
            bridge = "neutral"
        elif transition in AXIS_BRIDGE_TRANSITIONS:
            bridge = transition
        else:
            raise LineOfActionViolation(
                f"axis_180: screen_direction {previous} -> {current} crosses the 180-degree "
                "line of action without a neutral bridge or whip_pan/camera_cross transition"
            )
    return {
        "screen_direction": current,
        "previous_screen_direction": previous,
        "side": cur_side,
        "previous_side": prev_side,
        "crossed": crossed,
        "bridge": bridge,
        "passed": True,
    }


# --------------------------------------------------------------------------- track
@dataclass(frozen=True)
class DramaticCameraTrack:
    """A compiled dramatic camera track."""

    shot_id: str | None
    preset: str
    fps: int
    total_frames: int
    width: int
    height: int
    camera_curve: CameraCurve
    screen_direction: str
    dutch_start_deg: float
    dutch_end_deg: float
    dutch_easing: str
    rack_focus: RackFocusCue | None
    line_of_action: dict[str, Any] = field(default_factory=dict)

    def _zoom_at(self, t: float) -> float:
        curve = self.camera_curve
        if curve.mode == "static" or curve.mode == "pan":
            return curve.zoom
        if curve.mode == "slow_pull":
            return 1.0 + (curve.zoom - 1.0) * (1.0 - t)
        return 1.0 + (curve.zoom - 1.0) * t  # slow_push, ken_burns

    def _roll_at(self, t: float) -> float:
        eased = ease_progress(t, self.dutch_easing)
        return self.dutch_start_deg + (self.dutch_end_deg - self.dutch_start_deg) * eased

    def frames(self) -> list[dict[str, Any]]:
        """Return one JSON-safe sample per frame."""
        samples: list[dict[str, Any]] = []
        for idx in range(self.total_frames):
            t = self.camera_curve.evaluate(idx, self.total_frames)
            sample: dict[str, Any] = {
                "frame": idx,
                "progress": _round(t),
                "crop_box": list(
                    self.camera_curve.crop_box(self.width, self.height, idx, self.total_frames)
                ),
                "zoom": _round(self._zoom_at(t)),
                "roll_deg": _round(self._roll_at(t), 4),
            }
            if self.rack_focus is not None:
                sample["focus"] = {
                    "focus_from": self.rack_focus.focus_from,
                    "focus_to": self.rack_focus.focus_to,
                    "progress": _round(self.rack_focus.progress_at(idx)),
                }
            samples.append(sample)
        return samples

    def to_camera_curve(self) -> CameraCurve:
        """Return the underlying camera_curves-compatible CameraCurve."""
        return self.camera_curve

    def to_dict(self) -> dict[str, Any]:
        """Return the full JSON-safe track."""
        curve = self.camera_curve
        return {
            "schema": "dramatic_camera_track",
            "version": 1,
            "shot_id": self.shot_id,
            "preset": self.preset,
            "route": "PuppetRoute",
            "fps": self.fps,
            "total_frames": self.total_frames,
            "resolution": {"width": self.width, "height": self.height},
            "screen_direction": self.screen_direction,
            "camera_curve": {
                "mode": curve.mode,
                "easing": curve.easing,
                "zoom": curve.zoom,
                "pan_x": curve.pan_x,
                "pan_y": curve.pan_y,
            },
            "dutch_angle": {
                "start_deg": self.dutch_start_deg,
                "end_deg": self.dutch_end_deg,
                "easing": self.dutch_easing,
            },
            "rack_focus": self.rack_focus.to_dict() if self.rack_focus is not None else None,
            "line_of_action": dict(self.line_of_action),
            "frames": self.frames(),
        }


def _frame_count(duration_s: Any, fps: int) -> int:
    duration = _as_float("duration_s", duration_s)
    if duration <= 0.0:
        raise DramaticCameraError(f"duration_s must be > 0, got {duration}")
    return max(1, int(math.floor(duration * fps + 0.5)))


def _override_float(overrides: Mapping[str, Any], key: str, default: float) -> float:
    if overrides.get(key) is not None:
        return _as_float(key, overrides[key])
    return default


_OVERRIDE_KEYS = frozenset(
    {
        "mode",
        "easing",
        "zoom",
        "dutch_start_deg",
        "dutch_end_deg",
        "dutch_easing",
        "rack_focus",
        "focus_from",
        "focus_to",
        "rack_start",
        "rack_end",
        "rack_easing",
    }
)


def compile_dramatic_camera(
    shot: Mapping[str, Any],
    preset: str | None = None,
    *,
    previous_screen_direction: str | None = None,
    bridged: bool = False,
    overrides: Mapping[str, Any] | None = None,
    default_width: int = 1920,
    default_height: int = 1080,
) -> DramaticCameraTrack:
    """Compile one ShotContract-like mapping into a dramatic camera track.

    ``shot`` reads ``shot_id``, ``duration_s`` (required), ``fps`` (default 24),
    ``screen_direction`` (default ``neutral``), ``transition``, ``resolution``,
    ``camera_move`` (``type``, ``easing``, ``zoom_end``), and optionally
    ``dramatic_preset`` or ``camera_move.dramatic_preset``. The explicit
    ``preset`` argument wins; the default preset is ``dialogue``.
    """
    if not isinstance(shot, Mapping):
        raise DramaticCameraError(f"shot must be a mapping, got {type(shot).__name__}")
    chosen = preset
    move = shot.get("camera_move")
    if move is not None and not isinstance(move, Mapping):
        raise DramaticCameraError("camera_move must be a mapping")
    if chosen is None:
        chosen = shot.get("dramatic_preset")
    if chosen is None and isinstance(move, Mapping):
        chosen = move.get("dramatic_preset")
    if chosen is None:
        chosen = "dialogue"
    base = get_preset(chosen)

    if overrides is not None and not isinstance(overrides, Mapping):
        raise DramaticCameraError("overrides must be a mapping")
    ov: Mapping[str, Any] = overrides if overrides is not None else {}
    unknown = sorted(str(k) for k in set(ov) - _OVERRIDE_KEYS)
    if unknown:
        raise DramaticCameraError(f"unknown override keys: {unknown}")

    fps = _as_int("fps", shot.get("fps", 24), minimum=1, maximum=120)
    total_frames = _frame_count(shot.get("duration_s"), fps)

    resolution = shot.get("resolution")
    if resolution is None:
        width: Any = default_width
        height: Any = default_height
    elif isinstance(resolution, Mapping):
        width = resolution.get("width", default_width)
        height = resolution.get("height", default_height)
    else:
        raise DramaticCameraError("resolution must be a mapping with width and height")
    width = _as_int("width", width, minimum=1)
    height = _as_int("height", height, minimum=1)

    mode: Any = ov["mode"] if ov.get("mode") is not None else base.mode
    easing: Any = ov["easing"] if ov.get("easing") is not None else base.easing
    zoom = _override_float(ov, "zoom", base.zoom)
    if isinstance(move, Mapping):
        if ov.get("mode") is None and move.get("type") is not None:
            mode = move["type"]
        if ov.get("easing") is None and move.get("easing") is not None:
            easing = move["easing"]
        if ov.get("zoom") is None and move.get("zoom_end") is not None:
            zoom = _as_float("zoom_end", move["zoom_end"])
    _as_choice("mode", mode, CAMERA_MODES)
    _as_choice("easing", easing, CAMERA_EASINGS)
    try:
        curve = CameraCurve(mode=mode, easing=easing, zoom=zoom)
    except ValueError as exc:
        raise DramaticCameraError(str(exc)) from exc

    dutch_start = _override_float(ov, "dutch_start_deg", base.dutch_start_deg)
    dutch_end = _override_float(ov, "dutch_end_deg", base.dutch_end_deg)
    for label, angle in (("dutch_start_deg", dutch_start), ("dutch_end_deg", dutch_end)):
        if abs(angle) > _MAX_DUTCH_DEG:
            raise DramaticCameraError(f"{label} must be within +/-{_MAX_DUTCH_DEG} degrees")
    dutch_easing: Any = (
        ov["dutch_easing"] if ov.get("dutch_easing") is not None else base.dutch_easing
    )
    _as_choice("dutch_easing", dutch_easing, CAMERA_EASINGS)

    rack_enabled: Any = ov["rack_focus"] if ov.get("rack_focus") is not None else base.rack_focus
    if not isinstance(rack_enabled, bool):
        raise DramaticCameraError(f"rack_focus must be a boolean, got {rack_enabled!r}")
    cue: RackFocusCue | None = None
    if rack_enabled:
        focus_from: Any = ov["focus_from"] if ov.get("focus_from") is not None else base.focus_from
        focus_to: Any = ov["focus_to"] if ov.get("focus_to") is not None else base.focus_to
        _as_choice("focus_from", focus_from, FOCUS_PLANES)
        _as_choice("focus_to", focus_to, FOCUS_PLANES)
        if focus_from == focus_to:
            raise DramaticCameraError("rack focus requires focus_from != focus_to")
        rack_easing: Any = (
            ov["rack_easing"] if ov.get("rack_easing") is not None else base.rack_easing
        )
        _as_choice("rack_easing", rack_easing, CAMERA_EASINGS)
        rack_start = _override_float(ov, "rack_start", base.rack_start)
        rack_end = _override_float(ov, "rack_end", base.rack_end)
        if not 0.0 <= rack_start < rack_end <= 1.0:
            raise DramaticCameraError(
                "rack focus window must satisfy 0 <= rack_start < rack_end <= 1"
            )
        last = total_frames - 1
        start_frame = int(math.floor(rack_start * last + 0.5))
        end_frame = int(math.floor(rack_end * last + 0.5))
        if end_frame <= start_frame:
            end_frame = min(last, start_frame + 1)
            if end_frame <= start_frame:
                start_frame = max(0, end_frame - 1)
        cue = RackFocusCue(focus_from, focus_to, start_frame, end_frame, rack_easing)

    screen_direction: Any = shot.get("screen_direction", "neutral")
    transition = shot.get("transition")
    guard = check_line_of_action(
        screen_direction, previous_screen_direction, transition, bridged=bridged
    )

    shot_id = shot.get("shot_id")
    if shot_id is not None and not isinstance(shot_id, str):
        raise DramaticCameraError(f"shot_id must be a string or None, got {shot_id!r}")

    return DramaticCameraTrack(
        shot_id=shot_id,
        preset=base.name,
        fps=fps,
        total_frames=total_frames,
        width=width,
        height=height,
        camera_curve=curve,
        screen_direction=screen_direction,
        dutch_start_deg=dutch_start,
        dutch_end_deg=dutch_end,
        dutch_easing=dutch_easing,
        rack_focus=cue,
        line_of_action=guard,
    )


def compile_dramatic_sequence(
    shots: Sequence[Mapping[str, Any]],
    presets: Sequence[str | None] | None = None,
) -> list[DramaticCameraTrack]:
    """Compile ordered shots, carrying the 180-degree line-of-action state forward.

    A ``neutral`` shot bridges the axis, matching the continuity QA rule.
    """
    if isinstance(shots, (str, bytes)) or not isinstance(shots, Sequence):
        raise DramaticCameraError("shots must be a sequence of mappings")
    if presets is not None:
        if isinstance(presets, (str, bytes)) or not isinstance(presets, Sequence):
            raise DramaticCameraError("presets must be a sequence")
        if len(presets) != len(shots):
            raise DramaticCameraError("presets must have one entry per shot")
    tracks: list[DramaticCameraTrack] = []
    last_side: str | None = None
    bridged = True
    for idx, shot in enumerate(shots):
        if not isinstance(shot, Mapping):
            raise DramaticCameraError(f"shots[{idx}] must be a mapping")
        preset = presets[idx] if presets is not None else None
        previous: str | None = None
        if last_side == "left":
            previous = "L_to_R"
        elif last_side == "right":
            previous = "R_to_L"
        try:
            track = compile_dramatic_camera(
                shot,
                preset,
                previous_screen_direction=previous,
                bridged=bridged,
            )
        except LineOfActionViolation as exc:
            raise LineOfActionViolation(f"shots[{idx}]: {exc}") from exc
        tracks.append(track)
        side = _side(track.screen_direction)
        if side == "neutral":
            bridged = True
        else:
            last_side, bridged = side, False
    return tracks
