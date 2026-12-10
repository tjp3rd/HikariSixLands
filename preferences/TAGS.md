# Style tags: glossary and alias map

Kept by: Iroha (Art Director), the profile keeper for the Creative Preference Learning System.
Rule (LEO, 2026-12-10): style tags grow freely. Any bot may create a tag when it logs a like or dislike. When Iroha updates the profile, she merges duplicate tags and near-synonyms (for example "rainy-light" and "rain-lighting") into one canonical tag here. A merge never rewrites old entries: the entry files keep the tag the logging bot wrote. `prefs.py stats` reads the alias map below and counts every alias under its canonical tag.

How to record a merge (Iroha):
1. Pick the canonical tag (the clearest existing one) and add it to the Glossary with a short meaning, if it is not there yet.
2. Add one row per alias to the Alias map: alias -> canonical tag.
3. Do not edit entry files. Run `prefs.py check` (it flags cycles, self-aliases and canonical tags missing from the glossary), then `prefs.py stats` to see the merged counts.
Tags are lowercase words joined by hyphens (the same form `prefs.py log` stores).

## Glossary

| Canonical tag | Meaning |
|---|---|

## Alias map

| Alias | Canonical tag |
|---|---|
