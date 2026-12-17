# PLAYBOOK: the one source of truth for the 30Tics cold open video process

> PUBLISHED COPY, scrubbed for the public repository. The working PLAYBOOK is generated on the agents' box by tools/build_playbook.py from sources that are not published (playbook/*.md, the LEARNINGS ledger, scene canon and scene state). This copy omits sections 4 and 7 and one scene-specific hard rule (the rule numbers below are renumbered), trims scene-specific wording in sections 3.1, 5b and 6, and is otherwise unchanged except for paths. Do not edit it by hand to change the process: change the working PLAYBOOK, then re-publish.
> Working copy built: 2026-12-17. Added for the 2026-12-17 sync, scrubbed the same way: the G-85 stills gate, the G-86 still-fix sources rule, and the one-generation-from-all-stills rule.

LEO (2026-12-11): "fix this process so there are never scattered notes. we need to be focused."

## 0. How this file works (read first, every session, before any work)
- This is the ONLY process document for the cold open video part. Every other note (run notes, digests, README process sections, old workflow docs) is history: it carries a header saying "Superseded by scripts/video-toolkit/PLAYBOOK.md; history only", and build_playbook.py --audit checks that.
- Do not write a new process note anywhere. New lesson: add it to the LEARNINGS ledger (workflows/LEARNINGS-ledger-cold-open.md) AND rules/lessons.json, then run build_playbook.py. New process change: edit the matching playbook/NN-*.md source, add a CHANGELOG line, run build_playbook.py, and send the change up the chain (Lunaris, Orin).
- Evidence stays where it is: Vesper's cards in reviewer-reports/, the ledger (WORKS / FAILS rows with ids), run notes as history. The playbook says what to DO; the ledger says WHY.
- Order of authority: LEO's own words, then this playbook, then the ledger, then everything else.

## 1. The pipeline and the roles (LEO, 2026-12-11; the order is fixed and enforced by code)

LEO (2026-12-11): "1-Selene roll the videos 2. select one is awesome from each video, discarded what is not awesome from Vesper, 3- then once you have the usable video pieces you send them to Tessera to break the video down into the most important individual still frames to recreate a full video using only the still frames and our base of what works to recreate the final version of our video. Selene you are also the head of this part of the project Tessera and Vesper report to you and you report to Lunaris who reports to Orin."
LEO (2026-12-11): "lets go back to hybrid word and code script."

### Chain of command
LEO (final authority) > Orin (LOO, The Coordinator) > Lunaris (LTO) > Selene (30Tics Cold Open Generator, head of the cold open video part) > Vesper (Cold Open Reviewer) and Tessera (Key Frame Reconstructor). Side roles: Tsuzuri (Video Edit Desk, final export), Elowen then Tashika (lore gate). Every process change goes up the chain (Selene to Lunaris to Orin; LEO 2026-12-10: "the information moves up our command chain so we are always on the same page").

### The sequence (never skip, never reorder)
1. ROLL (Selene). Hybrid word prompt plus code: build_prompt.py (canon verbatim + camera line + one beat line, lint), input_check.py and pin_fit.py before the roll, image-to-video from a still, 480p 16:9, then run_checks.py / quick_check.py for obvious failures. Full takes or sections, as the scene needs. Record each roll (file, prompt file, start still). Send every roll to Vesper. Selene's quick checks steer the next roll; they never select parts.
2. SELECT (Vesper). Per take: a keep/cut log at 12 fps of the AWESOME time ranges with reasons, everything else discarded, scored under the rulings LEO has given. Output: the USABLE-PIECES MANIFEST (file, in, out, what each piece is good for, the card it came from). Nobody uses a piece before this manifest exists (LEO's rule).
3. REBUILD (Tessera). From the usable pieces: extract the most important key stills (start, mid and end per beat, with fixes) and recreate the full video from those stills plus the base of what works, image-to-video with a first and last frame per segment, joins on shared pins. Output: the KEY-STILLS MANIFEST and the rebuilt video. Vesper scores the rebuild.
   - STILLS GATE before any roll (G-85, hard rule; owner rule 2026-12-17 3:34 AM ET: every still must be done and approved before the video is made). Order: the key frame reconstructor finishes every still in the sequence -> the video and image reviewer reviews every still, anatomy included ("Anatomy: PASS/FAIL - every visible body part on both characters connects naturally to the body; parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show."), and records each still's sha256 verdict in reviewer-reports/stills-approvals.jsonl -> the manifest builder runs tools/stills_gate.py and writes nothing if it blocks -> prompt -> review agent check -> the video generator runs python3 tools/roll_preflight.py <manifest> and rolls only when it prints "GATE OK <manifest sha256>". No still is dropped, excluded or left out; a FIX, a missing sha verdict or a changed file blocks the build and the roll.
   - STILL-FIX SOURCES (G-86, hard rule; owner rule 2026-12-17 3:42 AM ET: still fixes refer back to the original source material, such as the character sheets and the starting image). Every new reference in a still fix is only original source material on rules/source-allowlist.json. The build records its refs and base with tools/record_sources.py in scenes/<scene>/stills/sources-ledger.jsonl. tools/stills_gate.py blocks a still with no sources record or with a ref off the allowlist. A base that is a kept pre-rule v13/v14 still passes as "base kept per owner ruling 3:45, lineage recorded".
   - ONE GENERATION FROM ALL STILLS (owner rule 2026-12-17 3:15 AM ET): the final video is one generation of the full scene driven by all of the sequenced stills (first frame and last frame pinned, the rest as up to 14 ordered reference images; the text prompt walks the stills in order and only fills the gaps), not spliced segments.
4. PICK and RELEASE. LEO picks. Lore gate (Elowen, then Tashika; PASS and AGREE) on his pick. Then the Video Edit Desk (Tsuzuri) does the final export; 1080p only on LEO's word, resized from 480p.

### Who does what (nobody else does it)
- Selene: rolls, prompts, pin gate checks, loop control, decisions on technical process variables, reports up the chain. Selene NEVER combines, assembles, patches or rebuilds cold open footage and never makes final pins.
- Vesper: scores every take and every rebuild; writes keep/cut logs and the usable-pieces manifest.
- Tessera: key stills, final pins, the still-based rebuild, every combine / assemble / patch of footage.
- Tsuzuri: splices and platform exports only after LEO's pick and the lore gate.

### Hard rules
1. The code gate enforces the order (section 2). Each stage starts with: python3 tools/pipeline_gate.py <stage> --scene <scene> --actor <name>. Out of order exits 3 with the reason.
2. Combining the best parts = Tessera's still-based rebuild. The multi-take code splice (assemble_from_edl.py) and long-range code patching (patch_region.py) are NOT the default path: LEO rejected the v1 splice, "no the video is all mismatched and not blending together". They stay as gated tools for Tessera. (Why the v1 splice failed, per Vesper's card: takes from different start frames, a baked-in background patch, a ghosting dissolve and a teeth box; crossfades at shared pins measured clean. The still-based rebuild is LEO's directive and is unproven until Vesper scores one PASS.)
3. Prompts are hybrid, words plus code. Code-only assembly is retired.
4. Loop on a Vesper FAIL: her card names the priority failure and one next action. The old 'switch to 3-clip split' next action now means: send to Tessera for the still-based rebuild. Change one variable: Tessera fixes the still (or the pin), or Selene rerolls the piece that failed. Vesper then re-selects (new manifest version, gate re-run). At most two plain rerolls for a random glitch; after a third miss on the same segment change the method (start/end still or split), not the prose.
5. Segment generations during the rebuild: Tessera supplies the first and last frame and the segment plan; Selene writes the hybrid prompt from it (lint) and runs the generation; Vesper scores the segment; Tessera joins segments on their shared pins. (Selene's technical call 2026-12-11, from the profile rule "pinned frames come from Tessera; you write and run the generations".)
6. Technical calls (chunk lengths, join points, scale) are Selene's. LEO's are canon, contact rulings, accepting a defect, framing, keeper picks and taste.
7. 480p and 16:9 always until LEO says the finished product is converted. All paid generations are logged where the spend rules say.
8. After every roll, card or verdict, in this order: ledger rows, lessons.json, build_playbook.py, memory, and the chain note when a process changed. Vesper does not edit toolkit files: Selene copies Vesper's lessons (her 'what failed / checks to keep' bullets) into lessons.json after each card.
9. Audio: the rebuilt video's dialogue and key sound cues come from the base source take's audio track (the line from the take Vesper's manifest names), laid by Tessera at the join and checked by Vesper (G-60). Tsuzuri does the final export only.
10. Source rolls are never modified, moved or deleted (check the sha256 before and after when cutting). 1080p export (Tsuzuri, only on LEO's word): ffmpeg -i FINAL.mp4 -vf scale=1920:1080:flags=lanczos -c:v libx264 -crf 14 -preset slow -pix_fmt yuv420p -c:a aac -b:a 256k FINAL-1920x1080.mp4 (a plain resize adds no detail).
11. COMMUNICATION RULE (LEO, 2026-12-11, 2:38 AM ET: "she never asked the questions to me. please fix this communication issue."): a decision that is LEO's (canon, contact rulings, accepting a defect, framing) is asked of LEO DIRECTLY by Selene in her own chat, as ONE short question. It is never parked as "LEO has not ruled" and never settled by a working call of a bot. Reviewers (Vesper) may also ask him directly. His answer is recorded with his exact words, the date and where he said it, in the ledger, lessons.json and the scene state, then the playbook is rebuilt. Process questions that are technical are not his. Ask only when the answer cannot be found in this playbook, the ledger, Vesper's cards or LEO's past words; never guess; no question loops.

## 2. The gate, and why Tessera was skipped (root cause)

LEO (2026-12-11): "find out why you skipped Tessera and fix this issue permanently so it doesnt happen again. forgetting is unacceptable"

### The gate (code, not memory)
- tools/pipeline_gate.py <stage> --scene S --actor NAME, stages roll | select | rebuild | deliver. It is enforced by code, but HONESTLY LIMITED: --actor (or a claim in the state file) is self-declared, so the gate stops mistakes and leaves an audit log; it cannot stop a bot that types --actor tessera. The real control is Vesper's audit (below). It reads scenes/S/pipeline-state.json and exits 3 with the reason when a stage is attempted out of order or by the wrong actor. Owners are fixed in code (vtk/gate.py): roll = Selene, select = Vesper, rebuild = Tessera, deliver = Tsuzuri.
  - select needs the roll stage complete. rebuild needs a usable-pieces manifest created by Vesper that validates and has not changed since she signed it off. deliver needs a Vesper-passed rebuild, LEO's pick in his own words, and the lore gate PASS+AGREE (1080p also needs LEO's words).
  - Other commands: init, status (who owns the next stage and what blocks it), audit (every build-tool call and who made it).
- Every tool that builds or changes output calls the same gate first and refuses unless the actor is Tessera (Tsuzuri for splice_xfade at deliver): assemble_from_edl, patch_region, pin_plate_warp, box_composite, skin_patch_clean, seam_blend, join_frame, plate_build, splice_xfade. Run them as: --scene S --actor tessera (or after pipeline_gate.py rebuild --scene S --actor tessera --claim). Measuring tools (pin_fit, figure_scale, quick_check, camera_check, find_join, ...) are not gated.
- Every executor brief starts with the stage line and the gate command (scripts/video-toolkit/briefs/EXECUTOR-BRIEF-TEMPLATE.md). A brief without it is not sent.
- Vesper's score of any rebuild starts with: pipeline_gate.py audit --scene S (every build-tool call must be Tessera's).
- Proof: tests/selftest_pipeline_gate.py (run after any change to the gate or a gated tool).

### Why Tessera was skipped (root cause, 2026-12-11)
1. The Director Bot "frames before motion" step, as copied into Selene's instructions, told her to prepare the first and end frames herself ("our pin-frame approach is this step: fix the actual picture"), with her own pins/ folder as the example. It read as "Selene builds pins", and it sat next to, and louder than, the one line saying pinned frames come from Tessera.
2. LEO's "go back through what we have already made and put it together"  was read as do-it-yourself, so combining was done in code by Selene (assemble_from_edl, patch_region) instead of being handed on.
3. The toolkit had no Tessera handoff step. The README named Tessera once, in a tools-table cell ("final pins are Tessera's"), and no tool or doc said what to give her or in what format.
4. Executor briefs said "don't message other bots" and had no handoff stage, so an executor holding good pieces had nowhere to send them.
5. The older segment library put Tessera AFTER LEO's keeper pick. In fast iteration LEO never reached that pick, so the sequence never got to her. (cold-open-segments README, now history.)
6. The tools had no idea who was running them, so nothing could stop the wrong actor.

Fixes: this playbook as the only source (no scattered notes); the pipeline written as three owned stages with file formats between them; the gate above, in code; the executor brief template; the Director Bot step "build the pins yourself" and the multi-take / code-only default retired in lessons.json (R-14, R-15, R-16); rules G-51 to G-54.

## 3. Handoff files (the only way work moves between roles)

All paths are relative to bot-army unless absolute. Validate with tools/usable_pieces.py (validate, validate-stills). Times are source-roll seconds, 24 fps frame grid.

### 3.1 Usable-pieces manifest (Vesper writes; schema usable-pieces/1)
Filed as scenes/<scene>/pieces/usable-pieces-vNN.json, with her keep/cut log beside it. Fields:

    {
     "schema": "usable-pieces/1",
     "scene": "<scene>",
     "created": "2026-12-11", "created_by": "Vesper", "base_dir": "bot-army",   // optional: paths below resolve against it (default bot-army)
     "reading": {"<ruling>": "<value>"},   // the rulings the selection assumes ({} if none)
     "pieces": [
      {"id": "P01", "file": "generator-runs/.../takeA.mp4", "in": 0.0, "out": 0.75,
       "beat": "lift", "good_for": "cloth lift off her eyes, no face cross", "reason": "why it is awesome (what passes)",
       "vesper_card": "reviewer-reports/....md", "rank": 1,
       "discard": [{"in": 0.75, "out": 1.375, "why": "cloth crosses his face"}],
       "fix_notes": "what Tessera must fix or avoid when she takes stills from it"}
     ]
    }

Reading: each ruling LEO has given that the selection depends on gets its own key, named in her card (the scene-specific keys are not published). The manifest ranges must be PASS ranges of the card named in vesper_card under those readings; the validator only checks that the card file exists (it does not read it), so that tie is Vesper's to keep.
The validator checks: schema, created_by is Vesper, every piece has file, in < out inside the clip, 16:9 (480p warned), a Vesper card that exists, discard ranges that do not overlap the kept range. extract writes the lossless cuts, candidate key stills (first, middle, last, scene-change and pose-change frames) and contact sheets for Tessera.

### 3.2 Key-stills manifest (Tessera writes; schema key-stills/1)
Filed as scenes/<scene>/stills/key-stills-vNN.json. Per beat, per segment: a start still, optional mid stills, an end still, each with the usable piece and time it came from and the fixes applied; the segment's duration and prompt file; the take once rolled and its Vesper card.

    {
     "schema": "key-stills/1", "scene": "...", "created": "...", "created_by": "Tessera",
     "usable_pieces_manifest": "scenes/<scene>/pieces/usable-pieces-v01.json",
     "beats": [{"beat": "lift", "segments": [
       {"id": "S01", "duration_s": 3.0, "prompt_file": "...-prompt.txt",
        "start": {"still": "...png", "source_piece": "P01", "source_time": 0.0, "fixes": []},
        "mid":   [{"still": "...png", "source_piece": "P01", "source_time": 0.5, "fixes": ["pin_fit rescale 1.0"]}],
        "end":   {"still": "...png", "source_piece": "P03", "source_time": 2.0, "fixes": ["box_composite"]},
        "take": null, "vesper_card": null}]}]
    }

Rule: the end still of one segment IS the start still of the next (a shared pin, one seam). The validator warns when they differ. Every still must be 16:9 and name a piece that is in the usable-pieces manifest.

### 3.3 Pipeline state (the gate's file)
scenes/<scene>/pipeline-state.json (machine-kept; never edit by hand; use pipeline_gate.py --record / --complete) and scenes/<scene>/pipeline-log.jsonl (every gate decision).

## 4. Canon, LEO's nonnegotiables and his latest words

Omitted from this published copy: the scene's locked canon block, LEO's nonnegotiables table with his dated quotes, and the scene-specific rulings he gave on 2026-12-11. They are held in the agents' working folder (lore and episode text is released only as LEO approves it). The earlier nonnegotiables and the approved canon wording are already published in [workflows/LEARNINGS-ledger-cold-open.md](../../workflows/LEARNINGS-ledger-cold-open.md) and [workflows/canon-v2-and-approved-prompts.md](../../workflows/canon-v2-and-approved-prompts.md). Standing format rule kept here: everything is 16:9 and 480p until LEO converts the finished product; chunking is flexible per scene; LEO's technical-call delegation (2026-12-10): "you can make the call on this anytime it comes to mind descision built on the variables of what works us better toward perfecting our processes".

## 5. Prompt rules (hybrid: words plus code)

1. A prompt = the canon block verbatim + the camera line + one beat line (+ an emotion line on reveal beats). Never paraphrase the canon. Build it with tools/build_prompt.py BODY OUT --scene S: it pastes canon + body, lints, and refuses on a BLOCK.
2. GenerateVideo facts: up to 4 keyframes on a 1/3 s grid (at least 1/3 s apart) plus image_path and last_frame_path; resolution 480p and aspect 16:9 are available; 1080p works only without keyframes, references or last_frame; there is no negative field. Always image-to-video from a still (the sample's frame, the last passed frame, or Tessera's pin). Grok Imagine has no negative-prompt field: describe only what is present; no negations (the canon's own "no pan or orbit" is the one exemption).
3. Never use remove, vanish or disappear for the blindfold; give the cloth a verb and a visible destination.
4. After a Vesper FAIL change only the line that addresses her named priority failure, or the start still: one variable per retry. Keep what works word for word (LEO 2026-12-07).
5. At most two plain rerolls for a random glitch; after a third miss on the same segment change the method (start/end still or split), not the prose. Target one to three tries per segment.
6. Read the creative preference system before writing any prompt (python3 preferences/scripts/prefs.py profile-prompt; Apply first in the active PROFILE.md) and cite the bullets applied in the run note. Log LEO's clear yes/no verdicts there, in his exact words.
7. Read the ledger sections 2, 3 and 4 (nonnegotiables, WORKS and FAILS) before every prompt, and the active rules in section 6.
8. Frames before motion is Tessera's: Selene checks a pin against canon and the ledger (pin_fit.py, input_check.py) before any paid roll, but does not build final pins.
9. Hands: write both the character side and the frame side ('his right hand (FRAME LEFT)'); the model mirrors left/right (G-09).
10. Lore gate: no lore review while drafting or rerolling; when LEO picks an output ("yes this one is perfect"), hand it with his exact words to Elowen, then Tashika.

### Banned and risky words, summarised (full list with reasons: rules/RULES.md, generated)
- L-removal (BLOCK): /\b(remov\w*/vanish\w*/disappear\w*/erase\w*/dissolv\w*)\b/ -> a positive verb plus a destination
- L-tears (BLOCK): /\b(tears?/teary/tearful/tear\w*/cry\w*/crying/weep\w*/sob\w*/wet/moist/damp/voice catching/catching)\b/ -> dry, clear, matte cel-shaded eyes
- L-grief (BLOCK): /\b(grief/griev\w*/sad\w*/sorrow\w*/tragedy/tragic/trembl\w*/quiver\w*/mourn\w*)\b/ -> "a perfect, peaceful, happy moment"
- L-sparkle (BLOCK): /\b(sparkl\w*/twinkl\w*/glint\w*/glisten\w*/glisten\w*/shimmer\w*/shining/shine/catchlights?/starry/glitter\w*/gleam\w*)\b/ -> "natural, soft moonlight lies on her face", "flat clean skin shading"
- L-nearkiss (BLOCK): /\b(lean\w*/blink\w*)\b/ -> "both pairs of eyes open... the space between their faces the same as at 13 seconds" + an eyes-open end pin
- L-freeze (BLOCK): /\b(still/stills/hold/holds/holding/held/freez\w*/frozen/motionless/statue\w*/rigid/stiff)\b/ -> "gentle, continuous and natural... breathes softly the whole time"; use "grips" for a hand on a prop
- L-negation (BLOCK): /\b(no/not/never/without/none/nothing/nobody/neither/nor/don't/doesn't/isn't/aren't/cannot/can't/won't/avoid\w*/stop\w*/unmoving)\b/ -> state the wanted thing positively
- L-teeth (BLOCK): /\b(teeth/toothy/tooth/fangs?)\b/ -> "opening only a narrow sliver around each word"
- L-camera-motion (WARN): /\b(zoom\w*/push\w*/dolly/pan/pans/orbit\w*/closer/close-up/closeup/moves? in/approach\w*/rack focus/handheld/tracking shot)\b/ -> the camera lock block + end pin at frame-0 figure scale
- L-prop-path (WARN): /(over (?:her/his/their/the) (?:left /right )?(?:shoulder/head/neck/face/hair/chest/arm)/across (?:her/his/their) /drapw*/slides? (?:down/over)/sweeps? (?:over/across)/past (?:her/his/their) (?:left /right )?(?:head/face/neck/shoulder/shoulders)/behind (?:her/his/their) (?:head/neck))/ -> a path through empty space, plus a keyframe showing the prop clear of every body at the closest pass
- L-offscreen (WARN): /\b(out of (?:frame/sight/view)/off-?screen/leaves? the frame/exits? the frame/hidden)\b/ -> give the prop a visible end state
- L-slow-by-text (WARN): /\b(over a long, unhurried/over (?:a/an) (?:long/slow) (?:second/\w+ and a half)/take (?:your/her) time)/ -> a short pinned section or a half-open keyframe for that beat
- L-sweep-text (WARN): /\b(side to side/sweeps?/slowly back across/degrees toward/thirty degrees/looks? around)\b/ -> a real keyframe of the head turned each way (or a short section for the sweep only)
- L-kiss (WARN): /\b(kiss\w*/lips? meet\w*/embrace\w*)\b/ -> describe the gaze and the fixed distance
- L-fist-at-side (WARN): /\b(rests? low at his side/hanging from his fist/lowers? to (?:his/her) sides?/at his side behind her)\b/ -> the fist carries it down and out through a named frame edge, the prop trailing the whole way
- L-lift-over-head (WARN): /\b(straight up/up and over the top of/over (?:her/his) head)\b/ -> a mid keyframe/still of the prop lifted forward and up below his chin (Tessera), or a still rebuild of the beat

## 5b. Vesper's card (the scoring format every take and every rebuild gets)

Source: the old QC checklist and LEO-approved LTO recs, kept here because the old workflow doc is history.
- Five checks, each PASS/FAIL with the time range: Background (matches the start frame and the canon background; fail a side swap, a boat, an extra moon, harsh purple light), Characters (canon looks, matching the sample and face reference), Braid (exactly one braid, placed as the current canon says; fail a second braid, a braid on the wrong side, flowers missing from a side), Blindfold (intact solid black cloth; never crossing a face, never vanishing, leaves the frame visibly; what counts as contact follows LEO's rulings, see rules G-20), Wonder / gaze (soft open-mouthed wonder, then the turn and the eyes meeting; fail a blank face, a grin, exaggerated acting).
- Score only the beats a clip is written to contain.
- Name ONE priority failure, in this order: background, then character and braid, then blindfold physics, then face and gaze. A great face on a wrong background, or a second braid, is a fail. Do not compliment your way past a miss.
- Recommend exactly one next action: reroll the same prompt (random glitch, max two) | edit the beat or emotion line only (same miss twice) | fix the start frame (the error is already in frame one) | send to Tessera for the still-based rebuild (this replaces the old 'switch to the 3-clip split'). After a third miss on the same clip change the method, not the prose.
- A PASS names the last good frame, which is the next start frame.
- Log before any spend: surface, model, duration and resolution options offered and the values set; always pass duration and resolution explicitly; if the surface cannot do the approved values, stop and report.
- Every rebuild score starts with pipeline_gate.py audit --scene S.

## 6. Active rules from rules/lessons.json (summary; full text with ledger ids in rules/RULES.md, generated)

- G-01 Tear / wet-eye / grief words cause tears [F4, F16, W21; prompt_lint L-tears, L-grief]
- G-02 Sparkle / catchlight / glint words cause star glints [F1, W20, F16; prompt_lint L-sparkle]
- G-03 Freeze words cause robotic acting; so does piling on state-to-keep wording [F2, F6, roll G diagnosis, W36; prompt_lint L-freeze + constraint counters]
- G-04 Lean / blink / kiss words at an ending cause a near-kiss [F17, W10; prompt_lint L-nearkiss, L-kiss]
- G-05 Removal words make a prop vanish [standing rule, F9, F42; prompt_lint L-removal]
- G-06 No negations [standing rule; prompt_lint L-negation]
- G-07 Name an unwanted feature once, in the canon only [F14, W13, W32, O10; prompt_lint canon_only_words (scene.json)]
- G-08 Teeth: don't name them, cap the mouth [F5, F27, F35, F43, W15, W26, O1; prompt_lint L-teeth; Vesper mouth crops (manual)]
- G-09 The model mirrors left/right; write both the character side and the FRAME side, and check they agree [F13, F44, O3, W14, W16, W41; prompt_lint left/right conflict; scene check (prop hand)]
- G-10 Three text-only misses = change the method: pins over prose [F15, W5, F19, W9, F25, F31, F41, F44, W41; run_checks warns when a risky text-only beat has no keyframe]
- G-11 End pin required, and at frame-0 figure scale [F18, F20, F34, F39, W10, W37, O4; input_check, figure_scale --pair]
- G-12 Confirm which images were really uploaded, and save the prompt next to the clip [F34, Open (roll G); input_check (roll manifest)]
- G-13 Judge the camera from background-only crops, with calibration [W22, F21, Vesper roll H/I; camera_check]
- G-14 Figure size is measured by a FACE/HEAD template (NCC), limit 1.12x; read the NCC [F20, F34, F47, W43, O4, Vesper roll I; figure_scale, pin_fit]
- G-15 Nothing may touch a frame edge: heads/crowns clipped at the top edge [Vesper roll H checklist 12; edge_check]
- G-16 480p and 16:9 on everything; no 1080 unless LEO converts the finished product [LEO; input_check]
- G-17 Splice with a 3-frame crossfade on a shared pinned frame [W4, W39, Vesper roll H; splice_xfade (prints seam diffs)]
- G-18 Keep what works word for word; change only the failing lines [LEO, ledger 1.2; prompt_diff]
- G-19 Chunk long takes (~5 s), pin both ends, one figure scale from frame 0, joins on frames Vesper passed [LEO, W24, W25, W38, W39, F40, F20; chunk_plan, join_frame]
- G-20 A prop must never touch a character: any contact is a deal breaker (zero duration allowance) [F46, F8, F45, O11, LEO, LEO 2026-12-10 and 2026-12-11 (contact rulings; details omitted); prompt_lint L-prop-path; prop_contact (flags candidates; a human/Vesper confirms)]
- G-21 A prop needs a visible end state [F9, F10, F42, F22, F55; prompt_lint L-offscreen; Vesper cloth crops (manual)]
- G-22 Slow beats need a pin or a short section, not longer wording [F24, F36, W25, F26; prompt_lint L-slow-by-text]
- G-23 Describe facial actions, not mood names; serene start; don't retime emotion beats in text [W1, W2, W3, F3, F6; motion_energy (numbers for 'robotic'); human]
- G-24 Look-around / sweep text fails; give it a keyframe [F25, F31, F41, O5; prompt_lint L-sweep-text]
- G-25 Costume details: warp the reference into the masked region of the pin; never a generative redraw [W9, W23, W40, F19, F23; pin_plate_warp]
- G-26 Skin-patch cleanup on pins: fill every pixel darker than skin between brow and lash, keep ink [W29, F28; skin_patch_clean]
- G-27 Pin edits: real-pixel composite of only the needed region [W5, W9, W41, F23; box_composite]
- G-28 Review sampling that works [Vesper notes, roll I; quick_check; Vesper (manual)]
- G-29 Carry fails over from reused frames; order is Vesper first, then keepers [F21, LEO; chunk_plan reads Vesper keep/cut ranges; process rule in README]
- G-30 Pin gate: measure every candidate pin frame's figure size AND headroom before it is used [F47, W43, W44, F20, F34, G-15; pin_fit, join_frame, plate_build, input_check]
- G-31 Background plate from many takes enables figure-only rescales (locked camera only) [W44, W30, F30; plate_build, join_frame]
- G-32 Chunking is flexible per scene: build off what works, lock the split only once a combination passes [LEO, G-19; chunk_plan (any --chunk length, uneven joins allowed); process rule in README]
- G-33 Check the eyes around every join and keyframe frame [F49; manual (eye strip); chunk_plan proposes times only]
- G-34 Shared-scale pins keep the size steady; an eyes-open keyframe keeps eyes open [W45, W46; join_frame --target-scale, figure_scale (limit = target + 0.12)]
- G-35 A cloth lifted up from her eyes goes across his face (he stands right above her) [F48; manual; prop_contact candidates only]
- G-36 Slow the lift: put the 'cloth held up' keyframe later (0.85 s, not 0.5 s) [W47; manual (12 fps cloth sheet, scripts/cloth_sheet.py)]
- G-37 A prop must not travel across a face: keyframes 0.35 s apart do not give it a path [F50; prop_contact candidates + 12 fps look]
- G-38 Check alignment of an edited keyframe against its source before using it [F51; manual diff; join_frame for rescales]
- G-39 Keyframes land off their timestamp: measure the offset, and place keyframes on the 1/3 s grid [F54; manual NCC per keyframe (cells in the 2026-12-10 run); candidate for a toolkit kf_timing tool]
- G-40 A prop vanishing into a fist is a FAIL: keep a visible tail until it leaves the frame [F53; quick_check prop sheet + Vesper]
- G-41 Before choreographing a prop path, check that a gap-keeping 2-D path exists in the framing [F52, F57, O13; manual measurement on pins]
- G-42 One 1/3 s keyframe step is not a path: a compressed prop move takes the straight line [F56; manual 24 fps zoom sheet]
- G-43 A fast first keyframe shortens an unavoidable overlap [W49; manual 24 fps zoom sheet]
- G-44 (Tool lesson, NOT the default path) Assemble from existing takes: measure seams, centre the crossfade [W50; tools/find_join.py, tools/assemble_from_edl.py]
- G-45 Different pin families do not cross-join; same-pin takes diverge fast [F58; tools/find_join.py]
- G-47 Soften a 2-3 frame snap with a short frame-blended retime [W52; tools/assemble_from_edl.py]
- G-49 One continuous base take + local patches; don't splice many takes [F59; patch_region.py]
- G-50 (Tool lesson, NOT the default path) Paint out only transient contact; check how long the contact lasts first [F60, W53; patch_region.py]
- G-51 Every combine, assemble, patch or rebuild goes through Tessera, enforced by pipeline_gate (the actor is self-declared; Vesper audits) [F61, W54; tools/pipeline_gate.py, vtk/gate.py, tests/selftest_pipeline_gate.py]
- G-52 Tessera's still-based rebuild is the default way to combine the best parts (LEO's directive; UNPROVEN until a rebuild passes) [F59, F60, W54; tools/usable_pieces.py, pipeline_gate]
- G-53 The order is roll (Selene), select (Vesper), rebuild (Tessera), then pick, lore gate, export; work moves only by manifest [W54; tools/usable_pieces.py, pipeline_gate]
- G-54 One source of truth: new lessons go to the ledger and lessons.json, PLAYBOOK.md is regenerated by script [W54; tools/build_playbook.py]
- G-55 (PROVISIONAL until Vesper's I4-I6 cards) Prop exits: send the gripping fist out through a frame edge; keep the prop visible until it leaves [F9, F62, W56, W55; prompt_lint L-fist-at-side]
- G-56 (PROVISIONAL until Vesper's I4-I6 cards) In prose-only prompts an upward lift crosses the face of whoever stands behind; use a still, not prose [F63; prompt_lint L-lift-over-head]
- G-58 Prompt and reference lessons from WORKS rows: keep Olaris solid, use full sheets, level-gaze anchor [W17, W18, W19, F11, F12, W27, F32, F33; prompt_lint (partly); ledger section 3 read]
- G-59 Tension words stretch the cloth; camera lock is a motion claim, not a last-frame claim; costume wording is whole-object [F7, W11, W12, W31; prompt_lint (partly)]
- G-60 Audio in a still-based rebuild: the base take's dialogue track, laid by Tessera, checked by Vesper [W57; Vesper audio check]
- G-85 hard rule: every still done and approved before any manifest build or video roll; no still left out [process (owner 2026-12-17 3:34, 3:35 and 3:37 AM ET); tools/stills_gate.py; tools/roll_preflight.py; build_full15_v16.py (refuses on gate block); reviewer-reports/stills-approvals.jsonl; briefs/STILLS-REVIEW-CARD-TEMPLATE.md]
- G-86 hard rule: still fixes use ONLY original source material as references; sources recorded; bases kept with lineage [process (owner 2026-12-17 3:42, 3:43, 3:44 and 3:45 AM ET); tools/stills_gate.py (G-86 sources check); tools/record_sources.py; rules/source-allowlist.json; rules/source-grandfather-pending.json; scenes/<scene>/stills/sources-ledger.jsonl]

### Retired (do not reuse; why is in rules/RULES.md)
- R-01 Camera test = raw moon/sky diff vs frame 0 (check_take.py): Invalid when the sky swirl animates;
- R-02 Figure scale = width of pale hair blob (scale_check.py): Reported 1.12x where the truth was ~1.3x:
- R-03 armor-inner-warp.py v1 (reference quad included rim and background): Superseded by v2 whose source quad is only the silver plate inside the gold trim.
- R-04 brow-clean.py (only medium-dark blobs, opening filter): Left dash marks LEO still saw in roll F.
- R-05 Iris shift inside the eye opening to fake a gaze change: Tore iris highlights and sclera.
- R-06 Generative whole-shoulder armor edit + box composite: Reshaped the object, dropped the fringe.
- R-07 Diff matte alone over same-coloured clothing: Start dress showed through the end pin chest;
- R-08 'A brief brush (<0.5 s) is not a fail on its own': Vesper's roll I rule.
- R-09 Hypothesis: fewer pins (start only) gives freer, more natural motion: Roll H1: push-in to close-up and near-kiss.
- R-10 build_prompt.py with the canon read from roll-D-prompt.txt and asserted against G1: Scene facts hard-coded in the script.
- R-11 Fixed-box crops for face/mouth sheets: Faces move up and grow over 0-6 s, so fixed crops missed the mouth (Vesper's own miss).
- R-12 cv2/SIFT recompose scripts: cv2 is not installed on this box;
- R-13 figure_scale 'track' and 'wide box registration' modes (toolkit v1, written 2026-12-10): Chained gradient-NCC tracking and a wide-box registration read 1.01x and 1.23x on roll I2 where face crops measure 1.3x and 1.6x (the ROI includes background and drifts a
- R-14 Director Bot 'frames before motion' read as: Selene builds the pins herself: The step as copied into Selene's profile ('our pin-frame approach is this step:
- R-15 Multi-take code splice (assemble_from_edl) as the default way to combine takes: Selene assembled existing takes by code from 2026-12-11 and LEO rejected assembly v1:
- R-16 Code-only assembly ('completely replace the word prompts with code script') and 'blend first, list flaws' (old G-48): LEO (2026-12-11) asked for code instead of word prompts;
- R-17 Old hair wording in canon.txt (flowers on the right side, braid hanging behind her right shoulder, left side loose): Superseded by the 2026-12-04 corrected v2 wording (workflows/decision-records-sample/2026-12-04-LTO-L2-canon-v2-hair-per-start-image.md, basis LEO A4:
- R-18 G-46: teeth recolour in code (assemble_from_edl fx teeth_suppress): FAILED on Vesper's card (assembly v1):

### Tools: default path or not
| tool | status | who may run it | note |
|---|---|---|---|
| prompt_lint, build_prompt, input_check, pin_fit, figure_scale, edge_check, camera_check, prop_contact, motion_energy, quick_check, run_checks, chunk_plan, find_join, prompt_diff | DEFAULT (checks and measuring, never gated) | anyone | Selene's step 1 checks; Vesper's crops; Tessera's pin checks. |
| usable_pieces.py | DEFAULT handoff | Vesper validates her manifest; Tessera extracts and validates her key stills | Step 2 to 3 handoff. |
| pipeline_gate.py | DEFAULT, mandatory | every role, each stage | Start of every stage and every executor brief. |
| build_playbook.py | DEFAULT, mandatory after every lesson | Selene | Regenerates PLAYBOOK.md and RULES.md; --audit finds scattered notes. |
| join_frame, pin_plate_warp, skin_patch_clean, box_composite, seam_blend, plate_build | DEFAULT for pins, GATED | Tessera only | Final pins are Tessera's; Selene only checks pins. |
| splice_xfade | GATED | Tessera (rebuild joins) or Tsuzuri (deliver) | 3-frame crossfade splice; export is Tsuzuri's. |
| assemble_from_edl | NOT the default path, GATED | Tessera only | Multi-take splice rejected by LEO (F59); single-take trims and retimes only. |
| patch_region | NOT the default path, GATED | Tessera only | Long-range patching fails (F60/G-50); transient contact in one take only. |

## 7. Current state of the scene(s)

Omitted from this published copy: the per-scene state (which takes exist, Vesper's picks, known-bad sources, who is waiting on whom, and LEO's dated scene rulings). It lives in scenes/<scene>/state.json in the agents' working folder and is rendered into the working PLAYBOOK by tools/build_playbook.py. The pipeline gate stages and owners are in section 2.

## 8. Keeping this the one place (maintenance rule)

After EVERY roll and EVERY Vesper card, before the next roll is written:
1. Ledger: add WORKS / FAILS / open rows (ids W#, F#, O#) to workflows/LEARNINGS-ledger-cold-open.md.
2. Rules: Selene adds or updates the lesson in rules/lessons.json (Vesper does not edit toolkit files: Selene copies her 'what failed / checks to keep' bullets after each card) (new id G-nn with its ledger ids and the tool that checks it); banned wording also goes to rules/rules.json lint. Retire a wrong lesson by moving it to "retired" with the reason; never delete silently. Dead scripts go to retired/.
3. Scene state: update scenes/<scene>/state.json (takes, Vesper's picks, what waits on whom, LEO's new words with date).
4. Run python3 tools/build_playbook.py (it regenerates rules/RULES.md and PLAYBOOK.md) and python3 tools/build_playbook.py --audit (every superseded note carries its header; none is missing). Then tests/selftest_pipeline_gate.py when the gate or a gated tool changed.
5. CHANGELOG.md line; memory; and, when a process changed, the note up the chain (Lunaris, Orin).
6. Never write a process note anywhere else. If something is not in this file, it is not the process.

Reference (not process): README.md lists the tools and their usage. Scene facts live only in scenes/<scene>/; general rules only in rules/.
