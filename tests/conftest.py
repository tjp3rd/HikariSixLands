"""Generate synthetic fixture media and the smoke run on a clean checkout.

Binary media under tests/fixtures/synthetic_3shot/ is not committed. When any
expected input file is missing, regenerate it before tests run. Each pytest session
builds its smoke run in its own temporary directory.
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
FIXTURE_PACK = FIXTURES / "synthetic_3shot"
SMOKE_SHOTS = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SMOKE_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
EXPECTED_SMOKE = (
    Path("dailies/dailies_reel.mp4"),
    Path("dailies/dailies.receipt.json"),
    Path("runs/syn_shot_01_dialogue/post/syn_shot_01_dialogue_post.mp4"),
    Path("runs/receipts/syn_shot_01_dialogue/puppet_2d.receipt.json"),
    Path("keepers/syn_shot_02_bridge_keeper_handoff.json"),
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


def _generate_smoke_run(smoke: Path) -> None:
    contracts = [str(FIXTURE_PACK / name) for name in SMOKE_SHOTS]
    _cli(
        "validate",
        "--beat-sheet", str(FIXTURE_PACK / "beat_sheet.json"),
        "--contracts", *contracts,
        "--check-files",
    )
    for name, shot_id in zip(SMOKE_SHOTS, SMOKE_IDS):
        contract = str(FIXTURE_PACK / name)
        _cli("run", "--contract", contract, "--runs-dir", str(smoke / "runs"))
        # The second pass is the cache-hit invocation. The run report reads cache
        # status from this saved run log, matched to the receipts on disk.
        log = _cli("run", "--contract", contract, "--runs-dir", str(smoke / "runs"))
        log_path = smoke / "runs" / shot_id / "run_log.json"
        log_path.write_text(log, encoding="utf-8")
    posts = [
        str(smoke / "runs" / shot_id / "post" / f"{shot_id}_post.mp4")
        for shot_id in SMOKE_IDS
    ]
    _cli("assemble", "--shots", *posts, "--output-dir", str(smoke / "dailies"))
    _cli(
        "mark-keeper",
        "--shot-id", "syn_shot_02_bridge",
        "--artifact", posts[1],
        "--quote", "Synthetic test keeper",
        "--keepers-dir", str(smoke / "keepers"),
    )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    # Session fixtures run before module fixtures, so check the golden toolchain
    # here, before the session generates synthetic media.
    if item.path.resolve() == ROOT_REPO / "tests" / "test_mvm_golden_regression.py":
        import json

        module = getattr(item, "module", None)
        if module is not None:
            golden = json.loads(module.capture.GOLDEN.read_text(encoding="utf-8"))
            module._check_tools(golden)


@pytest.fixture(scope="session", autouse=True)
def synthetic_3shot_media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if _media_missing():
        subprocess.run([sys.executable, str(SCRIPT)], check=True)
    still_missing = [str(path) for path in EXPECTED_MEDIA if not path.is_file()]
    if still_missing:
        raise FileNotFoundError(
            "synthetic media still missing after generation: " + ", ".join(still_missing)
        )
    # Build once per session, so receipts always come from the current package
    # and another pytest session in the same checkout cannot replace these files.
    smoke = tmp_path_factory.mktemp("smoke_session").resolve() / "v0_smoke_clean"
    _generate_smoke_run(smoke)
    smoke_missing = [str(smoke / path) for path in EXPECTED_SMOKE if not (smoke / path).is_file()]
    if smoke_missing:
        raise FileNotFoundError(
            "synthetic smoke run still missing after generation: " + ", ".join(smoke_missing)
        )
    return smoke


@pytest.fixture(scope="session")
def smoke_run(synthetic_3shot_media: Path) -> Path:
    return synthetic_3shot_media
