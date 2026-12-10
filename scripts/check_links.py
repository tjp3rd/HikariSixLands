#!/usr/bin/env python3
"""Check relative Markdown links in the repo.

What it does: scans every .md file for [text](relative/path) links and reports links whose target does not exist.
Used by: any contributor or CI job. Run from the repo root.
Origin: written for this repo (new, small runnable example).
"""
import os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FENCE = chr(96) * 3
bad = 0
for d, _, fs in os.walk(ROOT):
    # A substring test would also skip .github, so match the .git component only.
    if any(part == ".git" for part in d.split(os.sep)):
        continue
    for f in fs:
        if not f.endswith(".md"): continue
        p = os.path.join(d, f)
        text = re.sub(FENCE + ".*?" + FENCE, "", open(p, errors="ignore").read(), flags=re.S)
        for m in re.finditer(r"\[[^\]]*\]\(([^)#\s]+)(#[^)]*)?\)", text):
            t = m.group(1)
            if re.match(r"^[a-z]+:", t): continue
            if not os.path.exists(os.path.normpath(os.path.join(d, t))):
                print("BROKEN", os.path.relpath(p, ROOT), "->", t); bad += 1
print(f"{bad} broken link(s)")
sys.exit(1 if bad else 0)
