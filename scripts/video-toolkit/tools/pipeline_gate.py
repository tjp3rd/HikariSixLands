#!/usr/bin/env python3
"""pipeline_gate.py - the hard code gate for LEO's cold open pipeline (scripts/video-toolkit/PLAYBOOK.md). Forgetting a stage is not possible: out-of-order work is refused.

  pipeline_gate.py init   --scene S [--legacy-rolls FILE]     create scenes/S/pipeline-state.json
  pipeline_gate.py status --scene S                           where the scene is, who owns the next stage, what blocks it
  pipeline_gate.py <roll|select|rebuild|deliver> --scene S --actor NAME [options]
        without --complete: may this stage start? (owner + prerequisites). Exit 0 = go, 3 = refused with the reason.
        --complete: check the stage's exit conditions and close it (writes state, prints the next handoff).
        --add-roll FILE (roll) | --manifest PATH (select) | --claim / --release (rebuild: Tessera claims the build tools)
        --record key=value ...  record a fact under the stage, e.g. rebuild: key_stills_manifest=PATH video=PATH vesper_card=PATH vesper_verdict=PASS
                                deliver: leo_pick.words="..." leo_pick.date=2026-12-12 lore.review=PATH lore.verification=PATH lore.result=PASS+AGREE export=PATH
  pipeline_gate.py audit  --scene S                           every build-tool call and who made it (Vesper reads this when she scores a rebuild)

Owners are fixed in code: roll = Selene, select = Vesper, rebuild = Tessera, deliver = Tsuzuri (the Video Edit Desk, after LEO's pick and the lore gate).
The build tools (assemble_from_edl, patch_region, pin_plate_warp, box_composite, skin_patch_clean, seam_blend, join_frame, plate_build, splice_xfade) call the same
gate and refuse unless the actor is Tessera (Tsuzuri for splice_xfade at deliver) and the stage prerequisites hold. Exit codes: 0 ok, 1 usage, 3 refused.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk import gate as G
from vtk import pieces as P


def refuse(msgs, stage=None):
    sys.stderr.write("\nPIPELINE GATE REFUSED%s:\n" % (" (%s)" % stage if stage else ""))
    for m in msgs:
        sys.stderr.write("  - %s\n" % m)
    sys.stderr.write("  Order: roll (Selene) -> select (Vesper) -> rebuild (Tessera) -> deliver (Tsuzuri). See scripts/video-toolkit/PLAYBOOK.md.\n")
    sys.exit(G.REFUSED)


def setpath(d, dotted, val):
    ks = dotted.split(".")
    for k in ks[:-1]:
        d = d.setdefault(k, {})
    d[ks[-1]] = val


def parse_val(v):
    try:
        return json.loads(v)
    except Exception:
        return v


def status(s):
    print("scene %s" % s["scene"])
    nxt = None
    for st in G.STAGES:
        ok, msgs = G.check(st, s, None)
        d = s["stages"][st]["status"]
        print("  %-8s owner=%-8s status=%-5s %s" % (st, G.OWNER[st], d, "" if ok else "BLOCKED: " + msgs[0]))
        if nxt is None and d != "done":
            nxt = st
    print("  next stage: %s (%s)" % (nxt or "none, all done", G.OWNER.get(nxt, "-")))
    cl = G.active_claim(s)
    if cl:
        print("  rebuild claim: %s (build tools accept that actor)" % cl)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["init", "status", "audit"] + G.STAGES)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--actor")
    ap.add_argument("--complete", action="store_true")
    ap.add_argument("--claim", action="store_true"); ap.add_argument("--release", action="store_true")
    ap.add_argument("--add-roll", action="append", default=[]); ap.add_argument("--manifest")
    ap.add_argument("--record", nargs="*", default=[]); ap.add_argument("--legacy-rolls")
    a = ap.parse_args()
    actor = a.actor.lower() if a.actor else None
    try:
        if a.cmd == "init":
            p = G.state_path(a.scene)
            if os.path.exists(p):
                refuse(["state already exists: " + p], "init")
            s = G.default_state(a.scene)
            if a.legacy_rolls:
                s["stages"]["roll"]["legacy_rolls_ref"] = a.legacy_rolls
            G.save(a.scene, s); G.log(a.scene, event="init", actor=actor)
            print("created " + p); status(s); return 0
        s = G.load(a.scene)
        if a.cmd == "status":
            status(s); return 0
        if a.cmd == "audit":
            n = {}
            lp = G.log_path(a.scene)
            for ln in (open(lp) if os.path.isfile(lp) else []):
                e = json.loads(ln)
                if e.get("event") == "tool":
                    k = (e["tool"], e.get("actor"), "ok" if e["ok"] else "REFUSED")
                    n[k] = n.get(k, 0) + 1
            for k, v in sorted(n.items(), key=str):
                print("  %-22s actor=%-8s %-8s x%d" % (k[0], k[1], k[2], v))
            bad = [k for k in n if k[2] == "ok" and k[1] not in G.TOOL_ACTORS.get(k[0], G.DEFAULT_TOOL_ACTORS)]
            print("  => " + ("FAIL: build tool run by a non-owner" if bad else "PASS: every successful build-tool call was made by its owner"))
            return 1 if bad else 0
        stage = a.cmd
        st = s["stages"][stage]
        # recording relayed facts (LEO's pick, lore cards): allowed for the relay roles; everything else only for the stage owner
        for kv in a.record:
            if "=" not in kv:
                refuse(["--record needs key=value, got %r" % kv], stage)
            k = kv.split("=", 1)[0]
            relay = stage == "deliver" and any(k.startswith(x) for x in G.RELAY_KEYS)
            vcard = stage == "rebuild" and k in ("vesper_card", "vesper_verdict") and actor == "vesper"
            if not (actor == G.OWNER[stage] or vcard or (relay and actor in G.RELAY_ACTORS)):
                refuse(["%s facts are recorded by %s%s, not %s" % (stage, G.OWNER[stage].capitalize(), " (relay keys: " + ", ".join(G.RELAY_KEYS) + ")" if stage == "deliver" else "", actor)], stage)
        if a.record and not (a.complete or a.add_roll or a.manifest or a.claim or a.release):
            for kv in a.record:
                k, v = kv.split("=", 1); setpath(st, k, parse_val(v))
            G.save(a.scene, s); G.log(a.scene, event="record", stage=stage, actor=actor, keys=[x.split("=")[0] for x in a.record])
            print("recorded %d fact(s) under %s" % (len(a.record), stage)); return 0
        ok, msgs = G.check(stage, s, actor)
        if not ok:
            G.log(a.scene, event="stage", stage=stage, actor=actor, ok=False, why=msgs)
            refuse(msgs, stage)
        for kv in a.record:
            k, v = kv.split("=", 1); setpath(st, k, parse_val(v))
        for f in a.add_roll:
            # 2026-12-11 (Selene): store paths relative to the shared working folder; a cwd-relative path was stored as given and then read as missing at --complete.
            if not os.path.isabs(f) and not os.path.isfile(G._rel(f)) and os.path.isfile(f):
                f = os.path.relpath(os.path.abspath(f), P.BOT_ARMY)
            if not os.path.isfile(G._rel(f)):
                refuse(["roll file not found: " + f + " (give it relative to bot-army or absolute)"], stage)
            if f not in st["rolls"]:
                st["rolls"].append(f)
        if a.manifest:
            st["manifest"] = a.manifest
            if os.path.isfile(G._rel(a.manifest)):
                st["manifest_sha256"] = P.sha256(G._rel(a.manifest))
        if a.claim and stage == "rebuild":
            st["claim"] = "tessera"
        if a.release and stage == "rebuild":
            st["claim"] = None
        if a.complete:
            bad = G.complete(stage, s)
            if bad:
                G.log(a.scene, event="complete", stage=stage, actor=actor, ok=False, why=bad)
                refuse(["cannot complete %s:" % stage] + ["  " + b for b in bad], stage)
            if stage == "select":
                st["manifest_sha256"] = P.sha256(G._rel(st["manifest"]))
            st["status"] = "done"; st["completed"] = G.now()
            if stage == "rebuild":
                st["claim"] = None
            G.save(a.scene, s); G.log(a.scene, event="complete", stage=stage, actor=actor, ok=True)
            print("GATE OK: %s complete." % stage); print(G.NEXT[stage].format(s=a.scene)); return 0
        if st["status"] == "done":
            print("note: %s was already complete; this re-opens work on it (loop back after a Vesper FAIL). Downstream stages stay as recorded until re-completed." % stage)
        G.save(a.scene, s); G.log(a.scene, event="stage", stage=stage, actor=actor, ok=True)
        print("GATE OK: %s may run as %s%s." % (stage, actor, " (claim set: build tools accept Tessera)" if a.claim else ""))
        return 0
    except G.Refused as e:
        refuse([str(e)])


if __name__ == "__main__":
    sys.exit(main())
