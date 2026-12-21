# 30Tics Fan Agent Lean MVP: Solana Tipping (Beta, Hidden by Default)

Beta tipping is an optional, receive-only support preview for the Demo
Kiosk. It is **HIDDEN by default**. The module `solana_tipping` is pure
standard library and fully offline: it never makes network calls, never
signs anything and never handles private keys or wallet recovery
secrets. Tipping is unrelated to rendering: `animepipe`, the headless
animation pipeline, never touches wallets.

## Relation to the 4-gate model

Tipping visibility is separate from, and additional to, the release 4-gate
model (Gate 1 Lore `Elowen -> Tashika`, Gate 2 Mamori Rights & Clearance,
Gate 3 Platform / AI-Disclosure / Conduct, Gate 4 LEO owner approval).
Mamori approval and LEO approval appear in both.

## Components

- **Receive-only public Solana address placeholder.**
  `BetaTippingConfig.public_recipient_address` defaults to `""` (no address
  configured). Only a public Solana mainnet address may be stored;
  `network` must be `solana-mainnet`.
- **Address validation.** `validate_solana_public_address` requires a
  base58 address of 32-44 characters (`BASE58_RE =
  ^[1-9A-HJ-NP-Za-km-z]{32,44}$`). Base/EVM `0x` addresses are rejected
  ("Solana mainnet address required; Base/EVM 0x addresses are not
  accepted"). Input that looks like a wallet recovery secret, and secret-looking
  values, are rejected.
- **Solana Pay URI.** `build_solana_pay_uri` builds
  `solana:<recipient>?amount=...&spl-token=...&reference=...&label=...&message=...`.
  Supported assets are `SOL` and `USDC` (USDC mainnet mint
  `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`). Amounts must satisfy
  `0 < amount <= 10000`.
- **Placeholder QR SVG.** `render_deterministic_qr_svg` draws a
  deterministic 25x25 finder-patterned SVG labelled
  `BETA SOLANA PAY QR PLACEHOLDER — USE PLAIN ADDRESS FALLBACK IF UNSCANNED`.
  It is **not** a standards-compliant, scannable QR code. Always show the
  plain address fallback (`plain_address_fallback`) next to it until a
  scannable QR encoder is added.
- **Read-only RPC verification stub.** `ReadOnlyRpcVerifier` only builds
  JSON-RPC request payloads (`getSignaturesForAddress` for a reference,
  `getTransaction` for a signature) and parses responses offline with
  `verify_parsed_transfer`. It performs no network I/O and never signs or
  holds keys.

`build_kiosk_tipping_payload` returns the URI, placeholder QR SVG and plain
address fallback only for a fully approved config; otherwise it returns
`{"visible": False, "status": "hidden", "reasons": [...]}`.

## Visibility: hidden by default

`GET /api/tipping` on the localhost kiosk (`127.0.0.1:3847`) returns
**`403`** with:

```json
{"visible": false, "status": "hidden", "reason": "Requires Mamori + Kotoha + LEO + public_hosting approvals"}
```

The kiosk shows tipping (`tipping_is_visible`) only when **all** of these
hold:

1. `FanAgentConfig.beta_tipping_visible=True` (default `False`);
2. `BetaTippingConfig.enabled=True` (default `False`);
3. Mamori rights approval: `mamori_approved=True`;
4. Kotoha financial approval: `kotoha_approved=True`;
5. LEO approval: `leo_approved=True`;
6. LEO public hosting green-light: `public_hosting_approved=True`;
7. a non-empty, valid base58 Solana public address in
   `public_recipient_address` (Base/EVM `0x` rejected).

`BetaTippingConfig` itself refuses `enabled=True` unless the address and
all four approvals are present. `is_tipping_publicly_visible` additionally
requires `network == "solana-mainnet"` and a valid address, and lists every
missing reason.

When visible, the kiosk payload is `status: beta_visible` with `network`,
`recipient`, `sns_name` and the disclaimer
`Beta tipping preview only. Receive-only public address; no private keys or wallet recovery secrets are stored or served. Not publicly hosted.`

The beta disclaimer text is:
`BETA — Optional support only. Zero promises of NFTs, tokens, or governance. Solana mainnet only (never bridged Base SOL).`

Even when every flag is set, the kiosk remains a localhost preview; public
hosting is outside the MVP scope.
