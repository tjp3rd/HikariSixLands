#!/usr/bin/env python3
"""prompt_diff.py OLD.txt NEW.txt : line-level diff so you can check 'keep what works word for word, change only the failing lines' (LEO's rule).
Prints unchanged-line count, then each changed/added/removed line with its time-beat label. Exit 0 always (it is a review aid)."""
import difflib, re, sys
a = open(sys.argv[1]).read().splitlines(); b = open(sys.argv[2]).read().splitlines()
sm = difflib.SequenceMatcher(None, a, b)
same = sum(i2 - i1 for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag == "equal")
print("%d of %d old lines unchanged; %d new lines" % (same, len(a), len(b)))
for tag, i1, i2, j1, j2 in sm.get_opcodes():
    if tag == "equal":
        continue
    for l in a[i1:i2]: print("- " + l[:230])
    for l in b[j1:j2]: print("+ " + l[:230])
    print()
