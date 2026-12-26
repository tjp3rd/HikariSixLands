# Prompt compile and Pre-Roll lint

Prompt compile turns a ShotContract into a Kling 4.5 structured prompt, and the 20-check Pre-Roll lint reports failures, warnings, and telemetry such as camera-cue coverage and character budget before any generation.

## Sub-features

- `compile-kling45` compiles a structured Kling 4.5 prompt through `prompt-compile --structured --model kling-4.5-preview`.
- `preroll-clean` requires `run_preroll_lint` to report 0 fails and 0 warns.
- `telemetry-camera` requires non-zero `camera_cue_count` and reports block shares and timed beats.
- `budget-check` requires `lint_prompt` to report no errors and the prompt to fit the structured Kling 4.5 budget.
- `negative-camera` proves a 3-beat prompt with camera cues stripped raises `PREROLL_20_CAMERA_CUE_COVERAGE`.
- `negative-budget` proves an over-budget prompt raises `prompt_too_long`.

## How to get to it (user POV)

- Run `python -B -m animepipe.cli --json prompt-compile --contract <shot.json> --beat-sheet <beats.json> --provider kling --model kling-4.5-preview --structured`.
- Call `animepipe.skinning.preroll_lint.run_preroll_lint` and `prompt_telemetry` from Python for a prompt written elsewhere.
- Call `animepipe.skinning.prompt_compiler.lint_prompt` with `model="kling-4.5-preview"` and `profile="structured"`.

## Driving it with verify_e2e.py

Preconditions:

- `doctor` exits 0.
- Stage 1 has copied the fixture into `ws/` (the helper derives the Kling 4.5 contract there).

- **Full chain.** Run `$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID"`. `evidence/summary.json` shows `"prompt_compile_and_preroll_lint": true`.
- **Compile.** `evidence/03_prompt_lint.json` shows the `prompt-compile` transcript with exit code `0`, `compiled.model` `kling-4.5-preview`, and `compiled.passed` true. The prompt text is saved as `evidence/03_compiled_prompt.txt`.
- **Lint.** `preroll_lint.fail_count` is `0`, `preroll_lint.warn_count` is `0`, and `prompt_telemetry.camera_cue_count` is greater than `0`.
- **Budget.** `lint_prompt_normalized.issues` is empty and `char_count` is within `max_chars` (`52000` for the structured profile).
- **Negative camera probe.** `negative_stripped_camera.report` has `timed_beat_count` `3`, `camera_cue_count` `0`, and a `PREROLL_20_CAMERA_CUE_COVERAGE` warning. The probe prompt is saved as `evidence/03_negative_no_camera_prompt.txt`.
- **Negative budget probe.** `negative_over_budget.report.passed` is `false` with a `prompt_too_long` issue.

## Gotchas

- The synthetic bridge contract is 1.5 s with `blueprint.control_mode` `pinned_keyframes`. Kling 4.5 accepts durations in `[3, 45]`, and `pinned_keyframes` is not a Kling control mode, so compiling the fixture unchanged fails. The helper derives `kling45/kling45_contract.json` from it (duration 6.0 s, provider `kling`, model `kling-4.5-preview`, control mode `start_end_frame`) and renames the beat label `1.5s action gap bridge` to `action gap bridge` because the embedded `1.5s` conflicts with the new duration (`PREROLL_01_DURATION_AND_PARAMS`).
- `lint_prompt` reports a `not_normalized` warning on every multi-line structured prompt because block newlines count as irregular whitespace. That warning is layout, not content; the helper checks the normalized text separately and still requires zero `lint_prompt` errors on the raw text.
- The fixture's blueprint prompt contains `locked camera`, which counts as a camera cue. The negative probe removes that phrase before compiling three beats; otherwise `PREROLL_20` stays silent.
- `PREROLL_20_CAMERA_CUE_COVERAGE` is a warning and only applies at three or more timed beats.
- `prompt-compile --structured` exits `1` when `preroll_lint` has any fail, but warnings alone do not fail it. Read `preroll_lint.warn_count`.
