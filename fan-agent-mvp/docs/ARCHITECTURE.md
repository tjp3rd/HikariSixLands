# 30Tics Fan Agent Lean MVP: Architecture

The Fan Agent Lean MVP is a local, pure-Python (standard library plus the box
`ffmpeg` / `ffprobe` binaries and Pillow) pipeline. It turns media drops into
**draft** social posts and serves a read-only Demo Kiosk for humans and bots.
It is `$0` (`allow_paid=False`), draft-only (`auto_post=False`) and
localhost-only (`127.0.0.1:3847`).

## End-to-end local dataflow

```text
inbox -> media_processor -> clearance -> lore_gate -> four_gate -> yuna_bridge
      -> draft_queue -> telemetry -> bot_surfaces / human_surfaces
      -> localhost :3847 kiosk_server
```

| # | Stage (module) | What it does | Key entry points |
| --- | --- | --- | --- |
| 1 | `inbox` | Reads a drop folder (never writes to it), copies new media (`.mp4`, `.mov`, `.png`, `.jpg`, `.jpeg`, `.webp`) into `inbox_dir / batch_id`, skips SHA-256 duplicates via `dedup_index.json`, writes `batch_manifest.json` and `SHA256SUMS`. | `ingest_drop_batch`, `write_sha256sums`, `verify_sha256sums` |
| 2 | `media_processor` | Cuts hook clips (1.0-15.0 s), preview GIFs, thumbnails and a small preview sheet. Refuses blocked voice audio, asserts silent exports have zero audio streams, scans outputs for C2PA / JUMBF atoms, records SHA-256 per artifact. | `probe_media`, `cut_hook_clip`, `cut_preview_gif`, `export_thumbnail`, `export_small_preview_sheet`, `scan_c2pa_atoms`, `assert_zero_audio` |
| 3 | `clearance` | Builds the Mamori rights/provenance record (Gate 2), default `pending`, applies provider rules, writes a JSON + Markdown clearance bundle, checks `SHA256SUMS` parity. | `build_provenance_record`, `render_clearance_sheet`, `write_clearance_bundle`, `verify_provenance_parity` |
| 4 | `lore_gate` | Automated caption pre-screen plus the Elowen -> Tashika dual-reviewer decision (Gate 1). | `scan_text_for_lore_violations`, `evaluate_lore_gate`, `create_pending_lore_receipt`, `save_lore_receipt`, `load_lore_receipt` |
| 5 | `four_gate` | Combines Gates 1-4 into a frozen `FourGateReport`; fail-closed. | `evaluate_four_gates` |
| 6 | `yuna_bridge` | Builds the read-only `YunaHandoffManifest` that crosses into Yuna's drafting lane. | `build_yuna_handoff`, `assert_yuna_read_only`, `write_yuna_handoff`, `load_yuna_handoff` |
| 7 | `draft_queue` | Creates drafts authored as "the 30Tics team", locked to `auto_post=False`, stamped `STATUS: DRAFT ONLY — REQUIRES 4-GATE & LEO APPROVAL (NEVER AUTO-POST)`; stores `<channel>_draft.json` + `.md` under `drafts_dir/<drop_id>/`. | `create_yuna_draft`, `render_draft_markdown`, `enqueue_draft`, `list_pending_drafts`, `check_unslop` |
| 8 | `telemetry` | Append-only local JSONL event log and weekly rollup ending in a 1 Keep / 1 Change / 1 Test action block. | `append_event`, `read_events`, `build_weekly_rollup`, `render_weekly_summary_md`, `write_weekly_summary_md` |
| 9 | `bot_surfaces` | Lore-free machine-readable surfaces exported into `kiosk_dir`: `llms.txt`, `openapi.json`, `jsonld.json`, `mcp-manifest.json`, `agent_brief.json`, `agent_brief.md`. | `build_llms_txt`, `build_openapi_spec`, `build_jsonld`, `build_mcp_manifest`, `build_agent_brief`, `render_agent_brief_md`, `export_bot_surfaces` |
| 9 | `human_surfaces` | Human surfaces exported into `kiosk_dir`: `QUICKSTART.md`, `HOWTO_60S_SCRIPT.md`, `howto_60s.srt` (strict SRT validation). | `build_human_quickstart_md`, `build_60s_howto_script_and_srt`, `validate_srt_strict`, `export_human_surfaces` |
| 10 | `kiosk_server` | Read-only (`GET` only) `ThreadingHTTPServer` bound to loopback, default `127.0.0.1:3847`. | `create_kiosk_server`, `tipping_is_visible` |

Side modules: `config` (paths, bind and flag guards), `schemas` (frozen typed
records and the shared secret guard `assert_no_secrets`), `recruiter`
(local-only candidate ranking; never contacts anyone) and `solana_tipping`
(hidden beta tipping helpers; see `docs/SOLANA_TIPPING_BETA.md`).

### Default workspace layout

Paths are relative to `workspace_root` (`FanAgentConfig`):

| Setting | Default |
| --- | --- |
| `inbox_dir` | `story-watch/inbox` |
| `processed_dir` | `story-watch/processed` |
| `drafts_dir` | `drafts` |
| `clearance_dir` | `clearance` |
| `logs_dir` | `logs` |
| `kiosk_dir` | `kiosk` |

### Kiosk endpoints (loopback only)

| Path | Serves |
| --- | --- |
| `/` | HTML index with the banner `LOCALHOST PREVIEW ONLY — NOT PUBLICLY HOSTED` |
| `/api/health` | `status`, `mode: localhost_preview_only`, `auto_post: false`, `allow_paid: false`, `tipping_visible` |
| `/api/drops` | Local drafts grouped by drop id |
| `/api/tipping` | `403` with `{"visible": false, "status": "hidden", ...}` unless every tipping approval is present; when visible, `200` with `solana_pay_uri`, `qr_svg`, `plain_address_fallback` |
| `/llms.txt`, `/openapi.json`, `/mcp-manifest.json`, `/jsonld.json`, `/agent-brief.json`, `/agent-brief.md` | Bot surfaces from `kiosk_dir` |
| `/QUICKSTART.md`, `/HOWTO_60S_SCRIPT.md`, `/howto_60s.srt` | Human surfaces from `kiosk_dir` |

Any method other than `GET` returns `405`. Paths containing `..`, NUL,
backslashes or dot-prefixed segments return `400`. Only the exact file names
above are served, and only regular non-symlink files inside `kiosk_dir` and
`workspace_root`; missing exports return `404`.

`export_bot_surfaces` writes `mcp-manifest.json` (hyphen), the same file name
the kiosk serves at `/mcp-manifest.json` and that `llms.txt` links to, so the
route returns `200 OK` once surfaces are exported. When tipping is visible,
`GET /api/tipping` (`200`) adds `solana_pay_uri`, `qr_svg` and
`plain_address_fallback` from `solana_tipping.build_kiosk_tipping_payload`;
the hidden default (`403` with the hidden payload) is unchanged.

### Command-line interface

`fan_agent_mvp/cli.py` implements the console script declared in
`pyproject.toml` (`fan-agent-mvp = "fan_agent_mvp.cli:main"`), and
`python -m fan_agent_mvp` runs the same entry point. Subcommands:
`process-once`, `kiosk-serve`, `export-surfaces`, `recruit-score`,
`telemetry-rollup`, `tipping-status` and `hygiene-check`. The commands
advertised by `human_surfaces`, `fan-agent-mvp process-once --workspace
./fan-agent-data` and `fan-agent-mvp kiosk-serve`, are runnable.

## Canonical terminology

| Term | Meaning |
| --- | --- |
| `animepipe` | The headless animation pipeline. Always spelled `animepipe`; the old spelling is never used. |
| `Keeper` | A finished shot the owner has selected to keep. `animepipe mark-keeper` pins a copy that retention never deletes and writes a handoff record. |
| `ShotContract` | The JSON contract describing one shot. `animepipe run` validates it before any render. |
| `ValidationGate` | The `animepipe` check (`animepipe validate`) that verifies the JSON Schema first, then pipeline rules, and exits `1` on failure. |

## Read-only `YunaHandoffManifest` boundary

`yuna_bridge.build_yuna_handoff` is the only hand-off into Yuna's drafting
lane, and it fails closed (`YunaBoundaryError`):

- **Strict workspace containment.** Every artifact `source_path` and
  `output_path`, plus `sha256sums_path`, `clearance_sheet_path` and
  `logs_path`, must resolve strictly inside `config.workspace_root`. `..`
  components, symlinks, and the root itself are refused.
- **Zero Windows PC access.** Paths containing `\` or a drive designator
  (for example `C:`) are refused. `can_access_windows` is always `False`.
- **Zero raw lore exposure.** Path tokens `lore-raw`, `private-lore`,
  `secrets`, `.env`, `wallet` and `seed` are refused.
  `can_access_lore_raw` is always `False`.
- **Unsafe media refused.** Artifacts with `audio_mode=blocked_voice` or
  `has_c2pa=True` cannot cross.
- **Invariants.** `read_only_boundary=True`, `can_publish=False`,
  `can_spend=False`, `can_access_windows=False`,
  `can_access_lore_raw=False`. The schema enforces them on construction and
  `assert_yuna_read_only` re-checks them on write and load.

## Durable folder rule

Durable state (config, inbox, drafts, clearance, logs, kiosk exports,
telemetry) must never live under `build/`, `dist/`, `out/`, `coverage/`,
`target/` or hidden caches (`.cache`, `.next`, `.pytest_cache`,
`__pycache__`, or any dot-prefixed directory).
`config.validate_durable_path` enforces this and also refuses `..`, NUL
bytes and any symlink in any prefix of the path.

## See also

- `docs/SAFETY_AND_GATES.md`: spend, posting, bind and 4-gate rules.
- `docs/SOLANA_TIPPING_BETA.md`: hidden beta tipping surface.
