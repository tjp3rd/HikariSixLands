#!/usr/bin/env python3
"""build_playbook.py - regenerate scripts/video-toolkit/PLAYBOOK.md, the ONE source of truth for the cold open video process (LEO 2026-12-11: "there are never scattered notes").

  build_playbook.py            rebuild PLAYBOOK.md (and rules/RULES.md) from: playbook/NN-*.md (process text), rules/lessons.json, rules/rules.json,
                               the LEARNINGS ledger section 2, and per scene scenes/<scene>/{canon.txt,state.json,pipeline-state.json}
  build_playbook.py --check    exit 1 if PLAYBOOK.md is stale (differs from what the sources produce); change nothing
  build_playbook.py --audit    exit 1 if (a) a note listed in playbook/superseded.json lacks the 'Superseded by scripts/video-toolkit/PLAYBOOK.md' header, or the
                               ledger lacks its process note, or (b) a new loose .md process note appeared in scripts/video-toolkit/ outside the allowed places
  build_playbook.py --stamp    add the missing superseded headers (never deletes or rewrites history)
Rule (G-54): new lessons go to the ledger AND rules/lessons.json, then run this script. Do not write process notes anywhere else.
"""
import datetime, glob, json, os, re, subprocess, sys
TK = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, TK)
BA = os.path.dirname(TK)
PB = os.path.join(TK, "playbook"); OUT = os.path.join(TK, "PLAYBOOK.md")
LEDGER = os.path.join(BA, "generator-runs", "LEARNINGS-what-works-what-doesnt.md")
ALLOWED_LOOSE = {"README.md", "CHANGELOG.md", "PLAYBOOK.md", "PIPELINE.md", "PIPELINE-change-2026-12-11.md"}
SUP_RE = re.compile(r"Superseded by scripts/video-toolkit/PLAYBOOK\.md", re.I)


def jl(p):
    return json.load(open(p))


def ledger_s2():
    t = open(LEDGER).read()
    m = re.search(r"## 2\. LEO's nonnegotiables.*?(?=\n---\n|\n## 3\.)", t, re.S)
    return re.sub(r"^## 2\..*\n", "", m.group(0)).strip() if m else "(ledger section 2 not found: check workflows/LEARNINGS-ledger-cold-open.md)"


def first_sentence(s, n=170):
    s = s.strip().replace("\n", " ")
    m = re.match(r"(.{20,%d}?[.;:])(\s|$)" % n, s)
    return m.group(1) if m else s[:n]


def active_rules(L):
    return "\n".join("- %s %s [%s; %s]" % (x["id"], x["title"], x["ledger"], x["tool"].replace("\n", " ")) for x in L["lessons"])


def retired_rules(L):
    return "\n".join("- %s %s: %s" % (x["id"], x["title"], first_sentence(x["text"])) for x in L["retired"])


def tool_status(L):
    rows = ["| tool | status | who may run it | note |", "|---|---|---|---|"]
    for t in L.get("tool_status", []):
        rows.append("| %s | %s | %s | %s |" % (t["tool"], t["status"], t["who"], t["note"]))
    return "\n".join(rows)


def lint_summary(R):
    out = []
    for x in R["lint"]:
        out.append("- %s (%s): /%s/ -> %s" % (x["id"], x["severity"], x["regex"].replace("|", "/"), x.get("instead") or x["reason"]))
    return "\n".join(out)


def scenes():
    d = os.path.join(TK, "scenes")
    return sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n, "state.json")))


def scene_canon():
    o = []
    for n in scenes():
        c = open(os.path.join(TK, "scenes", n, "canon.txt")).read().strip()
        o.append("### Scene %s: canon block (verbatim from scenes/%s/canon.txt, paste unchanged)\n\n%s" % (n, n, "\n".join("    " + l for l in c.splitlines())))
    return "\n\n".join(o)


def scene_state():
    from vtk import gate as G
    o = []
    for n in scenes():
        s = jl(os.path.join(TK, "scenes", n, "state.json"))
        o.append("### Scene %s (state updated %s)" % (n, s["updated"]))
        try:
            ps = G.load(n); o.append("Pipeline gate stages:")
            for st in G.STAGES:
                ok, msgs = G.check(st, ps, None)
                o.append("- %s (owner %s): %s%s" % (st, G.OWNER[st], ps["stages"][st]["status"], "" if ok else "; BLOCKED: " + msgs[0].split(":")[0][:150]))
        except G.Refused as e:
            o.append("Pipeline gate: not initialised (%s)" % e)
        o.append("\nLEO's words that govern this scene (exact, dated):")
        o += ['- %s (%s): "%s"' % (x["date"], x["ref"], x["quote"]) for x in s["leo_words"]]
        o.append("\nCurrent choreography: " + s["choreography"])
        if s.get("lift_framing"): o.append("\nLift framing: " + s["lift_framing"])
        o.append("\nTakes that exist (files in generator-runs/2026-12-07-imagine-take/ unless a path is given):")
        o += ["- %s: %s. %s" % (t["group"], t["where"], t["note"]) for t in s["takes"]]
        if s.get("known_bad_sources"):
            o.append("\nKnown-bad sources (not clean; do not select or use as start/pin frames):"); o += ["- " + x for x in s["known_bad_sources"]]
        o.append("\nVesper's picks:"); o += ["- " + x for x in s["vesper_picks"]]
        o.append("\nWaiting on whom:"); o += ["- %s: %s" % (w["who"], w["what"]) for w in s["waiting_on"]]
        o.append("\nOpen items:"); o += ["- " + x for x in s["open_items"]]
    return "\n".join(o)


def build():
    L = jl(os.path.join(TK, "rules", "lessons.json")); R = jl(os.path.join(TK, "rules", "rules.json"))
    subs = {"SCENE_CANON": scene_canon(), "LEDGER_S2": ledger_s2(), "LINT_SUMMARY": lint_summary(R), "ACTIVE_RULES": active_rules(L),
            "RETIRED_RULES": retired_rules(L), "TOOL_STATUS": tool_status(L), "SCENE_STATE": scene_state(), "BUILT": "@@BUILT@@"}
    parts = []
    for f in sorted(os.listdir(PB)):
        if f.endswith(".md"):
            t = open(os.path.join(PB, f)).read().rstrip() + "\n"
            for k, v in subs.items():
                t = t.replace("{{%s}}" % k, v)
            parts.append(t)
    return "\n".join(parts)


def stamp_line(path):
    return SUP_RE.search("".join(open(path, errors="replace").readlines()[:40])) is not None


def put_header(path, header):
    """Insert the header at the top, or right after a YAML front matter block (howto pages) so the page still parses."""
    t = open(path).read()
    m = re.match(r"---\n.*?\n---\n", t, re.S) if t.startswith("---\n") else None
    if m:
        open(path, "w").write(t[:m.end()] + "\n" + header + "\n" + t[m.end():])
    else:
        open(path, "w").write(header + "\n\n" + t)


def audit(fix=False):
    reg = jl(os.path.join(PB, "superseded.json")); bad = []
    for f in reg["files"]:
        p = os.path.join(BA, f)
        if not os.path.isfile(p):
            bad.append("missing file listed as superseded: " + f); continue
        if not stamp_line(p):
            if fix:
                put_header(p, reg["header"])
            else:
                bad.append("no superseded header: " + f)
    listed = {os.path.normpath(os.path.join(BA, f)) for f in reg["files"]}
    for g in reg.get("watch_globs", []):
        for p in glob.glob(os.path.join(BA, g), recursive=True):
            if any(x in p for x in reg.get("watch_exclude_substrings", [])):
                continue
            if os.path.normpath(p) not in listed:
                bad.append("note in a watched folder is neither stamped nor listed in superseded.json: " + os.path.relpath(p, BA))
    lt = open(LEDGER).read()
    if "PROCESS lives in scripts/video-toolkit/PLAYBOOK.md" not in lt[:6000]:
        if fix:
            ls = lt.split("\n", 1); open(LEDGER, "w").write(ls[0] + "\n\n" + reg["ledger_note"] + "\n" + ls[1])
        else:
            bad.append("ledger lacks its process note at the top")
    for n in os.listdir(TK):
        if n.endswith(".md") and n not in ALLOWED_LOOSE:
            bad.append("loose process note in scripts/video-toolkit/: %s (process lives in playbook/ and PLAYBOOK.md only; move its content there or list it in superseded.json)" % n)
    return bad


def main():
    a = sys.argv[1:]
    if "--stamp" in a:
        audit(fix=True); print("stamped; re-checking"); a = ["--audit"]
    if "--audit" in a:
        bad = audit()
        for b in bad:
            print("  FAIL " + b)
        print("AUDIT " + ("FAILED (%d)" % len(bad) if bad else "PASSED: every superseded note points to PLAYBOOK.md; no loose notes"))
        sys.exit(1 if bad else 0)
    new = build()
    if "--check" in a:
        cur = open(OUT).read() if os.path.isfile(OUT) else ""
        cur = re.sub(r"Built: [^.]*\.", "Built: @@BUILT@@.", cur, count=1)
        ok = cur.strip() == new.strip()
        print("PLAYBOOK.md is %s" % ("current" if ok else "STALE: run python3 tools/build_playbook.py"))
        sys.exit(0 if ok else 1)
    subprocess.run([sys.executable, os.path.join(TK, "tools", "rules_md.py")], check=True)
    open(OUT, "w").write(new.replace("@@BUILT@@", datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")))
    print("wrote %s (%d lines)" % (OUT, new.count("\n")))


if __name__ == "__main__":
    main()
