"""Broadcast and vertical social UI-occlusion safe-zone validator.

Pure standard-library module. A :class:`SafeZoneSpec` describes, for one generic
delivery format, the fractional inset margins that keep important content away
from frame edges, plus fractional rectangles describing interface chrome
(buttons, captions, top bars) that a viewing app may draw on top of the picture.
Every fraction is a share of the frame width (horizontal values) or the frame
height (vertical values), so one spec works at any resolution.

Element boxes are given in pixels of the frame being audited. All geometry uses
exact rational arithmetic (:class:`fractions.Fraction`), so reported pixel
overlap widths, heights, and areas are exact: integral values are returned as
`int` and other values as `float`. Touching a zone edge without overlapping it
(zero-area contact) is not a violation. Overlap rectangles are clipped to the
frame; parts of a box outside the frame are reported separately as
`outside_frame`. Per-zone overlaps may share corner pixels, so
`violated_area_px` on each element reports the exact union instead of a sum.

Preset values are generic, conservative defaults for each format. They are not
tied to any particular platform's published guidelines and can be replaced by a
caller-supplied spec.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from types import MappingProxyType
from typing import Any

__all__ = [
    "PLATFORM_SAFE_ZONES",
    "SafeZoneReport",
    "SafeZoneSpec",
    "SafeZoneViolation",
    "audit_frame_safe_zones",
    "check_box_safe_zone",
]

KIND_OUTSIDE_FRAME = "outside_frame"
KIND_INSET_MARGIN = "inset_margin"
KIND_UI_OCCLUSION = "ui_occlusion"

SEVERITY_ERROR = "error"

_ZERO = Fraction(0)

_Rect = tuple[Fraction, Fraction, Fraction, Fraction]


class SafeZoneError(ValueError):
    """Raised when a box, element, spec, platform, or frame size is unusable."""


def _fraction(value: Any, label: str) -> Fraction:
    """Convert an int, float, or numeric string to an exact Fraction."""
    if isinstance(value, bool):
        raise SafeZoneError(f"{label} must be a number, got a boolean")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SafeZoneError(f"{label} must be finite, got {value!r}")
        return Fraction(str(value))
    if isinstance(value, str):
        try:
            return _fraction(float(value), label)
        except ValueError as exc:
            raise SafeZoneError(f"{label} must be numeric, got {value!r}") from exc
    try:
        as_float = float(value)
    except (TypeError, ValueError) as exc:
        raise SafeZoneError(f"{label} must be a number, got {value!r}") from exc
    return _fraction(as_float, label)


def _number(value: Fraction) -> int | float:
    """Return an int for integral Fractions, otherwise a float."""
    if value.denominator == 1:
        return int(value)
    return float(value)


def _positive_dimension(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise SafeZoneError(f"{label} must be a positive integer, got {value!r}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        raise SafeZoneError(f"{label} must be a positive integer, got {value!r}")
    if value <= 0:
        raise SafeZoneError(f"{label} must be a positive integer, got {value!r}")
    return value


@dataclass(frozen=True)
class OccludedRegion:
    """A fractional rectangle that viewing-app interface chrome may cover."""

    name: str
    x: float
    y: float
    width: float
    height: float

    def rect(self) -> _Rect:
        """Return the validated fractional rectangle (x0, y0, x1, y1)."""
        x = _fraction(self.x, f"region {self.name!r} x")
        y = _fraction(self.y, f"region {self.name!r} y")
        w = _fraction(self.width, f"region {self.name!r} width")
        h = _fraction(self.height, f"region {self.name!r} height")
        if w <= 0 or h <= 0:
            raise SafeZoneError(f"region {self.name!r} width and height must be positive")
        if x < 0 or y < 0 or x + w > 1 or y + h > 1:
            raise SafeZoneError(f"region {self.name!r} must lie inside the unit frame")
        return (x, y, x + w, y + h)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        x0, y0, x1, y1 = self.rect()
        return {
            "name": self.name,
            "x": _number(x0),
            "y": _number(y0),
            "width": _number(x1 - x0),
            "height": _number(y1 - y0),
        }


@dataclass(frozen=True)
class SafeZoneSpec:
    """Fractional safe-zone description for one generic delivery format.

    `inset_*` values are fractions in [0, 1). `frame_width` and
    `frame_height` are optional: when set, :func:`check_box_safe_zone` can
    evaluate pixel boxes against this spec directly.
    """

    platform: str
    aspect_ratio: str
    inset_left: float
    inset_top: float
    inset_right: float
    inset_bottom: float
    occluded_regions: tuple[OccludedRegion, ...] = ()
    frame_width: int | None = None
    frame_height: int | None = None

    def insets(self) -> tuple[Fraction, Fraction, Fraction, Fraction]:
        """Return validated (left, top, right, bottom) inset fractions."""
        left = _fraction(self.inset_left, "inset_left")
        top = _fraction(self.inset_top, "inset_top")
        right = _fraction(self.inset_right, "inset_right")
        bottom = _fraction(self.inset_bottom, "inset_bottom")
        for value in (left, top, right, bottom):
            if value < 0 or value >= 1:
                raise SafeZoneError(f"insets must be fractions in [0, 1), got {_number(value)}")
        if left + right >= 1 or top + bottom >= 1:
            raise SafeZoneError("opposing insets must leave a non-empty safe area")
        return (left, top, right, bottom)

    def regions(self) -> tuple[tuple[str, _Rect], ...]:
        """Return validated (name, fractional rect) pairs for occluded regions."""
        out: list[tuple[str, _Rect]] = []
        seen: set[str] = set()
        for region in self.occluded_regions:
            if not isinstance(region, OccludedRegion):
                raise SafeZoneError("occluded_regions must contain OccludedRegion values")
            if not isinstance(region.name, str) or not region.name:
                raise SafeZoneError("occluded region names must be non-empty strings")
            if region.name in seen:
                raise SafeZoneError(f"duplicate occluded region name {region.name!r}")
            seen.add(region.name)
            out.append((region.name, region.rect()))
        return tuple(out)

    def with_frame(self, width: int, height: int) -> SafeZoneSpec:
        """Return a copy of this spec bound to a concrete frame size."""
        return replace(
            self,
            frame_width=_positive_dimension(width, "width"),
            frame_height=_positive_dimension(height, "height"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        left, top, right, bottom = self.insets()
        self.regions()
        return {
            "platform": self.platform,
            "aspect_ratio": self.aspect_ratio,
            "insets": {
                "left": _number(left),
                "top": _number(top),
                "right": _number(right),
                "bottom": _number(bottom),
            },
            "occluded_regions": [r.to_dict() for r in self.occluded_regions],
            "frame_width": self.frame_width,
            "frame_height": self.frame_height,
        }


def _region(name: str, x: float, y: float, w: float, h: float) -> OccludedRegion:
    return OccludedRegion(name=name, x=x, y=y, width=w, height=h)


PLATFORM_SAFE_ZONES: Mapping[str, SafeZoneSpec] = MappingProxyType(
    {
        "broadcast_16_9": SafeZoneSpec(
            platform="broadcast_16_9",
            aspect_ratio="16:9",
            inset_left=0.05,
            inset_top=0.05,
            inset_right=0.05,
            inset_bottom=0.05,
            occluded_regions=(),
        ),
        "vertical_short": SafeZoneSpec(
            platform="vertical_short",
            aspect_ratio="9:16",
            inset_left=0.04,
            inset_top=0.04,
            inset_right=0.04,
            inset_bottom=0.04,
            occluded_regions=(
                _region("top_bar", 0.0, 0.0, 1.0, 0.10),
                _region("bottom_caption", 0.0, 0.80, 0.80, 0.20),
                _region("right_actions", 0.85, 0.30, 0.15, 0.50),
            ),
        ),
        "square_feed": SafeZoneSpec(
            platform="square_feed",
            aspect_ratio="1:1",
            inset_left=0.05,
            inset_top=0.05,
            inset_right=0.05,
            inset_bottom=0.05,
            occluded_regions=(
                _region("top_bar", 0.0, 0.0, 1.0, 0.06),
                _region("bottom_caption", 0.0, 0.90, 1.0, 0.10),
            ),
        ),
        "portrait_4_5": SafeZoneSpec(
            platform="portrait_4_5",
            aspect_ratio="4:5",
            inset_left=0.05,
            inset_top=0.05,
            inset_right=0.05,
            inset_bottom=0.05,
            occluded_regions=(
                _region("top_bar", 0.0, 0.0, 1.0, 0.06),
                _region("bottom_caption", 0.0, 0.88, 1.0, 0.12),
            ),
        ),
    }
)


def _resolve_platform(platform: Any) -> SafeZoneSpec:
    if isinstance(platform, SafeZoneSpec):
        return platform
    if isinstance(platform, str):
        key = platform.strip().lower().replace("-", "_")
        spec = PLATFORM_SAFE_ZONES.get(key)
        if spec is None:
            known = ", ".join(sorted(PLATFORM_SAFE_ZONES))
            raise SafeZoneError(f"unknown platform {platform!r}; known platforms: {known}")
        return spec
    raise SafeZoneError(f"platform must be a name or SafeZoneSpec, got {platform!r}")


def _first(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _parse_box(box: Any) -> _Rect:
    """Parse a box into (x0, y0, x1, y1) pixel Fractions."""
    if isinstance(box, Mapping):
        nested = box.get("box")
        if isinstance(nested, Mapping) or _is_sequence(nested):
            return _parse_box(nested)
        edges = (
            _first(box, ("left", "x0")),
            _first(box, ("top", "y0")),
            _first(box, ("right", "x1")),
            _first(box, ("bottom", "y1")),
        )
        if None not in edges:
            x0, y0, x1, y1 = (_fraction(v, "edge") for v in edges)
            if x1 <= x0 or y1 <= y0:
                raise SafeZoneError("box right/bottom must be greater than left/top")
            return (x0, y0, x1, y1)
        bbox = box.get("bbox")
        if _is_sequence(bbox):
            return _parse_box(list(bbox))
        values = (
            _first(box, ("x",)),
            _first(box, ("y",)),
            _first(box, ("width", "w")),
            _first(box, ("height", "h")),
        )
        if None in values:
            raise SafeZoneError(
                "box mapping needs x/y/width/height, left/top/right/bottom, or bbox"
            )
    elif _is_sequence(box):
        if len(box) != 4:
            raise SafeZoneError("box sequence must have 4 values: x, y, width, height")
        values = tuple(box)
    else:
        raise SafeZoneError(f"unsupported box type {type(box).__name__}")
    x0 = _fraction(values[0], "x")
    y0 = _fraction(values[1], "y")
    wv = _fraction(values[2], "width")
    hv = _fraction(values[3], "height")
    if wv <= 0 or hv <= 0:
        raise SafeZoneError("box width and height must be positive")
    return (x0, y0, x0 + wv, y0 + hv)


def _element_id(element: Any, index: int) -> str:
    if isinstance(element, Mapping):
        for key in ("element_id", "id", "name"):
            value = element.get(key)
            if value is not None:
                return str(value)
    return f"element_{index}"


def _intersection(a: _Rect, b: _Rect) -> _Rect | None:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _area(rect: _Rect) -> Fraction:
    return (rect[2] - rect[0]) * (rect[3] - rect[1])


def _rect_dict(rect: _Rect, area: Fraction | None = None) -> dict[str, Any]:
    return {
        "x": _number(rect[0]),
        "y": _number(rect[1]),
        "width": _number(rect[2] - rect[0]),
        "height": _number(rect[3] - rect[1]),
        "area": _number(_area(rect) if area is None else area),
    }


def _subtract(base: _Rect, cuts: Sequence[_Rect]) -> list[_Rect]:
    """Return disjoint pieces of `base` not covered by any rectangle in `cuts`."""
    pieces = [base]
    for cut in cuts:
        next_pieces: list[_Rect] = []
        for px0, py0, px1, py1 in pieces:
            hit = _intersection((px0, py0, px1, py1), cut)
            if hit is None:
                next_pieces.append((px0, py0, px1, py1))
                continue
            hx0, hy0, hx1, hy1 = hit
            if py0 < hy0:
                next_pieces.append((px0, py0, px1, hy0))
            if hy1 < py1:
                next_pieces.append((px0, hy1, px1, py1))
            if px0 < hx0:
                next_pieces.append((px0, hy0, hx0, hy1))
            if hx1 < px1:
                next_pieces.append((hx1, hy0, px1, hy1))
        pieces = next_pieces
    return pieces


def _union_bounds(rects: Sequence[_Rect]) -> _Rect:
    return (
        min(r[0] for r in rects),
        min(r[1] for r in rects),
        max(r[2] for r in rects),
        max(r[3] for r in rects),
    )


@dataclass(frozen=True)
class SafeZoneViolation:
    """One safe-zone violation for one element against one zone.

    `overlap` is the bounding rectangle (x0, y0, x1, y1) of the overlap in
    pixels and `overlap_area` is its exact area; the two agree except for
    `outside_frame`, where the outside portion may be non-rectangular and the
    bounding rectangle then encloses more than `overlap_area`.
    """

    element_id: str
    element_index: int
    kind: str
    zone: str
    severity: str
    message: str
    overlap: _Rect
    overlap_area: Fraction
    box: _Rect

    @property
    def overlap_area_px(self) -> int | float:
        return _number(self.overlap_area)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "element_id": self.element_id,
            "element_index": self.element_index,
            "kind": self.kind,
            "zone": self.zone,
            "severity": self.severity,
            "message": self.message,
            "overlap_px": _rect_dict(self.overlap, self.overlap_area),
            "box_px": _rect_dict(self.box),
        }


@dataclass(frozen=True)
class ElementResult:
    """Per-element summary: box, violated union area, and violation count."""

    element_id: str
    element_index: int
    box: _Rect
    violated_area: Fraction
    violation_count: int

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        box_area = _area(self.box)
        return {
            "element_id": self.element_id,
            "element_index": self.element_index,
            "box_px": _rect_dict(self.box),
            "violated_area_px": _number(self.violated_area),
            "violated_fraction": float(self.violated_area / box_area),
            "violation_count": self.violation_count,
            "passed": self.violation_count == 0,
        }


@dataclass(frozen=True)
class SafeZoneReport:
    """Result of a safe-zone check. `passed` is False when any violation exists."""

    platform: str
    width: int
    height: int
    violations: tuple[SafeZoneViolation, ...]
    elements: tuple[ElementResult, ...]
    safe_rect: _Rect
    occluded_area: Fraction

    @property
    def passed(self) -> bool:
        return not self.violations

    @property
    def elements_checked(self) -> int:
        return len(self.elements)

    @property
    def violation_count(self) -> int:
        return len(self.violations)

    def violations_for(self, element_id: str) -> tuple[SafeZoneViolation, ...]:
        """Return the violations recorded for one element id."""
        return tuple(v for v in self.violations if v.element_id == element_id)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        by_kind: dict[str, int] = {}
        for v in self.violations:
            by_kind[v.kind] = by_kind.get(v.kind, 0) + 1
        failing = sorted({v.element_id for v in self.violations})
        return {
            "passed": self.passed,
            "platform": self.platform,
            "width": self.width,
            "height": self.height,
            "elements_checked": self.elements_checked,
            "violation_count": self.violation_count,
            "violations_by_kind": {k: by_kind[k] for k in sorted(by_kind)},
            "failing_element_ids": failing,
            "safe_rect_px": _rect_dict(self.safe_rect),
            "occluded_area_px": _number(self.occluded_area),
            "elements": [e.to_dict() for e in self.elements],
            "violations": [v.to_dict() for v in self.violations],
        }


def _safe_rect(spec: SafeZoneSpec, width: int, height: int) -> _Rect:
    left, top, right, bottom = spec.insets()
    w = Fraction(width)
    h = Fraction(height)
    return (left * w, top * h, w - right * w, h - bottom * h)


def _region_rects(spec: SafeZoneSpec, width: int, height: int) -> tuple[tuple[str, _Rect], ...]:
    w = Fraction(width)
    h = Fraction(height)
    return tuple((name, (r[0] * w, r[1] * h, r[2] * w, r[3] * h)) for name, r in spec.regions())


def _check_one(
    rect: _Rect,
    element_id: str,
    index: int,
    spec: SafeZoneSpec,
    width: int,
    height: int,
) -> tuple[list[SafeZoneViolation], Fraction]:
    w = Fraction(width)
    h = Fraction(height)
    frame: _Rect = (_ZERO, _ZERO, w, h)
    found: list[SafeZoneViolation] = []
    bad_pieces: list[_Rect] = []

    def add(kind: str, zone: str, overlap: _Rect, area: Fraction) -> None:
        found.append(
            SafeZoneViolation(
                element_id=element_id,
                element_index=index,
                kind=kind,
                zone=zone,
                severity=SEVERITY_ERROR,
                message=f"{element_id}: {kind} at {zone} overlaps {_number(area)} px^2",
                overlap=overlap,
                overlap_area=area,
                box=rect,
            )
        )

    outside = _subtract(rect, [frame])
    if outside:
        bad_pieces.extend(outside)
        add(
            KIND_OUTSIDE_FRAME,
            "frame",
            _union_bounds(outside),
            sum((_area(p) for p in outside), _ZERO),
        )

    inside = _intersection(rect, frame)
    if inside is not None:
        left, top, right, bottom = spec.insets()
        strips = (
            ("left", (_ZERO, _ZERO, left * w, h)),
            ("top", (_ZERO, _ZERO, w, top * h)),
            ("right", (w - right * w, _ZERO, w, h)),
            ("bottom", (_ZERO, h - bottom * h, w, h)),
        )
        zones: list[tuple[str, str, _Rect]] = [(KIND_INSET_MARGIN, z, s) for z, s in strips]
        zones.extend((KIND_UI_OCCLUSION, n, r) for n, r in _region_rects(spec, width, height))
        for kind, zone, zone_rect in zones:
            hit = _intersection(inside, zone_rect)
            if hit is not None:
                bad_pieces.append(hit)
                add(kind, zone, hit, _area(hit))

    violated = _area(rect) - sum(
        (_area(p) for p in _subtract(rect, bad_pieces)), _ZERO
    )
    return found, violated


def _occluded_area(spec: SafeZoneSpec, width: int, height: int) -> Fraction:
    """Frame area that is outside the safe rect or inside an occluded region."""
    safe = _safe_rect(spec, width, height)
    regions = [r for _, r in _region_rects(spec, width, height)]
    clear = sum((_area(p) for p in _subtract(safe, regions)), _ZERO)
    return Fraction(width) * Fraction(height) - clear


def _build_report(
    spec: SafeZoneSpec,
    width: int,
    height: int,
    items: Sequence[tuple[str, _Rect]],
) -> SafeZoneReport:
    violations: list[SafeZoneViolation] = []
    results: list[ElementResult] = []
    for index, (element_id, rect) in enumerate(items):
        found, violated = _check_one(rect, element_id, index, spec, width, height)
        violations.extend(found)
        results.append(
            ElementResult(
                element_id=element_id,
                element_index=index,
                box=rect,
                violated_area=violated,
                violation_count=len(found),
            )
        )
    return SafeZoneReport(
        platform=spec.platform,
        width=width,
        height=height,
        violations=tuple(violations),
        elements=tuple(results),
        safe_rect=_safe_rect(spec, width, height),
        occluded_area=_occluded_area(spec, width, height),
    )


def check_box_safe_zone(box: Any, spec: SafeZoneSpec) -> SafeZoneReport:
    """Check one pixel box against a spec that carries a frame size.

    `spec` must have `frame_width` and `frame_height` set (see
    :meth:`SafeZoneSpec.with_frame`). The element id is taken from the box
    mapping when present, otherwise `element_0`.
    """
    if not isinstance(spec, SafeZoneSpec):
        raise SafeZoneError("spec must be a SafeZoneSpec")
    if spec.frame_width is None or spec.frame_height is None:
        raise SafeZoneError(
            "spec has no frame size; bind one with spec.with_frame(width, height) "
            "or use audit_frame_safe_zones"
        )
    width = _positive_dimension(spec.frame_width, "frame_width")
    height = _positive_dimension(spec.frame_height, "frame_height")
    rect = _parse_box(box)
    return _build_report(spec, width, height, [(_element_id(box, 0), rect)])


def audit_frame_safe_zones(
    elements: Any,
    platform: Any,
    width: Any,
    height: Any,
) -> SafeZoneReport:
    """Audit every element box in one frame against a platform safe-zone preset.

    `platform` is a preset name from :data:`PLATFORM_SAFE_ZONES` or a
    :class:`SafeZoneSpec`. `elements` is a sequence of boxes or element
    mappings; a single mapping is treated as one element and None as none.
    """
    spec = _resolve_platform(platform)
    w = _positive_dimension(width, "width")
    h = _positive_dimension(height, "height")
    if elements is None:
        raw: list[Any] = []
    elif isinstance(elements, Mapping):
        raw = [elements]
    elif _is_sequence(elements):
        raw = list(elements)
    else:
        raise SafeZoneError("elements must be a sequence of boxes")
    items = [(_element_id(e, i), _parse_box(e)) for i, e in enumerate(raw)]
    return _build_report(spec, w, h, items)
