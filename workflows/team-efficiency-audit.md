<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Team efficiency audit (VFA-14)

Compiled: 2026-12-07, ~4:20 PM ET, by the executor for LOO, The Coordinator - Orin.
Trigger: LEO  (4:03 PM ET): "lets do all of these. make sure that we are not overloading any one bot. You know what our team can and cannot handle so these decisions are IGS - Level 2. reevaluate our entire group and just be sure we are running with effeciency. create any new bot as you see is needed so we operate at peak conditions at all times"
Scope: read-only audit plus drafts. No bots were created, no profiles edited, and Legends/README.md, Legends/IGS.md and LOO/2026-12-07-secretary-open-items-handover.md were not edited. Text for those three files is in <tmp>

Sources: all 18 profile.json files under <box> Legends/README.md, IGS.md, 2026-11-30-org-chart.md, all 16 files in Legends/decisions/; LOO/2026-12-07-plugins-and-bots-scan.md (including Orin's addendum); LOO/2026-12-07-secretary-open-items-handover.md; generator-runs/ (Dec 4 rolls 1-10 and Dec 7 A-E); reviewer-reports/; the learnings ledgers; completion-secretary logs; and the VFA-13 persona drafts in <tmp>
Limit: LEO's two attachments (series overview and Production Pipeline) are not on the box. Pipeline details below come from Orin's scan addendum and the task brief.

## 1. Who is on the team (counting planned bots)

- Existing: 18 (17 teammates + Orin).
- VFA-13 template bots (LEO approved in ): 5. Art Director, Video Edit Desk (LTO); Stills & Clips Desk, Mentions Digest, X Brief (LMO).
-  gap proposals: 5 bots + 1 file. Key Frame Reconstructor, Music Video & Lip-Sync Generator, Card Game Simulator (LTO); Rights & Clearance Desk, Lore Keeper (LMO); Spend Ledger = an Orin-kept file.
- This audit's extra recommendation: 1 bot, the 30Tics Music Video & Edit Reviewer (LTO).
- Total if all are created: **29 bots**.

## 2. Load table

Load is judged from the files each bot produced and from its duties, not from token meters (none were available). "Now" = Dec 7 afternoon.

| Bot | Chain | Main duties | Evidence of activity | Load now | Load after all new bots | Single point of failure? |
|---|---|---|---|---|---|---|
| LOO - Orin | Top, under LEO | Operations; Secretary duties since Dec 7 (open list, decisions, routing, IGS rules); technical analyst; Spend Ledger (new) | LOO/ has 2 files, both Dec 7; Legends/decisions has 3 Dec 7 files | Medium-high | Medium-high | Yes: only route for LEO decisions and IGS rules |
| LTO - Lunaris | LTO | Technical pipeline, routing, retries | lto/ last file Dec 4 | Low-medium | Medium: span grows from 6 to 10 bots | No |
| Selene - Cold Open Generator | LTO | Prompts and video generations; built pins and splices itself | generator-runs: 53 md/txt, 34 mp4; roll E (E1-E3) 4:09-4:13 PM Dec 7 | **High** | Medium-high (pins and splices move out) | Yes for cold open generation |
| Vesper - Cold Open Reviewer | LTO | QC of cold open videos; reviewer notes in ledger | reviewer-reports: 18 cards (Dec 4, 6 of them duplicate copies) + notes (Dec 7) | High when rolls run | **High / overloaded** if it also takes the Key Frame Reconstructor, Music Video and Video Edit Desk | Yes for video QC |
| Kestrel - Prompt Scout | LTO | Prompt research | prompt-scout/ 2 files, Nov 30 | Idle | Idle | No |
| Kotoha - Image Generator | LTO | Images; character, background and item sheets (5-image process) | image-generator/ folder not created yet | Low | Low-medium | No |
| Mirelle - Image Reviewer | LTO | Image QC; 5-image part comparison | image-reviewer/ empty | Low | Low-medium | No |
| Art Director (VFA-13) | LTO | Style guide, palette, prompt sheets, drift audits | draft | — | Low | No |
| Video Edit Desk (VFA-13) | LTO | Splices, automatic subtitles, platform exports | draft; past splices were made on the generator side | — | Medium once edits start | No |
| Key Frame Reconstructor (new) | LTO | Pipeline steps 3-4: best frames, pinned start/mid/end frames | pins/ in imagine-take (so far built on the generator side) | — | Medium (blindfold test) | No |
| Music Video & Lip-Sync Generator (new) | LTO | Music video flow, lip-sync, blindfold voice-over update | none yet | — | Low now, medium before Feb | No |
| Card Game Simulator (new) | LTO | Simulations once LEO gives rules | none | — | Asleep | No |
| Music Video & Edit Reviewer (recommended) | LTO | QC of music videos, lip-sync, edits, subtitles | none | — | Low now | No |
| Kanshi - LTO Review Agent | LTO | Monthly process review; IGS audit; review tree | lto-review/ last Dec 1 | Low (monthly) | Low-medium: tree grows by ~6 | No |
| LMO - Lyra | LMO | Marketing, calendar, Fairground plan | lmo/ 9 md files, latest Dec 7 | Medium | Medium | No |
| Lumen - LMO Review Agent | LMO | Monthly process review; IGS audit | lmo-review/ last Dec 1 | Low (monthly) | Low-medium: adds Rights and Lore | No |
| Hoshi - X Researcher | LMO | X creator research | x-research/ Nov 30 | Idle | Idle | No |
| Sora - YouTube & Rollout Researcher | LMO | YouTube, rollout, Fairground research | youtube-rollout-research/ Nov 30 | Idle | Idle | No |
| Wren - Fan Agent | LMO | Fan replies, recruiting agenda | fan-agent/ empty | Dormant | Dormant until clips | No |
| Kaze - X Social | LMO | X drafts, folder posting | x-social/ empty | Dormant | Dormant | No |
| Hikari - YouTube Social | LMO | YouTube packages | youtube-social/ empty | Dormant | Dormant | No |
| Tsumugi - Discord Social | LMO | Discord server and channels | no folder | Dormant | Dormant | No |
| Seren - Social Reviewer | LMO | QC of every outgoing post and reply, one by one | social-reviewer/ empty | Dormant | Low-medium after launch (also reviews Stills, Digest, X Brief) | Yes for social QC after launch |
| Stills & Clips Desk (VFA-13) | LMO | Stills, covers, GIFs, short clips from footage | draft | — | Low until clips | No |
| Mentions Digest (VFA-13) | LMO | Daily mentions digest at launch | draft, dormant | — | Asleep until launch | No |
| X Brief (VFA-13) | LMO | X watch-list brief at launch | draft, dormant | — | Asleep until launch | No |
| Rights & Clearance Desk (new) | LMO | Rights ledger, clearance checks, Fairground score claim | none | — | Medium before Dec 14-17 | No |
| Lore Keeper (new) | LMO | Continuity, lore and museum archive | none | — | Low | No |
| Quill - Completion Secretary | Under LOO | Files completed work | completed/ 14 records, last Dec 4 | Low | Low | No |

## 3. Issues found

1. **Vesper becomes the video QC bottleneck.** Today Vesper reviews Selene. The planned setup adds three more producers that feed Vesper: VFA-13's Video Edit Desk draft says "QC: the 30Tics Cold Open Reviewer, Vesper ... checks every cut and every subtitle file", and the  list puts the Key Frame Reconstructor and the Music Video & Lip-Sync Generator under Vesper. That is 4 producers on one reviewer. Vesper's review is frame-heavy: head crops every 0.125 s through turns, cloth crops at 4-6 fps, mouth crops, camera diffs, seam checks and pin diffs (ledger section 7). Its checklist is built for the pier blindfold scene; music videos, lip-sync and subtitle files need different checks.
2. **Selene carries pin-building and splicing on top of generation.** The pins/ folder in generator-runs/2026-12-07-imagine-take/ and the splice scripts (6b, 6c, 7, 8, A, C, D) were produced on the generator side. The Key Frame Reconstructor and the Video Edit Desk take these over, which lowers Selene's load.
3. **Overlap: pin building vs. stills pulling.** The Key Frame Reconstructor and the Stills & Clips Desk both pull frames with ffmpeg. They serve different ends: production pins for a rebuild vs. social stills, covers and GIFs. Keep both, with a written boundary.
4. **Overlap: Art Director vs. Mirelle and Kestrel.** The Art Director draft already says it does not score single generations or pick best parts (Mirelle does). Kestrel researches prompt wording; the Art Director writes prompt sheets. Keep the boundary; Art Director prompt sheets should feed the generators' ledgers.
5. **Overlap: Mentions Digest vs. X Brief vs. Hoshi vs. Wren.** Both digest bots are dormant until launch (LEO). The drafts already split them: mentions of us vs. new posts on the watch list. After launch, two separate daily outputs could double token spend. No change now; revisit at launch.
6. **Orin is a coordination single point of failure.** Since Dec 7 Orin holds the Secretary duties, routes IGS rules, coordinates Kotoha, and now keeps the Spend Ledger. Orin's own profile still describes only the technical-analyst role and does not mention the Secretary duties. Quill files completions but cannot present or route. No new bot is proposed: LEO retired The Secretary for redundancy , and a second coordinator would repeat it.
7. **Spend drift.** The Spend Ledger (LOO/SPEND-LEDGER.md) shows 23 video generations, of which only rolls 1-3 are covered by a Legends spend decision (S2, up to 3 rolls). The other 20 have a LEO quote or turn reference only in a run note (including roll E, E1-E3).
8. **Stale review trees.** lto-review/review-tree.md and lmo-review/review-tree.md were last updated Dec 1 and do not list Kotoha, Mirelle or Tsumugi.
9. **Canon hair mismatch in older profiles.** Selene's and Vesper's profiles still say the braid hangs "behind her right shoulder", while the LTO Level 2 decision of Dec 4 corrected it to "forward over her left shoulder". A consistency risk, not a load issue.
10. **Lore sources are missing.** No episode or book files were found on the box, so the Lore Keeper cannot start its archive until LEO provides them. The Card Game Simulator likewise waits for LEO's rules.

## 4. Rebalancing recommendation

**Recommended extra bot (1): 30Tics Music Video & Edit Reviewer**, under the LTO; Kanshi reviews its process. Persona: <tmp>
Why: it takes music video, lip-sync, edit and subtitle QC off Vesper, so Vesper keeps the cold open and the Key Frame Reconstructor's pin sets (same scene, same checklist). It sleeps until music video or edit work exists, so it costs nothing while idle (LEO's sleep rule).
If Orin prefers no extra bot: Vesper stays QC for all video, and the LTO adds a helper reviewer later under the Level 2 helper rule once music videos and edits are produced at the same time as cold open rolls.

**Duty moves (profile changes for Orin to apply):**

| # | Bot | Change |
|---|---|---|
| R1 | Vesper | Add: "You review the cold open generations from Selene and the pin sets from the 30Tics Key Frame Reconstructor. Music video, lip-sync, edit and subtitle QC belongs to the 30Tics Music Video & Edit Reviewer." (Only if the new reviewer is created.) |
| R2 | Selene | Add: "Pinned start, mid and end frames for a rebuild come from the Key Frame Reconstructor. Splices, subtitle files and platform exports go to the Video Edit Desk. You write and run the generations." Optional: update the braid line to the Dec 4 hair correction ("forward over her left shoulder"). Add the Director Bot order LEO asked for in  (set the look, approve the first frame, then image-to-video) if VFA-13 has not already added it. |
| R3 | Video Edit Desk (VFA-13 draft) | Change its QC line from Vesper to "the 30Tics Music Video & Edit Reviewer" (if created). |
| R4 | Music Video & Lip-Sync Generator | Drafted with the new reviewer as QC. |
| R5 | Orin | Add the Secretary duties taken over on Dec 7 (present open items, record and route decisions, IGS rules, notify Quill, keep the log) and "Keeps bot-army/LOO/SPEND-LEDGER.md". |
| R6 | Kanshi | Update the review tree: Kotoha, Mirelle, Art Director, Video Edit Desk, Key Frame Reconstructor, Music Video & Lip-Sync Generator, Card Game Simulator, and (if created) Music Video & Edit Reviewer. Add: "In each review, check LOO/SPEND-LEDGER.md for paid rolls with no matching approval." |
| R7 | Lumen | Update the review tree: Tsumugi, Stills & Clips Desk, Mentions Digest, X Brief, Rights & Clearance Desk, Lore Keeper. |
| R8 | Lunaris / Lyra | Add their new direct reports to the "You oversee" lists. |

**No merges or retirements recommended.** Kestrel is idle but is still the prompt-research source for new scenes and music videos. The two digest bots are dormant until launch and already have separate jobs; merging them would undo LEO's  approval.

## 5. Final proposed org chart

~~~
LEO (final authority)
└── LOO, The Coordinator - Orin (operations, Secretary duties, Spend Ledger file)
    ├── The Completion Secretary - Quill
    ├── LTO - Lunaris
    │   ├── Cold open video
    │   │   ├── Cold Open Generator - Selene
    │   │   ├── Cold Open Reviewer - Vesper  (QC: Selene + Key Frame Reconstructor pins)
    │   │   ├── Key Frame Reconstructor (new, )
    │   │   └── Prompt Scout - Kestrel (idle)
    │   ├── Music video and finishing
    │   │   ├── Music Video & Lip-Sync Generator (new, )
    │   │   ├── Video Edit Desk (VFA-13, auto subtitles)
    │   │   └── Music Video & Edit Reviewer (recommended new; QC for both)
    │   ├── Image team
    │   │   ├── Image Generator - Kotoha
    │   │   ├── Image Reviewer - Mirelle
    │   │   └── Art Director (VFA-13)
    │   ├── Card Game Simulator (new, ; asleep until rules)
    │   └── LTO Review Agent - Kanshi (monthly)
    └── LMO - Lyra
        ├── Research: X Researcher - Hoshi; YouTube & Rollout Researcher - Sora (idle)
        ├── Social (dormant until clips): Fan Agent - Wren; X Social - Kaze; YouTube Social - Hikari; Discord Social - Tsumugi; Social Reviewer - Seren
        ├── Stills & Clips Desk (VFA-13)
        ├── Launch-only: Mentions Digest, X Brief (VFA-13; dormant)
        ├── Rights & Clearance Desk (new, ; QC Lumen)
        ├── Lore Keeper (new, ; QC Lumen)
        └── LMO Review Agent - Lumen (monthly)
~~~

## 6. Deliverables from this job

- Personas: <tmp> <tmp> <tmp> <tmp> <tmp> <tmp>
- Spend Ledger: bot-army/LOO/SPEND-LEDGER.md
- Append texts: <tmp> <tmp> <tmp>
