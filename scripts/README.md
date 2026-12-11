# Scripts

Real scripts that agents ran on the box during the beta. Each has a header comment saying what it does, which agent uses it, and its origin. Paths were generalised for publication (`bot-army/` is the agents' shared working folder; inputs such as generated videos are not in this repo), so most are **evidence of method, not one-command tools**.

| Folder | What | Agents |
|---|---|---|
| [splice/](splice/) | ffmpeg splices with 3-frame crossfades, audio stitching, re-encode to a fixed size and frame rate | Selene (then handed to Tsuzuri) |
| [pins/](pins/) | Key-frame pin builders: feathered composite of a corrected zone onto a real frame, seam blending, eye-zone cleaning, scale fit | Selene, Tessera |
| [qc/](qc/) | Reviewer measurements: moon/camera lock tracking, phase-correlation scale fit, luminance of the eye zone against the character sheet, contact sheets | Vesper |
| [art-director/](art-director/) | Palette measurement (median / k-means of labelled boxes) for the style guide | Iroha |
| [subtitles/](subtitles/) | Local faster-whisper transcriber producing SRT, word timings and JSON | Tsuzuri |
| [lmo/](lmo/) | Weighted platform-scoring helpers for the third-platform evaluation | Lyra's research team |
| [extracted-from-run-notes/](extracted-from-run-notes/) | ffmpeg commands recorded in run notes and docs, re-assembled into small documented scripts (labelled as extracted) | Selene, Vesper, Tsuzuri, Koma |
| [video-toolkit/](video-toolkit/) | The cold open video toolkit: [PLAYBOOK.md](video-toolkit/PLAYBOOK.md) (the single process document), the hard order gate (roll, select, rebuild, deliver), prompt lint and checks, pin and join builders, the usable-pieces handoff validator and the rules learned from the ledger. Scene canon and per-scene state are not published. | Selene, Vesper, Tessera, Tsuzuri |
| [validate_agents.py](validate_agents.py) | **Runnable**: validates configs/agents.yaml and prints a Mermaid org chart | any |
| [check_links.py](check_links.py) | **Runnable**: checks relative Markdown links in the repo | any |
| [howto.py](howto.py) | **Runnable**: search and lint the living how-to library in [docs/howto/](../docs/howto/) | any |

Run the runnable ones from the repo root:

```
python3 scripts/validate_agents.py            # validates the roster
python3 scripts/validate_agents.py --mermaid  # prints an org chart
python3 scripts/check_links.py                # checks relative links
python3 scripts/howto.py lint             # checks the how-to library
python3 scripts/howto.py search "how to"  # finds a how-to page
```
