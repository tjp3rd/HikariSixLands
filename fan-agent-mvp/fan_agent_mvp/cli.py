"""Deterministic command-line interface for the 30Tics Fan Agent Lean MVP.

Pure standard library. Every command is local-only, $0 and draft-only: no
network calls are made beyond the loopback kiosk, nothing is posted, and the
kiosk only ever binds to a loopback address. Errors fail closed: a non-zero
exit code plus a clear message on stderr (or a JSON error object on stdout
with ``--json``), never a traceback.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

from fan_agent_mvp import __version__
from fan_agent_mvp.bot_surfaces import BotSurfaceError, export_bot_surfaces
from fan_agent_mvp.config import (
    DEFAULT_KIOSK_HOST,
    DEFAULT_KIOSK_PORT,
    ConfigError,
    FanAgentConfig,
    validate_durable_path,
    validate_localhost_bind,
)
from fan_agent_mvp.human_surfaces import HumanSurfaceError, export_human_surfaces
from fan_agent_mvp.hygiene import run_hygiene_audit
from fan_agent_mvp.kiosk_server import KioskServerError, create_kiosk_server, tipping_is_visible
from fan_agent_mvp.landing_page import (
    DEFAULT_DEMO_BASE_URL,
    LandingPageConfig,
    LandingPageError,
    export_static_site,
)
from fan_agent_mvp.process_once import ProcessOnceError, run_process_once
from fan_agent_mvp.recruiter import rank_candidates
from fan_agent_mvp.schemas import BetaTippingConfig, RecruitCandidate, SchemaError
from fan_agent_mvp.solana_tipping import (
    TippingError,
    build_kiosk_tipping_payload,
    is_tipping_publicly_visible,
)
from fan_agent_mvp.telemetry import (
    TelemetryError,
    build_weekly_rollup,
    read_events,
    write_weekly_summary_md,
)

__all__ = ["DEFAULT_WORKSPACE", "EXIT_ERROR", "EXIT_HYGIENE_FAILED", "EXIT_OK", "main"]

PROG = "fan-agent-mvp"
DEFAULT_WORKSPACE = "./fan-agent-data"
CONFIG_FILE_NAME = "config.json"
EVENTS_LOG_NAME = "events.jsonl"
TIPPING_CONFIG_NAME = "beta_tipping.json"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_HYGIENE_FAILED = 2
EXIT_INTERRUPTED = 130

COMMANDS = (
    "process-once",
    "kiosk-serve",
    "export-surfaces",
    "recruit-score",
    "telemetry-rollup",
    "tipping-status",
    "hygiene-check",
    "build-site",
)

_KNOWN_ERRORS = (
    ConfigError,
    ProcessOnceError,
    KioskServerError,
    BotSurfaceError,
    HumanSurfaceError,
    SchemaError,
    TippingError,
    TelemetryError,
    LandingPageError,
)


class CliError(Exception):
    """A user-facing CLI failure with an exit code (never a traceback)."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that raises CliError instead of exiting the process."""

    def error(self, message: str) -> Any:
        raise CliError(message, EXIT_USAGE)

    def exit(self, status: int = 0, message: str | None = None) -> Any:
        if message:
            self._print_message(message, sys.stderr)
        raise CliError(message or "", status)


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit machine-readable JSON on stdout",
    )


def _add_workspace_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace",
        default=DEFAULT_WORKSPACE,
        metavar="DIR",
        help=f"workspace directory (default: {DEFAULT_WORKSPACE})",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the full argument parser (top level plus every subcommand)."""
    parser = _Parser(
        prog=PROG,
        description=(
            "30Tics Fan Agent Lean MVP: local-only, $0, draft-only media-to-draft "
            "pipeline and localhost Demo Kiosk."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    _add_json_flag(parser)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", parser_class=_Parser)

    p = sub.add_parser("process-once", help="run one inbox pass and export surfaces")
    _add_workspace_flag(p)
    p.add_argument("--inbox", metavar="DIR", default=None, help="override the inbox directory")
    p.add_argument(
        "--no-export-surfaces",
        action="store_true",
        help="skip exporting bot and human kiosk surfaces",
    )
    _add_json_flag(p)

    p = sub.add_parser("kiosk-serve", help="serve the read-only localhost Demo Kiosk")
    _add_workspace_flag(p)
    p.add_argument(
        "--host",
        default=None,
        metavar="HOST",
        help=f"loopback host (default: {DEFAULT_KIOSK_HOST})",
    )
    p.add_argument(
        "--port",
        type=int,
        default=None,
        metavar="PORT",
        help=f"port (default: {DEFAULT_KIOSK_PORT})",
    )
    p.add_argument(
        "--export-only",
        action="store_true",
        help="export surfaces and exit 0 without starting the server",
    )
    _add_json_flag(p)

    p = sub.add_parser("export-surfaces", help="export all bot and human kiosk surfaces")
    _add_workspace_flag(p)
    p.add_argument(
        "--output-dir",
        metavar="DIR",
        default=None,
        help="output directory (default: <workspace>/kiosk)",
    )
    p.add_argument("--kiosk-url", metavar="URL", default=None, help="kiosk base URL to advertise")
    _add_json_flag(p)

    p = sub.add_parser("recruit-score", help="score and rank recruitment candidates locally")
    p.add_argument(
        "--input",
        required=True,
        metavar="JSON_FILE",
        help="JSON file holding one candidate object or a list of candidates",
    )
    _add_json_flag(p)

    p = sub.add_parser("telemetry-rollup", help="build the weekly telemetry rollup")
    _add_workspace_flag(p)
    p.add_argument(
        "--output-md", metavar="PATH", default=None, help="also write the weekly summary Markdown"
    )
    _add_json_flag(p)

    p = sub.add_parser("tipping-status", help="report beta tipping visibility (hidden by default)")
    _add_workspace_flag(p)
    _add_json_flag(p)

    p = sub.add_parser("build-site", help="export a $0 static hybrid landing page gated by hygiene")
    p.add_argument(
        "--output",
        required=True,
        metavar="DIR",
        help="durable output directory for the exported static site",
    )
    _add_workspace_flag(p)
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--demo",
        action="store_true",
        default=False,
        help="export neutral Example Studio demo mode (default)",
    )
    mode_group.add_argument(
        "--studio",
        action="store_true",
        default=False,
        help="export studio mode from --workspace cleared drops",
    )
    p.add_argument(
        "--base-url",
        default=DEFAULT_DEMO_BASE_URL,
        metavar="URL",
        help=f"https:// canonical base URL (default: {DEFAULT_DEMO_BASE_URL})",
    )
    _add_json_flag(p)

    p = sub.add_parser("hygiene-check", help="audit the tree for hygiene violations")
    p.add_argument(
        "--root", default=".", metavar="DIR", help="root directory to audit (default: .)"
    )
    p.add_argument(
        "--surfaces-only", action="store_true", help="audit only exported kiosk surfaces"
    )
    _add_json_flag(p)
    return parser


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _wants_json(argv: Sequence[str]) -> bool:
    return any(arg == "--json" or arg.startswith("--json=") for arg in argv)


def _checked_path(value: str, label: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise CliError(f"{label} must not be empty")
    try:
        return validate_durable_path(Path(value))
    except ConfigError as exc:
        raise CliError(f"invalid {label}: {exc}") from exc


def _existing_file(value: str, label: str) -> Path:
    path = _checked_path(value, label)
    if not path.is_file():
        raise CliError(f"{label} not found or not a regular file: {value}")
    return path


def _dir_or_absent(path: Path, label: str) -> Path:
    if path.exists() and not path.is_dir():
        raise CliError(f"{label} exists and is not a directory: {str(path)!r}")
    return path


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read {label} {str(path)!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CliError(f"{label} {str(path)!r} is not valid JSON: {exc.msg}") from exc


def _load_config(args: argparse.Namespace) -> FanAgentConfig:
    workspace = _dir_or_absent(_checked_path(args.workspace, "--workspace"), "--workspace")
    kwargs: dict[str, Any] = {"workspace_root": workspace}
    try:
        config_file = validate_durable_path(workspace / CONFIG_FILE_NAME)
    except ConfigError as exc:
        raise CliError(f"{CONFIG_FILE_NAME} is unsafe: {exc}") from exc
    if config_file.exists() and not config_file.is_file():
        raise CliError(f"{CONFIG_FILE_NAME} is not a regular file: {str(config_file)!r}")
    if config_file.is_file():
        data = _read_json(config_file, "config")
        try:
            base = FanAgentConfig.from_dict(data)
        except (ConfigError, TypeError, ValueError) as exc:
            raise CliError(f"invalid config {str(config_file)!r}: {exc}") from exc
        kwargs = {f.name: getattr(base, f.name) for f in fields(base)}
        kwargs["workspace_root"] = workspace
    inbox = getattr(args, "inbox", None)
    if inbox is not None:
        kwargs["inbox_dir"] = _dir_or_absent(_checked_path(inbox, "--inbox"), "--inbox")
    try:
        return FanAgentConfig(**kwargs)
    except (ConfigError, TypeError, ValueError) as exc:
        raise CliError(f"invalid configuration: {exc}") from exc


def _kiosk_url(config: FanAgentConfig) -> str:
    host = f"[{config.kiosk_host}]" if ":" in config.kiosk_host else config.kiosk_host
    return f"http://{host}:{config.kiosk_port}"


def _export_all(output_dir: Path, kiosk_url: str) -> dict[str, str]:
    try:
        bot_files = export_bot_surfaces(output_dir, server_url=kiosk_url)
        human_files = export_human_surfaces(output_dir, kiosk_url=kiosk_url)
    except (BotSurfaceError, HumanSurfaceError, ConfigError) as exc:
        raise CliError(f"surface export failed: {exc}") from exc
    exported = {path.name: str(path) for path in bot_files.values()}
    exported.update({path.name: str(path) for path in human_files.values()})
    return dict(sorted(exported.items()))


def _emit(payload: dict[str, Any], lines: list[str], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for line in lines:
            print(line)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_process_once(args: argparse.Namespace, as_json: bool) -> int:
    config = _load_config(args)
    result = run_process_once(config, export_surfaces=not args.no_export_surfaces)
    data = result.to_dict()
    lines = [
        f"process-once: workspace {data['workspace_root']}",
        f"  ingested: {data['ingested_count']}  skipped duplicates: {data['skipped_duplicates']}",
        f"  processed: {len(data['processed_drops'])}  blocked: {len(data['blocked_drops'])}"
        f"  ready for owner approval: {len(data['ready_for_owner_approval'])}",
        f"  surfaces exported: {len(data['surfaces_exported'])}  events logged: "
        f"{data['events_logged']}",
        "  draft-only: nothing was posted; owner approval is required before anything leaves.",
    ]
    _emit({"ok": True, "command": "process-once", **data}, lines, as_json)
    return EXIT_OK


def _cmd_kiosk_serve(args: argparse.Namespace, as_json: bool) -> int:
    config = _load_config(args)
    host = config.kiosk_host if args.host is None else args.host
    port = config.kiosk_port if args.port is None else args.port
    try:
        host, port = validate_localhost_bind(host, port)
    except ConfigError as exc:
        raise CliError(str(exc)) from exc
    config = replace(config, kiosk_host=host, kiosk_port=port)
    url = _kiosk_url(config)
    if config.kiosk_dir is None:
        raise CliError("kiosk_dir is not configured")
    kiosk_dir = Path(config.kiosk_dir)
    exported = _export_all(kiosk_dir, url)
    if args.export_only:
        _emit(
            {
                "ok": True,
                "command": "kiosk-serve",
                "export_only": True,
                "serving": False,
                "url": url,
                "host": host,
                "port": port,
                "output_dir": str(kiosk_dir),
                "surfaces_exported": exported,
            },
            [f"kiosk-serve: exported {len(exported)} surface file(s) to {kiosk_dir} (not serving)"],
            as_json,
        )
        return EXIT_OK

    server = create_kiosk_server(config)
    bound_port = int(server.server_address[1])
    _emit(
        {
            "ok": True,
            "command": "kiosk-serve",
            "export_only": False,
            "serving": True,
            "url": url,
            "host": host,
            "port": bound_port,
            "output_dir": str(kiosk_dir),
            "surfaces_exported": exported,
        },
        [f"LOCALHOST PREVIEW ONLY - serving at {url} (Ctrl+C to stop)"],
        as_json,
    )
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


def _cmd_export_surfaces(args: argparse.Namespace, as_json: bool) -> int:
    config = _load_config(args)
    if args.output_dir is None:
        if config.kiosk_dir is None:
            raise CliError("kiosk_dir is not configured")
        output_dir = Path(config.kiosk_dir)
    else:
        output_dir = _dir_or_absent(_checked_path(args.output_dir, "--output-dir"), "--output-dir")
    url = args.kiosk_url if args.kiosk_url is not None else _kiosk_url(config)
    exported = _export_all(output_dir, url)
    lines = [f"export-surfaces: wrote {len(exported)} file(s) to {output_dir}"]
    lines += [f"  {name}" for name in exported]
    _emit(
        {
            "ok": True,
            "command": "export-surfaces",
            "output_dir": str(output_dir),
            "kiosk_url": url,
            "surfaces_exported": exported,
        },
        lines,
        as_json,
    )
    return EXIT_OK


def _cmd_recruit_score(args: argparse.Namespace, as_json: bool) -> int:
    path = _existing_file(args.input, "--input")
    data = _read_json(path, "--input")
    if isinstance(data, dict):
        raw_items = [data]
    elif isinstance(data, list):
        raw_items = data
    else:
        raise CliError("--input must contain a candidate object or a list of candidates")
    candidates: list[RecruitCandidate] = []
    for index, item in enumerate(raw_items):
        try:
            candidates.append(RecruitCandidate.from_dict(item))
        except (SchemaError, TypeError, ValueError) as exc:
            raise CliError(f"candidate[{index}] is invalid: {exc}") from exc
    decisions = rank_candidates(candidates)
    accepted = sum(1 for d in decisions if d.accepted)
    payload = {
        "ok": True,
        "command": "recruit-score",
        "total": len(decisions),
        "accepted": accepted,
        "rejected": len(decisions) - accepted,
        "decisions": [d.to_dict() for d in decisions],
        "note": "local ranking only; no one was contacted, messaged or followed",
    }
    lines = [f"recruit-score: {len(decisions)} candidate(s), {accepted} accepted"]
    for d in decisions:
        verdict = "ACCEPTED" if d.accepted else "rejected"
        lines.append(f"  tier {d.priority_tier} {verdict}: {d.handle} ({d.venue})")
        lines += [f"      - {r}" for r in d.reasons]
    _emit(payload, lines, as_json)
    return EXIT_OK


def _cmd_telemetry_rollup(args: argparse.Namespace, as_json: bool) -> int:
    config = _load_config(args)
    if config.logs_dir is None:
        raise CliError("logs_dir is not configured")
    log_path = Path(config.logs_dir) / EVENTS_LOG_NAME
    events = read_events(log_path)
    rollup = build_weekly_rollup(events)
    written: str | None = None
    if args.output_md is not None:
        target = _checked_path(args.output_md, "--output-md")
        if target.exists() and target.is_dir():
            raise CliError(f"--output-md is a directory: {args.output_md}")
        written = str(write_weekly_summary_md(rollup, target))
    payload = {
        "ok": True,
        "command": "telemetry-rollup",
        "log_path": str(log_path),
        "rollup": rollup,
        "output_md": written,
    }
    lines = [
        f"telemetry-rollup: {rollup['total_events']} event(s), "
        f"{rollup['unique_drops']} unique drop(s) from {log_path}",
        f"  blocked: {rollup['blocked_count']}  approved: {rollup['approved_count']}  "
        f"pending: {rollup['pending_count']}",
    ]
    if written is not None:
        lines.append(f"  wrote {written}")
    _emit(payload, lines, as_json)
    return EXIT_OK


def _load_tipping_config(config: FanAgentConfig) -> tuple[BetaTippingConfig | None, str | None]:
    path = validate_durable_path(config.workspace_root / TIPPING_CONFIG_NAME)
    if not path.exists():
        return None, None
    if not path.is_file():
        raise CliError(f"{TIPPING_CONFIG_NAME} is not a regular file: {str(path)!r}")
    try:
        return BetaTippingConfig.from_dict(_read_json(path, TIPPING_CONFIG_NAME)), str(path)
    except (SchemaError, TypeError, ValueError) as exc:
        raise CliError(f"{TIPPING_CONFIG_NAME} is invalid: {exc}") from exc


def _cmd_tipping_status(args: argparse.Namespace, as_json: bool) -> int:
    config = _load_config(args)
    tipping, source = _load_tipping_config(config)
    effective = tipping if tipping is not None else BetaTippingConfig()
    _, module_reasons = is_tipping_publicly_visible(effective)
    reasons = list(module_reasons)
    if config.beta_tipping_visible is not True:
        reasons.insert(0, "kiosk beta tipping is disabled (beta_tipping_visible=False)")
    if tipping is None:
        reasons.insert(0, f"no {TIPPING_CONFIG_NAME} in workspace; defaults are hidden")
    visible = tipping_is_visible(config, tipping)
    payload: dict[str, Any] = {
        "ok": True,
        "command": "tipping-status",
        "visible": visible,
        "status": "beta_visible" if visible else "hidden",
        "reasons": [] if visible else reasons,
        "config_source": source,
        "beta_tipping_visible": config.beta_tipping_visible,
    }
    if visible:
        payload["tipping"] = build_kiosk_tipping_payload(effective)
    lines = [f"tipping-status: {'VISIBLE (beta)' if visible else 'HIDDEN'}"]
    if not visible:
        lines += [f"  - {r}" for r in reasons]
    _emit(payload, lines, as_json)
    return EXIT_OK


def _cmd_hygiene_check(args: argparse.Namespace, as_json: bool) -> int:
    root = _checked_path(args.root, "--root")
    if not root.is_dir():
        raise CliError(f"--root is not a directory: {args.root}")
    report = run_hygiene_audit(root, scan_surfaces_only=args.surfaces_only)
    data = report.to_dict()
    lines = [
        f"hygiene-check: {'PASS' if report.passed else 'FAIL'} "
        f"({report.files_scanned} file(s) scanned, {len(report.violations)} violation(s))"
    ]
    for v in report.violations:
        where = f"{v.path}:{v.line}" if v.line is not None else v.path
        lines.append(f"  [{v.code}] {where}: {v.message}")
    _emit({"ok": report.passed, "command": "hygiene-check", **data}, lines, as_json)
    return EXIT_OK if report.passed else EXIT_HYGIENE_FAILED


def _cmd_build_site(args: argparse.Namespace, as_json: bool) -> int:
    output_dir = _checked_path(args.output, "--output")
    demo_mode = not bool(args.studio)
    workspace_root: Path | None = None
    if not demo_mode:
        workspace_root = _checked_path(args.workspace, "--workspace")
    cfg = LandingPageConfig(demo_mode=demo_mode, base_url=args.base_url)
    summary = export_static_site(output_dir, config=cfg, workspace_root=workspace_root)
    lines = [
        f"build-site: OK ({summary['file_count']} file(s), {summary['drop_count']} drop(s), "
        f"demo_mode={summary['demo_mode']}, hygiene=PASS) -> {summary['output_dir']}"
    ]
    _emit({"ok": True, "command": "build-site", **summary}, lines, as_json)
    return EXIT_OK


_HANDLERS = {
    "process-once": _cmd_process_once,
    "kiosk-serve": _cmd_kiosk_serve,
    "export-surfaces": _cmd_export_surfaces,
    "recruit-score": _cmd_recruit_score,
    "telemetry-rollup": _cmd_telemetry_rollup,
    "tipping-status": _cmd_tipping_status,
    "hygiene-check": _cmd_hygiene_check,
    "build-site": _cmd_build_site,
}


def _report_error(message: str, code: int, as_json: bool, command: str | None) -> int:
    if as_json:
        print(
            json.dumps(
                {"ok": False, "command": command, "error": message, "exit_code": code},
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"{PROG}: error: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return a process exit code (never raises for user errors)."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    as_json = _wants_json(args_list)
    command = next((a for a in args_list if a in COMMANDS), None)
    parser = build_parser()
    try:
        args = parser.parse_args(args_list)
        as_json = bool(getattr(args, "json", False))
        if args.command is None:
            if as_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "command": None,
                            "version": __version__,
                            "commands": list(COMMANDS),
                        },
                        indent=2,
                        sort_keys=True,
                    )
                )
            else:
                parser.print_help()
            return EXIT_OK
        return _HANDLERS[args.command](args, as_json)
    except CliError as exc:
        if exc.exit_code == 0 and not exc.message:
            return EXIT_OK
        return _report_error(
            exc.message.strip() or "invalid arguments", exc.exit_code, as_json, command
        )
    except SystemExit as exc:  # argparse --help / --version
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR
    except _KNOWN_ERRORS as exc:
        return _report_error(str(exc), EXIT_ERROR, as_json, command)
    except KeyboardInterrupt:
        return _report_error("interrupted", EXIT_INTERRUPTED, as_json, command)
    except OSError as exc:
        return _report_error(
            f"{type(exc).__name__}: {exc.strerror or exc}", EXIT_ERROR, as_json, command
        )
    except Exception as exc:  # fail closed, never a traceback
        return _report_error(
            f"unexpected {type(exc).__name__}: {exc}", EXIT_ERROR, as_json, command
        )


if __name__ == "__main__":
    raise SystemExit(main())
