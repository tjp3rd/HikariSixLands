"""Manual-handoff clip ingest for Skinning (animepipe v0).

When a ``manual_handoff`` clip comes back from the external UI, ``ingest_clip``:

1. probes the clip with ``ffprobe`` (codec, width, height, fps, duration);
2. computes the SHA-256 of the returned clip bytes;
3. checks 720p / 1080p target resolution against the contract's ``post.upscale``
   flag ("upscale-flag parity") and flags clips below target or needing upscale;
4. copies the clip into ``run_dir`` and writes a portable ``ingest_receipt.json``
   whose paths are relative to ``run_dir`` (never absolute).

Control-mode validation is provider-aware: the Skinning provider is read from
``skinning.provider``, then ``blueprint.provider``, then a top-level ``provider``
(default ``kling`` when none is declared, except that a shot whose
``control_mode`` only Grok Imagine accepts, such as ``image_to_video`` or
``pinned_keyframes``, or whose ``duration_s`` is under the Kling 3 s minimum,
stays ``grok_imagine`` so older contracts keep working).
Each provider's accepted ``control_mode`` values live in
``PROVIDER_CONTROL_MODES``; further providers (for example ``seedance``) can be
added with :func:`register_provider_control_modes` or through the SkinProvider
registry (``animepipe.skinning.registry``). A control mode that belongs
to a different provider is rejected with a message naming both providers.

Local only, `$0`, stdlib + ``ffprobe``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Mapping

from animepipe.provider_defaults import (
    GROK_PROVIDER,
    KLING_MIN_DURATION_S,
    KLING_PROVIDER,
)
from animepipe.skinning.kling_provider import SUPPORTED_CONTROL_MODES as KLING_CONTROL_MODES
from animepipe.skinning.provider import GrokImagineProvider
from animepipe.skinning.runway_provider import SUPPORTED_CONTROL_MODES as RUNWAY_CONTROL_MODES
from animepipe.skinning.seedance_provider import SUPPORTED_CONTROL_MODES as SEEDANCE_CONTROL_MODES
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

RECEIPT_NAME = "ingest_receipt.json"
INGEST_DIR_NAME = "ingest"

# Control mode -> native target resolution of the returned clip.
CONTROL_MODE_RESOLUTION = {"image_to_video": "1080p", "pinned_keyframes": "720p"}
# Control mode -> required post.upscale value (resolution guard parity).
CONTROL_MODE_UPSCALE = {"image_to_video": "none", "pinned_keyframes": "ffmpeg_lanczos"}
# Resolution label -> minimum (short side, long side) in pixels.
RESOLUTION_MIN_SIDES = {"720p": (720, 1280), "1080p": (1080, 1920)}
FINAL_OUTPUT_RESOLUTION = "1080p"

DEFAULT_PROVIDER = KLING_PROVIDER
# Grok Imagine keeps its own resolution/upscale rules and v0 ingest error wording.
# Grok Imagine control modes that Kling does not accept (legacy omitted-provider rule).
LEGACY_GROK_CONTROL_MODES: tuple[str, ...] = tuple(
    m for m in GrokImagineProvider.supported_control_modes if m not in KLING_CONTROL_MODES
)
# Provider name -> control modes that provider accepts (provider-aware ingest validation).
PROVIDER_CONTROL_MODES: dict[str, tuple[str, ...]] = {
    GROK_PROVIDER: tuple(GrokImagineProvider.supported_control_modes),
    "kling": tuple(KLING_CONTROL_MODES),
    "seedance": tuple(SEEDANCE_CONTROL_MODES),
    "runway": tuple(RUNWAY_CONTROL_MODES),
}
# Provider -> {control mode -> target resolution / required post.upscale} for non-default providers.
PROVIDER_RESOLUTION_RULES: dict[str, dict[str, str]] = {}
PROVIDER_UPSCALE_RULES: dict[str, dict[str, str]] = {}

_CHUNK = 1 << 20


@dataclass
class IngestResult:
    """Outcome of ingesting one manually returned clip."""

    shot_id: str | None
    passed: bool
    status: str
    clip_sha256: str = ""
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    duration_s: float | None = None
    control_mode: str | None = None
    target_resolution: str | None = None
    clip_resolution_class: str | None = None
    upscale: str | None = None
    expected_upscale: str | None = None
    upscale_parity: bool = False
    below_target: bool = False
    needs_upscale: bool = False
    ingested_clip_path: str | None = None
    receipt_path: str | None = None
    cost_usd: float = 0.0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict (portable relative paths only)."""
        return {
            "shot_id": self.shot_id,
            "stage": "skinning_ingest",
            "passed": self.passed,
            "status": self.status,
            "clip_sha256": self.clip_sha256,
            "codec": self.codec,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "duration_s": self.duration_s,
            "control_mode": self.control_mode,
            "target_resolution": self.target_resolution,
            "clip_resolution_class": self.clip_resolution_class,
            "upscale": self.upscale,
            "expected_upscale": self.expected_upscale,
            "upscale_parity": self.upscale_parity,
            "below_target": self.below_target,
            "needs_upscale": self.needs_upscale,
            "ingested_clip_path": self.ingested_clip_path,
            "receipt_path": self.receipt_path,
            "cost_usd": self.cost_usd,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_rate(value: Any) -> float | None:
    if not isinstance(value, str) or not value or value in ("0/0", "N/A"):
        return None
    try:
        rate = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return round(float(rate), 6) if rate > 0 else None


def probe_clip(clip_path: str | Path) -> dict[str, Any]:
    """Return ``{codec, width, height, fps, duration_s}`` for the first video stream.

    Raises ``ValueError`` when ``ffprobe`` fails or the file has no video stream.
    """
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(clip_path),
    ]
    proc = subprocess.run(pin_ffmpeg_args(cmd), capture_output=True, text=True, check=False, timeout=60)
    if proc.returncode != 0:
        detail = proc.stderr.strip().replace(str(clip_path), Path(clip_path).name)
        raise ValueError(f"ffprobe failed: {detail or 'unknown error'}")
    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"ffprobe returned invalid JSON: {exc}") from exc
    video = next(
        (s for s in info.get("streams", []) if s.get("codec_type") == "video"), None
    )
    if video is None:
        raise ValueError("clip has no video stream")
    fps = _parse_rate(video.get("avg_frame_rate")) or _parse_rate(video.get("r_frame_rate"))
    duration_raw = video.get("duration") or (info.get("format") or {}).get("duration")
    try:
        duration = round(float(duration_raw), 6) if duration_raw not in (None, "N/A") else None
    except (TypeError, ValueError):
        duration = None
    return {
        "codec": video.get("codec_name"),
        "width": int(video.get("width") or 0) or None,
        "height": int(video.get("height") or 0) or None,
        "fps": fps,
        "duration_s": duration,
    }


def classify_resolution(width: int | None, height: int | None) -> str:
    """Classify a frame size as ``1080p``, ``720p`` or ``below_720p`` by short/long side."""
    if not width or not height:
        return "unknown"
    short, long_ = sorted((int(width), int(height)))
    for label in ("1080p", "720p"):
        min_short, min_long = RESOLUTION_MIN_SIDES[label]
        if short >= min_short and long_ >= min_long:
            return label
    return "below_720p"


def register_provider_control_modes(
    provider: str,
    control_modes: Iterable[str],
    *,
    control_mode_resolution: Mapping[str, str] | None = None,
    control_mode_upscale: Mapping[str, str] | None = None,
) -> None:
    """Register (or replace) the control modes accepted for ``provider``.

    Optionally supply ``control_mode -> target resolution`` (``720p``/``1080p``)
    and ``control_mode -> required post.upscale`` so the provider also takes part
    in the resolution and upscale-parity checks. Modes without a resolution entry
    are validated for the provider but skip those checks.
    """
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("provider must be a non-empty string")
    modes = tuple(str(m) for m in control_modes)
    if not modes or any(not m for m in modes):
        raise ValueError(f"control_modes for provider {provider!r} must be non-empty strings")
    for label, mapping in (
        ("control_mode_resolution", control_mode_resolution),
        ("control_mode_upscale", control_mode_upscale),
    ):
        if mapping is not None and not isinstance(mapping, Mapping):
            raise ValueError(f"{label} must be a mapping")
    for mode, res in (control_mode_resolution or {}).items():
        if mode not in modes:
            raise ValueError(f"control_mode_resolution key {mode!r} is not in control_modes")
        if res not in RESOLUTION_MIN_SIDES:
            raise ValueError(f"unsupported target resolution {res!r} for control_mode {mode!r}")
    for mode in (control_mode_upscale or {}):
        if mode not in modes:
            raise ValueError(f"control_mode_upscale key {mode!r} is not in control_modes")
    PROVIDER_CONTROL_MODES[provider] = modes
    # Rules are stored per provider so a shared mode name (for example
    # ``image_to_video``) never changes another provider's resolution rules.
    PROVIDER_RESOLUTION_RULES[provider] = dict(control_mode_resolution or {})
    PROVIDER_UPSCALE_RULES[provider] = dict(control_mode_upscale or {})
    if provider == GROK_PROVIDER:
        for mode in modes:
            CONTROL_MODE_RESOLUTION.pop(mode, None)
            CONTROL_MODE_UPSCALE.pop(mode, None)
        CONTROL_MODE_RESOLUTION.update(dict(control_mode_resolution or {}))
        CONTROL_MODE_UPSCALE.update(dict(control_mode_upscale or {}))


def _resolution_rules(provider: str) -> tuple[Mapping[str, str], Mapping[str, str]]:
    """Return ``(mode -> target resolution, mode -> required upscale)`` for ``provider``."""
    if provider == GROK_PROVIDER:
        return CONTROL_MODE_RESOLUTION, CONTROL_MODE_UPSCALE
    return PROVIDER_RESOLUTION_RULES.get(provider, {}), PROVIDER_UPSCALE_RULES.get(provider, {})


def _resolve_control_mode(contract: dict[str, Any]) -> str | None:
    bp = contract.get("blueprint")
    mode = None
    if isinstance(bp, dict):
        mode = bp.get("control_mode")
    if mode is None:
        mode = contract.get("control_mode")
    return str(mode) if mode is not None else None


def _declared_provider(value: Any) -> str | None:
    """Return a non-empty provider name, or ``None`` when the value is omitted."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_duration(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        duration = float(value)
    except OverflowError as exc:
        raise ValueError("duration_s is invalid") from exc
    return duration if duration == duration and duration not in (float("inf"), float("-inf")) else None


def default_provider_for_omitted(
    blueprint: Any = None,
    control_mode: Any = None,
    duration_s: Any = None,
) -> str:
    """Return the provider for a shot that names none (shared omitted-provider rule).

    ``kling`` (the default video provider), except that a shot whose
    ``control_mode`` only Grok Imagine accepts (``image_to_video`` or
    ``pinned_keyframes``), or whose duration is under the Kling 3 s minimum,
    stays ``grok_imagine`` so older contracts keep working.
    ``blueprint`` is the contract's ``blueprint`` block, or a full contract.
    ``control_mode`` and ``duration_s`` override the values read from it when given.
    """
    if isinstance(blueprint, dict):
        nested = blueprint.get("blueprint")
        if control_mode is None and isinstance(nested, dict):
            control_mode = nested.get("control_mode")
        if control_mode is None:
            control_mode = blueprint.get("control_mode")
        if duration_s is None:
            duration_s = blueprint.get("duration_s")
            if duration_s is None and isinstance(nested, dict):
                duration_s = nested.get("duration_s")
    duration = _as_duration(duration_s)
    if duration is not None and duration < KLING_MIN_DURATION_S:
        return GROK_PROVIDER
    if control_mode is not None and str(control_mode) in LEGACY_GROK_CONTROL_MODES:
        return GROK_PROVIDER
    return DEFAULT_PROVIDER


def resolve_provider(contract: dict[str, Any]) -> str:
    """Return the Skinning provider declared by ``contract``.

    Looks at ``skinning.provider``, then ``blueprint.provider``, then a top-level
    ``provider``; when none is declared, applies :func:`default_provider_for_omitted`.
    """
    for section in ("skinning", "blueprint"):
        block = contract.get(section)
        if isinstance(block, dict):
            declared = _declared_provider(block.get("provider"))
            if declared is not None:
                return declared
    declared = _declared_provider(contract.get("provider"))
    if declared is not None:
        return declared
    return default_provider_for_omitted(
        contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else contract,
        _resolve_control_mode(contract),
        contract.get("duration_s"),
    )


def _known_provider_modes() -> dict[str, tuple[str, ...]]:
    """Merge ``PROVIDER_CONTROL_MODES`` with providers in the SkinProvider registry.

    Entries registered here (via :func:`register_provider_control_modes`) win.
    The registry import is lazy and optional so ingest keeps working without it.
    """
    merged = dict(PROVIDER_CONTROL_MODES)
    try:
        from animepipe.skinning import registry
    except ImportError:
        return merged
    for name in registry.list_skin_providers():
        if name not in merged:
            merged[name] = tuple(registry.get_provider_capabilities(name).supported_control_modes)
    return merged


def _providers_for_mode(control_mode: str, known: dict[str, tuple[str, ...]] | None = None) -> list[str]:
    table = known if known is not None else _known_provider_modes()
    return [name for name, modes in table.items() if control_mode in modes]


def validate_provider_control_mode(
    provider: str, control_mode: str | None
) -> str | None:
    """Return ``None`` when ``control_mode`` is valid for ``provider``, else an error message."""
    known = _known_provider_modes()
    if provider not in known:
        return (
            f"unsupported provider {provider!r}; registered providers: "
            f"{tuple(sorted(known))}"
        )
    supported = known[provider]
    if control_mode in supported:
        return None
    owners = (
        [o for o in _providers_for_mode(control_mode, known) if o != provider]
        if control_mode is not None else []
    )
    if owners:
        return (
            f"control_mode {control_mode!r} is not supported by provider {provider!r} "
            f"(it belongs to provider {', '.join(owners)!r}); "
            f"provider {provider!r} supports: {supported}"
        )
    return (
        f"unsupported or missing control_mode {control_mode!r} for provider {provider!r}; "
        f"supported: {supported}"
    )


def _write_receipt(result: IngestResult, run_dir: Path) -> None:
    receipt = run_dir / RECEIPT_NAME
    result.receipt_path = RECEIPT_NAME
    receipt.write_text(
        json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def ingest_clip(
    contract: dict[str, Any], clip_path: str | Path, run_dir: str | Path
) -> IngestResult:
    """Ingest a ``manual_handoff`` clip return into ``run_dir``.

    Copies the clip to ``run_dir/ingest/<shot_id>_ingested<suffix>`` and writes
    ``run_dir/ingest_receipt.json``. Paths stored in the result and receipt are
    relative to ``run_dir``.
    """
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    clip = Path(clip_path)
    shot_id_raw = contract.get("shot_id")
    shot_id = str(shot_id_raw) if shot_id_raw is not None else None
    result = IngestResult(shot_id=shot_id, passed=False, status="ingest_failed")

    control_mode = _resolve_control_mode(contract)
    result.control_mode = control_mode
    provider = resolve_provider(contract)
    mode_error = validate_provider_control_mode(provider, control_mode)
    if mode_error is not None:
        # Keep the v0 wording for Grok Imagine so existing callers/tests match.
        if provider == GROK_PROVIDER:
            result.errors.append(f"unsupported or missing control_mode {control_mode!r}")
            if control_mode is not None and _providers_for_mode(control_mode):
                result.errors.append(mode_error)
        else:
            result.errors.append(mode_error)
    elif control_mode in _resolution_rules(provider)[0]:
        res_rules, up_rules = _resolution_rules(provider)
        result.target_resolution = res_rules[control_mode]
        result.expected_upscale = up_rules.get(control_mode)
    else:
        result.warnings.append(
            f"no ingest resolution rule for control_mode {control_mode!r} "
            f"(provider {provider!r}); resolution and upscale-parity checks skipped"
        )
    post = contract.get("post") or {}
    upscale = post.get("upscale")
    result.upscale = str(upscale) if upscale is not None else None

    if not clip.is_file():
        result.status = "awaiting_manual_handoff"
        result.errors.append(f"manual clip not found: {clip.name}")
        _write_receipt(result, run_dir)
        return result

    result.clip_sha256 = _sha256_file(clip)
    try:
        info = probe_clip(clip)
    except ValueError as exc:
        result.errors.append(str(exc))
        _write_receipt(result, run_dir)
        return result
    result.codec = info["codec"]
    result.width = info["width"]
    result.height = info["height"]
    result.fps = info["fps"]
    result.duration_s = info["duration_s"]
    if not result.width or not result.height:
        result.errors.append("clip resolution could not be read")
    if not result.duration_s or result.duration_s <= 0:
        result.errors.append("clip duration is missing or <= 0")
    if not result.fps:
        result.errors.append("clip fps could not be read")

    result.clip_resolution_class = classify_resolution(result.width, result.height)

    # Upscale-flag parity: post.upscale must match the control mode's requirement.
    if result.expected_upscale is not None:
        result.upscale_parity = result.upscale == result.expected_upscale
        if not result.upscale_parity:
            result.errors.append(
                f"upscale parity mismatch: control_mode {control_mode!r} requires "
                f"post.upscale {result.expected_upscale!r}, got {result.upscale!r}"
            )

    # Below-target / needs-upscale flags.
    if result.target_resolution is not None and result.width and result.height:
        short, long_ = sorted((result.width, result.height))
        t_short, t_long = RESOLUTION_MIN_SIDES[result.target_resolution]
        result.below_target = short < t_short or long_ < t_long
        if result.below_target:
            result.warnings.append(
                f"clip {result.width}x{result.height} is below target {result.target_resolution}"
            )
        f_short, f_long = RESOLUTION_MIN_SIDES[FINAL_OUTPUT_RESOLUTION]
        clip_below_final = short < f_short or long_ < f_long
        result.needs_upscale = result.upscale == "ffmpeg_lanczos" and clip_below_final
        if result.needs_upscale:
            result.warnings.append("clip needs upscale to 1080p in PostRecipe")
        if result.upscale == "none" and clip_below_final and result.target_resolution == "1080p":
            result.warnings.append("post.upscale is 'none' but clip is below 1080p")

    # Copy into run_dir under a portable relative path.
    safe_shot = "".join(c if (c.isalnum() or c in "_.-") else "_" for c in (shot_id or "shot"))
    dest_dir = run_dir / INGEST_DIR_NAME
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{safe_shot}_ingested{clip.suffix or '.mp4'}"
    if clip.resolve() != dest.resolve():
        shutil.copyfile(clip, dest)
    result.ingested_clip_path = dest.relative_to(run_dir).as_posix()
    if _sha256_file(dest) != result.clip_sha256:
        result.errors.append("ingested copy hash differs from source clip")

    result.passed = not result.errors
    result.status = "ingested_manual_clip" if result.passed else "ingest_flagged"
    _write_receipt(result, run_dir)
    return result


__all__ = [
    "IngestResult",
    "ingest_clip",
    "probe_clip",
    "classify_resolution",
    "RECEIPT_NAME",
    "DEFAULT_PROVIDER",
    "GROK_PROVIDER",
    "default_provider_for_omitted",
    "PROVIDER_CONTROL_MODES",
    "register_provider_control_modes",
    "resolve_provider",
    "validate_provider_control_mode",
]
