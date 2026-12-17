<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# DECISION: Slowdown fixes delegated to coordinator (2026-12-17)

- Context: deep dive (internal file); Grok second opinion pasted by LEO (1:46 AM ET), saved at (internal file)
- LEO, 1:47 AM ET, verbatim: "I trust your decision on how we proceed with this, [coordinator]. You make the call and implement it please"
- Coordinator's calls:
  - D1 The S01/S03 prompt method is moot (v12-720 rolls approved 1:45 AM, script inputs only).
  - D2 Caps: 2 FIX rounds per still, 3 rolls per segment. Then the escalation ladder: denser keyframes, segments of about 2 s, a different free model, a pure stills sequence. Never another prose rewrite.
  - D3 Per-segment release: yes. Segment chaining: last frame to next first frame. No video without LEO's OK (unchanged).
  - D4 Watchdog routine: every 3 h, flags in-flight items past their ETA.
  - D5 What ran out on Dec 11: unknown.
  - D6 The code-script-only rule (LEO 1:35 AM) stands. Hand-edited prompts are flagged and blocked. The escape hatch is a logged phrase-library addition, and then the script regenerates the prompt.
  - Adopted from Grok: a complexity score that drives keyframes and segment length, and automated visual gates before video and image reviewer.
- Implementation: Technical officer owns the rollout; the prompt-script build goes in staging after the project pack.
- Details: (internal file) and (internal file) (in progress).
