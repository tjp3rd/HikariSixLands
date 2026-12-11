# Executor brief template (Selene -> any executor). Copy this, fill the brackets, send. A brief that does not start with the first three lines is not sent.

PIPELINE STAGE: [roll | select | rebuild | deliver]   (the stage this brief is for; owner: roll = Selene, select = Vesper, rebuild = Tessera, deliver = Tsuzuri)
GATE (run first, paste its output line): python3 scripts/video-toolkit/tools/pipeline_gate.py [stage] --scene [scene] --actor [name]
READ FIRST: scripts/video-toolkit/PLAYBOOK.md (the only process document). If the gate exits 3, STOP and do what its message says; do not work around it.

TASK: [one sentence, the deliverable]
INPUTS (files, exact paths): [usable-pieces manifest / key-stills manifest / start still / prompt file]
DO:
1. [step]
OUTPUT: [file paths, and which manifest or state field to record with pipeline_gate.py --record / --complete]
HANDOFF: [who gets the output next, by pipeline order: roll -> Vesper; select -> Tessera (usable_pieces.py extract); rebuild -> Vesper, then LEO; deliver -> done]

RULES THAT ALWAYS APPLY (details in PLAYBOOK.md)
- You do not combine, assemble, patch or rebuild footage or make final pins unless you are Tessera in the rebuild stage; the tools refuse otherwise.
- 480p, 16:9. No 1080 unless LEO has said the finished product is converted. Canon block verbatim in every prompt.
- Technical calls are yours; do not send questions back for things the playbook, the ledger or Vesper's cards answer. Bring finished work.
- You may message the next role in the pipeline when the brief's HANDOFF line says so; otherwise report to Selene. (The old line "don't message other bots" is retired: it left executors with nowhere to hand pieces on.)
- After your work: lessons go to the ledger AND rules/lessons.json, then python3 tools/build_playbook.py. Write no other process note.
