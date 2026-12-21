# 30Tics Fan Agent Lean MVP: Safety and Gates

Everything in the Lean MVP fails closed: missing evidence means "not
approved", and any hard violation means "blocked". Nothing in this package
posts, publishes, uploads, spends or signs anything. The MVP consumes media
produced by `animepipe`, the headless animation pipeline.

## Hard guardrails

| Rule | Enforcement in code |
| --- | --- |
| Hard `$0` spend (`allow_paid=False`) | `FanAgentConfig` raises `ConfigError("Paid spend is disabled in Lean MVP ($0 rule)")` if `allow_paid=True`. Gate 3 blocks when `allow_paid` is `True`. `/api/health` reports `allow_paid: false`. |
| Draft-only (`auto_post=False`) | `FanAgentConfig` raises `ConfigError("Auto-posting is permanently disabled; draft-only mode required")` if `auto_post=True`. `DraftPack` raises `SchemaError` if `auto_post` is not `False`. Drafts are stamped `STATUS: DRAFT ONLY — REQUIRES 4-GATE & LEO APPROVAL (NEVER AUTO-POST)`. `/api/health` reports `auto_post: false`. |
| Local-only preview (`127.0.0.1:3847`) | `validate_localhost_bind` allows only `127.0.0.1`, `localhost` or `::1`, ports `1024..65535`. The kiosk default is `127.0.0.1:3847`; port `0` is allowed only in tests with `allow_ephemeral_port=True`. The index shows `LOCALHOST PREVIEW ONLY — NOT PUBLICLY HOSTED`. The kiosk answers `GET` only (other methods get `405`). |

## 4-gate fail-closed release model

`four_gate.evaluate_four_gates` returns a `FourGateReport`. Each gate is
`approved`, `pending` or `blocked`. `overall` is `blocked` if any gate is
blocked, `approved` only if all four are approved, otherwise `pending`.
`ready_for_leo_publish` is `True` only when `overall` is `approved`.

### Gate 1: Lore (`Elowen -> Tashika`)

- Approved only when `visual_reviewed=True`, `caption_reviewed=True`,
  `elowen_verdict=PASS`, `tashika_verdict=AGREE`, `flagged_issues` is empty
  and the caption passes the automated pre-screen.
- Blocked on Elowen `FAIL`, Tashika `DISAGREE`, flagged issues, a caption
  pre-screen violation, or a receipt whose `drop_id` does not match.
- Pending when reviews are merely incomplete.
- The pre-screen (`scan_text_for_lore_violations`) flags unapproved
  future-arc spoilers (episode 6 or later, book 2 or later), co-authorship
  claims, premature fan-use, NFT, token or governance promises, and
  out-of-scope grant/partner copy.

### Gate 2: Mamori Rights & Clearance

- Clearance status defaults to `pending` (`ClearanceStatus.PENDING`) for the
  record and every asset.
- Fish.audio voice assets are `BLOCKED` (and not `social_cleared`).
- Fantasy+ music assets are `HELD` unless `license_ref` starts with
  `CLEARED-PACK:`.
- Suno music assets set `requires_ai_disclosure=True`, which turns the
  record's `ai_use_toggle` ON; Gate 3 then requires
  `draft.ai_disclosure_required=True`.
- A `cleared` asset without a provider or license reference is downgraded to
  `pending`. Only `cleared` assets may be `social_cleared`.
- The gate is approved only when the record and every asset are `cleared`
  and `social_cleared`, at least one asset exists, and `SHA256SUMS` is
  verified against provenance (`sha256sums_verified=True`). Any `held` or
  `blocked` asset blocks the gate.

### Gate 3: Platform / AI-Disclosure / Conduct

Blocked when:

- `allow_paid` is `True` (the MVP is `$0` only) or `draft.auto_post` is not
  `False`;
- `draft.author_voice` is not `"the 30Tics team"` (no posing as fans);
- the draft body contains banned engagement phrasing: `dm everyone`,
  `mass dm`, `follow for follow`, `f4f`, `like4like`, `engagement pod`;
- an artifact carries C2PA / JUMBF provenance data, has
  `audio_mode=blocked_voice`, or is `silent` but still has audio streams;
- AI use is recorded (`ai_use_toggle` or any asset with
  `requires_ai_disclosure`) but `draft.ai_disclosure_required` is `False`;
- the draft `drop_id` does not match.

Pending when no artifacts are supplied or the draft references an unknown
artifact.

### Gate 4: LEO explicit owner approval

- `blocked` if any earlier gate is `blocked`.
- `approved` only when `leo_approved=True` and Gates 1-3 are all `approved`.
- Otherwise `pending` ("LEO has not approved" and/or "an earlier gate is
  PENDING").
- Approval is recorded explicitly by LEO; the MVP never publishes. Only LEO
  publishes, by hand, outside this system.

## Strict MVP scope boundary

The Lean MVP includes none of the following:

- zero grant/partner application material;
- zero public website hosting (the kiosk is a localhost preview only);
- zero GitHub push/PR from the pipeline;
- zero Coinbase sign-in;
- zero Windows PC access (the `windows_drop_folder` setting is only a
  validated string and is never touched on disk; the Yuna boundary refuses
  Windows paths);
- zero private keys or wallet recovery secrets (`assert_no_secrets` rejects
  PEM, hex, base58 and byte-array private keys, recovery-secret markers and
  API keys before text is stored).

Beta Solana tipping is hidden by default; see `docs/SOLANA_TIPPING_BETA.md`.
