<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# DECISION: Creative Preference Learning System for the image, video and music bots (2026-12-10)

**LEO's words** (Orin's chat, 12:53 AM ET): "can we get this done please? Let me know if there are any questions?"

**LEO's instructions, verbatim from the same message:**
- "Always log clear likes and dislikes (with the reason) into the shared preference folders."
- "After feedback, update the shared preference profile by analyzing both folders together."
- "Use the current preference profile when generating or refining any image, video, or music so all creative outputs stay consistent with each other."
- "Keep the system open so a session can be saved and a clean new one started for a different creative direction."
- "Prioritize learning from explicit “yes/no + why” feedback so the profile becomes a reliable extension of the user’s creative judgment over time."
- "These folders start empty."

**Implemented by Orin (2026-12-10):**
- System at `preferences/` (README, WORKFLOW, scripts/prefs.py, active session `hikari-main`, empty). Selftest: 45/45 checks passed.
- Iroha (Art Director) keeps PROFILE.md; every creative bot reads its "Apply first" section before generating or reviewing.
- Preference section added to the profiles of Kotoha, Mirelle, Iroha, Tessera, Koma, Selene, Vesper, Kestrel, Tsuzuri, Kanade and Cadence.
- Only LEO's own words count as feedback. Technical limits stay in the LEARNINGS ledgers; taste lives in preferences.
