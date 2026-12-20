"""Disk retention: pinned keepers/ and quarantine/, prune closed-run intermediates only."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

FORBIDDEN_DURABLE_DIRS = {"build", "dist", "out", "coverage", "target"}
PINNED_DIRS = {"keepers", "quarantine"}
INTERMEDIATE_DIR_NAMES = {"frames", "intermediates"}
RECEIPTS_DIR_NAME = "receipts"


def validate_durable_path(path: Path) -> None:
    for part in Path(path).parts:
        if part in FORBIDDEN_DURABLE_DIRS:
            raise ValueError(
                f"durable path {path} contains forbidden directory name '{part}' "
                f"(forbidden: {sorted(FORBIDDEN_DURABLE_DIRS)})"
            )


def _dir_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total += p.stat().st_size
    return total


def _is_closed(run_dir: Path) -> bool:
    status_file = run_dir / "run_status.json"
    if not status_file.is_file():
        return False
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("status") == "closed"


def _intermediate_dirs(run_dir: Path) -> list[Path]:
    found: list[Path] = []
    for p in sorted(run_dir.rglob("*")):
        if p.is_symlink() or not p.is_dir():
            continue
        if p.name not in INTERMEDIATE_DIR_NAMES:
            continue
        rel_parts = set(p.relative_to(run_dir).parts)
        if rel_parts & PINNED_DIRS:
            continue
        if any(parent in found for parent in p.parents):
            continue
        found.append(p)
    return found


def run_gc(workspace_root: Path, dry_run: bool = True) -> dict:
    workspace_root = Path(workspace_root)
    runs_dir = workspace_root / "runs"
    eligible: list[Path] = []
    skipped_open: list[str] = []
    closed_runs: list[str] = []
    receipts_store: str | None = None

    if runs_dir.is_dir():
        for run_dir in sorted(p for p in runs_dir.iterdir() if p.is_dir() and not p.is_symlink()):
            if run_dir.name == RECEIPTS_DIR_NAME:
                # runs/receipts is the StageReceipt store, not a shot run; never pruned.
                receipts_store = str(run_dir)
                continue
            if not _is_closed(run_dir):
                skipped_open.append(str(run_dir))
                continue
            closed_runs.append(str(run_dir))
            eligible.extend(_intermediate_dirs(run_dir))

    pinned = [str(workspace_root / d) for d in sorted(PINNED_DIRS) if (workspace_root / d).exists()]
    sizes = {p: _dir_bytes(p) for p in eligible}
    report: dict = {
        "workspace_root": str(workspace_root),
        "dry_run": dry_run,
        "pinned": pinned,
        "closed_runs": closed_runs,
        "skipped_open_runs": skipped_open,
        "receipts_store": receipts_store,
    }
    if dry_run:
        report["would_delete"] = [str(p) for p in eligible]
        report["reclaimable_bytes"] = sum(sizes.values())
        return report

    deleted: list[str] = []
    errors: list[str] = []
    reclaimed = 0
    for p in eligible:
        try:
            shutil.rmtree(p)
            deleted.append(str(p))
            reclaimed += sizes[p]
        except OSError as exc:
            errors.append(f"{p}: {exc}")
    report["deleted"] = deleted
    report["reclaimed_bytes"] = reclaimed
    report["errors"] = errors
    return report
