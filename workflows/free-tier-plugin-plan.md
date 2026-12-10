<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Free-tier plugin plan for the 30Tics bot army

**Written:** 2026-12-07, about 4:35 PM ET, by the executor for LOO, The Coordinator - Orin.
**LEO's question (4:22 PM ET):** "is it enough for our needs if we plan properly. if so then create the plan to fit what we can use"
**LEO's ruling (4:21 PM ET):** "we wont use any that do not have a free option yet so keep those dormant as we do not have the extra spend for these yet."

**What this plan does:** it says which free resource covers each of our needs, how to split the scarce free credits, which rules apply, and where the free tiers fall short.
**What it does not do:** it spends nothing, runs no generation, and changes no bot profile. Nothing here approves any spend. Spending stays IGS Level 1, and only LEO's own words approve it.

---

## 1. Short answer

**Partly.** The free tiers cover most of the supporting work: YouTube research, drafts, editing, subtitles, exports and post previews. They do **not** cover the core production of finished video, and they don't cover lip-sync.

- Our main generators are the built-in GenerateVideo and GenerateImage, not the plugins. Earlier video rolls were treated as paid and needing LEO's approval, so they stay under the existing spend approvals in `LOO/SPEND-LEDGER.md`. The free plugins don't change that.
- The tightest pools are Picsart's 5 credits a week and fal's free use, which has no published quota.

| Need | Is the free tier enough? | What covers it |
|---|---|---|
| Cold open video (pier blindfold scene) | **No, not from plugins.** | Built-in GenerateVideo (Selene), under the existing spend approvals |
| Key-frame pins, splices, platform exports | **Yes** | ffmpeg and Pillow on the box (free) |
| Automatic subtitles for every video variant | **Yes, with a setup step** | Timings from fal's free speech-to-text (quota unknown), or a free open-source transcriber on the box. The subtitle file and burn-in are made with ffmpeg. |
| Image flow (5 images, best parts, final) | **Yes for now** | Built-in GenerateImage (Kotoha). fal's free FLUX.3 Klein is for drafts and pin edits only. |
| Music video and lip-sync | **No** | No free lip-sync tool was found. The free fal video models are 10 s and 480p-768p drafts. |
| Voice-over update for the blindfold scene | **Yes, if the producer's own voice tool plan allows commercial use** | the producer's own voice tool. fal's free ElevenLabs voice can make draft timing tracks only. |
| Stills, thumbnails, GIFs, clips | **Yes** | ffmpeg and Pillow on the box (Koma) |
| YouTube research and SEO | **Yes** | vidIQ Free: 150 credits a month, about 30 standard 5-credit calls |
| X posting | **Yes** | X plugin draft cards (LEO presses Post) |
| Discord | **Yes** | Manual posting by LEO, reusing the X and YouTube files |
| Scheduling across platforms (postiz) | **Not free, so dormant** | The free alternatives above |
| Rights clearance, Fairground Dec 14-17 | **Yes** | Research and a ledger, with no plugin needed |
| Lore Keeper, Card Game Simulator | **Yes** | No plugin needed. The Lore Keeper waits for LEO's episode and book files. |

---

## 2. What each plugin gives us for free

| Plugin | Free allowance | Per-call cost (source) | Status in this plan |
|---|---|---|---|
| **vidIQ** (Free plan) | 150 AI credits a month, refreshed monthly, no rollover | Most research calls 5 credits. Title/thumbnail scoring 5. Channel audit 10. Watching a long video 25, a Short 10. Generate a thumbnail 22 (12 for a plain image). Balance check 0. Sources: each tool's own description in the connector, vidIQ Help Center "Features & Credits by Plan" and "vidIQ MCP". | **Active, research only** |
| **fal** (free tier, no paid credits) | "Limited free use" on listed models only. **No published quota (UNVERIFIED).** Free only for fal OAuth sign-ins. | Paid list prices, for reference: FLUX.3 Klein image $0.008-$0.009 per image (768 px / 1K). MiniMax H3 Max image-to-video $0.03 per second. FLUX 3 Max image-to-video $0.17 per second at 720p from Dec 8 (regular rate). Seedance 2.5 about $0.2205 per second at 480p. ElevenLabs TTS v4 $0.08 per 1,000 characters. Scribe v2 speech-to-text $0.008 per minute. Sources: fal.ai model pages and fal.ai/pricing, read 2026-12-07. | **Active, drafts and tests only** |
| **Picsart** (free plan) | 5 credits a week (pricing-page plan data: "free: weekly 5"). Next refill Dec 14 at 4:17 PM ET. | Picsart's credit tutorial: background removal 2, Quality Boost (upscale) 5, AI Expand 3-5, budget image models 1-2, standard image models 3-5. **These are web-tutorial figures, not a quote for our account (UNVERIFIED for MCP).** The exact cost comes from the free `picsart_preflight`, or from the tool's own quote, before any run. Free tools: preflight, planning, shot lists, scene editor, scene export/render ("Free"), media probe, stills sheets, layout lint. | **Active, free tools only. The 5 credits are held in reserve.** |
| **postiz** | None. The 7-day trial needs a card. | Standard $29 a month. | **Dormant** |

**Built-in tools (not plugins):** GenerateVideo and GenerateImage are what Selene and Kotoha already use. Whether they draw on a separate allowance is not stated in any file. They are governed by the existing spend approvals in `LOO/SPEND-LEDGER.md`: the only Legends spend decision covers up to 3 rolls, and 20 later rolls have a LEO quote only in run notes.

**Box tools (free, no plugin):** ffmpeg, ffprobe and Pillow are installed and are already used for splices, frame sheets and pin diffs. **No speech-to-text tool is installed yet** (checked: no whisper or faster-whisper).


---

## 3. Need by need: who does it, and with what

| # | Need | Owner | Free resource | Notes |
|---|---|---|---|---|
| 1 | Cold open video generations | Selene (QC: Vesper) | Built-in GenerateVideo | Plugin video models are not used for finals. Paid rolls follow the spend ledger. |
| 2 | Pin frames (start, mid, end) | Tessera (QC: Vesper) | ffmpeg frame grabs, Pillow composites (both free). Optional: fal FLUX.3 Klein **edit-image**, free, for draft pin edits only. | The ledger shows pin edits made with GenerateImage. If Tessera ever uses fal for a pin, it goes in the ledger as a plugin use. |
| 3 | Splices and edits | Tsuzuri | ffmpeg on the box (free) | Already proven: the roll C, D and E splice scripts. |
| 4 | **Automatic subtitles on every video variant** | Tsuzuri (QC: Cadence) | **Timing:** fal `elevenlabs/speech-to-text/scribe-v2` (free-listed, quota unknown), or a free open-source transcriber installed on the box. **Subtitle file and burn-in:** ffmpeg `subtitles` filter (installed). | Subtitles can also come from the known script line. The blindfold line is "Olaris... this place... it's so beautiful." A transcript still needs a person or bot to check it against the audio. See the gap in section 6. |
| 5 | Platform exports (X 720p, YouTube 1080p, Discord reuse) | Tsuzuri | ffmpeg on the box (free). Picsart scene export is also free but needs the media on Picsart's servers, so it isn't needed. | Sizes come from `lmo/2026-12-04-export-specs-v1.md`. |
| 6 | Image flow: 5 images, best parts, final | Kotoha (QC: Mirelle; style: Iroha) | Built-in GenerateImage. fal FLUX.3 Klein (free, 1 MP max) for **draft** composition or style tests only. | A 1 MP free image is below final-sheet quality, so finals stay on the built-in generator. |
| 7 | Style guide, palette, prompt sheets | Iroha | None needed (text work) | fal and Picsart skills can be read as method references without generating. |
| 8 | Music video and lip-sync (target: before the Feb 2027 launch) | Kanade (QC: Cadence) | Planning only: storyboards and shot lists as text. fal free video models for **motion or timing drafts only** (10 s max, 480p-768p). | **No free lip-sync model is on fal's free list.** The built-in video generator "generates lip-synced speech" (15s-take plan, citing x.ai docs), but it is governed by spend approvals. |
| 9 | Voice-over update for the blindfold scene | Kanade (QC: Cadence) | **the producer's own voice tool** (preferred), edited in an editing tool or an editing tool. fal ElevenLabs TTS v4 (free-listed) for a draft timing track only. | the voice tool's Terms limit non-paid users to "personal, non-commercial use". **Whether the producer's account is paid is unknown.** Mamori should check before Fairground. |
| 10 | Stills, thumbnails, Shorts covers, GIFs, clips | Koma (QC: Seren for social-bound) | ffmpeg frame grabs, scaling and palette GIF (free). an editing tool (LEO's) for text overlays if LEO wants it. | No vidIQ thumbnail generation (22 credits) and no Picsart upscale (about 5 credits). |
| 11 | YouTube research and SEO for the rollout | Sora, Hikari | vidIQ Free (research calls at 5 credits) | See the budget in section 4. |
| 12 | X research and posting | Hoshi (research), Kaze (drafts) | The X plugin (already connected) for reads. X draft cards for posts, where LEO presses Post. | vidIQ's X-posting tool is not used: an X post costs 5 vidIQ credits, 40 with a link. |
| 13 | Discord | Tsumugi | Manual posting by LEO | postiz is dormant. |
| 14 | Mentions Digest, X Brief | Echo, Nagi | Dormant until launch | Recurring work goes to LEO's token-spend review first. |
| 15 | Rights clearance, Fairground Dec 14-17 | Mamori (QC: Lumen) | Public web research and a rights ledger (free) | Include the voice tool, the music generator and any plugin-made audio. fal and Picsart are third-party models, so any draft made with them needs a rights note before it appears in a submission. |
| 16 | Lore Keeper | Elowen | None needed | Waits for the 5 episode files and 3 books. |
| 17 | Card Game Simulator | Tally | None needed | Asleep until LEO gives the rules. |

---

## 4. Budgets for the scarce pools

### 4.1 vidIQ: 150 credits a month

**Rule of use:** one research pass per task, written to a file, then reused. No repeat calls for the same question. No generation tools (thumbnails, music, voice, clips). No publishing or metadata-change tools (those are posting, Level 1).

| Bot | Task | Calls | Credits |
|---|---|---|---|
| Sora | Keyword research for rollout topics (2 calls) | 2 | 10 |
| Sora | Outlier and trending Shorts in the fantasy niche (2 calls) | 2 | 10 |
| Sora | Comparable channels: stats (2) and videos (1) | 3 | 15 |
| Hikari | Titles: generate (1) and score (2) | 3 | 15 |
| Hikari | Thumbnail: score our own cover (2) and find similar thumbnails (1) | 3 | 15 |
| Hikari or Sora | Comment insights on 1 comparable channel | 1 | 5 |
| Unassigned reserve | Held back for LEO or Lyra | — | 30 |
| **Month 1 total (by about Jan 6)** | | **14 calls** | **100, leaving 50 unplanned** |

- **Before launch (now to Jan):** use at most about 70 credits a month, so unused credits stay available. They don't roll over, but the unused part isn't needed.
- **Launch month (placeholder Feb 1, 2027):** move more of the reserve to Hikari for packaging. After launch, our own channel's analytics tools (5 credits each) become useful.
- **Banned on free:** A/B test insights (100 credits), long-video watch (25), thumbnail generation (22), voice-over (up to 28 per 1,000 characters), music (25 per track).

### 4.2 Picsart: 5 credits a week

**Reservation:** the 5 credits are held for **one final hero-image or Shorts-cover upscale**, and only if the built-in output or an ffmpeg upscale isn't good enough.

**Who may spend them:** nobody without LEO's own words. Using paid credits is spending, which is Level 1, even when the credits are free-plan credits.
- The requesting bot (Kotoha for a hero image, Koma for a cover) writes a one-line ask: the asset, the operation, and the credit quote from the free preflight or quote.
- Orin puts the ask to LEO.
- If LEO says yes, the bot runs it once and logs it.

**Never on the free credits:** Picsart generation, background removal on drafts, vectorize, or comic and video generation.

**Free Picsart tools anyone may use:** preflight quotes, planning and shot-list boards, the scene editor, scene export, media probe, stills sheets and layout lint.

### 4.3 fal: free models, draft and test only

Because the free quota is unknown, we cap use by rule, not by number:

| Model (free-listed) | Who may use it | Allowed for | Not allowed for |
|---|---|---|---|
| `blackforestlabs/flux-3/klein` text-to-image and edit-image (1 output, up to 1 MP) | Kotoha, Tessera | Draft compositions, draft pin-edit ideas | Final sheets, final pins |
| `blackforestlabs/flux-3-max` image-to-video and text-to-video (up to 10 s, 720p) | Kanade | Motion and timing drafts for the music video | Cold open finals, music video finals |
| `bytedance/seedance-2.5` flash and standard, image-to-video and text-to-video (up to 10 s, 480p) | Kanade | Cheap motion drafts | Finals |
| `minimax/h3-max` image-, reference- and text-to-video (up to 10 s, 480p or 768p) | Kanade | Drafts with reference images (character look tests) | Finals |
| `elevenlabs/tts/eleven-v4` | Kanade | Draft voice timing only. **Not** for the delivered voice-over (third-party voice, rights unknown). | The blindfold voice-over update |
| `elevenlabs/sound-effects/v3` | Kanade | Draft sound ideas only | Any submitted or posted audio |
| `fal-ai/elevenlabs/speech-to-text/scribe-v2` | Tsuzuri | Subtitle timing for every video variant | — |

**fal rules:**
1. Selene does not use fal for the cold open. The cold open stays on the built-in generator.
2. At most **one draft per idea**. Change the prompt before retrying, as the learnings ledger says.
3. Before each run, the bot checks the free-availability list. If a run would be billed, it stops. Billed fal use needs LEO.
4. If a free run is refused for quota, fal drafts stop and the bot reports to Orin. Nobody tops up.

---

## 5. Rules (all bots)

1. **Free-only (LEO).** Plugins run on their free tiers only. postiz stays dormant. Any paid plugin spend is Level 1.
2. **Log every plugin use** in `LOO/SPEND-LEDGER.md`, "Plugin credits" section, **including free-tier use**, so we can see how fast each pool drains. Each row has the date and time (ET), the bot, the plugin and model, the task, the credits or dollars (0 if free), and the LEO approval if any. Kanshi flags any paid row with no approval.
3. **Nothing recurring without LEO's token-spend review.** Daily or weekly plugin use (for example a weekly vidIQ trend check, or the launch digests) goes to LEO first.
4. **Check before you run.** Use the free quote tools (Picsart preflight, fal pricing or cost estimate) before any plugin generation.
5. **Posting stays with LEO.** X posts go out through X draft cards that LEO presses. YouTube and Discord are posted by LEO. Plugin tools that publish, schedule or change a live video are posting, Level 1.
6. **Rights note for plugin output.** Anything made with fal or Picsart models is logged with the model name, so Mamori can check terms before it is submitted or posted.

---

## 6. Where free is not enough, and the cheapest fix

| Gap | Why free falls short | Cheapest fix | Real price |
|---|---|---|---|
| **Finished cold open and music video footage** | Free plugin video is 10 s max at 480p-768p, with an unknown quota, and from a different model family than our canon look. | Keep using the built-in GenerateVideo under LEO's spend approvals. Don't buy fal credits for finals. | Built-in cost per roll: not recorded in any file (**UNVERIFIED**). fal paid video, for comparison: MiniMax H3 Max $0.03/s, so a 10 s draft is about $0.30. |
| **Lip-sync** | No free lip-sync model is on fal's free list. | Time the mouth to LEO's existing voice-over in the built-in generator, which "generates lip-synced speech", under spend approvals. Test fal's lip-sync models only after checking their price. | Built-in cost **UNVERIFIED**. fal lip-sync price not checked (**UNVERIFIED**). |
| **Voice-over update** | fal's free ElevenLabs voice is a third-party voice, and its rights are unknown. | the producer's own voice tool. **Check the producer's plan:** the vendor's Terms limit non-paid users to personal, non-commercial use. | Its paid plan: $15 a month, or $11 a month billed yearly ($132 a year). |
| **Subtitle timing** | fal's free speech-to-text quota is unknown. No transcriber is on the box. | Install a free open-source transcriber (for example faster-whisper) on the box. It costs $0, but it uses bot time and disk. For a known script line, timing can also be set by hand from ffmpeg silence detection, which Vesper already uses. | $0. fal paid speech-to-text: $0.008 per minute. |
| **Final-image upscale** | Picsart's 5 weekly credits just cover one upscale (about 5 credits, UNVERIFIED for MCP). | Use an ffmpeg upscale (lanczos) first. Spend a Picsart credit only on the final hero image, with LEO's yes. | Picsart Pro: $15 a month, or $10.50 a month billed yearly, with 500 credits a month. |
| **Cross-platform scheduling** | postiz has no free plan. | X draft cards, plus manual posting by LEO for YouTube and Discord. Fine at our current pace. | postiz Standard: $29 a month. Self-hosting is free but needs our own server. |
| **More YouTube research than 150 credits** | About 30 standard calls a month. | Enough for pre-launch. Use the free web and X research for the rest. | vidIQ Boost: $19 a month, or $199 a year ($16.58 a month). |
| **fal free quota unknown** | fal publishes no number. | Treat fal as draft-only, with the caps in 4.3. | fal minimum top-up: $1 (reported; fal's docs don't state it). |

---

## 7. Timeline fit

| Date | What | Plugin use |
|---|---|---|
| Dec 7-13 | Cold open finishing, pin handoff to Tessera, edit handoff to Tsuzuri | ffmpeg only. fal drafts only if Kanade starts music video planning. |
| **Dec 14, 4:17 PM ET** | Picsart free credits refill (5) | Still reserved, unspent unless LEO says yes |
| **Dec 14-17** | Fairground submission window | No plugin spend. Mamori's clearance check covers the voice tool, the music generator and any plugin-made audio. |
| About Jan 6, 2027 | vidIQ monthly refresh | Month-1 budget: 100 of 150 credits planned |
| Before Feb 1, 2027 (placeholder launch) | Music video and lip-sync | Revisit gaps: lip-sync, voice-over plan, launch-month vidIQ split |

---

## 8. Questions for LEO (through Orin)

1. **the voice tool plan:** is your the voice tool account free or paid? Free-tier output is limited to non-commercial use under the vendor's Terms, which matters for Fairground.
2. **Subtitle timing:** may a bot install a free open-source transcriber on the box, or should Tsuzuri try fal's free speech-to-text first and fall back to hand timing?
3. **Picsart reserve:** agree that the 5 weekly credits stay unspent unless you approve one final upscale?

---

## Sources
- LEO  and  (Orin's chat, 2026-12-07 4:21 and 4:22 PM ET).
- `Legends/decisions/2026-12-07-DECISION-free-only-plugins.md`, `Legends/IGS.md` (approved plugins, free-only), `Legends/README.md`.
- `LOO/SPEND-LEDGER.md`, `LOO/2026-12-07-team-efficiency-audit.md`, `LOO/2026-12-07-plugins-and-bots-scan.md`, `LOO/2026-12-07-secretary-open-items-handover.md`.
- `generator-runs/LEARNINGS-what-works-what-doesnt.md`, `image-team/LEARNINGS-image-what-works-what-doesnt.md`, `lto/2026-12-04-15s-take-prompt-and-run-plan.md`, `lmo/2026-12-04-export-specs-v1.md`, `stills-clips/look-and-size-sheet.md`.
- Connector tool descriptions (read-only): vidIQ per-call credit costs; fal free-availability tool notes; Picsart scene export "Free", scene editor "Free".
- Web, read 2026-12-07: vidIQ plans and Help Center; fal.ai pricing and model pages; picsart.com pricing page data ("free: weekly 5") and Picsart credit tutorial; the voice vendor's plan page and Terms.
