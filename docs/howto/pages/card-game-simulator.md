---
title: Card game simulator (waiting for rules)
aliases:
  - what is Tally
  - simulate the card game
  - tune intensity and joy
  - card game rules
  - game balance simulation
  - when does the card game start
tags: [games, dormant]
owner: card game simulator (Tally)
status: active
version: 1.0
updated: 2026-12-10
related: [how-to-ask-a-bot-for-something, ask-dont-guess]
---

## Purpose
Describe a dormant bot so nobody asks it to guess rules.

## When to use
- LEO provides the card game rules.

## Steps
1. Tally stays asleep until LEO gives the rules; it invents no rules, cards or numbers.
2. When rules arrive it writes them exactly as LEO gave them to `card-game-simulator/RULES.md`, quoting him, and lists unclear points as questions via Orin.
3. It builds a Python simulator with fixed random seeds, runs thousands of games per rules version, and defines intensity and joy metrics before using them.
4. It compares rules versions and recommends one change at a time with the numbers; only LEO changes the official rules.

## Checks
- Results include tables and the simulator script.

## Gotchas
- Card names and effects must match the lore archive once it exists.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
