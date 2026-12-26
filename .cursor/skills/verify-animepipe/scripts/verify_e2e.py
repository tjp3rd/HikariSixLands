#!/usr/bin/env python3
"""$0 dry-run end-to-end verification loop for animepipe.

Subcommands:
  doctor                          read-only environment and guardrail check
  run-e2e --run-id ID [--keep-ws] drive the real 5-stage chain and write evidence
  cleanup --run-id ID             remove scratch ws, keep evidence

Isolation: every run owns /tmp/animepipe-verify-<run_id>/{ws,evidence}.
Scratch state lives in ws; proof artifacts live in evidence and survive cleanup.
No network access and no paid calls are made; the MCP stage runs under a Python
audit hook that records any socket, DNS, or URL-open event.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
FIXTURE_REL = Path("tests") / "fixtures" / "synthetic_3shot"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
TMP_ROOT = Path("/tmp")
KLING_MODEL = "kling-4.5-preview"
COMMAND_TIMEOUT_S = 600
NETWORK_AUDIT_EVENTS = (
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.sendto",
    "urllib.Request",
    "http.client.connect",
    "http.client.send",
)

AUDIT_LAUNCHER = '''"""Audit-hook launcher: records network-related audit events, then runs a module."""
import json
import runpy
import sys

log_path = sys.argv[1]
module = sys.argv[2]
sys.argv = [module] + sys.argv[3:]
events = []


def _hook(event, args):
    if event.startswith(("socket.", "urllib.", "http.client")):
        events.append(event)


sys.addaudithook(_hook)
code = 0
try:
    runpy.run_module(module, run_name="__main__", alter_sys=True)
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
finally:
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(events, fh)
sys.exit(code)
'''


class VerifyError(Exception):
    """A verification stage failed."""


def _run_root(run_id: str) -> Path:
    if not RUN_ID_RE.fullmatch(run_id):
        raise VerifyError("run-id must match [A-Za-z0-9][A-Za-z0-9_-]{0,63}")
    return TMP_ROOT / f"animepipe-verify-{run_id}"


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


EVIDENCE_WS: Path | None = None


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if EVIDENCE_WS is not None and "evidence" in path.parts:
        payload = _portable_obj(payload, EVIDENCE_WS)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _portable(text: str, ws: Path) -> str:
    return text.replace(str(ws), "<ws>")


def _portable_obj(value: Any, ws: Path) -> Any:
    """Recursively replace scratch-workspace paths inside JSON-like data."""
    if isinstance(value, str):
        return _portable(value, ws)
    if isinstance(value, list):
        return [_portable_obj(v, ws) for v in value]
    if isinstance(value, dict):
        return {k: _portable_obj(v, ws) for k, v in value.items()}
    return value


class Runner:
    """Runs child processes, records every started PID, and logs transcripts."""

    def __init__(self, ws: Path) -> None:
        self.ws = ws
        self.pids: list[int] = []
        self.transcripts: list[dict[str, Any]] = []

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        stdin_text: str | None = None,
        label: str,
    ) -> dict[str, Any]:
        started = time.monotonic()
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=_child_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.pids.append(proc.pid)
        self._save_pids()
        try:
            out, err = proc.communicate(stdin_text, timeout=COMMAND_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            raise VerifyError(f"{label}: timed out after {COMMAND_TIMEOUT_S}s") from None
        record = {
            "label": label,
            "command": [_portable(a, self.ws) for a in argv],
            "cwd": _portable(str(cwd), self.ws),
            "exit_code": proc.returncode,
            "stdout": _portable(out, self.ws),
            "stderr": _portable(err, self.ws),
            "elapsed_s": round(time.monotonic() - started, 3),
            "pid": proc.pid,
        }
        if stdin_text is not None:
            record["stdin"] = _portable(stdin_text, self.ws)
        self.transcripts.append(record)
        return record

    def _save_pids(self) -> None:
        _write_json(self.ws / "pids.json", {"pids": self.pids})


def _cli(args: list[str]) -> list[str]:
    return [sys.executable, "-B", "-m", "animepipe.cli", "--json", *args]


def _parse_json_stdout(record: dict[str, Any]) -> Any:
    try:
        return json.loads(record["stdout"])
    except json.JSONDecodeError as exc:
        raise VerifyError(f"{record['label']}: stdout is not JSON ({exc})") from None


def _ffprobe(runner: Runner, path: Path, cwd: Path, label: str) -> dict[str, Any]:
    rec = runner.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,format_name:stream=index,codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        cwd=cwd,
        label=label,
    )
    if rec["exit_code"] != 0:
        raise VerifyError(f"{label}: ffprobe exit {rec['exit_code']}")
    probe = _parse_json_stdout(rec)
    streams = probe.get("streams", [])
    fmt = probe.get("format", {})
    return {
        "path": _portable(str(path), runner.ws),
        "bytes": path.stat().st_size,
        "duration_s": float(fmt.get("duration", 0.0)),
        "video_streams": [s for s in streams if s.get("codec_type") == "video"],
        "audio_streams": [s for s in streams if s.get("codec_type") == "audio"],
        "raw": probe,
    }


# --------------------------------------------------------------------------- #
# Doctor
# --------------------------------------------------------------------------- #


def doctor() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": bool(ok), "required": required, "detail": detail})

    add("python_version", sys.version_info >= (3, 11), sys.version.split()[0])
    add("dont_write_bytecode", sys.dont_write_bytecode, f"sys.dont_write_bytecode={sys.dont_write_bytecode}")
    sys.path.insert(0, str(REPO_ROOT))
    try:
        import animepipe

        add("animepipe_importable", True, f"animepipe {getattr(animepipe, '__version__', 'unknown')}")
    except Exception as exc:  # report, do not crash the doctor
        add("animepipe_importable", False, f"{type(exc).__name__}: {exc}")
    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        add(f"{tool}_present", found is not None, found or "not on PATH")
    fixture = REPO_ROOT / FIXTURE_REL
    missing = [f for f in (*SHOT_FILES, "beat_sheet.json") if not (fixture / f).is_file()]
    add("synthetic_fixture_present", not missing, f"{FIXTURE_REL}: missing={missing}")
    try:
        from animepipe.connectors.kling_paid import models as km

        cfg = km.KlingPaidConfig()
        ok = cfg.allow_paid is False and cfg.allow_live_calls is False and cfg.dry_run is True
        add(
            "kling_paid_defaults_unpaid",
            ok,
            f"allow_paid={cfg.allow_paid}, allow_live_calls={cfg.allow_live_calls}, dry_run={cfg.dry_run}",
        )
    except Exception as exc:
        add("kling_paid_defaults_unpaid", False, f"{type(exc).__name__}: {exc}")
    cli = subprocess.run(
        _cli(["doctor"]),
        cwd=str(REPO_ROOT),
        env=_child_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    try:
        cli_doc = json.loads(cli.stdout)
    except json.JSONDecodeError:
        cli_doc = {}
    add("cli_doctor", cli.returncode == 0 and cli_doc.get("passed") is True, f"exit={cli.returncode}")
    git_dir = (REPO_ROOT / ".git").exists()
    add("git_checkout", git_dir, "git metadata present" if git_dir else "not a git checkout (informational)", False)
    caches = sorted(
        str(p.relative_to(REPO_ROOT))
        for name in ("__pycache__", ".pytest_cache", ".ruff_cache")
        for p in REPO_ROOT.rglob(name)
        if p.is_dir()
    )
    add("no_cache_dirs", not caches, f"cache dirs: {caches}", False)
    passed = all(c["ok"] for c in checks if c["required"])
    return {
        "stage": "doctor",
        "passed": passed,
        "checks": checks,
        "cli_doctor": cli_doc,
        "repo_root": "<repo>",
    }


# --------------------------------------------------------------------------- #
# Stages
# --------------------------------------------------------------------------- #


def stage_script_to_contract(runner: Runner, ws: Path, evidence: Path) -> dict[str, Any]:
    fixture_src = REPO_ROOT / FIXTURE_REL
    fixture = ws / "synthetic_3shot"
    shutil.copytree(fixture_src, fixture)
    contracts = [f"synthetic_3shot/{name}" for name in SHOT_FILES]
    validate = runner.run(
        _cli(["validate", "--contracts", *contracts, "--beat-sheet", "synthetic_3shot/beat_sheet.json", "--check-files"]),
        cwd=ws,
        label="validate",
    )
    validate_doc = _parse_json_stdout(validate)
    runs: list[dict[str, Any]] = []
    for name, shot_id in zip(SHOT_FILES, SHOT_IDS, strict=True):
        rec = runner.run(
            _cli(["run", "--contract", f"synthetic_3shot/{name}", "--runs-dir", "runs"]),
            cwd=ws,
            label=f"run {shot_id}",
        )
        doc = _parse_json_stdout(rec)
        runs.append(
            {
                "shot_id": shot_id,
                "exit_code": rec["exit_code"],
                "passed": doc.get("passed"),
                "effective_route": doc.get("effective_route"),
                "cost_usd": doc.get("cost_usd"),
                "final_output": _portable(str(doc.get("final_output")), ws),
                "receipt_stages": [r.get("stage") for r in doc.get("receipts", [])],
                "budget_allow_paid": _read_json(fixture / name).get("budget", {}).get("allow_paid"),
            }
        )
    ledger = runner.run(_cli(["cost-ledger", "--run-dir", "runs"]), cwd=ws, label="cost-ledger")
    ledger_doc = _parse_json_stdout(ledger)
    receipts = sorted(str(p.relative_to(ws)) for p in (ws / "runs" / "receipts").rglob("*.receipt.json"))
    posts = [ws / "runs" / s / "post" / f"{s}_post.mp4" for s in SHOT_IDS]
    checks = {
        "validate_exit_0": validate["exit_code"] == 0 and validate_doc.get("passed") is True,
        "all_contracts_passed": all(c.get("passed") for c in validate_doc.get("contracts", []))
        and len(validate_doc.get("contracts", [])) == 3,
        "beat_sheet_passed": validate_doc.get("beat_sheet", {}).get("passed") is True,
        "all_runs_exit_0": all(r["exit_code"] == 0 and r["passed"] is True for r in runs),
        "all_runs_cost_zero": all(r["cost_usd"] == 0.0 for r in runs),
        "contracts_allow_paid_false": all(r["budget_allow_paid"] is False for r in runs),
        "post_outputs_exist": all(p.is_file() and p.stat().st_size > 0 for p in posts),
        "receipts_written": len(receipts) >= 6,
        "cost_ledger_zero": ledger["exit_code"] == 0
        and ledger_doc.get("allow_paid") is False
        and ledger_doc.get("total_actual_usd") == 0.0,
    }
    result = {
        "stage": "01_script_to_contract",
        "passed": all(checks.values()),
        "checks": checks,
        "validate": validate_doc,
        "runs": runs,
        "receipts": receipts,
        "cost_ledger": ledger_doc,
        "commands": [t for t in runner.transcripts if t["label"] in {"validate", "cost-ledger"} or t["label"].startswith("run ")],
    }
    _write_json(evidence / "02_cli_run.json", result)
    return result


def _derive_kling_contract(ws: Path) -> tuple[Path, Path, Path]:
    """Derive a Kling 4.5 compile contract from the synthetic bridge fixture.

    The synthetic bridge shot is 1.5 s with control_mode pinned_keyframes, which the
    Kling structured compiler rejects (Kling 4.5 duration range is [3, 45] and
    pinned_keyframes is not a Kling control mode). The derived copy keeps the
    fixture's synthetic content and changes only those provider fields, the
    duration, and the beat label that hard-codes '1.5s'.
    """
    src = ws / "synthetic_3shot"
    contract = _read_json(src / "shot_02_bridge.json")
    contract["duration_s"] = 6.0
    contract["blueprint"]["provider"] = "kling"
    contract["blueprint"]["model"] = KLING_MODEL
    contract["blueprint"]["control_mode"] = "start_end_frame"
    contract_path = ws / "kling45" / "kling45_contract.json"
    _write_json(contract_path, contract)

    beats = _read_json(src / "beat_sheet.json")
    for beat in beats["beats"]:
        if beat.get("shot_id") == "syn_shot_02_bridge":
            beat["label"] = "action gap bridge"
    beats_path = ws / "kling45" / "kling45_beats.json"
    _write_json(beats_path, beats)

    negative = dict(contract)
    negative["blueprint"] = dict(contract["blueprint"])
    negative["blueprint"]["prompt"] = re.sub(
        r",?\s*locked camera", "", str(contract["blueprint"]["prompt"]), flags=re.IGNORECASE
    )
    negative_path = ws / "kling45" / "kling45_negative_contract.json"
    _write_json(negative_path, negative)
    three = {
        "beat_sheet_id": "bs_syn_verify_three_beat",
        "beats": [
            {"beat_id": f"b{i}", "shot_id": "syn_shot_02_bridge", "label": label}
            for i, label in enumerate(("Approach", "Clash", "Settle"))
        ],
    }
    three_path = ws / "kling45" / "kling45_three_beats.json"
    _write_json(three_path, three)
    return contract_path, beats_path, negative_path


def stage_prompt_lint(runner: Runner, ws: Path, evidence: Path) -> dict[str, Any]:
    sys.path.insert(0, str(REPO_ROOT))
    from animepipe.skinning.preroll_lint import prompt_telemetry, run_preroll_lint
    from animepipe.skinning.prompt_compiler import compile_structured_prompt, lint_prompt, normalize_prompt_text

    contract_path, beats_path, negative_path = _derive_kling_contract(ws)
    rec = runner.run(
        _cli(
            [
                "prompt-compile",
                "--contract",
                "kling45/kling45_contract.json",
                "--beat-sheet",
                "kling45/kling45_beats.json",
                "--asset-pack",
                "synthetic_3shot/asset_pack/sheet.json",
                "--provider",
                "kling",
                "--model",
                KLING_MODEL,
                "--structured",
            ]
        ),
        cwd=ws,
        label="prompt-compile",
    )
    compiled = _parse_json_stdout(rec)
    prompt = compiled.get("prompt", "")
    (evidence / "03_compiled_prompt.txt").write_text(prompt, encoding="utf-8")
    contract = _read_json(contract_path)
    preroll = run_preroll_lint(prompt, contract, model=KLING_MODEL).to_dict()
    telemetry = prompt_telemetry(prompt)
    raw_lint = lint_prompt(prompt, provider="kling", model=KLING_MODEL, profile="structured").to_dict()
    norm_lint = lint_prompt(
        normalize_prompt_text(prompt), provider="kling", model=KLING_MODEL, profile="structured"
    ).to_dict()

    # Negative probe 1: 3 timed beats with every camera cue stripped.
    neg_contract = _read_json(negative_path)
    three = _read_json(ws / "kling45" / "kling45_three_beats.json")
    neg = compile_structured_prompt(
        neg_contract, beat_sheet=three, provider="kling", model=KLING_MODEL, strict=False
    )
    neg_report = run_preroll_lint(neg.prompt, neg_contract, model=KLING_MODEL).to_dict()
    (evidence / "03_negative_no_camera_prompt.txt").write_text(neg.prompt, encoding="utf-8")
    neg_codes = [f["code"] for f in neg_report["findings"]]

    # Negative probe 2: over-budget prompt for the structured Kling 4.5 profile.
    over = prompt + "\n" + ("stone " * 12000)
    over_lint = lint_prompt(over, provider="kling", model=KLING_MODEL, profile="structured").to_dict()
    over_codes = [i["code"] for i in over_lint["issues"]]

    checks = {
        "prompt_compile_exit_0": rec["exit_code"] == 0 and compiled.get("passed") is True,
        "model_is_kling_45": compiled.get("model") == KLING_MODEL,
        "preroll_zero_fails": preroll["fail_count"] == 0,
        "preroll_zero_warns": preroll["warn_count"] == 0,
        "camera_cues_present": telemetry["camera_cue_count"] > 0,
        "within_budget": norm_lint["char_count"] <= norm_lint["max_chars"],
        "lint_prompt_no_errors": not [i for i in raw_lint["issues"] if i["severity"] == "error"],
        "normalized_lint_clean": norm_lint["issues"] == [],
        "negative_camera_caught": "PREROLL_20_CAMERA_CUE_COVERAGE" in neg_codes
        and neg_report["telemetry"]["timed_beat_count"] == 3
        and neg_report["telemetry"]["camera_cue_count"] == 0,
        "negative_over_budget_caught": "prompt_too_long" in over_codes and over_lint["passed"] is False,
    }
    result = {
        "stage": "02_prompt_compile_and_preroll_lint",
        "passed": all(checks.values()),
        "checks": checks,
        "derivation": {
            "source_contract": "tests/fixtures/synthetic_3shot/shot_02_bridge.json",
            "changes": {
                "duration_s": [1.5, 6.0],
                "blueprint.provider": "kling",
                "blueprint.model": KLING_MODEL,
                "blueprint.control_mode": ["pinned_keyframes", "start_end_frame"],
                "beat label": ["1.5s action gap bridge", "action gap bridge"],
            },
        },
        "compiled": {k: v for k, v in compiled.items() if k != "prompt"},
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "preroll_lint": preroll,
        "prompt_telemetry": telemetry,
        "lint_prompt_raw": raw_lint,
        "lint_prompt_raw_note": (
            "lint_prompt flags 'not_normalized' on any multi-line structured prompt because block "
            "newlines are layout, not content; lint_prompt_normalized checks the same text after "
            "normalize_prompt_text."
        ),
        "lint_prompt_normalized": norm_lint,
        "negative_stripped_camera": {
            "expected_code": "PREROLL_20_CAMERA_CUE_COVERAGE",
            "report": neg_report,
        },
        "negative_over_budget": {
            "expected_code": "prompt_too_long",
            "char_count": len(over),
            "report": over_lint,
        },
        "commands": [rec],
    }
    _write_json(evidence / "03_prompt_lint.json", result)
    return result


def stage_mcp_dry_run(runner: Runner, ws: Path, evidence: Path, prompt: str) -> dict[str, Any]:
    launcher = ws / "audit_launcher.py"
    launcher.write_text(AUDIT_LAUNCHER, encoding="utf-8")
    audit_log = ws / "mcp_audit_events.json"
    flat_prompt = " ".join(prompt.split())
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "verify-animepipe", "version": "0.1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kling_paid_status", "arguments": {}}},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "kling_paid_dry_run",
                "arguments": {
                    "request": {
                        "job_id": "verify_dry_run_001",
                        "kind": "text_to_video",
                        "prompt": flat_prompt,
                        "duration_s": 5,
                        "aspect_ratio": "16:9",
                    }
                },
            },
        },
    ]
    stdin_text = "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in requests)
    (evidence / "04_mcp_requests.jsonl").write_text(stdin_text, encoding="utf-8")
    rec = runner.run(
        [
            sys.executable,
            "-B",
            str(launcher),
            str(audit_log),
            "animepipe.connectors.kling_paid.server",
        ],
        cwd=ws,
        stdin_text=stdin_text,
        label="mcp stdio (audit-hook launcher)",
    )
    (evidence / "04_mcp_responses.jsonl").write_text(rec["stdout"], encoding="utf-8")
    responses = [json.loads(line) for line in rec["stdout"].splitlines() if line.strip()]
    by_id = {r.get("id"): r for r in responses}
    audit_events = _read_json(audit_log) if audit_log.is_file() else None

    def tool_payload(msg_id: int) -> dict[str, Any]:
        msg = by_id.get(msg_id, {})
        content = msg.get("result", {}).get("content", [])
        if not content:
            return {}
        return json.loads(content[0]["text"])

    status = tool_payload(3)
    dry = tool_payload(4)
    tools = [t.get("name") for t in by_id.get(2, {}).get("result", {}).get("tools", [])]
    plan = dry.get("plan", {})
    receipt = dry.get("receipt", {})
    network_events = [e for e in (audit_events or []) if e in NETWORK_AUDIT_EVENTS or e.startswith("socket.")]
    checks = {
        "server_exit_0_on_eof": rec["exit_code"] == 0,
        "stderr_empty": rec["stderr"].strip() == "",
        "initialize_ok": by_id.get(1, {}).get("result", {}).get("serverInfo", {}).get("name") == "animepipe-kling-paid",
        "tools_listed": "kling_paid_dry_run" in tools and "kling_paid_status" in tools,
        "status_allow_paid_false": status.get("allow_paid") is False,
        "status_allow_live_calls_false": status.get("allow_live_calls") is False,
        "status_dry_run_true": status.get("dry_run") is True,
        "dry_run_would_dispatch_false": dry.get("would_dispatch") is False,
        "dry_run_network_called_false": plan.get("network_called") is False and receipt.get("network_called") is False,
        "dry_run_cost_zero": plan.get("cost_usd") == 0.0 and receipt.get("cost_usd") == 0.0,
        "dry_run_carries_compiled_prompt": plan.get("payload", {}).get("prompt") == flat_prompt,
        "audit_hook_recorded": audit_events is not None,
        "zero_network_audit_events": audit_events is not None and network_events == [],
    }
    result = {
        "stage": "03_plugin_payload_dry_run_mcp_stdio",
        "passed": all(checks.values()),
        "checks": checks,
        "equivalent_raw_command": "python -B -m animepipe.connectors.kling_paid.server < requests.jsonl",
        "audit_launcher_note": (
            "The launcher installs a sys.addaudithook recorder and then executes the unchanged "
            "animepipe.connectors.kling_paid.server module as __main__ over the same stdin/stdout."
        ),
        "requests": requests,
        "responses": responses,
        "status_payload": status,
        "dry_run_payload": dry,
        "audit_events": audit_events,
        "network_audit_events": network_events,
        "exit_code": rec["exit_code"],
        "commands": [rec],
    }
    _write_json(evidence / "04_mcp_dryrun.json", result)
    return result


def stage_timeline(runner: Runner, ws: Path, evidence: Path) -> dict[str, Any]:
    posts = [f"runs/{s}/post/{s}_post.mp4" for s in SHOT_IDS]
    assemble = runner.run(
        _cli(["assemble", "--shots", *posts, "--output-dir", "assembled"]), cwd=ws, label="assemble"
    )
    assemble_doc = _parse_json_stdout(assemble)
    sequence = _read_json(ws / "assembled" / "sequence.json") if (ws / "assembled" / "sequence.json").is_file() else {}
    cuts = []
    for entry in sequence.get("sequence", []):
        shot_id = entry["meta"]["shot_id"]
        cuts.append(
            {
                "shot_id": shot_id,
                "record_in_s": entry["start_s"],
                "record_out_s": round(entry["start_s"] + entry["duration_s"], 6),
                "media_path": f"runs/{shot_id}/post/{shot_id}_post.mp4",
            }
        )
    _write_json(ws / "assembled" / "cuts.json", {"cuts": cuts})
    edl = runner.run(
        _cli(["edl", "--sequence", "assembled/cuts.json", "--output", "assembled/timeline.otio", "--format", "otio"]),
        cwd=ws,
        label="edl otio",
    )
    edl_doc = _parse_json_stdout(edl) if edl["stdout"].strip() else {}
    otio_path = ws / "assembled" / "timeline.otio"
    otio = _read_json(otio_path) if otio_path.is_file() else {}
    tracks = otio.get("tracks", {}).get("children", []) if isinstance(otio, dict) else []
    clips = [c for t in tracks for c in t.get("children", []) if c.get("OTIO_SCHEMA", "").startswith("Clip")]
    clip_frames = [c.get("source_range", {}).get("duration", {}).get("value", 0) for c in clips]
    clip_rates = [c.get("source_range", {}).get("duration", {}).get("rate", 0) for c in clips]
    otio_duration = sum(f / r for f, r in zip(clip_frames, clip_rates, strict=True) if r)

    reel = _ffprobe(runner, ws / "assembled" / "dailies_reel.mp4", ws, "ffprobe dailies_reel")
    shot_probes = [_ffprobe(runner, ws / p, ws, f"ffprobe {p}") for p in posts]
    wav = _ffprobe(runner, ws / "synthetic_3shot" / "audio" / "shot1_dialogue.wav", ws, "ffprobe shot1_dialogue.wav")
    shot_sum = sum(p["duration_s"] for p in shot_probes)
    seq_sum = sum(e["duration_s"] for e in sequence.get("sequence", []))

    art = evidence / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    copied = []
    for src in (
        ws / "assembled" / "dailies_reel.mp4",
        ws / "assembled" / "sequence.json",
        ws / "assembled" / "cuts.json",
        otio_path,
        ws / "synthetic_3shot" / "audio" / "shot1_dialogue.wav",
    ):
        if src.is_file():
            if src.suffix == ".json":
                _write_json(art / src.name, _read_json(src))
            else:
                shutil.copy2(src, art / src.name)
            copied.append({"file": f"artifacts/{src.name}", "sha256": _sha256(art / src.name), "bytes": src.stat().st_size})

    checks = {
        "assemble_exit_0": assemble["exit_code"] == 0 and assemble_doc.get("passed") is True,
        "assemble_cost_zero": assemble_doc.get("cost_usd") == 0.0,
        "sequence_has_three_shots": len(sequence.get("sequence", [])) == 3,
        "edl_otio_exit_0": edl["exit_code"] == 0 and edl_doc.get("passed") is True,
        "otio_schema_timeline": otio.get("OTIO_SCHEMA") == "Timeline.1",
        "otio_three_clips": len(clips) == 3,
        "otio_duration_matches_sequence": abs(otio_duration - seq_sum) <= 1.0 / 24.0 + 1e-6,
        "reel_non_zero_bytes": reel["bytes"] > 0,
        "reel_has_video_and_audio": bool(reel["video_streams"]) and bool(reel["audio_streams"]),
        "reel_duration_matches_shots": abs(reel["duration_s"] - shot_sum) <= 0.1,
        "wav_audio_stream_48k": bool(wav["audio_streams"]) and wav["audio_streams"][0].get("sample_rate") == "48000",
        "artifacts_copied_to_evidence": len(copied) == 5,
    }
    result = {
        "stage": "04_stitched_timeline_artifacts",
        "passed": all(checks.values()),
        "checks": checks,
        "assemble": assemble_doc,
        "sequence": sequence,
        "cuts_note": (
            "assemble writes sequence.json with a 'sequence' list and absolute media paths; edl reads "
            "'cuts'/'entries'/'shots' and rejects absolute media paths, so cuts.json is derived with "
            "record_in_s/record_out_s and workspace-relative media_path values."
        ),
        "edl": edl_doc,
        "otio_summary": {
            "schema": otio.get("OTIO_SCHEMA"),
            "clip_names": [c.get("name") for c in clips],
            "clip_duration_frames": clip_frames,
            "duration_s": round(otio_duration, 6),
        },
        "ffprobe": {"dailies_reel": reel, "shot_posts": shot_probes, "dialogue_wav": wav},
        "durations": {"shot_sum_s": round(shot_sum, 6), "sequence_sum_s": round(seq_sum, 6)},
        "evidence_artifacts": copied,
        "commands": [t for t in runner.transcripts if t["label"] in {"assemble", "edl otio"} or t["label"].startswith("ffprobe")],
    }
    _write_json(evidence / "05_artifacts_ffprobe.json", result)
    return result


# --------------------------------------------------------------------------- #
# Cleanup
# --------------------------------------------------------------------------- #


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pid_belongs_to_run(pid: int, ws: Path) -> bool:
    """True only if the live PID still runs a child of this run (cwd or argv under ws)."""
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = ""
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
    except OSError:
        argv = ""
    marker = str(ws)
    cwd_inside = cwd == marker or cwd.startswith(marker + os.sep)
    argv_inside = re.search(re.escape(marker) + r"(?:" + re.escape(os.sep) + r"|\s|$)", argv) is not None
    return cwd_inside or argv_inside


def _containment_problem(run_id: str) -> str | None:
    """Return a reason if the run root, ws, or evidence is a symlink or escapes /tmp."""
    root = _run_root(run_id)
    expected = TMP_ROOT.resolve() / f"animepipe-verify-{run_id}"
    for label, path in (("run root", root), ("ws", root / "ws"), ("evidence", root / "evidence")):
        if path.is_symlink():
            return f"{label} is a symlink; refusing to touch it"
    try:
        resolved_root = root.resolve()
    except OSError as exc:
        return f"run root cannot be resolved: {exc}"
    if resolved_root != expected:
        return "run root resolves outside its expected /tmp location"
    for label in ("ws", "evidence"):
        child = root / label
        try:
            resolved_child = child.resolve()
        except OSError as exc:
            return f"{label} cannot be resolved: {exc}"
        if resolved_child != resolved_root / label or resolved_root not in resolved_child.parents:
            return f"{label} resolves outside the run root"
    return None


def cleanup(run_id: str) -> dict[str, Any]:
    root = _run_root(run_id)
    problem = _containment_problem(run_id)
    if problem is not None:
        raise VerifyError(problem)
    ws = root / "ws"
    evidence = root / "evidence"
    killed: list[int] = []
    recorded: list[int] = []
    pids_file = ws / "pids.json"
    if pids_file.is_file():
        recorded = [int(p) for p in _read_json(pids_file).get("pids", [])]
    skipped: list[int] = []
    for pid in recorded:
        if pid == os.getpid() or not _pid_alive(pid):
            continue
        if not _pid_belongs_to_run(pid, ws):
            skipped.append(pid)
            continue
        try:
            os.killpg(pid, signal.SIGTERM)
            killed.append(pid)
        except (ProcessLookupError, PermissionError):
            pass
    if ws.exists():
        shutil.rmtree(ws)
    evidence_files = sorted(str(p.relative_to(evidence)) for p in evidence.rglob("*") if p.is_file()) if evidence.is_dir() else []
    result = {
        "stage": "cleanup",
        "run_id": run_id,
        "ws_removed": not ws.exists(),
        "recorded_pids": recorded,
        "killed_pids": killed,
        "skipped_pids_not_owned": skipped,
        "evidence_dir": str(evidence),
        "evidence_files": evidence_files,
        "summary_survives": (evidence / "summary.json").is_file(),
    }
    result["passed"] = result["ws_removed"] and (result["summary_survives"] or not evidence_files)
    if evidence.is_dir():
        _write_json(evidence / "06_cleanup.json", result)
    return result


def _derive_spend(evidence: Path) -> tuple[bool | None, float | None, dict[str, Any]]:
    """Derive allow_paid and spend from recorded stage evidence; None means unknown."""
    sources: dict[str, Any] = {}
    flags: list[Any] = []
    costs: list[Any] = []
    cli_path = evidence / "02_cli_run.json"
    mcp_path = evidence / "04_mcp_dryrun.json"
    if cli_path.is_file():
        cli = _read_json(cli_path)
        ledger = cli.get("cost_ledger", {})
        sources["cli_ledger_allow_paid"] = ledger.get("allow_paid")
        sources["cli_ledger_total_actual_usd"] = ledger.get("total_actual_usd")
        sources["cli_run_costs_usd"] = [r.get("cost_usd") for r in cli.get("runs", [])]
        sources["cli_contract_budgets_allow_paid"] = [r.get("budget_allow_paid") for r in cli.get("runs", [])]
        flags.append(ledger.get("allow_paid"))
        flags.extend(sources["cli_contract_budgets_allow_paid"])
        costs.append(ledger.get("total_actual_usd"))
        costs.extend(sources["cli_run_costs_usd"])
    if mcp_path.is_file():
        mcp = _read_json(mcp_path)
        status = mcp.get("status_payload", {})
        dry = mcp.get("dry_run_payload", {})
        sources["mcp_status_allow_paid"] = status.get("allow_paid")
        sources["mcp_would_dispatch"] = dry.get("would_dispatch")
        sources["mcp_plan_cost_usd"] = dry.get("plan", {}).get("cost_usd")
        sources["mcp_receipt_cost_usd"] = dry.get("receipt", {}).get("cost_usd")
        flags.extend([status.get("allow_paid"), dry.get("would_dispatch")])
        costs.extend([sources["mcp_plan_cost_usd"], sources["mcp_receipt_cost_usd"]])
    if not flags or any(not isinstance(f, bool) for f in flags):
        allow_paid: bool | None = True if any(f is True for f in flags) else None
    else:
        allow_paid = any(flags)
    numeric = [c for c in costs if isinstance(c, (int, float)) and not isinstance(c, bool)]
    if len(numeric) != len(costs) or not costs:
        spend: float | None = None
    else:
        ledger_total = sources.get("cli_ledger_total_actual_usd", 0.0)
        mcp_cost = max(
            float(sources.get("mcp_plan_cost_usd") or 0.0),
            float(sources.get("mcp_receipt_cost_usd") or 0.0),
        )
        spend = round(float(ledger_total) + mcp_cost, 6)
        if any(float(c) != 0.0 for c in numeric):
            spend = max(spend, max(float(c) for c in numeric))
    return allow_paid, spend, sources


def run_e2e(run_id: str, keep_ws: bool) -> dict[str, Any]:
    root = _run_root(run_id)
    problem = _containment_problem(run_id)
    if problem is not None:
        raise VerifyError(problem)
    ws = root / "ws"
    evidence = root / "evidence"
    if root.exists() or root.is_symlink():
        raise VerifyError(f"{root} already exists; pick a new run-id or remove it first")
    ws.mkdir(parents=True)
    evidence.mkdir(parents=True)
    global EVIDENCE_WS
    EVIDENCE_WS = ws
    runner = Runner(ws)
    stages: dict[str, Any] = {}
    failure: str | None = None
    try:
        doc = doctor()
        _write_json(evidence / "01_doctor.json", doc)
        stages["doctor"] = doc["passed"]
        s1 = stage_script_to_contract(runner, ws, evidence)
        stages["script_to_contract"] = s1["passed"]
        s2 = stage_prompt_lint(runner, ws, evidence)
        stages["prompt_compile_and_preroll_lint"] = s2["passed"]
        prompt = (evidence / "03_compiled_prompt.txt").read_text(encoding="utf-8")
        s3 = stage_mcp_dry_run(runner, ws, evidence, prompt)
        stages["plugin_payload_dry_run"] = s3["passed"]
        s4 = stage_timeline(runner, ws, evidence)
        stages["stitched_timeline_artifacts"] = s4["passed"]
    except (VerifyError, OSError, ValueError, KeyError) as exc:
        failure = f"{type(exc).__name__}: {exc}"
    problem = _containment_problem(run_id)
    if problem is not None:
        raise VerifyError(problem)
    allow_paid, spend_usd, spend_sources = _derive_spend(evidence)
    summary = {
        "run_id": run_id,
        "stages": stages,
        "failure": failure,
        "allow_paid": allow_paid,
        "spend_usd": spend_usd,
        "spend_sources": spend_sources,
        "evidence_dir": str(evidence),
        "ws_dir": str(ws),
        "child_pids": runner.pids,
    }
    summary["passed"] = (
        failure is None
        and len(stages) == 5
        and all(stages.values())
        and allow_paid is False
        and spend_usd == 0.0
    )
    _write_json(evidence / "summary.json", summary)
    if not keep_ws:
        clean = cleanup(run_id)
        summary["cleanup"] = {
            "ws_removed": clean["ws_removed"],
            "summary_survives": clean["summary_survives"],
            "killed_pids": clean["killed_pids"],
        }
        summary["passed"] = summary["passed"] and clean["ws_removed"] and clean["summary_survives"]
        _write_json(evidence / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="animepipe $0 end-to-end verification loop")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="read-only environment check")
    runp = sub.add_parser("run-e2e", help="drive the 5-stage dry-run chain")
    runp.add_argument("--run-id", required=True)
    runp.add_argument("--keep-ws", action="store_true", help="leave the scratch ws directory in place")
    cleanp = sub.add_parser("cleanup", help="remove scratch ws and keep evidence")
    cleanp.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            result = doctor()
        elif args.command == "run-e2e":
            result = run_e2e(args.run_id, args.keep_ws)
        else:
            result = cleanup(args.run_id)
    except VerifyError as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, indent=2, sort_keys=True))
        return 2
    except OSError as exc:
        print(json.dumps({"passed": False, "error": f"{type(exc).__name__}: {exc}"}, indent=2, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
