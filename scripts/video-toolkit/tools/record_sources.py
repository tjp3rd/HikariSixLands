#!/usr/bin/env python3
"""record_sources.py <still> [--ref PATH ...] [--pixel-source PATH ...] [--base PATH] [--base-lineage TEXT ...] [--by NAME] [--ledger FILE] [--check]

G-86 sources record (owner rule 2026-12-17 3:42, 3:43 and 3:45 AM ET). Appends ONE line for <still> to the scene's
append-only sources ledger (default: scenes/<scene>/stills/sources-ledger.jsonl). The latest line
per still sha256 counts.

  refs     new reference images used for this build or edit. Each must be on rules/source-allowlist.json
           (matched by sha256 of the file on disk), or the helper refuses and records nothing.
  base     the composite base (optional), by path and sha256.
  pixel sources  every image whose pixels were copied into <still> besides the base, declared with --pixel-source
           (or --ref). Checked exactly like refs: must be on rules/source-allowlist.json, OR be a generated edit image
           whose own sources record passes the gate (allowlisted refs, kept or allowlisted base). Pixels from a take = refused.
  base_lineage  free-form history of the base (--base-lineage, legacy alias --lineage). Allowed only when the base is a
           kept pre-rule v13/v14 still; required then (owner ruling 3:45 AM ET: keep the existing bases and record their history).
           For any other base it must not name a take or rolled frame.
--ledger must resolve to the canonical scenes/<scene>/stills/sources-ledger.jsonl.

--check: evaluate <still>'s recorded sources exactly as tools/stills_gate.py does, write nothing.
Stdlib only. Generates nothing, sends nothing.
"""
import argparse, datetime, hashlib, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TK = os.path.dirname(HERE)
BA = os.path.dirname(TK)
DEFAULT_LEDGER = os.path.join(TK, "scenes", "<scene>", "stills", "sources-ledger.jsonl")
ALLOWLIST = os.path.join(TK, "rules", "source-allowlist.json")
GRANDFATHER = os.path.join(TK, "rules", "source-grandfather-pending.json")


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def abspath(p):
    if os.path.isabs(p):
        return p
    for base in (os.getcwd(), BA, TK):
        c = os.path.join(base, p)
        if os.path.exists(c):
            return os.path.abspath(c)
    return os.path.abspath(p)


def allowed_shas(path=ALLOWLIST):
    d = json.load(open(path))
    out = {}
    for a in d.get("allowed", []):
        p = a["path"]
        if os.path.isfile(p):
            out[sha(p)] = a  # the file on disk must still match; compare by current content
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("still")
    ap.add_argument("--ref", action="append", default=[])
    ap.add_argument("--base")
    ap.add_argument("--pixel-source", action="append", default=[])
    ap.add_argument("--base-lineage", "--lineage", dest="lineage", action="append", default=[])
    ap.add_argument("--by", default="key stills builder")
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    still = abspath(a.still)
    if not os.path.isfile(still):
        sys.exit("NOT RECORDED: still not found: %s" % a.still)
    sys.path.insert(0, HERE)
    import stills_gate
    why = stills_gate.canonical_ledger_refusal(a.ledger)
    if why:
        sys.stderr.write(why + "\n"); return 2
    if a.check:
        probs, notes = stills_gate.check_sources_for(still, a.ledger)
        for n in notes:
            print("  note:", n)
        if probs:
            print("SOURCES BLOCKED", still)
            for p in probs:
                print("  -", p)
            return 1
        print("SOURCES OK", still, sha(still))
        return 0
    bad = []
    allow = allowed_shas()
    refs = []
    for r in a.ref:
        rp = abspath(r)
        if not os.path.isfile(rp):
            bad.append("ref not found: %s" % r); continue
        h = sha(rp)
        if h not in allow:
            bad.append("ref is not on the allowlist (rules/source-allowlist.json): %s (sha256 %s...)" % (r, h[:12]))
        refs.append({"path": rp, "sha256": h})
    pix = []
    srcs = stills_gate.load_sources(a.ledger)
    allow_disk = allow
    for r in a.pixel_source:
        rp = abspath(r)
        if not os.path.isfile(rp):
            bad.append("pixel source not found: %s" % r); continue
        h = sha(rp)
        if h not in allow_disk:
            sub = srcs.get(h)
            if sub is None or h in stills_gate.kept_set():
                bad.append("pixel source is not on the allowlist and has no passing sources record of its own: %s (sha256 %s...). Pixels copied from a take are blocked (G-86)" % (r, h[:12]))
            else:
                sp, _ = stills_gate.check_sources_for(rp, a.ledger, k=os.path.basename(rp))
                if sp:
                    bad.append("pixel source %s is a generated image whose own sources record does not pass: %s" % (r, "; ".join(sp)))
        pix.append({"path": rp, "sha256": h})
    base = None
    if a.base:
        bp = abspath(a.base)
        if not os.path.isfile(bp):
            bad.append("base not found: %s" % a.base)
        else:
            base = {"path": bp, "sha256": sha(bp), "base_lineage": a.lineage}
            hits = [x for x in a.lineage if stills_gate.take_name_hit(x)]
            if hits:
                bad.append("base lineage names a take or rolled frame (blocked whatever the base, owner rule 3:42 AM ET): %s" % " | ".join(hits))
            elif base["sha256"] in stills_gate.kept_set() and not [x for x in a.lineage if str(x).strip()]:
                bad.append("base is a kept pre-rule v13/v14 still: record its history with --base-lineage, without take or rolled-frame names (owner ruling 3:45 AM ET)")
    elif a.lineage:
        bad.append("--lineage given without --base")
    if stills_gate.take_name_hit(a.by):
        bad.append("--by names a take or rolled frame (blocked, owner rule 3:42 AM ET): %s" % a.by)
    if not refs and not base and not pix:
        bad.append("record at least the refs used, the pixel sources, or the base (use --ref / --pixel-source / --base)")
    if bad:
        print("NOT RECORDED:")
        for b in bad:
            print("  -", b)
        return 1
    kid = os.path.basename(still).split("-")[0]
    rec = {"still": kid, "path": still, "sha256": sha(still), "refs": refs, "new_pixel_sources": pix, "base": base, "by": a.by,
           "time_et": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    with open(a.ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("RECORDED sources for %s (sha256 %s) -> %s" % (still, rec["sha256"], a.ledger))
    return 0


if __name__ == "__main__":
    sys.exit(main())
