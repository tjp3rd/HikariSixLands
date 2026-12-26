# Kling plugin payload dry-run

The Kling plugin payload dry-run lets a user talk to the offline Kling paid MCP stdio server, list its tools, read its unpaid status, and get the request payload that would be sent, without any network call or spend.

## Sub-features

- `mcp-initialize` completes the JSON-RPC `initialize` handshake.
- `mcp-tools-list` lists `kling_paid_validate_request`, `kling_paid_check_compliance`, `kling_paid_dry_run`, and `kling_paid_status`.
- `mcp-status` reports `allow_paid: false`, `allow_live_calls: false`, and `dry_run: true`.
- `mcp-dry-run` plans a text-to-video job carrying the compiled prompt and returns `would_dispatch: false`, `network_called: false`, and `cost_usd: 0.0`.
- `mcp-offline-proof` records zero socket, DNS, or URL-open audit events while the server runs.
- `mcp-eof-shutdown` exits 0 when stdin closes.

## How to get to it (user POV)

- Start `python -B -m animepipe.connectors.kling_paid.server` and write one JSON-RPC request per line to stdin.
- Configure an MCP client with `plugins/animepipe-kling-paid/mcp.json`, which launches the same server over stdio.

## Driving it with verify_e2e.py

Preconditions:

- `doctor` exits 0 and `kling_paid_defaults_unpaid` is true.
- Stage 2 produced `evidence/03_compiled_prompt.txt`.

- **Full chain.** Run `$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID"`. `evidence/summary.json` shows `"plugin_payload_dry_run": true`.
- **Transcript.** `evidence/04_mcp_requests.jsonl` holds `initialize`, `notifications/initialized`, `tools/list`, `kling_paid_status`, and `kling_paid_dry_run`; `evidence/04_mcp_responses.jsonl` holds one response per request with an id.
- **Status.** `evidence/04_mcp_dryrun.json` shows `status_payload.allow_paid` false and `status_payload.dry_run` true.
- **Dry-run.** `dry_run_payload.would_dispatch` is false, `plan.network_called` and `receipt.network_called` are false, `plan.cost_usd` is `0.0`, and `plan.payload.prompt` equals the compiled prompt with whitespace collapsed.
- **Offline proof.** `audit_events` is an empty list and `network_audit_events` is empty.
- **Shutdown.** `exit_code` is `0` and `stderr` is empty.
- **By hand.** `$PY -B -m animepipe.connectors.kling_paid.server < requests.jsonl` prints the same responses and exits `0` at EOF.

## Gotchas

- The server is line-delimited JSON-RPC. Send one complete JSON object per line; a notification (no `id`) gets no response.
- The helper starts the server through a small audit-hook launcher written into `ws/` so network events can be observed. The launcher executes the unchanged server module as `__main__`; the raw command above is the equivalent user path.
- The dry-run compliance verdict can be `passed: false` (for example gate S7 when paid tier and input rights are not attested). That is expected for unattested synthetic input and does not mean a dispatch happened; check `would_dispatch` and `network_called`.
- Tool results are JSON encoded as text inside `result.content[0].text`.
- `duration_s` for the paid API request accepts only `5` or `10`.
