"""Lore-free Kling AI + animepipe Pipeline Demo builder for fan-core.

Pure standard library, fully offline, zero live network calls, zero spending.
Provides a synthetic "Example Studio" ShotContract -> kling_handoff_spec.json
demonstration covering Kling AI's 4 control modes, 4-rung Fallback Ladder,
14-module deterministic animepipe QA checks, and a clean placeholder slot ready
for an owner-supplied live Kling clip later.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from fan_agent_mvp.hygiene import contains_tier1_private_lore
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = [
    "DEFAULT_DEMO_BASE_URL",
    "DEMO_STUDIO_LABEL",
    "FALLBACK_LADDER_RUNGS",
    "KLING_CONTROL_MODES",
    "QA_MODULE_COUNT",
    "KlingDemoError",
    "build_kling_pipeline_demo_v1",
]

DEFAULT_DEMO_BASE_URL = "https://example.com"
DEMO_STUDIO_LABEL = "Example Studio"
KLING_CONTROL_MODES: tuple[str, ...] = (
    "ref_image",
    "start_end_frame",
    "video_to_video",
    "motion_control",
)
FALLBACK_LADDER_RUNGS: int = 4
QA_MODULE_COUNT: int = 14

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_URL_LEN = 2048


def _has_unsafe_unicode(text: str) -> bool:
    """True for control, format (zero-width/bidi), surrogate or private-use chars."""
    return any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Co", "Cn"} for ch in text)


class KlingDemoError(ValueError):
    """Raised when Kling AI + animepipe pipeline demo inputs are invalid."""


def _validate_base_url(base_url: Any) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise KlingDemoError("base_url must be a non-empty https:// URL")
    cleaned = base_url.strip().rstrip("/")
    if len(cleaned) > _MAX_URL_LEN:
        raise KlingDemoError("base_url exceeds maximum URL length")
    if _CONTROL_RE.search(cleaned) or _has_unsafe_unicode(cleaned):
        raise KlingDemoError("base_url must not contain control, zero-width or bidi characters")
    if any(ch.isspace() for ch in cleaned):
        raise KlingDemoError("base_url must not contain whitespace")
    if "\\" in cleaned:
        raise KlingDemoError("base_url must not contain backslashes")
    if "?" in cleaned or "#" in cleaned:
        raise KlingDemoError("base_url must not contain a query or fragment")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise KlingDemoError("base_url is not a valid URL") from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise KlingDemoError("base_url must use https:// with a hostname")
    if port is not None and not 1 <= port <= 65535:
        raise KlingDemoError("base_url port is out of range")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise KlingDemoError("base_url must not contain credentials")
    try:
        assert_no_secrets(cleaned, field_name="base_url")
    except SchemaError as exc:
        raise KlingDemoError(str(exc)) from exc
    if contains_tier1_private_lore(cleaned):
        raise KlingDemoError("base_url must not contain private lore terms")
    return cleaned


def _control_modes_spec() -> list[dict[str, Any]]:
    return [
        {
            "mode": "ref_image",
            "label": "Reference Image Anchor",
            "summary": "Locks character silhouette and costume palette to a cleared keyframe.",
            "sample_params": {
                "ref_image_slot": "assets/example-studio/keyframe_001.png",
                "identity_weight": 0.85,
                "cfg_scale": 0.5,
                "duration_sec": 5,
            },
            "dry_run": True,
            "allow_paid": False,
            "auto_post": False,
        },
        {
            "mode": "start_end_frame",
            "label": "Start / End Frame Bridge",
            "summary": "Interpolates deterministic motion between cleared start/end keyframes.",
            "sample_params": {
                "start_frame_slot": "assets/example-studio/shot_001_start.png",
                "end_frame_slot": "assets/example-studio/shot_001_end.png",
                "motion_smoothness": 0.75,
                "duration_sec": 5,
            },
            "dry_run": True,
            "allow_paid": False,
            "auto_post": False,
        },
        {
            "mode": "video_to_video",
            "label": "Video-to-Video Restyle",
            "summary": "Transfers timing from a local 2D animatic guide into the target look.",
            "sample_params": {
                "guide_video_slot": "assets/example-studio/animatic_guide_001.mp4",
                "structure_adherence": 0.8,
                "denoise_strength": 0.45,
                "duration_sec": 5,
            },
            "dry_run": True,
            "allow_paid": False,
            "auto_post": False,
        },
        {
            "mode": "motion_control",
            "label": "Motion Control Camera & Trajectory",
            "summary": "Applies explicit camera path and subject vectors from ShotContract.",
            "sample_params": {
                "camera_trajectory": "slow_push_in_12deg",
                "motion_brush_regions": 2,
                "fps": 24,
                "duration_sec": 5,
            },
            "dry_run": True,
            "allow_paid": False,
            "auto_post": False,
        },
    ]


def _fallback_ladder_spec() -> list[dict[str, Any]]:
    return [
        {
            "rung": 1,
            "name": "Primary Control Pass",
            "control_modes": ["ref_image", "motion_control"],
            "trigger": "Default ShotContract handoff under deterministic seed & prompt lock",
            "cost_tier": "dry_run_preview",
        },
        {
            "rung": 2,
            "name": "Start/End Keyframe Lock",
            "control_modes": ["start_end_frame"],
            "trigger": "Fallback if Rung 1 fails temporal coherence or drift threshold",
            "cost_tier": "dry_run_preview",
        },
        {
            "rung": 3,
            "name": "Animatic Video-to-Video Guided Pass",
            "control_modes": ["video_to_video"],
            "trigger": "Fallback if Rung 2 fails pose geometry or framing lock",
            "cost_tier": "dry_run_preview",
        },
        {
            "rung": 4,
            "name": "Deterministic Local Blueprint Safety Render",
            "control_modes": ["local_animatic_blueprint"],
            "trigger": "Fail-closed $0 local animepipe render if generative passes miss QA",
            "cost_tier": "$0_local_stdlib_ffmpeg",
        },
    ]


def _qa_modules_spec() -> list[dict[str, Any]]:
    specs: tuple[tuple[str, str, str, str], ...] = (
        ("qa-01", "ShotContract Schema Validation", "contract", "100% strict schema pass"),
        ("qa-02", "AssetPack SHA-256 Integrity", "integrity", "0 hash mismatches"),
        ("qa-03", "Resolution & Aspect Ratio Lock", "geometry", "1920x1080 exact (16:9)"),
        ("qa-04", "Frame Rate & Cadence Check", "timing", "24.0 fps constant"),
        ("qa-05", "Duration Tolerance Gate", "timing", "5.0s +/- 0.04s"),
        ("qa-06", "Color Space & Grade Consistency", "color", "Rec.709 deltaE <= 3.0"),
        ("qa-07", "Black / Frozen Frame Detector", "continuity", "0 frozen runs > 3 frames"),
        ("qa-08", "Temporal Flicker & Luma Stability", "continuity", "luma jitter <= 4.0%"),
        ("qa-09", "Silhouette & Identity Anchor Score", "identity", "cosine similarity >= 0.82"),
        ("qa-10", "Camera Trajectory Alignment", "motion", "path error <= 6.0%"),
        ("qa-11", "Audio Stem 48kHz / LUFS Gate", "audio", "48 kHz WAV, -14 LUFS +/- 1.0"),
        ("qa-12", "Caption & Safe-Area Margin Check", "delivery", "inside 90% title-safe box"),
        ("qa-13", "Four-Gate Rights & AI Disclosure", "governance", "4/4 gates + AI label"),
        ("qa-14", "Hygiene & Zero-Secret Export Gate", "security", "0 leaks, 0 forbidden terms"),
    )
    return [
        {
            "module_id": module_id,
            "name": name,
            "category": category,
            "threshold": threshold,
            "status": "ready_dry_run",
            "blocking": True,
        }
        for module_id, name, category, threshold in specs
    ]


def build_kling_pipeline_demo_v1(*, base_url: str = DEFAULT_DEMO_BASE_URL) -> dict[str, Any]:
    """Build the deterministic, lore-free Kling AI + animepipe Pipeline Demo v1 payload."""
    clean_base = _validate_base_url(base_url)
    qa_checks = _qa_modules_spec()
    control_modes = _control_modes_spec()
    fallback_ladder = _fallback_ladder_spec()
    payload: dict[str, Any] = {
        "schema_version": "kling-pipeline-demo.v1",
        "studio": DEMO_STUDIO_LABEL,
        "pipeline": "animepipe",
        "dry_run": True,
        "allow_paid": False,
        "auto_post": False,
        "estimated_cost_usd": 0.0,
        "endpoint": f"{clean_base}/v1/pipeline-demo",
        "shot_contract": {
            "schema_version": "shot-contract.v1",
            "shot_id": "example-shot-001",
            "scene_id": "example-scene-01",
            "studio": DEMO_STUDIO_LABEL,
            "title": "Example Studio — Lantern Courtyard Establishing Shot",
            "duration_sec": 5.0,
            "fps": 24,
            "resolution": "1920x1080",
            "aspect_ratio": "16:9",
            "style_preset": "dark_fantasy_cel_demo",
            "camera_motion": "slow_push_in_12deg",
            "ai_disclosure": True,
            "allow_paid": False,
            "auto_post": False,
        },
        "kling_handoff_spec": {
            "spec_file": "kling_handoff_spec.json",
            "provider": "Kling AI",
            "control_modes": control_modes,
            "control_mode_names": [item["mode"] for item in control_modes],
            "fallback_ladder": fallback_ladder,
            "fallback_rung_count": len(fallback_ladder),
            "qa_checks": qa_checks,
            "qa_module_count": len(qa_checks),
            "allow_paid": False,
            "auto_post": False,
        },
        "live_clip_slot": {
            "status": "awaiting_owner_kling_clip",
            "clip_url": None,
            "poster_url": None,
            "ready_for_owner_drop_in": True,
            "notes": (
                "Placeholder slot reserved for an owner-approved live Kling AI clip "
                "after the engineering pass completes."
            ),
        },
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    payload["etag"] = hashlib.sha256(canonical).hexdigest()[:32]
    return payload
