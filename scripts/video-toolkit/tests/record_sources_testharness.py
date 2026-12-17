#!/usr/bin/env python3
"""Test-only harness for tools/record_sources.py. NOT for production use.
record_sources.py refuses any --ledger other than a canonical scenes/<scene>/stills/sources-ledger.jsonl.
Tests that need a temp ledger run the helper through this harness, which imports it and, only when the
--ledger given resolves under /tmp, makes the canonical-ledger check accept that /tmp ledger.
  python3 tests/record_sources_testharness.py <still> --ledger /tmp/...jsonl [record_sources options]
  python3 tests/record_sources_testharness.py --probes
      Runs every review-agent take-name probe through record_sources at WRITE time on a /tmp ledger copy of the live ledger,
      for K25 v17-720 with --base K08 v14-720: once in --base-lineage, and the 'by' probes in --by. Then --check.
      Exit 0 only if every bypass is NOT RECORDED and every legit control is RECORDED and SOURCES OK.
"""
import os, sys, runpy, io, json, shutil, contextlib, tempfile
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

a = sys.argv[1:]

def allow_tmp_ledger(led):
    real = os.path.realpath(led)
    orig = stills_gate.canonical_ledger_refusal
    stills_gate.canonical_ledger_refusal = lambda p: None if os.path.realpath(p) == real else orig(p)

def call(args):
    buf = io.StringIO()
    old = sys.argv
    sys.argv = ["record_sources.py"] + args
    rc = 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            runpy.run_path(os.path.join(TK, "tools", "record_sources.py"), run_name="__main__")
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
    finally:
        sys.argv = old
    return rc, buf.getvalue().strip().replace("\n", " ")

def run_probes():
    S = os.path.join(TK, "scenes", "<scene>", "stills")
    still = os.path.join(S, "v17-720", "K25-cloth-whole-low-frameR.png")
    k08 = os.path.join(S, "v14-720", "K08-eyes-closed.png")
    d = tempfile.mkdtemp(prefix="rs-probes-", dir="/tmp")
    fails = 0
    def fresh():
        led = os.path.join(d, "ledger-%d.jsonl" % len(os.listdir(d)))
        shutil.copy2(LIVE_LEDGER, led); allow_tmp_ledger(led); return led
    def one(label, lineage, by, want_block):
        nonlocal fails
        led = fresh()
        rc, out = call([still, "--base", k08, "--base-lineage", lineage, "--by", by, "--ledger", led])
        rc2, out2 = call([still, "--check", "--ledger", led])
        blocked = rc != 0
        ok = blocked if want_block else (rc == 0 and rc2 == 0)  # a refused write leaves the earlier live record, so --check is not judged for bypasses
        fails += 0 if ok else 1
        print("%s %-58s write exit=%d %s; check exit=%d %s" % ("OK  " if ok else "FAIL", ascii(label)[1:-1], rc,
              "NOT RECORDED" if blocked else "RECORDED", rc2, ("SOURCES OK" if rc2 == 0 else "BLOCKED") + (" (live record unchanged)" if blocked else "")))
    clean = "K08 v14-720 kept base per owner ruling 3:45; history in rules/source-grandfather-pending.json"
    print("== write-time bypass probes in --base-lineage (expect NOT RECORDED)")
    for label, text in PROBES_BLOCK:
        one(label, text, "key stills builder", True)
    print("== write-time bypass probes in --by (expect NOT RECORDED)")
    for label, by in PROBES_BY_BLOCK:
        one(label, clean, by, True)
    print("== legit controls (expect RECORDED and SOURCES OK)")
    for text in LEGIT:
        if text in ("key stills builder", "video generator", "technical officer", "coordinator", "video and image reviewer"):
            one("legit --by: " + text, clean, text, False)
        else:
            one("legit lineage: " + text, text, "key stills builder", False)
    print("PROBES %s: %d unexpected result(s)" % ("PASSED" if fails == 0 else "FAILED", fails))
    return 0 if fails == 0 else 1

if a and a[0] == "--probes":
    sys.exit(run_probes())
led = a[a.index("--ledger") + 1] if "--ledger" in a else None
if led and os.path.realpath(led).startswith("/tmp/"):
    allow_tmp_ledger(led)
sys.argv = ["record_sources.py"] + a
runpy.run_path(os.path.join(TK, "tools", "record_sources.py"), run_name="__main__")
