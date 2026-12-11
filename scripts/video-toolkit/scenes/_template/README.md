# New scene template

1. `cp -r scenes/_template scenes/<scene-name>`
2. Paste the canon block into `canon.txt` exactly (never reword it) and run `python3 tools/set_canon_hash.py <scene-name>`.
3. Fill `scene.json`: characters and which way they face (camera/away), figure ROIs (`scale_rois`), the frame-edge watch, camera landmarks (things that must not move), the prop and its hands if any, and `text_fail_beats` for beats that are known to fail as text.
4. Optional: copy an existing scene's `checks.py` (not published here) and replace its checks with this scene's facts. `checks.py` may define `prompt_checks(full, body, scene, rep)`.
5. Add roll manifests to `rolls/` (see the roll manifest fields in tools/input_check.py) so `run_checks.py` can check inputs.
6. Only scene facts go here. General lessons go in `rules/` (see the maintenance rule in the main README).
