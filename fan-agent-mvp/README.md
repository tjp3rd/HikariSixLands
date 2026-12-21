# 30Tics Fan Agent Lean MVP

A local, pure-Python pipeline that turns media drops (including Keepers from
`animepipe`, the headless animation pipeline) into **draft** social posts, and
a read-only Demo Kiosk for humans and bots. It runs at `$0`, never posts on its
own, and only ever listens on localhost.

## What it does

```text
inbox -> media_processor -> clearance -> lore_gate -> four_gate -> yuna_bridge
      -> draft_queue -> telemetry -> bot_surfaces / human_surfaces
      -> localhost :3847 kiosk_server
```

- Pulls new media from a drop folder, skips duplicates by SHA-256, and records
  checksums.
- Cuts short hook clips, preview GIFs and thumbnails with `ffmpeg` / `ffprobe`.
- Builds a rights/clearance record and runs the lore pre-screen.
- Combines the four release gates and hands approved material to the drafting
  lane through a read-only boundary.
- Writes drafts stamped `DRAFT ONLY` and logs local telemetry.
- Exports human and bot surfaces and serves them from the local kiosk.

## Quickstart

Requires Python 3.11+, `Pillow>=10.0.0` (used by `media_processor.py` for
thumbnails and preview sheets), and the `ffmpeg` / `ffprobe` binaries. All
other 19 modules use only the Python standard library.

```bash
cd fan-agent-mvp
python -m venv .venv && . .venv/bin/activate
pip install -e .

# Process the inbox once (ingest, cut previews, gate, draft, export surfaces)
fan-agent-mvp process-once --workspace ./fan-agent-data

# Serve the local Demo Kiosk
fan-agent-mvp kiosk-serve
```

Then open `http://127.0.0.1:3847/` in a browser. Bot-facing files are at
`/llms.txt`, `/openapi.json`, `/mcp-manifest.json`, `/jsonld.json`,
`/agent-brief.json` and `/agent-brief.md`; human guides are at
`/QUICKSTART.md`, `/HOWTO_60S_SCRIPT.md` and `/howto_60s.srt`.

The same commands also run as `python -m fan_agent_mvp process-once --workspace
./fan-agent-data` and `python -m fan_agent_mvp kiosk-serve`. Other subcommands:
`export-surfaces`, `recruit-score`, `telemetry-rollup`, `tipping-status` and
`hygiene-check` (`fan-agent-mvp --help` lists them).

Run the checks:

```bash
pytest -q
ruff check .
```

## 4-gate safety summary

Every draft must pass all four gates before LEO can approve it. Missing
evidence means "pending"; any hard violation means "blocked".

1. **Lore (Elowen -> Tashika):** visual and caption review, plus an automated
   spoiler and claims pre-screen.
2. **Rights (Mamori):** provenance and clearance record; defaults to `pending`.
3. **Spend:** hard `$0` (`allow_paid=False`); paid actions are refused.
4. **Posting and owner approval:** draft-only (`auto_post=False`); nothing is
   posted, uploaded or published without LEO's explicit approval.

The kiosk is read-only (`GET` only), bound to `127.0.0.1:3847`, and labelled
`LOCALHOST PREVIEW ONLY — NOT PUBLICLY HOSTED`.

## Solana tipping (hidden by default)

Beta tipping is receive-only and **hidden by default**: `GET /api/tipping`
returns `403` with a hidden status. It becomes visible only when the config
flag, the tipping enable switch, the Mamori, Kotoha, LEO and public-hosting
approvals, and a valid public Solana address are all present. When visible,
the response includes a Solana Pay URI, a placeholder QR SVG and the plain
address fallback. No private keys or wallet secrets are ever stored or
served. See `docs/SOLANA_TIPPING_BETA.md`.

## Documentation

- `docs/ARCHITECTURE.md`: modules, dataflow, kiosk endpoints and boundaries.
- `docs/SAFETY_AND_GATES.md`: spend, posting, bind and 4-gate rules.
- `docs/SOLANA_TIPPING_BETA.md`: hidden beta tipping surface.
