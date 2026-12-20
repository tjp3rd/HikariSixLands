"""mark-keeper: pin a LEO-selected Keeper and emit keeper_handoff.json for the Lore Protection Agent -> Lore Verifier gate."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from animepipe.cache.dag_cache import hash_file
from animepipe.ops.gc import validate_durable_path

_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def mark_keeper(shot_id: str, artifact_path: Path, leo_quote: str, keepers_dir: Path) -> dict:
    if not isinstance(leo_quote, str) or not leo_quote.strip():
        raise ValueError("leo_quote must be a non-empty verbatim quote from LEO")
    if not isinstance(shot_id, str) or not _SHOT_ID_RE.match(shot_id):
        raise ValueError(f"invalid shot_id: {shot_id!r}")
    artifact_path = Path(artifact_path)
    keepers_dir = Path(keepers_dir)
    validate_durable_path(keepers_dir)
    if not artifact_path.is_file():
        raise FileNotFoundError(f"artifact not found: {artifact_path}")

    digest = hash_file(artifact_path)
    keepers_dir.mkdir(parents=True, exist_ok=True)
    pinned = keepers_dir / f"{shot_id}_{digest[:12]}{artifact_path.suffix}"
    if pinned.resolve() != artifact_path.resolve():
        shutil.copy2(artifact_path, pinned)
    if hash_file(pinned) != digest:
        raise RuntimeError(f"pinned Keeper copy hash mismatch: {pinned}")

    handoff = {
        "shot_id": shot_id,
        "output_path": str(pinned),
        "sha256": digest,
        "leo_quote": leo_quote,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "target_gate": "Lore Protection Agent -> Lore Verifier",
    }
    (keepers_dir / f"{shot_id}_keeper_handoff.json").write_text(
        json.dumps(handoff, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return handoff
