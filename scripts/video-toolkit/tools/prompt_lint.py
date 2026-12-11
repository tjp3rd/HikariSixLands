#!/usr/bin/env python3
"""prompt_lint.py PROMPT.txt --scene NAME [--json]
Lints a full roll prompt (canon + body) against the general rules (rules/rules.json) and the scene's facts.
 * canon must appear verbatim at the start (BLOCK if not) and is then exempt from word rules;
 * banned words (BLOCK) / risky words (WARN) with the reason and ledger id;
 * words the scene allows only in the canon (scene.json canon_only_words);
 * left/right: every 'his/her left|right ... (FRAME LEFT|RIGHT)' pair must agree for a character facing the camera;
 * constraint counters (chin/gaze/lips/clean/beats/words, freeze score) warn past the thresholds (roll G's freeze);
 * scene checks from scenes/NAME/checks.py (prompt_checks).
Exit 1 on BLOCK/FAIL. ASK findings are conflicts only the owner can settle: do not edit canon, ask."""
import argparse, importlib.util, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, load_rules, load_scene, read_text, sha256

SIDE = re.compile(r"\b(his|her|their)\s+(left|right)\b", re.I)
FRAME = re.compile(r"\bFRAME\s+(LEFT|RIGHT)\b")


def split_canon(text, scene):
    canon = read_text(scene["canon_file"]).strip()
    t = text.lstrip()
    if t.startswith(canon):
        return canon, t[len(canon):].strip(), True
    return canon, text, False


def lr_pairs(full, scene, rep):
    toks = [(m.start(), "side", m) for m in SIDE.finditer(full)] + [(m.start(), "frame", m) for m in FRAME.finditer(full)]
    toks.sort(key=lambda x: x[0])
    chars = scene.get("characters", {})
    untagged = 0
    pending = None
    checked = 0
    for pos, kind, m in toks:
        if kind == "side":
            if pending is not None:
                untagged += 1
            pending = (pos, m)
        else:
            if pending is not None and pos - pending[0] <= 70:
                pm = pending[1]
                faces = chars.get(pm.group(1).lower(), {}).get("faces", "camera")
                side = pm.group(2).lower()
                expect = {"camera": {"right": "LEFT", "left": "RIGHT"}, "away": {"right": "RIGHT", "left": "LEFT"}}[faces][side]
                checked += 1
                if m.group(1) != expect:
                    rep.add("FAIL", "left-right-conflict", "'%s' is followed by FRAME %s but a character facing %s has that side on FRAME %s: \"...%s\"" % (pm.group(0), m.group(1), faces, expect, full[max(0, pm.start() - 10):m.end() + 5].replace("\n", " ")), "F13, O3")
                pending = None
            else:
                pending = None
    if pending is not None:
        untagged += 1
    rep.add("PASS" if checked else "INFO", "left-right-pairs", "%d character-side/FRAME pairs checked, %d character-side phrases without a FRAME tag (mirroring risk: tag them)" % (checked, untagged), "G-09")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    rules = load_rules(); scene = load_scene(a.scene)
    text = read_text(a.prompt)
    rep = Report("prompt_lint %s [%s]" % (os.path.basename(a.prompt), a.scene))
    canon, body, ok = split_canon(text, scene)
    h = scene.get("canon_sha256")
    if h and sha256(scene["canon_file"]) != h:
        rep.add("BLOCK", "canon-file", "scenes/%s/canon.txt does not match its recorded sha256: the canon was edited. Restore it or ask the owner." % a.scene, "standing rule")
    if not ok:
        rep.add("BLOCK", "canon-verbatim", "the prompt does not start with the scene's canon block verbatim", "standing rule")
    else:
        rep.add("PASS", "canon-verbatim", "canon block present verbatim (%d chars)" % len(canon))
    allow = set(w.lower() for w in scene.get("allow_words", []))
    for r in rules["lint"]:
        hits = sorted(set(m.group(0).lower() for m in re.finditer(r["regex"], body, re.I)) - allow)
        if hits:
            rep.add(r["severity"], r["id"], "%s -> %s | use instead: %s" % (", ".join(hits), r["reason"], r.get("instead", "")), r["ledger"])
    for w in scene.get("canon_only_words", []):
        n = len(re.findall(r"\b%s\w*\b" % re.escape(w), body, re.I))
        if n:
            rep.add("BLOCK", "canon-only-word", "'%s' appears %d time(s) outside the canon block: naming it elsewhere seeds it" % (w, n), "F14, W13")
    lr_pairs(text, scene, rep)
    # constraint counters on the full prompt (like the roll G diagnosis)
    th = rules["thresholds"]["constraint_warn"]
    cnt = {k: len(re.findall(v, text, re.I)) for k, v in rules["constraint_patterns"].items()}
    cnt["words"] = len(text.split())
    freeze = cnt["chin_level"] + cnt["gaze_level"] + cnt["lips_together"]
    line = " ".join("%s=%d" % (k, v) for k, v in cnt.items()) + " freeze_score=%d" % freeze
    over = [k for k in cnt if k in th and cnt[k] > th[k]] + (["freeze_score"] if freeze >= th["freeze_score"] else [])
    rep.add("WARN" if over else "PASS", "constraint-counters", ("past threshold: %s | " % ", ".join(over) if over else "") + line + " (roll G: chin 4 gaze 5 lips 8 beats 10 words 1290 = robotic)", "G-03, F2, F6")
    cp = os.path.join(scene["_dir"], "checks.py")
    if os.path.exists(cp):
        spec = importlib.util.spec_from_file_location("scene_checks", cp); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        if hasattr(mod, "prompt_checks"):
            mod.prompt_checks(text, body, scene, rep)
    rep.print()
    sys.exit(rep.code())


if __name__ == "__main__":
    main()
