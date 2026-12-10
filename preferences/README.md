# Creative Preference Learning System (30Tics)

A shared, file-based taste memory for the image, video and music bots. LEO (producer, final authority) says yes or no and why; the bots log it in his exact words; the Art Director distils it into one short profile; every creative bot reads that profile before it generates or reviews. Over time the bots need fewer corrections and fewer tokens, and image, video and music stay cohesive.

It is files only: no network, no posting, no spend. Everything is driven by `scripts/prefs.py` (python3, stdlib only).

## How it works (one loop)

1. A bot generates something; LEO says yes or no, ideally with a reason.
2. The bot that received his words logs an entry **immediately** (`prefs.py log`): his exact quote, the why, tags.
   - If LEO gives the feedback in a creative bot's own chat, that bot logs it itself, with his exact words (LEO, 2026-12-10: "yes that bot can log it").
3. After a feedback batch the profile keeper (Art Director, Iroha) runs `prefs.py stats`, reads Likes and Dislikes together, and rewrites `PROFILE.md` (patterns need >= 2 supporting entries; contradictions flagged; changelog line).
4. Before any image/video/music prompt or review, every bot reads the profile's short **Apply first** section (or runs `prefs.py profile-prompt`) and cites the bullets it applied in its run notes.
5. Reviewers add a **Profile fit** line to QC cards. Orin (LOO) oversees.

The profile describes taste in the *work* (emotional, stylistic and narrative tendencies). It is not a personality assessment of LEO.

## Folder layout

```
preferences/
  README.md  WORKFLOW.md
  ACTIVE_SESSION                  # one line: the active session name (hikari-main)
  sessions/
    hikari-main/
      SESSION.md                  # name, created, brief, status
      PROFILE.md                  # shared cross-medium profile (Apply first <= 15 bullets, ...)
      image/{likes,dislikes}/     # one small .md per entry (starts empty, .gitkeep)
      video/{likes,dislikes}/
      music/{likes,dislikes}/
  archive/<name>-<date>/          # snapshots from "session save"
  TAGS.md                         # style-tag glossary + alias map (kept by Iroha)
  templates/                      # PROFILE.template.md, SESSION.template.md, TAGS.template.md
  scripts/prefs.py                # the tool
  scripts/selftest.sh             # runs every command against a temp copy
```

"Each creative bot keeps Likes and Dislikes folders": the folders are per **medium** (image, video, music), shared by the bots that work in that medium, and each entry records which bot logged it (`bot:`). This keeps one knowledge base while still letting you filter by bot or medium.

## Entry format

One small file per entry, `sessions/<s>/<medium>/<likes|dislikes>/YYYY-MM-DD-NNN-<slug>.md`:

```
# Like: stills/ep1-cold-open-03.png
- id: image-like-2026-12-11-001-stills-ep1-cold-open-03-png
- date: 2026-12-11
- session: hikari-main
- bot: Kotoha
- medium: image
- verdict: like
- asset: stills/ep1-cold-open-03.png        (path or short description)
- why: the rim light on her hair feels warm       (the reason; "not given" if LEO gave none)
- why_weight: normal                        (low when no why was given)
- tags: rim-light, warm-palette

## LEO's exact words
> yes!! this one. the rim light is exactly it
```

Rules: only LEO's own words count (no paraphrase in the quote block, no bot opinions). No why: ask once; if none, log "why: not given" (weight low = counts half). Tags are lowercase-hyphen words. **Style tags grow freely** (LEO, 2026-12-10): any bot may create a new tag when it logs, and should reuse an existing tag when one fits (`prefs.py stats` and `prefs.py tags` list them). When Iroha updates the profile, she merges duplicate tags and near-synonyms (for example `rainy-light` and `rain-lighting`) into one canonical tag in `TAGS.md`, which holds a glossary and an alias map. A merge never rewrites old entries; `prefs.py stats` counts every alias under its canonical tag.

## Commands

All run as `python3 preferences/scripts/prefs.py <command>`. Add `--session <name>` to work on a non-active session.

| Command | What it does |
|---|---|
| `log --medium image\|video\|music --verdict like\|dislike --bot <name> --asset <path or desc> --quote "<LEO words>" --why "<reason>" [--tags a,b] [--date YYYY-MM-DD]` | Writes one entry file. Refuses an empty quote. |
| `list [--medium M] [--verdict V]` | Lists entries with paths. |
| `stats [--json]` | Counts per medium/verdict, tag frequency like vs dislike (aliases counted under their canonical tag from TAGS.md), candidate patterns (LEAN-LIKE, LEAN-DISLIKE, CONTRADICTION?, WATCH) with entry links. Deterministic; the keeper still reads the entries. |
| `session new <name> [--brief "..."] [--no-activate]` | Clean empty structure + blank PROFILE.md; becomes active unless `--no-activate`. |
| `session save <name>` | Snapshots the active session to `archive/<name>-<date>/` (live session unchanged). |
| `session switch <name>` | Makes a session active (old one marked paused). |
| `session list` | Sessions (* = active) and snapshots. |
| `profile-prompt` | Prints the compact prompt pack: Apply first + evidence counts + citing rule. Paste into generation context. |
| `check` | Validates entries (fields, quote present), PROFILE.md (all sections, <= 15 Apply-first bullets) and the TAGS.md alias map (no cycles, self-aliases or canonical tags missing from the glossary). |
| `tags` | Shows the canonical style tags (glossary) and the alias map that `stats` uses. |

## Sessions: save, new, switch

- **Save** a taste you want to keep: `session save hikari-v1` copies the active session to `archive/hikari-v1-<date>/`.
- **Start fresh** for a different vibe or project: `session new night-market --brief "quiet, rainy, slow"`. New folders are empty, the profile is blank, and it becomes active, so bots stop applying the old taste.
- **Switch back**: `session switch hikari-main`. Reopen an archived snapshot by copying it into `sessions/<new-name>/` and switching to it.
- Bots only ever read the **active** session (`ACTIVE_SESSION`). Never mix entries between sessions.

## Start your own taste profile (open source style)

1. Copy this folder anywhere (or keep it as is) and run `python3 scripts/prefs.py session new my-taste`.
2. Generate things. For every result, answer **yes or no, plus why**, in your own words. Consistent reasons are what the profile learns from.
3. Log each answer (`prefs.py log`), then have the profile keeper rewrite `PROFILE.md` after each batch (`WORKFLOW.md` has the rules).
4. Paste `prefs.py profile-prompt` into your generator's context. Run `bash scripts/selftest.sh` any time to verify the tool.
5. Prefer private: entries hold your exact words. Share the scripts and templates freely; share your sessions only if you want to.

## Links to the LEARNINGS ledgers (kept separate)

- generator-runs/LEARNINGS-what-works-what-doesnt.md (kept separately, not in this package)
- image-team/LEARNINGS-image-what-works-what-doesnt.md (kept separately, not in this package)

Those are **technical** ("what the model does": prompts that render, limits, failure modes). This system is **taste** ("what LEO likes"). Don't merge them. When writing a prompt: use the LEARNINGS to know what the generator can do, and the profile to decide what LEO wants it to do. If a profile bullet asks for something a LEARNINGS entry says the model can't do, say so in the run notes and ask the Art Director; don't drop the bullet silently.

## Efficiency

Bots read the Apply first section only (<= 15 bullets, a few hundred tokens), not the entries. As the evidence grows the bullets sharpen, so fewer retries and fewer corrections are needed. Iroha keeps it compact: merge, don't append.

## Publishing note

Entries contain LEO's exact words. Publishing (LEO, 2026-12-10: "yes"): the repo carries the preference scripts and templates only; sessions (including archives and PROFILE.md) stay private and are not part of the HikariSixLands nightly sync.
