# Reference: ecosystem integration seams

This page lists the v1.3 seams that let `animepipe` connect to the other parts
of the creative ecosystem: brief intake, lifecycle events, distribution
handoff, contract migration, style tokens, returned-clip checks, and local
production digests. Each seam is a local Python API with plain JSON inputs and
outputs, so another tool can call it without sharing internal state.

The seams are not wired into the `animepipe` command line yet. None of them
posts, publishes, uploads, or spends; those actions require explicit user
authorization.

## 1. Shared seam rules

| Rule | Detail |
| --- | --- |
| Local and `$0` | Standard library (plus local `ffmpeg`/`ffprobe` where media is read). No network client is imported. |
| Deterministic | No timestamps or clock reads in outputs; identical inputs give identical JSON. |
| Portable paths | Paths written into manifests and reports are relative POSIX paths. Absolute paths, drive letters, and `..` escapes are rejected or replaced. |
| Clean-room | No private lore, story, character, or bot names, and no platform brand names. Channel labels are generic. |
| Plain JSON | Inputs and outputs are JSON-compatible dicts, lists, and dataclasses with `to_dict()`. |

## 2. Brief intake

Module: `animepipe.adapter.brief_intake`.

| API | Purpose |
| --- | --- |
| `validate_brief_request(data)` | Returns a `BriefIntakeResult` with `accepted`, `errors`, `warnings`, and the normalized `request`. |
| `compile_brief_to_shot_contract(req)` | Compiles a single-shot brief into a `ValidationGate`-valid `ShotContract`. |
| `compile_brief_to_sequence(req)` | Compiles a brief into `sequence_contract`, `shot_contracts`, and `contract_paths`. |

Caps: each shot at most 15 s, at most 24 shots, total at most 180 s. A brief
that asks for paid spend is rejected, and every compiled contract carries
`allow_paid: false`. Each compiled `ShotContract` references the `AssetPack`
named by the brief (default `asset_pack`).

## 3. Lifecycle event bus

Module: `animepipe.adapter.event_bus`.

| API | Purpose |
| --- | --- |
| `EventBus(path, secret)` | Append-only signed JSONL log. `emit(...)`, `read(flt, verify=True)`, `verify_all()`. |
| `emit_stage_event(path, secret, stage, status, ...)` | Appends an event whose `event_type` is `stage.<status>`. |
| `read_event_log(path, flt=None, secret=None)` | Reads envelopes in order, optionally filtered and verified. A missing log reads as empty. |
| `verify_event_signature(envelope, secret)` | Constant-time HMAC-SHA256 check; returns `False` on mismatch or invalid envelope. |
| `compute_event_signature(event, secret)` | Computes the signature of an event. |
| `canonical_json(payload)` | Sorted keys, compact separators, non-finite floats rejected. |

Each `EventEnvelope` has `format` (the package name followed by `.event_envelope`), `version` (1),
`algorithm` (`hmac-sha256`), `event`, and `signature`. A `PipelineEvent` has
`seq`, `event_type`, `stage`, `shot_id`, `sequence_id`, and `payload`. `seq` is
the number of envelopes already in the log, so no wall-clock time is stored.
An `EventFilter` selects by `event_type`, `stage`, `shot_id`, and
`sequence_id`. Corrupt lines or non-monotonic sequence numbers raise
`EventBusError`. Keep the signing secret outside the repository.

## 4. Distribution handoff

Module: `animepipe.adapter.campaign_bridge`.

| API | Purpose |
| --- | --- |
| `build_distribution_manifest(slots, artifacts)` | Returns a `DistributionManifest` with `slots`, `matches`, `unassigned_artifacts`, `summary`, and `ready`. |
| `match_exports_to_slots(exports, slots)` | Returns `{"slots": [...], "unassigned_artifacts": [...]}`. |
| `validate_distribution_manifest(manifest)` | Checks a manifest dict and reports problems. |
| `portable_relative_path(value, label)` | Normalizes a portable relative path or raises `CampaignBridgeError`. |

A `CampaignSlot` needs `slot_id` and `aspect_ratio`, and may set
`max_duration_s`, `formats`, `channel` (default `generic`),
`require_thumbnail`, `require_captions`, and `accepted_clearance` (default
`cleared`). Artifact kinds are `video`, `thumbnail`, and `caption`. For video,
the longest cut that fits the duration ceiling wins, ties broken by path. Slot
status is `matched`, `partial`, or `unmatched`. The manifest schema name is
`distribution_manifest`, version `1.0`.

## 5. Social export and QA modules

| Module | Main APIs |
| --- | --- |
| `animepipe.post.social_reframe` | `reframe_clip`, `compute_crop_rect`, `get_preset_spec`, `PRESET_SPECS` for `16:9`, `9:16`, `1:1`, `4:5`. |
| `animepipe.post.teaser_cutdown` | `plan_cutdown_segments`, `build_teaser_cutdown`, `CutdownSpec`; targets 15, 30, 60 s. |
| `animepipe.post.thumbnail_picker` | `pick_hero_thumbnail`, `extract_thumbnail_candidates`, `score_frame_pil`. |
| `animepipe.post.caption_burnin` | `burn_in_captions`, `build_caption_ass`, `validate_caption_safe_area`, `CaptionStyle`. |
| `animepipe.qa.hook_pacing` | `analyze_shot_pacing`, `evaluate_hook_strength`, `FORMAT_PRESETS`. |
| `animepipe.qa.safe_zone` | `audit_frame_safe_zones`, `check_box_safe_zone`, `PLATFORM_SAFE_ZONES`. |

See [Take in a brief and produce social exports](../how-to/intake-brief-and-social-exports.md).

## 6. Release and provenance modules

| Module | Main APIs |
| --- | --- |
| `animepipe.contract.provenance` | `record_asset_provenance`, `verify_provenance_ledger`, `check_clearance_ready`, `ProvenanceLedger`. |
| `animepipe.contract.episode_manifest` | `build_episode_manifest`, `validate_episode_manifest`, `compute_episode_runtime`, `compute_season_runtime`, `safe_episode_id`. |
| `animepipe.ops.release_packager` | `build_release_package`, `verify_release_package`, `safe_release_id`. |
| `animepipe.qa.delivery_audit` | `audit_delivery_package`. |

See [Package and audit a release](../how-to/package-and-audit-release.md).

## 7. Contract migration

Module: `animepipe.contract.migration`.

| API | Purpose |
| --- | --- |
| `detect_contract_version(data)` | Returns `v0`, `v1.0`, `v1.1`, `v1.2` (the latest layout), or `unknown`. |
| `migrate_shot_contract(data)` | Returns a `MigrationResult` with `migrated`, `changed`, `source_version`, `target_version`, and `steps`. |
| `migrate_sequence_contract(data)` | Same for a `SequenceContract`. |

Migration works on a deep copy and never mutates the input. It is idempotent:
migrating an already migrated document changes nothing. Steps include removing
legacy version labels, renaming legacy key aliases, normalizing `resolution`,
filling documented defaults (`fps` 24, zero-cost `budget`,
`blueprint.execution_mode` of `manual_handoff`), and converting legacy shot
maps into ordered lists. Run the `ValidationGate` on the migrated document
before use.

## 8. Style bible and returned clips

| Module | Main APIs |
| --- | --- |
| `animepipe.skinning.style_bible` | `load_style_bible`, `validate_style_bible` (returns a list of problems, empty when valid), `merge_style_into_prompt(prompt, bible, provider="generic")`. |
| `animepipe.skinning.handoff_verify` | `verify_returned_clip`, `verify_dropbox_batch`, `HandoffExpectation`. |

A style bible stores visual style tokens (lighting, palette, line weight,
atmosphere, negative-prompt tokens) as JSON supplied by the caller. It carries
no lore, story, or character content. `merge_style_into_prompt` appends tokens
in fixed category order for the `Skinning` prompt of a `SkinProvider`.

## 9. Local production digest

Module: `animepipe.ops.telemetry_summary`.

| API | Purpose |
| --- | --- |
| `aggregate_run_reports(report_paths, ledger_path=None, event_log_path=None)` | Returns a `WeeklyDigest` of `ProductionMetrics`: shots, pass and fail rates, cache hit rate, duration, fallbacks, and spend. |
| `render_digest_markdown(digest)` | Renders the digest as deterministic Markdown. |

Only local files are read and nothing is written. Sources are labelled by file
name only, and absolute path tokens in copied text become `<external>`.

A `BeatSheet` from the human story writers can be split into `ShotContract`s
with `scene-split`; see [Direct performance beats](../how-to/direct-performance-beats.md).

## 10. Downstream seams

The mastered exports, distribution manifest, release package, QA reports, and
event log are the handoff points for later ecosystem parts such as audience-
facing tools and social media playbooks. Those parts stay separate for now; the
seams above keep their inputs and outputs as portable JSON and media files.

## Related

- [Take in a brief and produce social exports](../how-to/intake-brief-and-social-exports.md)
- [Package and audit a release](../how-to/package-and-audit-release.md)
- [Receipt and cache spec](receipt-and-cache-spec.md)
- [CLI reference](cli-reference.md)
- [Glossary](glossary-12-terms.md)
