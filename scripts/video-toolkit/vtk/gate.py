"""vtk.gate - the pipeline order gate (LEO 2026-12-11: "find out why you skipped Tessera and fix this issue permanently ... forgetting is unacceptable").

The sequence (PLAYBOOK.md): roll (Selene) -> select (Vesper) -> rebuild (Tessera) -> deliver (Tsuzuri, after LEO's pick and the lore gate).
State lives in scenes/<scene>/pipeline-state.json; every gate decision is appended to scenes/<scene>/pipeline-log.jsonl.
Two entry points:
  * tools/pipeline_gate.py <stage> ...   the stage gate (a stage cannot start, or be completed, out of order)
  * guard_cli(tool, argv)                called first thing by every tool that BUILDS or CHANGES output (assemble_from_edl, patch_region,
                                         pin_plate_warp, box_composite, skin_patch_clean, seam_blend, join_frame, plate_build, splice_xfade):
                                         refuses unless the actor is Tessera (Tsuzuri for splice_xfade at the deliver stage) and the stage
                                         prerequisites hold. Measuring tools (pin_fit, figure_scale, quick_check, ...) are never gated.
Stdlib only. Exit code 3 = refused by the gate.
"""
import datetime, hashlib, json, os, sys

from vtk import pieces as P

TOOLKIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENES = os.path.join(TOOLKIT, "scenes")
STAGES = ["roll", "select", "rebuild", "deliver"]
OWNER = {"roll": "selene", "select": "vesper", "rebuild": "tessera", "deliver": "tsuzuri"}
# builder tools: who may run them (stage prerequisites are checked for that actor's stage)
TOOL_ACTORS = {"splice_xfade": ("tessera", "tsuzuri")}
DEFAULT_TOOL_ACTORS = ("tessera",)
# facts other roles may record (relayed from LEO / the lore gate), nothing else outside the stage owner
RELAY_KEYS = ("leo_pick.", "lore.", "leo_1080.")
RELAY_ACTORS = ("selene", "lunaris", "orin", "tsuzuri", "elowen", "tashika")
REFUSED = 3


class Refused(Exception):
    pass


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def sdir(scene):
    d = os.path.join(SCENES, scene)
    if not os.path.isdir(d):
        raise Refused("no scene folder %s (copy scenes/_template first)" % d)
    return d


def state_path(scene):
    return os.path.join(sdir(scene), "pipeline-state.json")


def log_path(scene):
    return os.path.join(sdir(scene), "pipeline-log.jsonl")


def default_state(scene):
    return {"schema": "pipeline-state/1", "scene": scene, "owners": dict(OWNER),
            "stages": {"roll": {"status": "open", "rolls": [], "legacy_rolls_ref": None},
                       "select": {"status": "open", "manifest": None, "manifest_sha256": None},
                       "rebuild": {"status": "open", "claim": None, "key_stills_manifest": None, "video": None, "vesper_card": None, "vesper_verdict": None},
                       "deliver": {"status": "open", "leo_pick": {"words": None, "date": None}, "lore": {"review": None, "verification": None, "result": None},
                                   "leo_1080": {"words": None}, "export": None, "resolution": "480"}},
            "history": []}


def load(scene):
    p = state_path(scene)
    if not os.path.isfile(p):
        raise Refused("no pipeline state for scene %r (%s). Start it: python3 tools/pipeline_gate.py init --scene %s" % (scene, p, scene))
    s = json.load(open(p))
    if s.get("owners") != OWNER:
        raise Refused("state owners differ from the locked pipeline owners %s: the owners are fixed in code (vtk/gate.py), not in the state file" % json.dumps(OWNER))
    return s


def save(scene, s):
    json.dump(s, open(state_path(scene), "w"), indent=1)


def log(scene, **kw):
    kw["ts"] = now()
    try:
        with open(log_path(scene), "a") as f:
            f.write(json.dumps(kw) + "\n")
    except OSError:
        pass


def _rel(p):
    return p if os.path.isabs(p) else os.path.join(P.BOT_ARMY, p)


def _exists(p):
    return bool(p) and os.path.isfile(_rel(p))


# ------------------------------------------------------------------ prerequisites
def prereq(stage, s):
    """Problems that stop <stage> from starting (list of strings; empty = may start). Prerequisites are about the PREVIOUS stages only."""
    st, bad = s["stages"], []
    if stage == "roll":
        return bad
    if stage in ("select", "rebuild", "deliver"):
        r = st["roll"]
        if r["status"] != "done":
            bad.append("roll stage is not complete. Selene: pipeline_gate.py roll --scene %s --actor selene --complete (after the rolls are filed)" % s["scene"])
    if stage in ("rebuild", "deliver"):
        sel = st["select"]
        m = sel.get("manifest")
        if sel["status"] != "done" or not m:
            bad.append("NO usable-pieces manifest: Vesper has not completed the select stage. Nothing may be rebuilt or delivered until she lists the awesome time ranges "
                       "(PLAYBOOK.md step 2): pipeline_gate.py select --scene %s --actor vesper --manifest PATH --complete" % s["scene"])
        elif not _exists(m):
            bad.append("usable-pieces manifest missing on disk: " + m)
        else:
            err, _, d = P.validate_pieces(_rel(m))
            if err:
                bad.append("usable-pieces manifest no longer validates (%d errors, first: %s)" % (len(err), err[0]))
            elif d.get("scene") != s["scene"]:
                bad.append("manifest is for scene %r, not %r" % (d.get("scene"), s["scene"]))
            elif P.sha256(_rel(m)) != sel.get("manifest_sha256"):
                bad.append("the manifest changed after Vesper completed select (sha256 differs). She re-runs select --complete so Tessera works from the version she signed off")
    if stage == "deliver":
        rb = st["rebuild"]
        if rb["status"] != "done":
            bad.append("rebuild stage is not complete: the final video must be Tessera's still-based rebuild, scored by Vesper (PLAYBOOK.md step 3)")
        else:
            for k in ("video", "vesper_card", "key_stills_manifest"):
                if not _exists(rb.get(k)):
                    bad.append("rebuild.%s missing on disk: %s" % (k, rb.get(k)))
            if str(rb.get("vesper_verdict", "")).upper() != "PASS":
                bad.append("Vesper has not passed the rebuild (rebuild.vesper_verdict = %r)" % rb.get("vesper_verdict"))
        d = st["deliver"]
        if not (d["leo_pick"].get("words") and d["leo_pick"].get("date")):
            bad.append("no LEO pick recorded (his exact words and the date): deliver.leo_pick.words / .date")
        lo = d["lore"]
        if not (_exists(lo.get("review")) and _exists(lo.get("verification")) and str(lo.get("result", "")).upper().replace(" ", "") in ("PASS+AGREE", "PASSAGREE")):
            bad.append("lore gate not passed: need deliver.lore.review and .verification card files and result PASS+AGREE (Elowen, then Tashika)")
        if d.get("resolution") == "1080" and not d["leo_1080"].get("words"):
            bad.append("1080p export without LEO's words (deliver.leo_1080.words): 480p until LEO says the finished product is converted")
    return bad


def check(stage, s, actor):
    """(ok, messages) for starting <stage> as <actor>."""
    msgs = []
    if actor and actor != OWNER[stage]:
        msgs.append("%s belongs to %s, not %s." % (stage, OWNER[stage].capitalize(), actor))
    msgs += prereq(stage, s)
    return (not msgs), msgs


# ------------------------------------------------------------------ stage completion
def complete(stage, s):
    """Exit conditions for a stage; returns problems."""
    st, bad = s["stages"], []
    if stage == "roll":
        r = st["roll"]
        files = r.get("rolls", [])
        if not files and not _exists(r.get("legacy_rolls_ref")):
            bad.append("no rolls recorded (--add-roll FILE) and no legacy_rolls_ref")
        bad += ["roll file missing: " + x for x in files if not _exists(x)]
    elif stage == "select":
        m = st["select"].get("manifest")
        if not _exists(m):
            bad.append("record the manifest first: --manifest PATH")
        else:
            err, _, _ = P.validate_pieces(_rel(m))
            bad += ["manifest: " + e for e in err]
    elif stage == "rebuild":
        rb = st["rebuild"]
        k = rb.get("key_stills_manifest")
        if not _exists(k):
            bad.append("record rebuild.key_stills_manifest")
        else:
            err, _, _ = P.validate_stills(_rel(k))
            bad += ["key stills: " + e for e in err]
        for key in ("video", "vesper_card"):
            if not _exists(rb.get(key)):
                bad.append("record rebuild.%s (an existing file)" % key)
        if not rb.get("vesper_verdict"):
            bad.append("record rebuild.vesper_verdict (PASS or FAIL from Vesper's card; only PASS can be delivered)")
    elif stage == "deliver":
        if not _exists(st["deliver"].get("export")):
            bad.append("record deliver.export (the exported file)")
    return bad


NEXT = {"roll": "NEXT: Vesper selects: pipeline_gate.py select --scene {s} --actor vesper (keep/cut log -> usable-pieces manifest).",
        "select": "NEXT: HAND OFF TO TESSERA. python3 tools/usable_pieces.py extract MANIFEST OUTDIR, then pipeline_gate.py rebuild --scene {s} --actor tessera --claim. Selene does not assemble, patch or build final pins.",
        "rebuild": "NEXT: Vesper scores the rebuild (record the card + verdict), then LEO picks, then the lore gate (Elowen, Tashika), then the Video Edit Desk (Tsuzuri): pipeline_gate.py deliver --scene {s} --actor tsuzuri.",
        "deliver": "DONE: the export is filed. 1080p only on LEO's word."}


# ------------------------------------------------------------------ tool guard
def active_claim(s):
    return s["stages"]["rebuild"].get("claim")


def require_builder(tool, actor, scene):
    """Gate for any tool that builds or changes output. Raises Refused with the reason; logs every decision."""
    allowed = TOOL_ACTORS.get(tool, DEFAULT_TOOL_ACTORS)
    try:
        if not scene:
            raise Refused("scene unknown: pass --scene NAME (or VTK_SCENE, or a 'scene' key in the JSON config). The gate needs the scene's pipeline state.")
        s = load(scene)
        how = "flag"
        if not actor:
            actor = os.environ.get("VTK_ACTOR") or None
            how = "env"
        if not actor and active_claim(s) == "tessera":
            actor, how = "tessera", "state claim"
        if not actor:
            raise Refused("no actor. Assembly, patching and final-pin work are Tessera's: run with --actor tessera after pipeline_gate.py rebuild --scene %s --actor tessera --claim" % scene)
        actor = actor.lower()
        if actor not in allowed:
            raise Refused("%s is a build tool: only %s may run it, not %s. Selene rolls and coordinates; Vesper selects. The combine / assemble / patch / rebuild "
                          "work goes to Tessera through the usable-pieces manifest (G-51). Hand off: tools/usable_pieces.py extract, then pipeline_gate.py rebuild --scene %s --actor tessera --claim"
                          % (tool, " or ".join(a.capitalize() for a in allowed), actor.capitalize(), scene))
        stage = "rebuild" if actor == "tessera" else "deliver"
        bad = prereq(stage, s)
        if bad:
            raise Refused("%s as %s is out of order:\n    - %s" % (tool, actor, "\n    - ".join(bad)))
        log(scene, event="tool", tool=tool, actor=actor, via=how, ok=True)
        return actor
    except Refused as e:
        if scene and os.path.isdir(os.path.join(SCENES, scene)):
            log(scene, event="tool", tool=tool, actor=actor, ok=False, why=str(e)[:400])
        raise


def _pop(argv, flag):
    v = None
    i = 0
    while i < len(argv):
        if argv[i] == flag and i + 1 < len(argv):
            v = argv[i + 1]; del argv[i:i + 2]; continue
        if argv[i].startswith(flag + "="):
            v = argv[i].split("=", 1)[1]; del argv[i]; continue
        i += 1
    return v


def guard_cli(tool, argv=None, keep_scene=False):
    """Call first in a builder tool's main. Strips --actor (and --scene unless keep_scene) from argv in place, then enforces the gate.
    Scene fallbacks: VTK_SCENE, then a 'scene' key in any .json argument (EDL / patch config)."""
    argv = sys.argv if argv is None else argv
    rest = argv[1:]
    actor = _pop(rest, "--actor")
    scene = None
    if keep_scene:
        for i, a in enumerate(rest):
            if a == "--scene" and i + 1 < len(rest):
                scene = rest[i + 1]
            elif a.startswith("--scene="):
                scene = a.split("=", 1)[1]
    else:
        scene = _pop(rest, "--scene")
    scene = scene or os.environ.get("VTK_SCENE")
    if not scene:
        for a in rest:
            if a.lower().endswith(".json") and os.path.isfile(a):
                try:
                    scene = json.load(open(a)).get("scene")
                except Exception:
                    scene = None
                if scene:
                    break
    argv[1:] = rest
    try:
        actor = require_builder(tool, actor, scene)
    except Refused as e:
        sys.stderr.write("\nPIPELINE GATE REFUSED (%s):\n  %s\n  Order: roll (Selene) -> select (Vesper) -> rebuild (Tessera) -> deliver (Tsuzuri). See scripts/video-toolkit/PLAYBOOK.md.\n" % (tool, e))
        sys.exit(REFUSED)
    sys.stderr.write("pipeline gate OK: %s as %s (scene %s)\n" % (tool, actor, scene))
    return actor
