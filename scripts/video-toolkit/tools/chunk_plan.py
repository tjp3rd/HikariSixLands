#!/usr/bin/env python3
"""chunk_plan.py VESPER_CARD.md [--duration 15.0] [--chunk 5.0] [--speech a-b ...] [--fail a-b ...] [--max-shift 2.5] [--json OUT]
Plan chunks so that every JOIN falls on frames Vesper passed. FLEXIBLE (LEO, G-32): the count, lengths and joins differ scene to scene;
~5 s (--chunk) is only a starting point. Build off what works, dump what does not, and lock a split only once a combination passes (then mark it
LOCKED in the scene roll manifest).
Input: a Vesper card whose KEEP/CUT log has lines like '- 0.000-0.875 PASS - ...' or table rows '| 0.000-2.000 | FAIL | ...'.
  --fail a-b   extra ranges that are fails by a LATER ruling (e.g. F46: a brush on her shoulder is a fail: --fail 2.625-3.0);
               they override Vesper's PASS. Repeatable.
  --speech a-b ranges that carry the dialogue: a join inside them is penalised (the line should not straddle a join).
For each ideal join k*chunk, search +-max-shift (0.125 s grid) for a time whose window [t-margin, t+margin] (margin = crossfade + 0.25 s) lies
fully inside PASS ranges; pick the closest, preferring joins outside speech. Prints the plan: per chunk the range, whether it is REUSE
(no fails inside) or REBUILD (with the fail ranges to replace), its start/end pin source (join frame times), and warns about chunks far from
~5 s. Joins are only ever proposed on passed frames, so the splice is always Vesper-first (LEO's order rule). The first chunk starts at the scene start
pin and the last ends at the scene end pin; pins at joins come from the BEST take and must go through pin_fit.py / join_frame.py first (F47)."""
import argparse, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_rules, read_text

ROW = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*\|?\s*(PASS|FAIL)", re.I)


def parse_card(path):
    txt = read_text(path); i = txt.upper().find("KEEP/CUT"); txt = txt[i:] if i >= 0 else txt
    out = []
    for line in txt.splitlines():
        m = ROW.search(line)
        if m and float(m.group(2)) > float(m.group(1)):
            out.append((float(m.group(1)), float(m.group(2)), m.group(3).upper(), line.strip()[:110]))
    return sorted(out)


def parse_rng(s):
    a, b = s.split("-"); return float(a), float(b)


def is_pass(ranges, fails, t0, t1):
    if any(a < t1 and b > t0 for a, b in fails): return False
    cov = t0
    for a, b, v, _ in ranges:
        if v == "PASS" and a <= cov + 1e-6 < b: cov = b
        if cov >= t1 - 1e-6: return True
    return cov >= t1 - 1e-6


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("card"); ap.add_argument("--duration", type=float); ap.add_argument("--chunk", type=float)
    ap.add_argument("--speech", action="append", default=[]); ap.add_argument("--fail", action="append", default=[]); ap.add_argument("--max-shift", type=float, default=2.5)
    ap.add_argument("--json"); a = ap.parse_args()
    th = load_rules()["thresholds"]; chunk = a.chunk or th["chunk_seconds"]
    ranges = parse_card(a.card)
    if not ranges: raise SystemExit("no PASS/FAIL ranges found in " + a.card)
    D = a.duration or max(r[1] for r in ranges)
    fails = [parse_rng(x) for x in a.fail]; speech = [parse_rng(x) for x in a.speech]
    margin = th["crossfade_frames"] / 24.0 + th["chunk_margin_s"]
    n = max(1, int(round(D / chunk))); joins = []
    print("source ranges (Vesper):"); [print("  %.3f-%.3f %s" % (r[0], r[1], r[2])) for r in ranges]
    if fails: print("overrides (later rulings, treated as FAIL):", ", ".join("%.3f-%.3f" % f for f in fails))
    for k in range(1, n):
        ideal = k * D / n; best = None
        for i in range(int(-a.max_shift / 0.125), int(a.max_shift / 0.125) + 1):
            t = round(ideal + i * 0.125, 3)
            if t < 1.5 or t > D - 1.5 or not is_pass(ranges, fails, t - margin, t + margin): continue
            insp = any(s0 <= t <= s1 for s0, s1 in speech)
            cost = abs(t - ideal) + (4.0 if insp else 0.0)
            if best is None or cost < best[0]: best = (cost, t, insp)
        if best is None:
            print("JOIN %d: NO clean join within +-%.1f s of %.2f s: the chunk must be rebuilt across it (ask Vesper for a passing frame or widen --max-shift)" % (k, a.max_shift, ideal)); joins.append(None)
        else:
            joins.append(best[1]); print("JOIN %d: ideal %.2f s -> %.3f s (shift %+.3f)%s; window %.3f-%.3f is all PASS" % (k, ideal, best[1], best[1] - ideal, "  [INSIDE SPEECH: dialogue straddles the join]" if best[2] else "", best[1] - margin, best[1] + margin))
    bounds = [0.0] + [j for j in joins if j is not None] + [D]
    plan = []
    print("\nPLAN")
    for i in range(len(bounds) - 1):
        s, e = bounds[i], bounds[i + 1]
        inside = [(max(r[0], s), min(r[1], e)) for r in ranges if r[2] == "FAIL" and r[0] < e and r[1] > s] + [(max(f0, s), min(f1, e)) for f0, f1 in fails if f0 < e and f1 > s]
        merged = []
        for x in sorted(inside):
            if merged and x[0] <= merged[-1][1] + 1e-6: merged[-1][1] = max(merged[-1][1], x[1])
            else: merged.append(list(x))
        status = "REBUILD" if merged else "REUSE"
        pin_s = "scene start pin" if i == 0 else "join frame %.3f s of the best take (scale-matched: join_frame.py)" % s
        pin_e = "scene end pin" if i == len(bounds) - 2 else "join frame %.3f s of the best take (scale-matched: join_frame.py)" % e
        warn = "" if 3.0 <= e - s <= 6.5 else "  [WARN: %.2f s is far from ~%.0f s]" % (e - s, chunk)
        print("chunk %d: %.3f-%.3f s (%.2f s) %s%s\n   start pin: %s\n   end pin:   %s%s" % (i + 1, s, e, e - s, status, warn, pin_s, pin_e, ("\n   replace fails: " + ", ".join("%.3f-%.3f" % tuple(x) for x in merged)) if merged else ""))
        plan.append({"chunk": i + 1, "start": s, "end": e, "status": status, "fails": merged, "start_pin": pin_s, "end_pin": pin_e})
    print("\nNext: pin_fit.py on every join frame (figure size + headroom vs frame 0); Vesper scores every chunk; LEO picks; Tessera final pins; Tsuzuri blends with a 3-frame crossfade.")
    if a.json: json.dump({"joins": joins, "chunks": plan}, open(a.json, "w"), indent=1)


if __name__ == "__main__":
    main()
