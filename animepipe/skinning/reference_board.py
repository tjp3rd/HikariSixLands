"""Deterministic Reference Board composer and panel_map sidecar writer.

Composes multi-panel reference boards onto a solid black-gutter PNG with a
header-free default (preventing text-prior leakage into video generation latents)
and emits a deterministic ``<board_stem>.panel_map.json`` sidecar.

Panel caps (fail-closed):
  * ``480p`` draft tier: <= 6 panels
  * ``1080p``+ tier: <= 8 panels

Sidecar paths are portable (relative to the sidecar directory, or basename),
host paths never appear in error messages, and symlinks / ``..`` traversal on
panel sources, output, and sidecar paths are rejected fail-closed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

from animepipe.cache.dag_cache import hash_file

__all__ = [
    "BOARD_TIER_LIMITS",
    "DEFAULT_GUTTER_PX",
    "MAX_GUTTER_PX",
    "MAX_PANEL_SIDE_PX",
    "MIN_GUTTER_PX",
    "PANEL_MAP_SCHEMA",
    "ReferenceBoardError",
    "ReferenceBoardPanel",
    "compose_reference_board",
]

PANEL_MAP_SCHEMA = "animepipe.reference_board_panel_map.v1"
DEFAULT_GUTTER_PX = 8
MIN_GUTTER_PX = 6
MAX_GUTTER_PX = 256
MAX_PANEL_SIDE_PX = 4096
MAX_CANVAS_PIXELS = 64_000_000

BOARD_TIER_LIMITS: dict[str, int] = {
    "480p": 6,
    "720p": 6,
    "1080p": 8,
    "1080p+": 8,
    "2k": 8,
    "4k": 8,
}

VALID_TEMPLATES: tuple[str, ...] = (
    "single_take_scale_board",
    "multi_cut_turnaround_board",
)

VALID_PANEL_KINDS: tuple[str, ...] = (
    "character",
    "prop",
    "environment",
    "scale",
    "turnaround",
)

_DEFAULT_PANEL_SIZES: dict[int, tuple[int, int]] = {
    6: (320, 240),
    8: (480, 540),
}


class ReferenceBoardError(ValueError):
    """Raised when a reference board cannot be composed fail-closed."""


@dataclass(frozen=True)
class ReferenceBoardPanel:
    """Single panel input for ``compose_reference_board``."""

    source_path: str | Path
    role: str
    panel_id: str | None = None
    entity: str | None = None
    kind: str | None = None
    landmarks: tuple[str, ...] = ()


def _safe_name(path: Any) -> str:
    """Return a basename safe for error messages (never a host path)."""
    name = Path(str(path)).name
    return name if name else "<path>"


def _reject_unsafe_path(path: str | Path, label: str) -> Path:
    """Reject ``..`` segments and symlinks in the path or any parent component."""
    p = Path(path)
    if ".." in p.parts:
        raise ReferenceBoardError(f"{label} must not contain '..' segments: {_safe_name(p)}")
    probe = p if p.is_absolute() else Path.cwd() / p
    for component in (probe, *probe.parents):
        if component.is_symlink():
            raise ReferenceBoardError(
                f"{label} must not traverse a symlink ({_safe_name(component)})"
            )
    return p


def _portable_path(path: Path, base_dir: Path) -> str:
    """Return a portable path relative to ``base_dir`` when possible, else the basename."""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(base_dir))
    except (ValueError, OSError):
        return _safe_name(path)
    if rel.startswith("..") or os.path.isabs(rel):
        return _safe_name(path)
    return Path(rel).as_posix()


def _resolve_tier(tier: str) -> tuple[str, int]:
    key = str(tier or "").strip().lower()
    if key not in BOARD_TIER_LIMITS:
        allowed = ", ".join(sorted(BOARD_TIER_LIMITS))
        raise ReferenceBoardError(f"unsupported reference board tier {tier!r} (allowed: {allowed})")
    return key, BOARD_TIER_LIMITS[key]


def _grid_dims(count: int) -> tuple[int, int]:
    if count <= 2:
        return (count, 1)
    if count <= 4:
        return (2, 2)
    if count <= 6:
        return (3, 2)
    return (4, 2)


def _quadrant_label(row: int, col: int, rows: int, cols: int) -> str:
    v_label = "row1" if rows == 1 else ("top" if row == 0 else "bottom")
    if cols == 1:
        h_label = "center"
    elif cols == 2:
        h_label = "left" if col == 0 else "right"
    elif cols == 3:
        h_label = ("left", "center", "right")[col]
    else:
        h_label = f"col{col + 1}"
    return f"{v_label}-{h_label}"


def _coerce_panel(
    item: ReferenceBoardPanel | Mapping[str, Any] | str | Path,
    index: int,
) -> ReferenceBoardPanel:
    if isinstance(item, ReferenceBoardPanel):
        panel = item
    elif isinstance(item, (str, Path)):
        panel = ReferenceBoardPanel(source_path=Path(item), role=f"panel_{index + 1}")
    elif isinstance(item, Mapping):
        if "source_path" not in item:
            raise ReferenceBoardError(f"panel[{index}] missing required 'source_path'")
        raw_landmarks = item.get("landmarks") or ()
        if isinstance(raw_landmarks, str) or not isinstance(raw_landmarks, Sequence):
            raise ReferenceBoardError(f"panel[{index}] landmarks must be a sequence of strings")
        try:
            src_path = Path(item["source_path"])
        except TypeError as exc:
            raise ReferenceBoardError(f"panel[{index}] source_path must be a path string") from exc
        panel = ReferenceBoardPanel(
            source_path=src_path,
            role=str(item.get("role", "")).strip(),
            panel_id=str(item["panel_id"]).strip() if item.get("panel_id") is not None else None,
            entity=str(item["entity"]).strip() if item.get("entity") is not None else None,
            kind=str(item["kind"]).strip() if item.get("kind") is not None else None,
            landmarks=tuple(str(lm).strip() for lm in raw_landmarks if str(lm).strip()),
        )
    else:
        raise ReferenceBoardError(f"panel[{index}] must be ReferenceBoardPanel, mapping, or path")

    if not isinstance(panel.role, str) or not panel.role.strip():
        raise ReferenceBoardError(f"panel[{index}] requires a non-empty role")
    if panel.kind is not None and panel.kind not in VALID_PANEL_KINDS:
        raise ReferenceBoardError(f"panel[{index}] invalid kind {panel.kind!r}")
    src = Path(panel.source_path)
    _reject_unsafe_path(src, f"panel[{index}] source image")
    if not src.is_file():
        raise ReferenceBoardError(f"panel[{index}] source image not found: {_safe_name(src)}")
    return ReferenceBoardPanel(
        source_path=src,
        role=panel.role.strip(),
        panel_id=(panel.panel_id or f"panel_{index + 1}").strip(),
        entity=panel.entity.strip() if panel.entity else None,
        kind=panel.kind,
        landmarks=tuple(panel.landmarks),
    )


def _strict_int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReferenceBoardError(f"{label} must be an integer, got {type(value).__name__}")
    if value < minimum or value > maximum:
        raise ReferenceBoardError(f"{label} must be within {minimum}..{maximum}, got {value}")
    return value


def _validate_panel_size(panel_size: Any) -> tuple[int, int]:
    if isinstance(panel_size, (str, bytes)) or not isinstance(panel_size, (tuple, list)):
        raise ReferenceBoardError("panel_size must be a (width, height) pair of integers")
    if len(panel_size) != 2:
        raise ReferenceBoardError("panel_size must contain exactly width and height")
    pw = _strict_int(panel_size[0], "panel_size width", 1, MAX_PANEL_SIDE_PX)
    ph = _strict_int(panel_size[1], "panel_size height", 1, MAX_PANEL_SIDE_PX)
    return pw, ph


def _open_panel(src: Path, index: int, pw: int, ph: int) -> Image.Image:
    try:
        with Image.open(src) as raw_im:
            rgb = raw_im.convert("RGB")
            return ImageOps.contain(rgb, (pw, ph), method=Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ReferenceBoardError(
            f"panel[{index}] source image is unreadable or corrupt: {_safe_name(src)}"
        ) from exc


def compose_reference_board(
    panels: Sequence[ReferenceBoardPanel | Mapping[str, Any] | str | Path],
    output_path: str | Path,
    *,
    tier: str = "480p",
    gutter_px: int = DEFAULT_GUTTER_PX,
    panel_size: tuple[int, int] | None = None,
    header_text: str | None = None,
    template: str = "single_take_scale_board",
    sidecar_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compose a deterministic black-gutter Reference Board PNG and panel_map sidecar.

    Defaults to a clean header-free PNG (``header_text=None``) so zero text bleeds
    into video generation latents. Fails closed when ``panels`` is empty or exceeds
    the tier cap (<= 6 at ``480p``, <= 8 at ``1080p``+).
    """
    if isinstance(panels, (str, bytes, bytearray)) or isinstance(panels, Mapping):
        raise ReferenceBoardError("panels must be a sequence of panel entries, not a string/mapping")
    if not isinstance(panels, Sequence):
        raise ReferenceBoardError("panels must be a sequence of panel entries")
    norm_tier, max_panels = _resolve_tier(tier)
    if template not in VALID_TEMPLATES:
        raise ReferenceBoardError(
            f"unsupported template {template!r} (allowed: {', '.join(VALID_TEMPLATES)})"
        )
    gutter_px = _strict_int(gutter_px, "gutter_px", MIN_GUTTER_PX, MAX_GUTTER_PX)
    if not panels:
        raise ReferenceBoardError("reference board requires at least 1 panel")
    if len(panels) > max_panels:
        raise ReferenceBoardError(
            f"reference board tier {norm_tier!r} allows at most {max_panels} panels, got {len(panels)}"
        )

    # Validate every output target before touching the filesystem.
    out_path = _reject_unsafe_path(output_path, "output_path")
    sidecar = (
        _reject_unsafe_path(sidecar_path, "sidecar_path")
        if sidecar_path is not None
        else out_path.parent / f"{out_path.stem}.panel_map.json"
    )
    if out_path.exists() and not out_path.is_file():
        raise ReferenceBoardError(f"output_path is not a regular file: {_safe_name(out_path)}")
    if sidecar.exists() and not sidecar.is_file():
        raise ReferenceBoardError(f"sidecar_path is not a regular file: {_safe_name(sidecar)}")
    if sidecar.parent.exists() and not sidecar.parent.is_dir():
        raise ReferenceBoardError(f"sidecar parent is not a directory: {_safe_name(sidecar.parent)}")
    if out_path.parent.exists() and not out_path.parent.is_dir():
        raise ReferenceBoardError(f"output parent is not a directory: {_safe_name(out_path.parent)}")

    coerced = [_coerce_panel(item, idx) for idx, item in enumerate(panels)]
    if panel_size is not None:
        pw, ph = _validate_panel_size(panel_size)
    else:
        pw, ph = _DEFAULT_PANEL_SIZES[max_panels]

    cols, rows = _grid_dims(len(coerced))
    header_h = 28 if (isinstance(header_text, str) and header_text.strip()) else 0
    canvas_w = cols * pw + (cols + 1) * gutter_px
    canvas_h = header_h + rows * ph + (rows + 1) * gutter_px
    if canvas_w * canvas_h > MAX_CANVAS_PIXELS:
        raise ReferenceBoardError(
            f"reference board canvas {canvas_w}x{canvas_h} exceeds {MAX_CANVAS_PIXELS} pixels"
        )
    canvas_area = float(canvas_w * canvas_h)

    # Decode and fit every panel before writing anything (corrupt panels fail closed).
    fitted_panels = [_open_panel(Path(p.source_path), i, pw, ph) for i, p in enumerate(coerced)]

    board = Image.new("RGB", (canvas_w, canvas_h), (0, 0, 0))
    if header_h > 0:
        draw = ImageDraw.Draw(board)
        draw.text((gutter_px, 6), header_text.strip(), fill=(235, 235, 235))

    panel_entries: list[dict[str, Any]] = []
    for idx, (panel, fitted) in enumerate(zip(coerced, fitted_panels)):
        row = idx // cols
        col = idx % cols
        x0 = gutter_px + col * (pw + gutter_px)
        y0 = header_h + gutter_px + row * (ph + gutter_px)
        ox = x0 + (pw - fitted.width) // 2
        oy = y0 + (ph - fitted.height) // 2
        board.paste(fitted, (ox, oy))

        entry: dict[str, Any] = {
            "index": idx,
            "panel_id": panel.panel_id,
            "quadrant": _quadrant_label(row, col, rows, cols),
            "role": panel.role,
            "source_path": _portable_path(Path(panel.source_path), sidecar.parent),
            "bbox": {"x": x0, "y": y0, "width": pw, "height": ph},
            "content_bbox": {"x": ox, "y": oy, "width": fitted.width, "height": fitted.height},
            "area_ratio": round((fitted.width * fitted.height) / canvas_area, 6),
        }
        if panel.entity:
            entry["entity"] = panel.entity
        if panel.kind:
            entry["kind"] = panel.kind
        if panel.landmarks:
            entry["landmarks"] = list(panel.landmarks)
        panel_entries.append(entry)

    panel_map: dict[str, Any] = {
        "schema": PANEL_MAP_SCHEMA,
        "board_path": _portable_path(out_path, sidecar.parent),
        "board_sha256": "",
        "sidecar_path": _safe_name(sidecar),
        "tier": norm_tier,
        "max_panels": max_panels,
        "template": template,
        "head_trim_required": True,
        "head_trim_pad_s": 1.0,
        "header_free": header_h == 0,
        "gutter_px": gutter_px,
        "canvas_size": {"width": canvas_w, "height": canvas_h},
        "grid": {"cols": cols, "rows": rows},
        "panels": panel_entries,
    }

    board_existed = out_path.exists()
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        board.save(out_path, format="PNG", compress_level=6)
        panel_map["board_sha256"] = hash_file(out_path)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            json.dumps(panel_map, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        if not board_existed and out_path.is_file() and not out_path.is_symlink():
            out_path.unlink(missing_ok=True)
        raise ReferenceBoardError(
            f"failed to write reference board or sidecar: {_safe_name(sidecar)}"
        ) from exc
    return panel_map
