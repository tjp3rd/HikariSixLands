"""Deterministic dailies index: one Markdown and one self-contained HTML page per run.

build_dailies_index(runs_dir, output_dir) scans StageReceipt files, QA reports and
Keeper handoffs under one run directory and writes dailies.md and dailies.html
into output_dir. Both pages list every shot with its clips, contact sheets, a QA
status badge (PASS / WARN / FAIL) and its Keeper status.

Receipt discovery follows animepipe.ops.run_report:

- StageReceipt files are *.receipt.json objects carrying the canonical receipt
  keys. Files are walked recursively in sorted POSIX path order and symlinks
  are skipped.
- Canonical receipts live at <runs>/receipts/<shot_id>/<stage>.receipt.json (or
  directly in <runs>/receipts/). The runs directory is runs_dir itself, or
  runs_dir/runs when the receipts store is nested there.
- Precedence: for one (shot_id, stage) a canonical receipt always wins over a
  receipt found anywhere else (fallback copies). Among receipts of the same
  rank the first one in sorted POSIX path order wins; later duplicates and
  malformed receipts are listed under skipped_receipts.

Relative output paths in run receipts resolve against the runs directory, then
the receipt folder, then the scanned root. Absolute output paths recorded by
older assemble receipts are relocated into the scanned root by matching a
trailing path suffix, so a moved workspace still resolves. Every path written to
either page, and every path stored in the result, is relative to output_dir
(POSIX separators, ".." allowed). Files outside the scanned root and the output
directory are shown as <external> and never linked.

QA badges: a QA report is a JSON object whose file name contains "qa" (or whose
"command" is "qa") and that carries a boolean "passed". The shot is taken from
its "shot_id" or inferred from its file name or folder. passed=false is FAIL;
passed=true with any non-empty "warnings" list is WARN; otherwise PASS. Without
a QA report the badge comes from the shot's receipts: FAIL when any stage
failed, WARN when a passed stage recorded errors, else PASS.

Keeper status: a shot is a Keeper when <shot_id>_keeper_handoff.json (as written
by animepipe.ops.keeper.mark_keeper) names that shot.

Output is deterministic: no timestamps or absolute paths are written, ordering
is by shot id and path, and files are replaced atomically.
"""

from __future__ import annotations

import html
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import quote


__all__ = [
    "DailiesIndexResult",
    "DailiesShotEntry",
    "build_dailies_index",
]

MARKDOWN_NAME = "dailies.md"
HTML_NAME = "dailies.html"
DEFAULT_TITLE = "animepipe Dailies"

RECEIPT_SUFFIX = ".receipt.json"
RECEIPTS_DIR_NAME = "receipts"
KEEPERS_DIR_NAME = "keepers"
KEEPER_HANDOFF_SUFFIX = "_keeper_handoff.json"
EXTERNAL = "<external>"
KEEPER = "KEEPER"
NOT_KEEPER = "-"
QA_PASS = "PASS"
QA_WARN = "WARN"
QA_FAIL = "FAIL"

_RECEIPT_KEYS = ("shot_id", "stage", "input_hash", "output_paths", "passed", "cost_usd", "timestamp_utc")
_SKIP_DIR_NAMES = {"__pycache__", ".git"}
_VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_CONTACT_RE = re.compile(r"contact[_-]?sheet", re.IGNORECASE)
_QA_NAME_RE = re.compile(r"qa", re.IGNORECASE)


@dataclass(frozen=True)
class DailiesShotEntry:
    """One shot row of the dailies index. All paths are relative to output_dir."""

    shot_id: str
    qa_status: str
    qa_source: str
    keeper_status: str
    keeper_handoff: str | None
    clips: tuple[str, ...]
    contact_sheets: tuple[str, ...]
    stages: tuple[str, ...]
    receipts: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "qa_status": self.qa_status,
            "qa_source": self.qa_source,
            "keeper_status": self.keeper_status,
            "keeper_handoff": self.keeper_handoff,
            "clips": list(self.clips),
            "contact_sheets": list(self.contact_sheets),
            "stages": list(self.stages),
            "receipts": list(self.receipts),
        }


@dataclass(frozen=True)
class DailiesIndexResult:
    """Result of build_dailies_index. All paths are relative to output_dir."""

    title: str
    markdown_path: str
    html_path: str
    shots: tuple[DailiesShotEntry, ...]
    reels: tuple[str, ...]
    skipped_receipts: tuple[str, ...]

    @property
    def shot_count(self) -> int:
        return len(self.shots)

    def counts(self) -> dict[str, int]:
        return {
            "shots": len(self.shots),
            QA_PASS: sum(1 for s in self.shots if s.qa_status == QA_PASS),
            QA_WARN: sum(1 for s in self.shots if s.qa_status == QA_WARN),
            QA_FAIL: sum(1 for s in self.shots if s.qa_status == QA_FAIL),
            "keepers": sum(1 for s in self.shots if s.keeper_status == KEEPER),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "markdown_path": self.markdown_path,
            "html_path": self.html_path,
            "counts": self.counts(),
            "shots": [s.to_dict() for s in self.shots],
            "reels": list(self.reels),
            "skipped_receipts": list(self.skipped_receipts),
        }


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _is_receipt(doc: Any) -> bool:
    return isinstance(doc, dict) and all(k in doc for k in _RECEIPT_KEYS) and isinstance(doc["output_paths"], list)


def _walk_files(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES and not Path(dirpath, d).is_symlink())
        for name in sorted(filenames):
            p = Path(dirpath, name)
            if p.is_file() and not p.is_symlink():
                found.append(p)
    found.sort(key=lambda p: p.relative_to(root).as_posix())
    return found


def _locate_runs_root(root: Path) -> Path:
    """Runs directory holding receipts/ (root itself, or root/runs when nested)."""
    if (root / RECEIPTS_DIR_NAME).is_dir():
        return root
    if (root / "runs" / RECEIPTS_DIR_NAME).is_dir():
        return root / "runs"
    return root


def _runs_dir_for(receipt_path: Path, receipt: dict[str, Any]) -> Path | None:
    parent = receipt_path.parent
    if parent.name == str(receipt.get("shot_id", "")) and parent.parent.name == RECEIPTS_DIR_NAME:
        return parent.parent.parent
    if parent.name == RECEIPTS_DIR_NAME:
        return parent.parent
    return None


def _is_canonical(receipt_path: Path, receipt: dict[str, Any], runs_root: Path) -> bool:
    runs_dir = _runs_dir_for(receipt_path, receipt)
    return runs_dir is not None and runs_dir == runs_root


def _relocate_absolute(p: Path, receipt_path: Path, root: Path) -> Path | None:
    parts = p.parts[1:]
    for base in (receipt_path.parent, root):
        cand = base / p.name
        if cand.is_file():
            return cand
    matches: list[Path] = []
    for depth in range(len(parts), 0, -1):
        suffix = Path(*parts[-depth:])
        matches = [c for c in root.rglob(p.name) if c.is_file() and c.parts[-depth:] == suffix.parts]
        if matches:
            break
    if len(matches) == 1:
        return matches[0]
    if not matches and p.parent.name == receipt_path.parent.name:
        return receipt_path.parent / p.name
    return None


def _resolve_output(raw: Any, receipt_path: Path, receipt: dict[str, Any], root: Path) -> Path | str | None:
    """Resolve a receipt output path to an absolute Path, EXTERNAL, or None if unusable."""
    if not isinstance(raw, str) or not raw:
        return None
    p = Path(raw)
    if p.is_absolute():
        try:
            inside = p.resolve().is_relative_to(root)
        except OSError:
            inside = False
        if inside:
            resolved = p.resolve()
            return resolved if resolved != root else None
        relocated = _relocate_absolute(p, receipt_path, root)
        return relocated.resolve() if relocated is not None else EXTERNAL
    candidates: list[Path] = []
    runs_dir = _runs_dir_for(receipt_path, receipt)
    if runs_dir is not None:
        candidates.append(runs_dir / p)
    candidates.extend([receipt_path.parent / p, root / p])
    if PureWindowsPath(raw).is_absolute() or ".." in p.parts:
        chosen = next((c for c in candidates if c.exists()), None)
        if chosen is None:
            return EXTERNAL
    else:
        chosen = next((c for c in candidates if c.exists()), candidates[0])
    try:
        resolved = chosen.resolve()
    except OSError:
        return EXTERNAL
    if not resolved.is_relative_to(root) or resolved == root:
        return EXTERNAL
    return resolved


def _portable(path: Path, out_root: Path, root: Path, extra: tuple[Path, ...] = ()) -> str:
    """Path relative to the output directory, or EXTERNAL when outside both roots."""
    resolved = path.resolve()
    allowed = [root, out_root, *extra]
    if not any(resolved.is_relative_to(base) for base in allowed):
        return EXTERNAL
    return Path(os.path.relpath(resolved, out_root)).as_posix()


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
def _select_receipts(
    root: Path, runs_root: Path, files: list[Path]
) -> tuple[dict[tuple[str, str], dict[str, Any]], list[str]]:
    chosen: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: list[str] = []
    for canonical_pass in (True, False):
        for path in files:
            if not path.name.endswith(RECEIPT_SUFFIX):
                continue
            doc = _read_json(path)
            rel = path.relative_to(root).as_posix()
            if not _is_receipt(doc):
                if canonical_pass:
                    skipped.append(rel)
                continue
            if _is_canonical(path, doc, runs_root) != canonical_pass:
                continue
            key = (str(doc["shot_id"]), str(doc["stage"]))
            if key in chosen:
                skipped.append(rel)
                continue
            chosen[key] = {"path": path, "doc": doc}
    return chosen, sorted(set(skipped))


def _shot_from_name(path: Path, base: Path, shot_ids: list[str]) -> str | None:
    """Longest known shot id that is a token of the file name or one of its folders."""
    try:
        rel = path.relative_to(base)
    except ValueError:
        return None
    haystacks = [rel.stem, *rel.parts[:-1]]
    best: str | None = None
    for sid in shot_ids:
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(sid)}(?![A-Za-z0-9])")
        if any(h == sid or pattern.search(h) for h in haystacks):
            if best is None or len(sid) > len(best) or (len(sid) == len(best) and sid < best):
                best = sid
    return best


def _has_warnings(value: Any) -> bool:
    if isinstance(value, dict):
        w = value.get("warnings")
        if isinstance(w, list) and w:
            return True
        return any(_has_warnings(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_warnings(v) for v in value)
    return False


def _qa_badge(doc: dict[str, Any]) -> str:
    if doc.get("passed") is False:
        return QA_FAIL
    return QA_WARN if _has_warnings(doc) else QA_PASS


def _is_qa_report(path: Path, doc: Any) -> bool:
    return (
        path.suffix == ".json"
        and isinstance(doc, dict)
        and isinstance(doc.get("passed"), bool)
        and (
            _QA_NAME_RE.search(path.stem) is not None
            or path.parent.name.lower() == "qa"
            or doc.get("command") == "qa"
        )
        and not path.name.endswith(RECEIPT_SUFFIX)
    )


def _keeper_shot(path: Path, doc: Any) -> str | None:
    if not path.name.endswith(KEEPER_HANDOFF_SUFFIX) or not isinstance(doc, dict):
        return None
    sid = doc.get("shot_id")
    if isinstance(sid, str) and sid:
        return sid
    return path.name[: -len(KEEPER_HANDOFF_SUFFIX)] or None


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _md_text(value: str) -> str:
    out = html.escape(value, quote=False)
    for ch in ("\\", "|", "[", "]", "`", "*", "_"):
        out = out.replace(ch, "\\" + ch)
    return out.replace("\n", " ").replace("\r", " ")


def _url(path: str) -> str:
    return quote(path, safe="/-._~")


def _md_links(paths: tuple[str, ...] | list[str]) -> str:
    if not paths:
        return "-"
    parts = []
    for p in paths:
        if p == EXTERNAL:
            parts.append(_md_text(EXTERNAL))
        else:
            parts.append(f"[{_md_text(Path(p).name)}](<{_url(p)}>)")
    return ", ".join(parts)


def _summary(shots: list[DailiesShotEntry]) -> str:
    return (
        f"Shots: {len(shots)} | PASS: {sum(1 for s in shots if s.qa_status == QA_PASS)} | "
        f"WARN: {sum(1 for s in shots if s.qa_status == QA_WARN)} | "
        f"FAIL: {sum(1 for s in shots if s.qa_status == QA_FAIL)} | "
        f"Keepers: {sum(1 for s in shots if s.keeper_status == KEEPER)}"
    )


def _render_md(title: str, shots: list[DailiesShotEntry], reels: list[str], skipped: list[str]) -> str:
    lines = [
        f"# {_md_text(title)}",
        "",
        _summary(shots),
        "",
        "| Shot | QA | Keeper | Clips | Contact Sheets | Stages |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for s in shots:
        keeper = _md_text(s.keeper_status)
        if s.keeper_status == KEEPER and s.keeper_handoff and s.keeper_handoff != EXTERNAL:
            keeper = f"[{KEEPER}](<{_url(s.keeper_handoff)}>)"
        lines.append(
            f"| {_md_text(s.shot_id)} | {s.qa_status} | {keeper} | {_md_links(s.clips)} | "
            f"{_md_links(s.contact_sheets)} | {_md_text(', '.join(s.stages)) or '-'} |"
        )
    if not shots:
        lines.append("| (no shots) | - | - | - | - | - |")
    lines.extend(["", "## Dailies Reel", ""])
    lines.append(_md_links(reels) if reels else "None.")
    if skipped:
        lines.extend(["", "## Skipped or Duplicate Receipts", ""])
        lines.extend(f"- {_md_text(p)}" for p in skipped)
    return "\n".join(lines) + "\n"


_CSS = """
:root { color-scheme: dark; }
body { margin: 0; padding: 24px; background: #0f172a; color: #e2e8f0;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
h1 { color: #f8fafc; margin: 0 0 8px; }
h2 { color: #cbd5e1; margin: 24px 0 8px; font-size: 1.1rem; }
.summary { color: #94a3b8; margin-bottom: 16px; }
table { border-collapse: collapse; width: 100%; background: #1e293b; }
th, td { border: 1px solid #334155; padding: 8px 10px; text-align: left; vertical-align: top; }
th { background: #334155; color: #f1f5f9; }
a { color: #7dd3fc; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-weight: 600;
  font-size: 0.85rem; color: #0f172a; }
.badge-pass { background: #4ade80; }
.badge-warn { background: #fbbf24; }
.badge-fail { background: #f87171; }
.keeper { color: #fde68a; font-weight: 600; }
img.sheet { max-width: 240px; height: auto; display: block; margin-top: 4px;
  border: 1px solid #475569; }
.muted { color: #64748b; }
""".strip()


def _h(value: str) -> str:
    return html.escape(value, quote=True)


def _href(path: str) -> str:
    return _h(_url(path))


def _html_links(paths: tuple[str, ...] | list[str]) -> str:
    if not paths:
        return '<span class="muted">-</span>'
    parts = []
    for p in paths:
        if p == EXTERNAL:
            parts.append(f'<span class="muted">{_h(EXTERNAL)}</span>')
        else:
            parts.append(f'<a href="{_href(p)}">{_h(Path(p).name)}</a>')
    return ", ".join(parts)


def _html_sheets(paths: tuple[str, ...]) -> str:
    if not paths:
        return '<span class="muted">-</span>'
    parts = []
    for p in paths:
        if p == EXTERNAL:
            parts.append(f'<span class="muted">{_h(EXTERNAL)}</span>')
        else:
            name = _h(Path(p).name)
            parts.append(f'<a href="{_href(p)}"><img class="sheet" src="{_href(p)}" alt="{name}"></a>')
    return "".join(parts)


def _render_html(title: str, shots: list[DailiesShotEntry], reels: list[str], skipped: list[str]) -> str:
    t = _h(title)
    out = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{t}</title>",
        "<style>",
        _CSS,
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{t}</h1>",
        f'<p class="summary">{_h(_summary(shots))}</p>',
        "<table>",
        "<thead><tr><th>Shot</th><th>QA</th><th>Keeper</th><th>Clips</th>"
        "<th>Contact Sheets</th><th>Stages</th></tr></thead>",
        "<tbody>",
    ]
    for s in shots:
        badge = f'<span class="badge badge-{s.qa_status.lower()}">{_h(s.qa_status)}</span>'
        if s.keeper_status == KEEPER:
            if s.keeper_handoff and s.keeper_handoff != EXTERNAL:
                keeper = f'<a class="keeper" href="{_href(s.keeper_handoff)}">{KEEPER}</a>'
            else:
                keeper = f'<span class="keeper">{KEEPER}</span>'
        else:
            keeper = '<span class="muted">-</span>'
        stages = _h(", ".join(s.stages)) if s.stages else '<span class="muted">-</span>'
        out.append(
            f"<tr><td>{_h(s.shot_id)}</td><td>{badge}</td><td>{keeper}</td>"
            f"<td>{_html_links(s.clips)}</td><td>{_html_sheets(s.contact_sheets)}</td><td>{stages}</td></tr>"
        )
    if not shots:
        out.append('<tr><td colspan="6" class="muted">No shots found.</td></tr>')
    out.extend(["</tbody>", "</table>", "<h2>Dailies Reel</h2>"])
    reel_html = _html_links(reels) if reels else '<span class="muted">None.</span>'
    out.append(f"<p>{reel_html}</p>")
    if skipped:
        out.append("<h2>Skipped or Duplicate Receipts</h2>")
        out.append("<ul>")
        out.extend(f"<li>{_h(p)}</li>" for p in skipped)
        out.append("</ul>")
    out.extend(["</body>", "</html>", ""])
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def build_dailies_index(
    runs_dir: str | Path, output_dir: str | Path, *, title: str = DEFAULT_TITLE
) -> DailiesIndexResult:
    """Build dailies.md and dailies.html in output_dir from runs_dir.

    Raises NotADirectoryError if runs_dir is not a directory or output_dir
    exists as a file, TypeError if title is not a string.
    """
    root = Path(runs_dir)
    if not root.is_dir():
        raise NotADirectoryError(f"runs_dir is not a directory: {root.name}")
    out = Path(output_dir)
    if out.exists() and not out.is_dir():
        raise NotADirectoryError(f"output_dir is not a directory: {out.name}")
    if not isinstance(title, str):
        raise TypeError("title must be a string")
    root = root.resolve()
    out.mkdir(parents=True, exist_ok=True)
    out_root = out.resolve()

    runs_root = _locate_runs_root(root)
    extra: tuple[Path, ...] = ()
    files = _walk_files(root)
    receipts, skipped = _select_receipts(root, runs_root, files)

    by_shot: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    reels_abs: set[Path | str] = set()
    for (shot_id, stage), rec in receipts.items():
        if stage == "dailies":
            for raw in rec["doc"]["output_paths"]:
                resolved = _resolve_output(raw, rec["path"], rec["doc"], root)
                if resolved is None:
                    continue
                if resolved == EXTERNAL or Path(str(resolved)).suffix.lower() in _VIDEO_SUFFIXES:
                    reels_abs.add(resolved)
            continue
        by_shot.setdefault(shot_id, []).append((stage, rec))

    shot_ids = sorted(by_shot)
    sheets: dict[str, set[Path]] = {sid: set() for sid in shot_ids}
    clips: dict[str, set[Path]] = {sid: set() for sid in shot_ids}
    external_sheets: dict[str, bool] = dict.fromkeys(shot_ids, False)
    external_clips: dict[str, bool] = dict.fromkeys(shot_ids, False)

    # Contact sheets on disk are images whose file name contains "contact_sheet".
    for path in files:
        if path.suffix.lower() in _IMAGE_SUFFIXES and _CONTACT_RE.search(path.stem):
            sid = _shot_from_name(path, root, shot_ids)
            if sid is not None:
                sheets[sid].add(path.resolve())

    stages_of: dict[str, list[str]] = {}
    receipts_of: dict[str, list[str]] = {}
    receipt_badge: dict[str, str] = {}
    for sid in shot_ids:
        items = sorted(by_shot[sid], key=lambda kv: kv[0])
        stages_of[sid] = [stage for stage, _ in items]
        receipts_of[sid] = [_portable(rec["path"], out_root, root, extra) for _, rec in items]
        failed = any(not bool(rec["doc"].get("passed")) for _, rec in items)
        warned = any(isinstance(rec["doc"].get("errors"), list) and rec["doc"]["errors"] for _, rec in items)
        receipt_badge[sid] = QA_FAIL if failed else (QA_WARN if warned else QA_PASS)
        for _, rec in items:
            for raw in rec["doc"]["output_paths"]:
                resolved = _resolve_output(raw, rec["path"], rec["doc"], root)
                if resolved is None:
                    continue
                suffix = Path(raw).suffix.lower() if isinstance(raw, str) else ""
                if resolved == EXTERNAL:
                    if suffix in _VIDEO_SUFFIXES:
                        external_clips[sid] = True
                    elif suffix in _IMAGE_SUFFIXES:
                        external_sheets[sid] = True
                    continue
                target = Path(str(resolved))
                if target.suffix.lower() in _VIDEO_SUFFIXES:
                    clips[sid].add(target)
                elif target.suffix.lower() in _IMAGE_SUFFIXES:
                    sheets[sid].add(target)

    # QA reports and Keeper handoffs. Extra scan roots: the output directory, and
    # the sibling keepers/ folder when runs_dir is a nested runs store.
    scan_files = list(files)
    if out_root != root and not out_root.is_relative_to(root):
        scan_files.extend(_walk_files(out_root))
    if root.name == "runs":
        kd = root.parent / KEEPERS_DIR_NAME
        if kd.is_dir() and not kd.is_symlink():
            extra = (kd.resolve(),)
            scan_files.extend(_walk_files(kd))

    qa: dict[str, tuple[str, str]] = {}
    keepers: dict[str, Path] = {}
    for path in sorted(set(scan_files), key=lambda p: (0 if p.is_relative_to(root) else 1, p.as_posix())):
        if path.suffix != ".json":
            continue
        doc = _read_json(path)
        keeper_sid = _keeper_shot(path, doc)
        if keeper_sid is not None:
            keepers.setdefault(keeper_sid, path)
            continue
        if not _is_qa_report(path, doc):
            continue
        sid = doc.get("shot_id") if isinstance(doc.get("shot_id"), str) else None
        if sid not in by_shot:
            sid = None
            for base in (root, out_root):
                sid = _shot_from_name(path, base, shot_ids)
                if sid is not None:
                    break
        if sid is None or sid in qa:
            continue
        qa[sid] = (_qa_badge(doc), _portable(path, out_root, root, extra))

    def links(paths: set[Path], external: bool) -> tuple[str, ...]:
        rel = sorted({_portable(p, out_root, root, extra) for p in paths})
        if external and EXTERNAL not in rel:
            rel.append(EXTERNAL)
        return tuple(rel)

    entries: list[DailiesShotEntry] = []
    for sid in shot_ids:
        badge, source = qa.get(sid, (receipt_badge[sid], "receipts"))
        handoff = keepers.get(sid)
        entries.append(
            DailiesShotEntry(
                shot_id=sid,
                qa_status=badge,
                qa_source=source,
                keeper_status=KEEPER if handoff is not None else NOT_KEEPER,
                keeper_handoff=_portable(handoff, out_root, root, extra) if handoff is not None else None,
                clips=links(clips[sid], external_clips[sid]),
                contact_sheets=links(sheets[sid], external_sheets[sid]),
                stages=tuple(stages_of[sid]),
                receipts=tuple(receipts_of[sid]),
            )
        )

    reels = sorted({EXTERNAL if r == EXTERNAL else _portable(Path(str(r)), out_root, root, extra) for r in reels_abs})

    _atomic_write(out_root / MARKDOWN_NAME, _render_md(title, entries, reels, skipped))
    _atomic_write(out_root / HTML_NAME, _render_html(title, entries, reels, skipped))

    return DailiesIndexResult(
        title=title,
        markdown_path=MARKDOWN_NAME,
        html_path=HTML_NAME,
        shots=tuple(entries),
        reels=tuple(reels),
        skipped_receipts=tuple(skipped),
    )
