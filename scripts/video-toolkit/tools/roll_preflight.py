#!/usr/bin/env python3
"""roll_preflight.py <call-manifest> [--approvals FILE]
The video generator's preflight before ANY video roll (G-85). Runs tools/stills_gate.py on the call manifest.
Prints "GATE OK <manifest sha256>" and exits 0 only when every still in the scene's full sequence is in the
manifest and in the call, and each still file has a latest video and image reviewer PASS with anatomy PASS for its exact sha256.
Otherwise prints the block reasons and exits non-zero: do not roll.
Owner rule, 2026-12-17 3:34 AM ET: every still must be done and approved before the video is made.
Anatomy line (owner rule 3:37 AM ET wording): "Anatomy: PASS/FAIL - every visible body part on both characters connects naturally to the body; parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show."
Stdlib only. Generates nothing, sends nothing."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stills_gate

def main():
    args = sys.argv[1:]
    approvals = stills_gate.DEFAULT_APPROVALS
    if "--approvals" in args:
        i = args.index("--approvals")
        approvals = args[i + 1]
        del args[i:i + 2]
    why = stills_gate.canonical_refusal(approvals)
    if why:
        sys.stderr.write(why + "\n")
        return 2
    if len(args) != 1:
        sys.stderr.write("usage: roll_preflight.py <call-manifest> [--approvals FILE]\n")
        return 2
    return stills_gate.run_gate(args[0], approvals)

if __name__ == "__main__":
    sys.exit(main())
