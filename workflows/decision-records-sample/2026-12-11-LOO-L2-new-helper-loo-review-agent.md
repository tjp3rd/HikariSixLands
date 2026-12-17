<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# DECISION: New helper bot, LOO Review Agent (2026-12-11, 2:49 AM ET)
IGS: Level 1. LEO asked for this bot directly, and that request is the approval. (Corrected after Tadashi's check: IGS.md gives the Level 2 helper exception to the Legends only.)
LEO: "anything you find go ahead and fix it. create a verifier bot that works with you only to verify your work to ensure that we are running clean with our processes. thank you and we are done for the night"
- Created: LOO Review Agent (tadashi). Reports to Orin only; read-only; verdicts are PASS, FIX or ASK-LEO; outputs go to bot-army/loo-review/.
- It chose its own name, Tadashi; display name "LOO Review Agent - Tadashi".
- Agent file: agents/loo-review-agent.md
- LEO's "go ahead and fix it" covers fixing the problems found by the bot army routing map.
- "we are done for the night" triggers the HikariSixLands repo sync.
