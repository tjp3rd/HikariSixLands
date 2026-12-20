"""Generate synthetic fixture media and the smoke run on a clean checkout.

Binary media under tests/fixtures/synthetic_3shot/ and runs/v0_smoke_clean/ is not
committed. When any expected file is missing, regenerate it before tests run.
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


ROOT_REPO = Path(__file__).resolve().parents[1]
SMOKE = ROOT_REPO / "runs" / "v0_smoke_clean"
FIXTURE_PACK = FIXTURES / "synthetic_3shot"
SMOKE_SHOTS = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SMOKE_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
EXPECTED_SMOKE = (
    SMOKE / "dailies" / "dailies_reel.mp4",
    SMOKE / "dailies" / "dailies.receipt.json",
    SMOKE / "runs" / "syn_shot_01_dialogue" / "post" / "syn_shot_01_dialogue_post.mp4",
    SMOKE / "runs" / "receipts" / "syn_shot_01_dialogue" / "puppet_2d.receipt.json",
    SMOKE / "keepers" / "syn_shot_02_bridge_keeper_handoff.json",
)


def _cli(*args: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", *args],
        cwd=str(ROOT_REPO),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def _smoke_missing() -> bool:
    return any(not path.is_file() for path in EXPECTED_SMOKE)


def _generate_smoke_run() -> None:
    import shutil

    if SMOKE.exists():
        shutil.rmtree(SMOKE)
    contracts = [str(FIXTURE_PACK / name) for name in SMOKE_SHOTS]
    _cli(
        "validate",
        "--beat-sheet", str(FIXTURE_PACK / "beat_sheet.json"),
        "--contracts", *contracts,
        "--check-files",
    )
    for name, shot_id in zip(SMOKE_SHOTS, SMOKE_IDS):
        contract = str(FIXTURE_PACK / name)
        _cli("run", "--contract", contract, "--runs-dir", str(SMOKE / "runs"))
        # The second pass is the cache-hit invocation. The run report reads cache
        # status from this saved run log, matched to the receipts on disk.
        log = _cli("run", "--contract", contract, "--runs-dir", str(SMOKE / "runs"))
        log_path = SMOKE / "runs" / shot_id / "run_log.json"
        log_path.write_text(log, encoding="utf-8")
    posts = [
        str(SMOKE / "runs" / shot_id / "post" / f"{shot_id}_post.mp4")
        for shot_id in SMOKE_IDS
    ]
    _cli("assemble", "--shots", *posts, "--output-dir", str(SMOKE / "dailies"))
    _cli(
        "mark-keeper",
        "--shot-id", "syn_shot_02_bridge",
        "--artifact", posts[1],
        "--quote", "Synthetic test keeper",
        "--keepers-dir", str(SMOKE / "keepers"),
    )


@pytest.fixture(scope="session", autouse=True)
def synthetic_3shot_media() -> None:
    if _media_missing():
        subprocess.run([sys.executable, str(SCRIPT)], check=True)
    still_missing = [str(path) for path in EXPECTED_MEDIA if not path.is_file()]
    if still_missing:
        raise FileNotFoundError(
            "synthetic media still missing after generation: " + ", ".join(still_missing)
        )
    # Always rebuild. A leftover smoke run from an earlier package version
    # still has the expected files, but its receipts no longer count as cache hits.
    _generate_smoke_run()
    smoke_missing = [str(path) for path in EXPECTED_SMOKE if not path.is_file()]
    if smoke_missing:
        raise FileNotFoundError(
            "synthetic smoke run still missing after generation: " + ", ".join(smoke_missing)
        )
