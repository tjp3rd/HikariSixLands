"""Shared SkinProvider defaults for animepipe.

Stdlib only. Imported by ingest, routing, scaffold, project config, and brief
intake so the Kling default and the 3 s Kling floor stay in one place.
"""

from __future__ import annotations

KLING_PROVIDER = "kling"
GROK_PROVIDER = "grok_imagine"
KLING_MIN_DURATION_S = 3.0
DEFAULT_KLING_CONTROL_MODE = "start_end_frame"
DEFAULT_GROK_CONTROL_MODE = "image_to_video"

__all__ = [
    "DEFAULT_GROK_CONTROL_MODE",
    "DEFAULT_KLING_CONTROL_MODE",
    "GROK_PROVIDER",
    "KLING_MIN_DURATION_S",
    "KLING_PROVIDER",
]
