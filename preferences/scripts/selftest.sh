#!/usr/bin/env bash
# selftest.sh - runs every prefs.py command against a temporary COPY of this folder.
# The real sessions are never touched (a checksum before/after proves it).
# Usage: bash scripts/selftest.sh        (exit 0 = all passed)
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d /tmp/prefs-selftest.XXXXXX)"
unset PREFS_ROOT
sum() { (cd "$1" && find . -type f -print0 | sort -z | xargs -0 md5sum | md5sum); }
BEFORE="$(sum "$HERE")"
cp -r "$HERE/." "$TMP/"
P=(python3 "$TMP/scripts/prefs.py")
PASS=0; FAIL=0; LAST=""
# t <label> <expected-exit> <egrep-pattern or ""> -- command...
t() {
  local label="$1" want="$2" pat="$3"; shift 4
  local out rc
  out="$("$@" 2>&1)"; rc=$?
  LAST="$out"
  if [ "$rc" -ne "$want" ]; then FAIL=$((FAIL+1)); echo "FAIL  $label (exit $rc, wanted $want)"; echo "$out" | sed 's/^/        /'; return; fi
  if [ -n "$pat" ] && ! printf '%s\n' "$out" | grep -Eq -- "$pat"; then FAIL=$((FAIL+1)); echo "FAIL  $label (missing /$pat/)"; echo "$out" | sed 's/^/        /'; return; fi
  PASS=$((PASS+1)); echo "PASS  $label"
}
cd "$TMP"
# A public package ships no sessions. Start the test copy with one empty session.
if [ ! -f ACTIVE_SESSION ] || [ -z "$(ls -A sessions 2>/dev/null)" ]; then
  python3 scripts/prefs.py session new hikari-main >/dev/null
fi
t "empty hikari-main: stats"            0 "total entries: 0"            -- ${P[@]} stats
t "empty hikari-main: profile-prompt"   0 "No entries yet"              -- ${P[@]} profile-prompt
t "empty hikari-main: check"            0 "check ok"                    -- ${P[@]} check
t "log image like #1"                   0 "logged: sessions/hikari-main/image/likes/" -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset "stills/test-01.png" --quote "yes, I love the soft glow" --why "the glow feels warm" --tags soft-light,warm-palette
t "log image like #2 (shared tag)"      0 "image/likes/.*-002-"         -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset "stills/test-02.png" --quote "this one, same glow" --why "warm glow again" --tags "Soft Light,rim-light"
t "log image dislike (contradiction)"   0 "image/dislikes/"             -- ${P[@]} log --medium image --verdict dislike --bot Mirelle --asset "stills/test-03.png" --quote "no, too flat" --why "flat lighting" --tags soft-light,flat
t "log video dislike, no why"           0 "weight low"                  -- ${P[@]} log --medium video --verdict dislike --bot Selene --asset "clips/test.mp4" --quote "nope" --tags fast-cuts
t "log video dislike #2 (fast-cuts)"    0 "video/dislikes/"             -- ${P[@]} log --medium video --verdict dislike --bot Vesper --asset "clips/test2.mp4" --quote "too choppy" --why "cuts too quick" --tags fast-cuts
t "log music like"                      0 "music/likes/"                -- ${P[@]} log --medium music --verdict like --bot Kanade --asset "music/theme.wav" --quote "love the strings" --why "emotional strings" --tags soft-light
t "log multi-line quote"                0 "image/likes/"                -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset "x.png" --quote $'line one\nline two' --why "w" --tags rim-light
t "log without quote is refused"        2 "required"                    -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset a --quote "  " --why w
t "log bad medium is refused"           2 "invalid choice"              -- ${P[@]} log --medium sculpture --verdict like --bot K --asset a --quote q
t "log bad date is refused"             2 "YYYY-MM-DD"                  -- ${P[@]} log --medium image --verdict like --bot K --asset a --quote q --date 12/10/2026
t "list (all)"                          0 "entries: 7"                  -- ${P[@]} list
t "list --medium image"                 0 "entries: 4"                  -- ${P[@]} list --medium image
t "list --verdict dislike"              0 "entries: 3"                  -- ${P[@]} list --verdict dislike
t "list --medium video --verdict dislike" 0 "entries: 2"                -- ${P[@]} list --medium video --verdict dislike
t "stats: counts + lean-like"           0 "LEAN-LIKE +rim-light"        -- ${P[@]} stats
t "stats: lean-dislike"                 0 "LEAN-DISLIKE +fast-cuts"     -- ${P[@]} stats
t "stats: contradiction + cross-medium" 0 "CONTRADICTION\? +soft-light" -- ${P[@]} stats
t "stats: low-weight counted"           0 "video +0 +2 +1"              -- ${P[@]} stats
t "stats --json parses"                 0 '"patterns"'                  -- ${P[@]} stats --json
python3 -c "import json,sys; json.loads(sys.argv[1])" "$LAST" && { PASS=$((PASS+1)); echo "PASS  stats --json is valid JSON"; } || { FAIL=$((FAIL+1)); echo "FAIL  stats --json invalid"; }
t "check with entries"                  0 "check ok"                    -- ${P[@]} check
t "profile-prompt shows counts"         0 "image 3 like/1 dislike"      -- ${P[@]} profile-prompt
sed -i 's/^- No entries yet\.$/- AF1: test rule/' sessions/hikari-main/PROFILE.md
t "profile-prompt shows Apply first"    0 "AF1: test rule"              -- ${P[@]} profile-prompt
python3 - <<'PY'
import re
p="sessions/hikari-main/PROFILE.md"; s=open(p).read()
s=s.replace("- AF1: test rule", "\n".join("- AF%d: r" % i for i in range(1,17)))
open(p,"w").write(s)
PY
t "check refuses 16 Apply-first bullets" 1 "16 bullets"                -- ${P[@]} check
t "session new test-vibe"               0 "made it active"              -- ${P[@]} session new test-vibe --brief "quiet night market"
t "ACTIVE_SESSION is test-vibe"         0 "test-vibe"                   -- cat ACTIVE_SESSION
t "new session starts empty"            0 "total entries: 0"            -- ${P[@]} stats
t "new session has blank profile"       0 "No entries yet"              -- ${P[@]} profile-prompt
t "log goes to the new session only"    0 "sessions/test-vibe/video/likes/" -- ${P[@]} log --medium video --verdict like --bot Selene --asset a --quote "good" --why "slow pans"
t "session new duplicate refused"       2 "already exists"              -- ${P[@]} session new test-vibe
t "session new bad name refused"        2 "bad name"                    -- ${P[@]} session new "Bad Name"
t "session save"                        0 "archive/night-market-[0-9-]+" -- ${P[@]} session save night-market
t "snapshot dir exists with SESSION.md" 0 "archived"                    -- bash -c 'cat archive/night-market-*/SESSION.md'
t "session save twice same day -> -2"   0 "-2"                          -- ${P[@]} session save night-market
t "session switch hikari-main"          0 "now: hikari-main"            -- ${P[@]} session switch hikari-main
t "ACTIVE_SESSION is hikari-main"       0 "hikari-main"                 -- cat ACTIVE_SESSION
t "session switch unknown refused"      2 "no such session"             -- ${P[@]} session switch nope
t "session list"                        0 "\* hikari-main" -- ${P[@]} session list
t "session list shows both + archive"   0 "test-vibe"                   -- ${P[@]} session list
t "session new --no-activate"           0 "not activated"               -- ${P[@]} session new side-project --no-activate
t "still hikari-main active"            0 "hikari-main"                 -- cat ACTIVE_SESSION
# ---- style tags: free tags, Iroha merges aliases in TAGS.md, old entries never rewritten
t "session new tag-test"                0 "made it active"              -- ${P[@]} session new tag-test
t "tags: shared TAGS.md is used"        0 "tag file: TAGS.md"           -- ${P[@]} tags
t "log like, tag rainy-light"           0 "logged:"                     -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset t1.png --quote "love this" --why "rain light" --tags rainy-light
t "log like, tag rain-lighting"         0 "logged:"                     -- ${P[@]} log --medium image --verdict like --bot Kotoha --asset t2.png --quote "yes" --why "rain" --tags rain-lighting
t "log like, both spellings in one entry" 0 "logged:"                   -- ${P[@]} log --medium video --verdict like --bot Selene --asset t3.mp4 --quote "great" --why "rain" --tags "rainy-light,rain-lighting"
ENTRY_SUM_BEFORE="$(cd sessions/tag-test && find . -type f -name '*.md' -print0 | sort -z | xargs -0 md5sum | md5sum)"
t "before merge: rainy-light counted alone" 0 "^rainy-light +2 "        -- ${P[@]} stats
t "before merge: rain-lighting counted alone" 0 "^rain-lighting +2 "    -- ${P[@]} stats
cat > TAGS.md <<'EOF'
# Style tags

## Glossary

| Canonical tag | Meaning |
|---|---|
| rain-lighting | Rain lit by a light source; wet-street reflections. |

## Alias map

| Alias | Canonical tag |
|---|---|
| rainy-light | rain-lighting |
EOF
t "after merge: canonical rain-lighting has 3 likes" 0 "^rain-lighting +3 +0" -- ${P[@]} stats
t "after merge: alias listed as counted under canonical" 0 "rain-lighting <- rainy-light" -- ${P[@]} stats
t "after merge: alias no longer its own row" 0 ""                       -- bash -c '! python3 scripts/prefs.py stats | grep -Eq "^rainy-light +[0-9]"'
t "stats --json carries alias map"      0 '"rainy-light": "rain-lighting"' -- ${P[@]} stats --json
t "tags shows glossary + alias"         0 "rainy-light -> rain-lighting" -- ${P[@]} tags
ENTRY_SUM_AFTER="$(cd sessions/tag-test && find . -type f -name '*.md' -print0 | sort -z | xargs -0 md5sum | md5sum)"
if [ "$ENTRY_SUM_BEFORE" = "$ENTRY_SUM_AFTER" ] && grep -q "rainy-light" sessions/tag-test/image/likes/*.md; then PASS=$((PASS+1)); echo "PASS  merge did not rewrite old entries (still say rainy-light)"; else FAIL=$((FAIL+1)); echo "FAIL  old entries changed"; fi
t "check ok with a valid alias map"     0 "check ok"                    -- ${P[@]} check
# alias chain
cat >> TAGS.md <<'EOF'
| rain-lighting | rain-light-mood |
EOF
sed -i 's/^| rain-lighting | Rain lit by a light source; wet-street reflections. |$/| rain-light-mood | Rain and light mood. |/' TAGS.md
t "alias chain resolves to final canonical" 0 "^rain-light-mood +3 +0"  -- ${P[@]} stats
# per-session TAGS.md overrides the shared one
printf '# Style tags\n\n## Glossary\n\n| Canonical tag | Meaning |\n|---|---|\n\n## Alias map\n\n| Alias | Canonical tag |\n|---|---|\n' > sessions/tag-test/TAGS.md
t "per-session TAGS.md overrides shared" 0 "tag file: sessions/tag-test/TAGS.md" -- ${P[@]} tags
t "per-session empty map: no merge"     0 "^rain-lighting +2 "          -- ${P[@]} stats
rm sessions/tag-test/TAGS.md
# bad alias maps are caught by check
printf '# Style tags\n\n## Glossary\n\n| Canonical tag | Meaning |\n|---|---|\n| a-tag | x |\n| b-tag | y |\n\n## Alias map\n\n| Alias | Canonical tag |\n|---|---|\n| a-tag | b-tag |\n| b-tag | a-tag |\n' > TAGS.md
t "check catches an alias cycle"        1 "alias cycle"                 -- ${P[@]} check
printf '# Style tags\n\n## Glossary\n\n| Canonical tag | Meaning |\n|---|---|\n| a-tag | x |\n\n## Alias map\n\n| Alias | Canonical tag |\n|---|---|\n| a-tag | a-tag |\n' > TAGS.md
t "check catches a self-alias"          1 "points to itself"            -- ${P[@]} check
printf '# Style tags\n\n## Glossary\n\n| Canonical tag | Meaning |\n|---|---|\n| a-tag | x |\n\n## Alias map\n\n| Alias | Canonical tag |\n|---|---|\n| z-tag | missing-canon |\n' > TAGS.md
t "check catches canonical missing from glossary" 1 "missing from the glossary" -- ${P[@]} check
printf '# Style tags\n\n## Glossary\n\n| Canonical tag | Meaning |\n|---|---|\n| a-tag | x |\n\n## Alias map\n\n| Alias | Canonical tag |\n|---|---|\n| z-tag | a-tag |\n| z-tag | b-tag |\n' > TAGS.md
t "check catches an alias mapped twice" 1 "maps to both"                -- ${P[@]} check
cp templates/TAGS.template.md TAGS.md
t "empty TAGS template restored: check ok" 0 "check ok"                 -- ${P[@]} check
t "switch back to hikari-main"          0 "now: hikari-main"            -- ${P[@]} session switch hikari-main
cd /
AFTER="$(sum "$HERE")"
if [ "$BEFORE" = "$AFTER" ]; then PASS=$((PASS+1)); echo "PASS  real preferences folder untouched (checksum identical)"; else FAIL=$((FAIL+1)); echo "FAIL  real preferences folder CHANGED"; fi
rm -rf "$TMP"
echo "---- $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
