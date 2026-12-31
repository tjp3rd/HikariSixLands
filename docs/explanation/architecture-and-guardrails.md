# Architecture and guardrails

## Determinism first

`animepipe` is built so that the same inputs give the same outputs and the same receipts.
Deterministic stages use integer-pixel placement, seeded random generators, and bit-exact
FFmpeg encoding flags. Every stage records a `StageReceipt` with a sha256 `input_hash`,
so unchanged work is served from the content-addressed DAG cache instead of being redone.
Moving or copying a workspace keeps cache hits because hashes use workspace-relative names.
Stochastic work is labeled `stochastic: true` and is reused only under an explicit rule.

## Six-module headless architecture

| Module | Responsibility |
| --- | --- |
| `animepipe/contract/` | `ShotContract`, `BeatSheet`, `AssetPack`, and `StageReceipt` schemas, the `ValidationGate`, and the `AssetPack` loader |
| `animepipe/cache/` | stdlib sha256 DAG cache and `StageReceipt` helpers |
| `animepipe/puppet_2d/` | `PuppetRoute` deterministic 2D renderer |
| `animepipe/skinning/` | `SkinProvider` protocol, default video provider `KlingProvider`, testing provider `GrokImagineProvider`, and the Fallback Ladder |
| `animepipe/post/` | shared `PostRecipe` finishing and dailies assembly |
| `animepipe/ops/` | `doctor`, `gc`, and `mark-keeper` |

`animepipe/cli.py` ties them together behind a stateless JSON CLI. There is no server and
no UI; every interaction is a command that prints one JSON document.

## Routing economics

| | `PuppetRoute` | `BlueprintRoute` |
| --- | --- | --- |
| Cost | `$0`, local | `$0` in `manual_handoff`; paid only with explicit authorization |
| Determinism | `stochastic: false` | `stochastic: true` |
| Best for | dialogue, holds, parallax pans | generated action anchored by `HeroFrame`s |

Spending a stochastic generation on every shot is wasteful. `PuppetRoute` covers shots
that local rendering can do well, and `BlueprintRoute` is reserved for action that needs it.

## 4-step Hierarchical Fallback Ladder

When a `BlueprintRoute` shot cannot be produced, the ladder steps down one rung at a time:

1. `BlueprintRoute` full action
2. `BlueprintRoute` surgical `gap_bridge` (<= 2.0 s between two `HeroFrame`s)
3. `PuppetRoute` 2D motion with a `PostRecipe` impact punch
4. `PuppetRoute` `harmony_hold` still hold (terminal)

Each step emits an audit record with a 64-character sha256 `trigger_hash`, logged in the
`StageReceipt`. See [Troubleshoot fallback and GC](../how-to/troubleshoot-fallback-and-gc.md).

## Clean-room and lore isolation

- The repository, its docs, and its fixtures hold no private lore, story, or character
  content, and no secrets or credentials. Fixtures are synthetic geometric placeholders.
- A `Keeper` handoff names the generic review path
  `"Lore Protection Agent -> Lore Verifier"`, so the gate is described by role, not by person.
- `keepers/` and `quarantine/` are pinned, and durable outputs never go into
  `dist`, `build`, `out`, `coverage`, or `target`.

## Cost and authorization guardrails

- Default is `$0` `manual_handoff` with `allow_paid: false`.
- The `ValidationGate` rejects `api_live` and any positive estimated cost unless paid
  spend is explicitly allowed, and the provider raises `PermissionError` as a second guard.
- v0 ships no live API transport.
- The `ValidationGate`, `pytest`, and `ruff` must be green before any commit or pull request.
- All consequential actions (push, merge, spend, publish, delete shared skills) require explicit user authorization; 3-way consensus is a quality gate only.
