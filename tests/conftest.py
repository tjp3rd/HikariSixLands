"""Generate synthetic fixture media on a clean checkout.

Binary media under tests/fixtures/synthetic_3shot/ is not committed. When any
expected *.png, *.wav, or *.mp4 file is missing, regenerate it before tests run.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ROOT = FIXTURES / "synthetic_3shot"
SCRIPT = FIXTURES / "make_synthetic_3shot.py"

EXPECTED_MEDIA = (
    ROOT / "asset_pack" / "bg_dark_ruins.png",
    ROOT / "asset_pack" / "char_angle_front.png",
    ROOT / "asset_pack" / "char_expr_neutral.png",
    ROOT / "asset_pack" / "char_prop_blade.png",
    ROOT / "asset_pack" / "hero_slash_start.png",
    ROOT / "asset_pack" / "hero_slash_end.png",
    ROOT / "audio" / "shot1_dialogue.wav",
    ROOT / "manual_handoff" / "shot2_bridge_raw.mp4",
)


def _media_missing() -> bool:
    return any(not path.is_file() for path in EXPECTED_MEDIA)


@pytest.fixture(scope="session", autouse=True)
def synthetic_3shot_media() -> None:
    if _media_missing():
        subprocess.run([sys.executable, str(SCRIPT)], check=True)
    still_missing = [str(path) for path in EXPECTED_MEDIA if not path.is_file()]
    if still_missing:
        raise FileNotFoundError(
            "synthetic media still missing after generation: " + ", ".join(still_missing)
        )
