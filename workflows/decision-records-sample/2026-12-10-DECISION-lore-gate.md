<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# DECISION: Lore gate (Elowen + verifier Tashika) (2026-12-10)

**LEO's words** (Orin's chat):
- 1:39 AM ET: "Lore reviewer that reviews what the fan agent creates for quality and that new lore isn't accidentally being put out there or if the lore is being used properly. Use the lore bot for all these functions. create a verifier bot that double checks the lore review. I will also give Elowen the 5 completed episodes and the current lore..."
- (later message): "...because they will be creating gifs and post all types of different things"
- (later message): "and all the creative agents image video music"
- (later message): "also add Elowen to the pipeline group as this is a super cool addition that integrates seemlessly to the overall production product. every writer that has a depth of lore, would love for this design of creation ease"
- (later message): "Wren is the fan agent that is the name the fan agent gave it self"
- (later message): "now Elowen only runs when the creator says anything similar to yes this one is perfect, Iam gonna use this one, etc in the pipeline, but with the fan agent she will activate on anything Wren picks or creates to post or share"

**Applied by Orin (1:55 AM ET):**
- Created the 30Tics Lore Verifier - Tashika (tashika). It reports to Lyra (LMO), the same line as Elowen, with Orin as fallback.
- Updated profiles: Elowen, Wren, Kaze, Hikari, Tsumugi, Koma, Selene, Tessera, Iroha, Tsuzuri, Kestrel, Kotoha and Kanade.
- Trigger rule: creative bots hand off only when LEO picks a keeper. Wren hands off everything it picks or creates to post or share. Kaze, Hikari and Tsumugi are treated like Wren; this is Orin's assumption, LEO was told and may change it (superseded by the 1:00 PM update below).
- If LEO says keeper words to Orin, Orin hands the output to Elowen.
- Lore library scaffold is at lore/. The open list item for the episodes and lore is on LEO.


## Update 2026-12-10 2:49 AM ET: PR #2 merge approved
LEO, exact words: "you can merge lore protection link"
Result: PR #2 merged into main as c52f37d. Earlier (2:44 AM) LEO had his own README.md and PIPELINE.md committed to main (176bbb3), and at 2:45 AM he had the links section restored (92af3b6).

## Update 2026-12-10 1:00 PM ET: Kaze, Hikari and Tsumugi confirmed
LEO, exact words: "yes Kaze, Hikari, and Tsumugi get the same lore check as wren"
- This ends the "working default" status. Kaze, Hikari and Tsumugi go through the same lore gate as Wren (Elowen reviews, Tashika verifies), every time.
