# Reference: release v1 readiness checklist

This reference lists the checks that a local `v1.0.0` release candidate of
`animepipe` must pass before it is called ready. It is a checklist for review;
it does not publish, push, or merge anything. Pushing or merging a release
requires explicit user authorization.

## 1. Spend ceiling and ValidationGate

- [ ] Every project config keeps `allow_paid` at `False` and `budget_usd_cap`
      at `0.0`. `animepipe.ops.project_config` refuses any layer that tries to
      change either value.
- [ ] `animepipe.ops.project_init` refuses `allow_paid=True`, and the
      `allow_paid` check of `animepipe.ops.preflight` passes.
- [ ] `animepipe.skinning.provider_router` never selects live or paid
      `Skinning`: every decision has `estimated_cost_usd` of `0.0`, and a
      request with `allow_paid=True` raises `PermissionError`.
- [ ] `animepipe.adapter.rpc_studio` rejects any JSON-RPC params value that
      sets `allow_paid` to true.
- [ ] Every `ShotContract` and `BeatSheet` passes the `ValidationGate`
      (`animepipe validate`), including resolution, budget, audio and
      `PostRecipe` bounds.
- [ ] `BlueprintRoute` shots still use the `$0` `manual_handoff` default for
      their `SkinProvider`, `ControlPass` and `HeroFrame` inputs.

## 2. Code quality and tests

- [ ] `ruff check --no-cache` on the `animepipe` package and `tests` reports 0 errors.
- [ ] `pytest -q -W error -p no:cacheprovider tests` passes with 0 failures,
      0 skipped and 0 warnings.
- [ ] No inline lint or type-checker suppression comments exist in
      `animepipe/` or `tests/`.
- [ ] The full studio end-to-end test passes, covering bootstrap, preflight,
      the demo episode, finishing, QA and release notes.
- [ ] The local benchmark (`run_local_benchmark`) reports `passed` true.

## 3. Hygiene and public-repository checks

- [ ] `animepipe hygiene --root animepipe` and `animepipe hygiene --root docs`
      report 0 findings.
- [ ] No `__pycache__/`, `.pytest_cache/`, `.ruff_cache/` or other cache or
      build directories are present.
- [ ] No retired terms, private project, lore, story, character or bot names,
      secrets, or absolute host paths appear in code, docs or fixtures.
- [ ] No lore, story or character content is included unless the user has
      approved that exact item for the public repository.
- [ ] Snapshot folders are unchanged (`animepipe snapshot-verify`).
- [ ] Any pull request is opened as a draft, and is never merged without the
      user's explicit go-ahead.

## 4. Loudness, subtitle and aspect QA

Loudness presets in `animepipe.post.loudness_presets`:

| Preset | Target LUFS | Tolerance LU | True peak max dBTP | LRA max LU |
| --- | --- | --- | --- | --- |
| `youtube` | -14.0 | 1.0 | -1.0 | 20.0 |
| `broadcast_ebu_r128` | -23.0 | 0.5 | -1.0 | 20.0 |
| `broadcast_atsc_a85` | -24.0 | 2.0 | -2.0 | 20.0 |
| `streaming_cinema` | -27.0 | 2.0 | -2.0 | 20.0 |
| `social_short` | -14.0 | 1.0 | -1.0 | 15.0 |
| `podcast_dialogue` | -16.0 | 1.0 | -1.0 | 10.0 |
| `web_preview` | -16.0 | 1.0 | -1.0 | 20.0 |

- [ ] `check_loudness_compliance` passes for the preset of each delivery
      target.

Subtitle readability defaults of `audit_subtitles` in
`animepipe.qa.subtitle_qa`:

| Limit | Default | Severity when exceeded |
| --- | --- | --- |
| `max_cps` | `20.0` | warn |
| `max_line_length` | `42` | warn |
| `max_lines` | `2` | warn |
| `min_duration_ms` | `500` | warn |
| `max_duration_ms` | `7000` | warn |
| `min_gap_ms` | `0` | warn |

- [ ] `audit_subtitles` reports `passed` true (no `error` issues such as
      `cue_overlap`, `empty_cue` or `invalid_timestamp`).
- [ ] Subtitle timing offsets were corrected with
      `animepipe.post.subtitle_sync` (`shift_subtitles`, `fix_cue_overlaps`)
      where needed.
- [ ] `animepipe.qa.aspect_audit` finds no unintended letterbox or pillarbox
      bars and confirms the expected aspect ratio.
- [ ] Sound effect cues pass `validate_sfx_cue_sheet`.

## 5. Continuity and assets

- [ ] `audit_series_continuity` passes for the `SeriesLedger`: no
      `same_shot_conflict`, `locked_fact_violation` or
      `unexplained_state_flip` findings.
- [ ] `find_duplicate_assets` was reviewed for the release assets.
- [ ] Every delivered shot is a `Keeper` chosen by the user. Only the user
      decides whether a candidate replaces a `Keeper`.

## 6. Release notes

- [ ] `build_release_notes(before_manifest, after_manifest)` in
      `animepipe.ops.release_notes` was run between the previous release
      manifest and the candidate manifest.
- [ ] The `ReleaseDiff` lists of added, removed and modified files, modules
      and CLI commands were reviewed, and every change is intended.
- [ ] The rendered Markdown release notes are included with the candidate.

## 7. Independent review PASS gate

- [ ] An independent review of the candidate returned PASS after inspecting
      the test, lint, hygiene and documentation results.
- [ ] Any finding from that review was fixed and locked by a regression test
      or lint rule, and the review was repeated.
- [ ] The user has given explicit authorization before any push, release or
      merge.

## Related

- [Tutorial: full studio demo](../tutorials/full-studio-demo.md)
- [How to bootstrap and preflight a project](../how-to/bootstrap-and-preflight-project.md)
- [How to package and audit a release](../how-to/package-and-audit-release.md)
- [QA and continuity checks](qa-and-continuity-checks.md)
- [Glossary](glossary-12-terms.md)
