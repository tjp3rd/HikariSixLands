# animepipe Directions Library

The single source of truth for using `animepipe`, the headless, model-agnostic animation
pipeline core (v0, a local `$0` `manual_handoff` 3-shot vertical slice). It is written for
human creators and for AI agents or CLI orchestrators alike. The library is plain Markdown
with no build step.

> ### Standing Guardrails
>
> - **`$0` by default.** Every run uses `manual_handoff` with `allow_paid: false`. The
>   `ValidationGate` rejects `blueprint.execution_mode: "api_live"` and any
>   `estimated_cost_usd > 0` unless paid spend is explicitly allowed. v0 ships no live API transport.
> - **Clean-room isolation.** No private lore, story or character content, secrets, or
>   credentials belong in the repository, its docs, or its test fixtures. Fixtures are
>   synthetic geometric placeholders.
> - **Green before commit.** The `ValidationGate` must pass on every input, and `pytest`
>   and `ruff` must be green before any commit or pull request.
> - **Authorization.** All consequential actions (push, merge, spend, publish, delete shared skills) require explicit user authorization; 3-way consensus is a quality gate only.

## Quick pick

| If you are... | Start here | Then |
| --- | --- | --- |
| **I am a human creator...** who wants to see the pipeline work end to end | [Tutorial: quickstart v0](tutorials/quickstart-v0.md) | [Prepare an AssetPack](how-to/prepare-asset-pack.md), [Author a ShotContract](how-to/author-shot-contract.md), [Run a PostRecipe](how-to/run-post-recipe.md) |
| **I am an AI agent / CLI orchestrator...** driving `animepipe` headlessly | [CLI reference: Headless Agent Contract](reference/cli-reference.md#headless-agent-contract) | [Receipt and cache spec](reference/receipt-and-cache-spec.md), [Troubleshoot fallback and GC](how-to/troubleshoot-fallback-and-gc.md) |

## Canonical terminology

Use only the 12 locked canonical terms, defined in the [glossary](reference/glossary-12-terms.md):

`ShotContract`, `AssetPack`, `PuppetRoute`, `BlueprintRoute`, `ControlPass`, `HeroFrame`,
`BeatSheet`, `Skinning`, `SkinProvider`, `PostRecipe`, `ValidationGate`, `Keeper`.

## Tutorials (learning by doing)

- [Quickstart v0](tutorials/quickstart-v0.md): a `$0` synthetic 3-shot run from setup to `gc`.
- [Full studio demo](tutorials/full-studio-demo.md): bootstrap, preflight, and run a synthetic `$0` demo episode end to end.

## How-to guides (task runbooks)

- [Prepare an AssetPack](how-to/prepare-asset-pack.md)
- [Prepare audio stems](how-to/prepare-audio-stems.md)
- [Author a ShotContract](how-to/author-shot-contract.md)
- [Manual handoff to Grok Imagine](how-to/manual-handoff-grok-imagine.md)
- [Run a PostRecipe](how-to/run-post-recipe.md)
- [Mark a Keeper and hand it off](how-to/mark-keeper-handoff.md)
- [Troubleshoot fallback and GC](how-to/troubleshoot-fallback-and-gc.md)
- [Direct performance beats](how-to/direct-performance-beats.md)
- [Assemble a sequence and export EDL/OTIO](how-to/assemble-sequence-and-edl.md)
- [Run the QA gate and Keeper regression diff](how-to/run-qa-gate-and-regression.md)
- [Run an episode sequence](how-to/run-episode-sequence.md)
- [Master delivery exports](how-to/master-delivery-exports.md)
- [Intake a brief and build social exports](how-to/intake-brief-and-social-exports.md)
- [Package and audit a release](how-to/package-and-audit-release.md)
- [Localize and export stems](how-to/localize-and-export-stems.md)
- [Triage fan prompts and build playbooks](how-to/triage-fan-prompts-and-playbooks.md)
- [Bootstrap and preflight a project](how-to/bootstrap-and-preflight-project.md)

## Reference (authoritative lookup)

- [Glossary of the 12 canonical terms](reference/glossary-12-terms.md)
- [CLI reference](reference/cli-reference.md), including the [Headless Agent Contract](reference/cli-reference.md#headless-agent-contract)
- [Receipt and cache spec](reference/receipt-and-cache-spec.md)
- [Performance vocabulary](reference/performance-vocabulary.md)
- [SkinProvider matrix](reference/provider-matrix.md)
- [QA and continuity checks](reference/qa-and-continuity-checks.md)
- [Ecosystem integration seams](reference/ecosystem-integration-seams.md)
- [Studio QA and finishing](reference/studio-qa-and-finishing.md)
- [Release v1 readiness checklist](reference/release-v1-readiness-checklist.md)

## Explanation (background and rationale)

- [Architecture and guardrails](explanation/architecture-and-guardrails.md)

## Drift check

`tests/test_docs_sync.py` keeps this library in sync with the code. It checks that every
file listed here exists, that every CLI subcommand is documented, that all 12 canonical
terms appear, that no retired terms, bot names, internal paths, or private lore appear,
that the authorization sentence above is present, and that no relative link is broken.
