<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

IGS: Level 2
Opened: 2026-12-17 1:38 AM ET
Completed: 2026-12-17 1:38 AM ET
Status: RESOLVED
Decided by: Technical officer (LTO), pipeline lead (LEO, 1:32 AM: "[technical officer] runs the pipeline, [video generator] focuses on the final video")

# Stills scripting under the code-script-only rule

Context: LEO, 1:35 AM ET: "make sure we are using code script for making our still images and videos. we should not being using wording prompts anymore." Key frame reconstructor raised two questions.

1. One-off pixel scripts: allowed, because they are code and contain no word prompts. Use the toolkit tools (patch_region.py, box_composite.py, seam_blend.py) wherever they fit. When a one-off is needed, save it as a .py file next to the stills build and log the exact command, so it can be rerun. If the same one-off pattern is needed a second time, make it a tools/ script.
2. Key frame reconstructor adds tools/upconvert_stills.py. It reads key-stills-vNN.json, applies a PIL Lanczos resize from 848x480 to 1280x720 with no crop or pad, writes the vNN-720/ folder and manifest, and logs hashes. It is pure code with no prompt text.

Nothing is spent, posted or changed in canon. video and image reviewer's QC and the hold for LEO's OK are unchanged.
