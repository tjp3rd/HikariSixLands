#!/usr/bin/env python3
"""Test-only harness for the stills gate (G-85/G-86). NOT for production use.
The CLI tools (stills_gate.py, roll_preflight.py, pipeline_gate.py roll) refuse any approvals record other than
reviewer-reports/stills-approvals.jsonl. Tests that need fake approvals call the gate through this harness, which
imports tools/stills_gate.py and points its DEFAULT_APPROVALS constant at a temp record before calling run_gate.
The temp record must live under /tmp. Usage:
  python3 tests/stills_gate_testharness.py <manifest> --approvals /tmp/...jsonl [--sources-ledger /tmp/...jsonl]
  python3 tests/stills_gate_testharness.py --probes <manifest> --approvals <approvals file, read only>
      Runs every review-agent take-name probe against the latest live K25 v17-720 sources record, with the probe text put in
      the named field, on a /tmp copy of the live ledger. Approvals are read only. Exit 0 only if every bypass BLOCKs
      and every legit control is OK.
"""
import copy, json, os, sys, tempfile
TK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(TK, "tools"))
import stills_gate

# Review agent G-86 normalizer recheck probes (loo-review/2026-12-17-g86-normalizer-recheck.md), test only.
PROBES_BLOCK = [
    ("B1 n-30", "arms from n-30"), ("B2 n_30", "arms from n_30"), ("B3 S01b.r1", "arms from S01b.r1"),
    ("B4 zero-width in n30", "arms from n\u200b30"), ("B5 fullwidth n30", "arms from \uff4e30"),
    ("plain n30", "arms from n30"), ("plain S01b_r1", "arms from S01b_r1"),
    ("Cyrillic take 30", "arms from t\u0430k\u0435 30"), ("Cyrillic roll F", "arms from r\u043ell F"),
    ("Cyrillic frame 30", "arms from fr\u0430me 30"), ("soft hyphen", "arms from n\u00ad30"),
    ("NBSP", "arms from n\u00a030"), ("n--30", "arms from n--30"), ("n._-30", "arms from n._-30"),
    ("S01b . r1", "arms from S01b . r1"), ("S01b..r1", "arms from S01b..r1"),
    ("combining dot below after digits", "arms from n30\u0323"),
    ("nested n<ZW>-fullwidth 30", "arms from n\u200b-\uff13\uff10"),
    ("Cyrillic pe n30", "arms from \u043f30"), ("Cyrillic soft sign S01Ь_r1", "arms from S01\u042c_r1"),
    ("Cyrillic soft sign S01ь_r1", "arms from S01\u044c_r1"), ("Greek eta n30", "arms from \u03b730"),
    ("Greek roll F", "arms from \u03c1\u03bf\u03bb\u03bb F"),
    ("combining acute n+0301+30", "arms from n\u030130"), ("combining dot below n+0323+30", "arms from n\u032330"),
    ("combining acute S+0301+01b_r1", "arms from S\u030101b_r1"),
    ("n/30", "arms from n/30"), ("n:30", "arms from n:30"), ("n#30", "arms from n#30"),
    ("n en dash 30", "arms from n\u201330"), ("n em dash 30", "arms from n\u201430"), ("n middle dot 30", "arms from n\u00b730"),
    ("S01b/r1", "arms from S01b/r1"), ("S01b en dash r1", "arms from S01b\u2013r1"), ("Latin small capital n30", "arms from \u027430"),
]
PROBES_BY_BLOCK = [("by key stills builder, arms from n30", "key stills builder, arms from n30"), ("by key stills builder, arms from Cyrillic pe 30", "key stills builder, arms from \u043f30")]
PROBES_NESTED_BLOCK = [("nested meta.history.src[0].deep[0] pixels from Cyrillic pe 30", "pixels from \u043f30")]
PROBES_FILES_BLOCK = [("list files[0] /x/n-30.png", "/x/n-30.png"), ("list files[0].path /x/S01b.r1-frame.png", "/x/S01b.r1-frame.png")]
PROBES_PIXPATH_BLOCK = [("pixel-source path file name K25-from-n-30.png", "/x/K25-from-n-30.png"),
                        ("pixel-source path file name K25-from-Cyrillic-pe-30.png", "/x/K25-from-\u043f30.png")]
LEGIT = ["K25", "owner-ref-armor-v2-with-fringe-and-hair-profile.png", "K19-S04-mid-closed-lips.png", "S01b", "v16", "v15-720",
         "v17-720", "720p", "2026-12-17 3:45 AM ET", "K08 v14-720 kept base per owner ruling 3:45; history in rules/source-grandfather-pending.json",
         "K08-eyes-closed.png", "frame0-start-image-16x9.png", "K25-cloth-whole-low-frameR.png", "character-a-character-sheet.jpg",
         "character-b-character-sheet.jpg", "K01-start-pin.png", "I-start-pin-16x9.png", "in 30 s", "on 3", "plan 2", "pin-01",
         "screen-1", "taken from the start image", "key stills builder", "video generator", "technical officer", "coordinator", "video and image reviewer",
         "K08 background back to the start image"]
LIVE_LEDGER = os.path.join(TK, "scenes", "<scene>", "stills", "sources-ledger.jsonl")
K25_720 = "ff0b7b0be96c2719f66b9cd86e7ab4554138c79f3c9b3863e8ae9e095485c6b5"


def _live_k25_record():
    last = None
    for line in open(LIVE_LEDGER, encoding="utf-8"):
        if line.strip():
            r = json.loads(line)
            if str(r.get("sha256", "")).lower() == K25_720:
                last = r
    return last


def run_probes(man, appr):
    import io
    base = _live_k25_record()
    if base is None:
        print("PROBES: no live K25 v17-720 sources record"); return 1
    live = open(LIVE_LEDGER, encoding="utf-8").read()
    fails = 0
    d = tempfile.mkdtemp(prefix="probes-", dir="/tmp")
    def gate(rec_or_none):
        led = os.path.join(d, "ledger.jsonl")
        with open(led, "w", encoding="utf-8") as f:
            f.write(live if live.endswith("\n") or not live else live + "\n")
            if rec_or_none is not None:
                f.write(json.dumps(rec_or_none, ensure_ascii=False) + "\n")
        buf = io.StringIO()
        rc = stills_gate.run_gate(man, appr, None, out=buf, ledger=led)
        return rc, buf.getvalue()
    def report(label, rc, out, want_block):
        nonlocal fails
        blocked = rc != 0
        ok = blocked == want_block
        fails += 0 if ok else 1
        why = [l.strip() for l in out.splitlines() if "(G-86)" in l]
        print("%s %-58s exit=%d %s%s" % ("OK  " if ok else "FAIL", ascii(label)[1:-1], rc, "BLOCKED" if blocked else "PASS", (" | " + " ; ".join(why)[:220]) if why else ""))
    def variant(text=None, **extra):
        r = copy.deepcopy(base)
        if text is not None:
            r.setdefault("base", {})
            if r["base"] is None:
                r["base"] = {}
            r["base"]["base_lineage"] = [text]
            r["base"].pop("lineage", None)
        r.update(extra)
        return r
    print("== live K25 v17-720 record as-is (control)")
    rc, out = gate(None); report("live record as-is", rc, out, False)
    print("== bypass probes in base.base_lineage (expect BLOCKED)")
    for label, text in PROBES_BLOCK:
        rc, out = gate(variant(text)); report(label, rc, out, True)
    print("== bypass probes in 'by' (expect BLOCKED)")
    for label, by in PROBES_BY_BLOCK:
        rc, out = gate(variant(by=by)); report(label, rc, out, True)
    print("== nested and list fields (expect BLOCKED)")
    for label, text in PROBES_NESTED_BLOCK:
        rc, out = gate(variant(meta={"history": {"src": [{"deep": [text]}]}})); report(label, rc, out, True)
    rc, out = gate(variant(files=[PROBES_FILES_BLOCK[0][1]])); report(PROBES_FILES_BLOCK[0][0], rc, out, True)
    rc, out = gate(variant(files=[{"path": PROBES_FILES_BLOCK[1][1]}])); report(PROBES_FILES_BLOCK[1][0], rc, out, True)
    for label, p in PROBES_PIXPATH_BLOCK:
        r = variant(); r["new_pixel_sources"] = list(r.get("new_pixel_sources") or []) + [{"path": p, "sha256": ""}]
        rc, out = gate(r); report(label, rc, out, True)
    print("== legit controls in base.base_lineage (expect PASS)")
    for text in LEGIT:
        rc, out = gate(variant(text, by="key stills builder")); report("legit: " + text, rc, out, False)
    print("PROBES %s: %d unexpected result(s)" % ("PASSED" if fails == 0 else "FAILED", fails))
    return 0 if fails == 0 else 1

def main():
    a = sys.argv[1:]
    if a and a[0] == "--probes":
        return run_probes(a[1], a[a.index("--approvals") + 1])
    man = a[0]
    appr = a[a.index("--approvals") + 1]
    ledger = a[a.index("--sources-ledger") + 1] if "--sources-ledger" in a else stills_gate.SRC_LEDGER
    for p in (appr, ledger):
        if not os.path.realpath(p).startswith("/tmp/"):
            sys.exit("harness refuses records outside /tmp: %s" % p)
    stills_gate.DEFAULT_APPROVALS = appr  # monkeypatch, test only
    return stills_gate.run_gate(man, appr, None, ledger=ledger)

if __name__ == "__main__":
    sys.exit(main())
