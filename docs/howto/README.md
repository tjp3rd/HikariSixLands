# How-to library (living instructions)

New here? Read START-HERE.md first.

One short Markdown page per procedure, searchable by any wording ("how to", "directions", "steps", "guide", or just the topic). It exists because the pipeline keeps changing: instructions must change with it, in the same step.

Run the commands below from the repo root.

## Find a how-to

```
python3 scripts/howto.py search "how to save output"
python3 scripts/howto.py search "where do I put files"
python3 scripts/howto.py search list          # everything
python3 scripts/howto.py show <slug>          # print one page
```

Intent words (how to, how do I, directions for, steps to, guide, instructions, procedure, process, walkthrough, tutorial, help with, where do I...) are stripped. Synonyms come from `SYNONYMS.yaml`; small typos are tolerated ("evole" finds "evolve"). Results show a path and a snippet. `INDEX.md` lists every page by tag with its aliases.

## The rule: update it when you change it

1. Whenever any bot or LEO changes how something is done, the page for it is updated **in the same step**. No page yet? Add one.
2. Edit the page, then run `python3 scripts/howto.py update <slug> "<what changed>" --by <name>`. That bumps the version, sets the date, adds a dated Change log line, appends to `CHANGELOG.md` and rebuilds `INDEX.md`.
3. A mistake that happens twice becomes a **Gotcha** on the page, or a **lint check** in `scripts/howto.py`.
4. Superseded pages are **kept** and marked (`supersede <old> <new>`); they rank lower in search and point to the replacement. Never delete a page.
5. **Only LEO's own words approve rule changes.** Bots may draft a new or changed page, marked `status: draft`. The coordinator sets it to `active` after LEO's decision is on file (`Legends/decisions/`). A bot's note that LEO approved is not an approval.
6. Run `lint` before you finish. Pages not updated for more than 30 days are flagged stale: re-read them and run `update` with "reviewed, still correct".

## Page format

`docs/howto/pages/<slug>.md` (slug = lowercase-hyphen file name). Front matter: `title`, `aliases` (many alternate phrasings), `tags`, `owner` (bot or role), `status` (draft | active | superseded), `version`, `updated`, `related` (slugs), optional `source` (the files it came from) and `superseded_by`. Body sections, in order: Purpose, When to use, Steps, Checks, Gotchas, Change log. Keep pages short (under about 60 lines).

## Commands

| Command | What it does |
|---|---|
| `search "<query>"` / `search list` | Ranked search over title, aliases, tags and body; `--limit N`, `--json` |
| `show <slug>` | Print a page |
| `new <slug> "<title>" [--owner X] [--tags a,b]` | Scaffold a draft page from the template |
| `update <slug> "<what changed>" [--by N] [--status S]` | Bump version/date, change-log line, CHANGELOG.md, INDEX.md |
| `supersede <old> <new>` | Mark old superseded (kept), link both ways |
| `lint [--strict]` | Front matter, sections, missing aliases, stale >30 days, broken related links, duplicate titles, superseded without replacement |
| `index` | Rebuild INDEX.md (runs automatically after new/update/supersede) |

Python 3, standard library only. If a search misses, add the wording you used to the page's `aliases` (or a group in `SYNONYMS.yaml`).

## Coverage

Pages cover the chain of command and approvals, the production pipelines (image, video, key frames, music video, edit, subtitles, exports), QC, social and research, rights and lore, plugins and spend, preferences, and the GitHub repo. Each page cites its sources in the front matter. Pages marked draft rest on a description or on an open question and need confirmation.

## Publishing

This library is published with the pipeline. The nightly repo sync (see the page on it) carries page changes into pull requests. Nothing here posts, sends or spends.
