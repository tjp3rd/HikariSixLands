#!/usr/bin/env python3
"""prefs.py - Creative Preference Learning System helper (python3, stdlib only).

Purpose
    The 30Tics creative bots (image, video, music) share one taste knowledge base.
    This script is the only thing that touches it mechanically:
      * log        - write one Like/Dislike entry (LEO's exact words + his why)
      * list       - show entries
      * stats      - deterministic counts + candidate patterns (input for the profile keeper)
      * session    - new / save / switch / list (clean pipelines for other vibes/projects)
      * profile-prompt - compact "apply this" pack bots paste into their context
      * check      - validate entries, the PROFILE.md size rule and the tag alias map
      * tags       - show the canonical tags and the alias map that stats uses

    It never calls a network, never posts, never spends. It only reads/writes files
    under the preferences folder (the parent of scripts/, or $PREFS_ROOT if set).

Layout (see README.md)
    ACTIVE_SESSION                       text file: name of the active session
    sessions/<name>/SESSION.md           name, created, brief, status
    sessions/<name>/PROFILE.md           shared cross-medium profile (kept by the Art Director)
    sessions/<name>/<medium>/likes|dislikes/*.md   one small file per entry
    archive/<label>-<date>/              snapshots made by "session save"
    templates/                           PROFILE / SESSION / TAGS templates used by "session new"
    TAGS.md                              style-tag glossary + alias map (kept by Iroha, the profile keeper)
    sessions/<name>/TAGS.md              optional per-session tag file (overrides the shared TAGS.md)

Exit codes: 0 ok, 1 check found problems, 2 usage / validation error.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(os.environ.get("PREFS_ROOT") or Path(__file__).resolve().parent.parent)
SESSIONS = ROOT / "sessions"
ARCHIVE = ROOT / "archive"
ACTIVE_FILE = ROOT / "ACTIVE_SESSION"
TEMPLATES = ROOT / "templates"

MEDIA = ("image", "video", "music")
VERDICTS = ("like", "dislike")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FIELD_RE = re.compile(r"^- ([a-z_]+): ?(.*)$")
WEIGHTS = {"normal": 1.0, "low": 0.5}   # an entry with no "why" counts half
MIN_SUPPORT = 2                          # a pattern needs >= 2 supporting entries
MAX_APPLY_FIRST = 15                     # PROFILE.md "Apply first" bullet cap
QUOTE_HEADING = "## LEO's exact words"


# ----------------------------------------------------------------- helpers
def die(msg, code=2):
    print("error: " + msg, file=sys.stderr)
    sys.exit(code)


def today():
    return datetime.date.today().isoformat()


def valid_name(name):
    if not NAME_RE.match(name or ""):
        die("bad name %r: use lowercase letters, digits, - or _ (max 64, must start with a letter/digit)" % name)
    return name


def active_name():
    if not ACTIVE_FILE.exists():
        die("no ACTIVE_SESSION file; run: prefs.py session new <name>")
    name = ACTIVE_FILE.read_text(encoding="utf-8").strip()
    if not name or not (SESSIONS / name).is_dir():
        die("ACTIVE_SESSION names %r but that session folder does not exist" % name)
    return name


def resolve_session(args):
    name = getattr(args, "session", None) or active_name()
    valid_name(name)
    if not (SESSIONS / name).is_dir():
        die("no such session: %s" % name)
    return name


def one_line(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return (s[:40].strip("-")) or "entry"


def norm_tags(s):
    tags = []
    for t in (s or "").split(","):
        t = re.sub(r"\s+", "-", t.strip().lower())
        if t and t not in tags:
            tags.append(t)
    return sorted(tags)


def read_fields(path):
    """Parse '- key: value' lines of a SESSION.md-style file."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = FIELD_RE.match(line)
            if m:
                out.setdefault(m.group(1), m.group(2).strip())
    return out


def set_status(name, status):
    p = SESSIONS / name / "SESSION.md"
    if p.exists():
        txt = p.read_text(encoding="utf-8")
        new = re.sub(r"^- status:.*$", "- status: " + status, txt, count=1, flags=re.M)
        p.write_text(new, encoding="utf-8")


def render(template_name, mapping):
    p = TEMPLATES / template_name
    if not p.exists():
        die("missing template: %s" % p)
    txt = p.read_text(encoding="utf-8")
    for k, v in mapping.items():
        txt = txt.replace("{{" + k + "}}", v)
    return txt


# ----------------------------------------------------------------- style tags (alias map)
TAGS_FILE = "TAGS.md"
TAG_SECTIONS = {"glossary": "glossary", "alias map": "aliases", "aliases": "aliases"}


def norm_tag(s):
    return re.sub(r"\s+", "-", (s or "").strip().strip(chr(96)).lower())


def tags_path(session):
    """Per-session TAGS.md if present, else the shared preferences/TAGS.md, else None."""
    for cand in (SESSIONS / session / TAGS_FILE, ROOT / TAGS_FILE):
        if cand.is_file():
            return cand
    return None


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip().strip(chr(96)).strip() for c in s.split("|")]


def load_tag_map(session):
    """Read TAGS.md. Returns dict: path, glossary {canonical: meaning}, aliases {alias: canonical}, problems [str]."""
    path = tags_path(session)
    out = {"path": str(path.relative_to(ROOT)) if path else None, "glossary": {}, "aliases": {}, "problems": []}
    if not path:
        return out
    sec = None
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## "):
            sec = TAG_SECTIONS.get(line[3:].strip().lower())
            continue
        if not sec or not line.strip().startswith("|"):
            continue
        cells = _cells(line)
        if not cells or all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        first = norm_tag(cells[0])
        if first in ("canonical-tag", "alias", "canonical", "tag"):
            continue   # header row
        where = "%s:%d" % (out["path"], lineno)
        if sec == "glossary":
            if not first:
                continue
            if first in out["glossary"]:
                out["problems"].append("%s: canonical tag '%s' listed twice in the glossary" % (where, first))
            out["glossary"][first] = cells[1] if len(cells) > 1 else ""
        else:
            target = norm_tag(cells[1]) if len(cells) > 1 else ""
            if not first or not target:
                out["problems"].append("%s: alias row needs both an alias and a canonical tag" % where)
                continue
            if first == target:
                out["problems"].append("%s: alias '%s' points to itself" % (where, first))
                continue
            if first in out["aliases"] and out["aliases"][first] != target:
                out["problems"].append("%s: alias '%s' maps to both '%s' and '%s'" % (where, first, out["aliases"][first], target))
                continue
            out["aliases"][first] = target
    # resolve chains and detect cycles
    resolved = {}
    for a in out["aliases"]:
        seen, cur = [a], a
        while cur in out["aliases"]:
            cur = out["aliases"][cur]
            if cur in seen:
                out["problems"].append("%s: alias cycle: %s" % (out["path"], " -> ".join(seen + [cur])))
                cur = a
                break
            seen.append(cur)
        resolved[a] = cur
    out["aliases"] = resolved
    for canon in sorted(set(resolved.values())):
        if out["glossary"] and canon not in out["glossary"]:
            out["problems"].append("%s: canonical tag '%s' is used in the alias map but missing from the glossary" % (out["path"], canon))
    return out


def canonical_tag(tag, aliases):
    t = norm_tag(tag)
    return aliases.get(t, t)


# ----------------------------------------------------------------- entries
def parse_entry(path, session):
    text = path.read_text(encoding="utf-8")
    head, _, tail = text.partition(QUOTE_HEADING)
    fields = {}
    for line in head.splitlines():
        m = FIELD_RE.match(line)
        if m:
            fields.setdefault(m.group(1), m.group(2).strip())
    quote = "\n".join(l[2:] if l.startswith("> ") else l[1:] for l in tail.splitlines() if l.startswith(">"))
    return {
        "path": path,
        "rel": str(path.relative_to(ROOT)),
        "session": session,
        "medium": path.parent.parent.name,                 # folder is the source of truth
        "verdict": path.parent.name[:-1] if path.parent.name.endswith("s") else path.parent.name,
        "fields": fields,
        "quote": quote.strip(),
        "tags": [t.strip() for t in fields.get("tags", "").split(",") if t.strip()],
        "weight": WEIGHTS.get(fields.get("why_weight", "normal"), 1.0),
        "low": fields.get("why_weight", "normal") == "low",
    }


def load_entries(session, medium=None, verdict=None):
    out = []
    for m in MEDIA:
        if medium and m != medium:
            continue
        for v in VERDICTS:
            if verdict and v != verdict:
                continue
            d = SESSIONS / session / m / (v + "s")
            if d.is_dir():
                for f in sorted(d.glob("*.md")):
                    out.append(parse_entry(f, session))
    out.sort(key=lambda e: (e["fields"].get("date", ""), e["medium"], e["verdict"], e["path"].name))
    return out


# ----------------------------------------------------------------- log
def cmd_log(a):
    session = resolve_session(a)
    quote = (a.quote or "").strip()
    if not quote:
        die("--quote is required: only LEO's own words count (quote him exactly)")
    why = one_line(a.why)
    low = (not why) or why.lower() in ("not given", "n/a", "none", "-")
    if low:
        why = "not given"
    date = a.date or today()
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        die("--date must be YYYY-MM-DD")
    asset = one_line(a.asset)
    if not asset:
        die("--asset is required (path or short description)")
    tags = norm_tags(a.tags)
    folder = SESSIONS / session / a.medium / (a.verdict + "s")
    folder.mkdir(parents=True, exist_ok=True)
    # next sequence number = highest NNN already in this folder + 1
    nums = [int(m.group(1)) for f in folder.glob("*.md")
            for m in [re.match(r"^\d{4}-\d{2}-\d{2}-(\d{3})-", f.name)] if m]
    n = (max(nums) + 1) if nums else 1
    stem = "%s-%03d-%s" % (date, n, slugify(asset))
    path = folder / (stem + ".md")
    title = asset if len(asset) <= 80 else asset[:77] + "..."
    body = "\n".join([
        "# %s: %s" % (a.verdict.capitalize(), title),
        "- id: %s-%s-%s" % (a.medium, a.verdict, stem),
        "- date: " + date,
        "- session: " + session,
        "- bot: " + one_line(a.bot),
        "- medium: " + a.medium,
        "- verdict: " + a.verdict,
        "- asset: " + asset,
        "- why: " + why,
        "- why_weight: " + ("low" if low else "normal"),
        "- tags: " + ", ".join(tags),
        "",
        QUOTE_HEADING,
        "\n".join("> " + l if l else ">" for l in quote.splitlines()),
        "",
    ])
    with open(path, "x", encoding="utf-8") as fh:   # "x": never overwrite an existing entry
        fh.write(body)
    print("logged: " + str(path.relative_to(ROOT)))
    if low:
        print("note: no 'why' given -> logged as why: not given, weight low (ask LEO for the reason, then add it)")


# ----------------------------------------------------------------- list
def cmd_list(a):
    session = resolve_session(a)
    es = load_entries(session, a.medium, a.verdict)
    print("session: %s   entries: %d" % (session, len(es)))
    if not es:
        print("(no entries)")
    for e in es:
        f = e["fields"]
        print("%s  %-5s %-7s %-10s %-45s [%s]%s" % (
            f.get("date", "?"), e["medium"], e["verdict"], f.get("bot", "?")[:10],
            f.get("asset", "?")[:45], ", ".join(e["tags"]), "  (low weight)" if e["low"] else ""))
        print("    " + e["rel"])


# ----------------------------------------------------------------- stats
def compute_stats(session):
    es = load_entries(session)
    tm = load_tag_map(session)
    aliases = tm["aliases"]
    merged = {}   # canonical -> sorted list of aliases seen in entries
    counts = {m: {"like": 0, "dislike": 0, "low": 0} for m in MEDIA}
    tags = {}
    untagged = 0
    for e in es:
        counts[e["medium"]][e["verdict"]] += 1
        counts[e["medium"]]["low"] += 1 if e["low"] else 0
        if not e["tags"]:
            untagged += 1
        canon_tags = set()
        for raw in e["tags"]:
            c = canonical_tag(raw, aliases)
            canon_tags.add(c)
            if c != norm_tag(raw):
                merged.setdefault(c, set()).add(norm_tag(raw))
        for t in sorted(canon_tags):
            row = tags.setdefault(t, {"like": 0, "dislike": 0, "like_w": 0.0, "dislike_w": 0.0,
                                      "low_like": 0, "low_dislike": 0, "media": set(), "entries": []})
            row[e["verdict"]] += 1
            row[e["verdict"] + "_w"] += e["weight"]
            if e["low"]:
                row["low_" + e["verdict"]] += 1
            row["media"].add(e["medium"])
            row["entries"].append(e["rel"])
    patterns = []
    for t, r in tags.items():
        l, d = r["like"], r["dislike"]
        if l >= MIN_SUPPORT and d == 0:
            kind, low_only = "LEAN-LIKE", r["low_like"] == l
        elif d >= MIN_SUPPORT and l == 0:
            kind, low_only = "LEAN-DISLIKE", r["low_dislike"] == d
        elif l >= 1 and d >= 1:
            kind, low_only = "CONTRADICTION?", False
        else:
            kind, low_only = "WATCH", False   # single entry: not a pattern yet
        patterns.append({"tag": t, "kind": kind, "like": l, "dislike": d,
                         "media": sorted(r["media"]), "cross_medium": len(r["media"]) >= 2,
                         "low_weight_only": low_only, "entries": sorted(r["entries"])})
    order = {"LEAN-LIKE": 0, "LEAN-DISLIKE": 1, "CONTRADICTION?": 2, "WATCH": 3}
    patterns.sort(key=lambda p: (order[p["kind"]], -(p["like"] + p["dislike"]), p["tag"]))
    return {"session": session, "total": len(es), "counts": counts, "untagged": untagged,
            "tags_file": tm["path"],
            "alias_map": dict(sorted(aliases.items())),
            "aliases_counted": {c: sorted(v) for c, v in sorted(merged.items())},
            "tag_problems": tm["problems"],
            "tags": {t: {k: (sorted(v) if isinstance(v, set) else v) for k, v in r.items() if k != "entries"}
                     for t, r in sorted(tags.items())},
            "patterns": patterns}


def cmd_stats(a):
    session = resolve_session(a)
    s = compute_stats(session)
    if a.json:
        print(json.dumps(s, indent=2, sort_keys=True))
        return
    print("Session: %s   total entries: %d" % (session, s["total"]))
    print("\nCOUNTS (entries; low-weight = logged without a 'why')")
    print("%-6s %5s %8s %11s" % ("medium", "likes", "dislikes", "low-weight"))
    for m in MEDIA:
        c = s["counts"][m]
        print("%-6s %5d %8d %11d" % (m, c["like"], c["dislike"], c["low"]))
    print("entries with no tags (invisible to the tag pass): %d" % s["untagged"])
    print("\nTAG FREQUENCY (entries: like vs dislike)")
    if not s["tags"]:
        print("(none)")
    else:
        print("%-28s %5s %8s  media" % ("tag", "like", "dislike"))
        for p in s["patterns"]:
            print("%-28s %5d %8d  %s" % (p["tag"], p["like"], p["dislike"], ",".join(p["media"])))
    if s["aliases_counted"]:
        print("\nALIASES COUNTED UNDER THEIR CANONICAL TAG (from %s; old entries are not rewritten)" % s["tags_file"])
        for c, al in s["aliases_counted"].items():
            print("- %s <- %s" % (c, ", ".join(al)))
    if s["tag_problems"]:
        print("\nTAG FILE PROBLEMS (fix TAGS.md; run prefs.py check)")
        for pr in s["tag_problems"]:
            print(" - " + pr)
    print("\nCANDIDATE PATTERNS  (mechanical tag counts only; the profile keeper must read the entries,")
    print("confirm the pattern in words, and keep the rule: >= %d supporting entries)" % MIN_SUPPORT)
    shown = False
    for p in s["patterns"]:
        if p["kind"] == "WATCH":
            continue
        shown = True
        extra = []
        if p["cross_medium"]:
            extra.append("cross-medium")
        if p["low_weight_only"]:
            extra.append("low-weight evidence only")
        print("- %s  %s  (like %d / dislike %d; %s)%s" % (
            p["kind"], p["tag"], p["like"], p["dislike"], ",".join(p["media"]),
            "  [" + ", ".join(extra) + "]" if extra else ""))
        for rel in p["entries"]:
            print("    " + rel)
    if not shown:
        print("(none yet: need >= %d entries sharing a tag on the same side)" % MIN_SUPPORT)
    watch = [p["tag"] for p in s["patterns"] if p["kind"] == "WATCH"]
    if watch:
        print("\nWATCH (single entry, not a pattern yet): " + ", ".join(watch))


# ----------------------------------------------------------------- sessions
def seed_session(name, brief, date):
    sd = SESSIONS / name
    for m in MEDIA:
        for v in ("likes", "dislikes"):
            (sd / m / v).mkdir(parents=True, exist_ok=True)
            (sd / m / v / ".gitkeep").touch()
    mp = {"NAME": name, "CREATED": date, "DATE": date, "BRIEF": one_line(brief) or "(no brief given)"}
    (sd / "SESSION.md").write_text(render("SESSION.template.md", mp), encoding="utf-8")
    (sd / "PROFILE.md").write_text(render("PROFILE.template.md", mp), encoding="utf-8")


def activate(name):
    prev = ACTIVE_FILE.read_text(encoding="utf-8").strip() if ACTIVE_FILE.exists() else ""
    if prev and prev != name and (SESSIONS / prev).is_dir():
        set_status(prev, "paused")
    ACTIVE_FILE.write_text(name + "\n", encoding="utf-8")
    set_status(name, "active")


def cmd_session_new(a):
    name = valid_name(a.name)
    if (SESSIONS / name).exists():
        die("session %s already exists (use: session switch %s)" % (name, name))
    SESSIONS.mkdir(exist_ok=True)
    seed_session(name, a.brief, today())
    if a.no_activate:
        set_status(name, "paused")
        print("created session %s (not activated)" % name)
    else:
        activate(name)
        print("created session %s and made it active (clean folders + blank PROFILE.md)" % name)


def cmd_session_save(a):
    label = valid_name(a.name)
    src = active_name()
    base = "%s-%s" % (label, today())
    dest, i = ARCHIVE / base, 2
    while dest.exists():
        dest = ARCHIVE / ("%s-%d" % (base, i))
        i += 1
    ARCHIVE.mkdir(exist_ok=True)
    shutil.copytree(SESSIONS / src, dest)
    sm = dest / "SESSION.md"
    if sm.exists():
        txt = re.sub(r"^- status:.*$", "- status: archived", sm.read_text(encoding="utf-8"), count=1, flags=re.M)
        sm.write_text(txt.rstrip("\n") + "\n- saved_as: %s\n- saved_from: %s\n- saved_on: %s\n" % (dest.name, src, today()), encoding="utf-8")
    print("saved snapshot of %s -> %s" % (src, dest.relative_to(ROOT)))
    print("(the live session is unchanged; to reopen a snapshot, copy it into sessions/<new-name>/ and switch)")


def cmd_session_switch(a):
    name = valid_name(a.name)
    if not (SESSIONS / name).is_dir():
        die("no such session: %s (see: session list)" % name)
    activate(name)
    print("active session is now: " + name)


def cmd_session_list(a):
    cur = ACTIVE_FILE.read_text(encoding="utf-8").strip() if ACTIVE_FILE.exists() else ""
    print("SESSIONS (* = active)")
    names = sorted(p.name for p in SESSIONS.iterdir() if p.is_dir()) if SESSIONS.is_dir() else []
    for n in names:
        f = read_fields(SESSIONS / n / "SESSION.md")
        print("%s %-24s %-9s created %-10s entries %-3d %s" % (
            "*" if n == cur else " ", n, f.get("status", "?"), f.get("created", "?"),
            len(load_entries(n)), f.get("brief", "")[:60]))
    if not names:
        print("(none)")
    print("\nARCHIVE (snapshots)")
    snaps = sorted(p.name for p in ARCHIVE.iterdir() if p.is_dir()) if ARCHIVE.is_dir() else []
    for n in snaps:
        print("  " + n)
    if not snaps:
        print("  (none)")


# ----------------------------------------------------------------- profile
def section(text, title):
    """Body of the '## <title>' section (HTML comments and blank lines stripped)."""
    out, on = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if on:
                break
            on = line[3:].strip().lower().startswith(title.lower())
            continue
        if on:
            out.append(line)
    body = re.sub(r"<!--.*?-->", "", "\n".join(out), flags=re.S)
    return "\n".join(l.rstrip() for l in body.splitlines() if l.strip())


def cmd_profile_prompt(a):
    session = resolve_session(a)
    pp = SESSIONS / session / "PROFILE.md"
    if not pp.exists():
        die("no PROFILE.md in session " + session)
    text = pp.read_text(encoding="utf-8")
    apply_first = section(text, "Apply first") or "- No entries yet."
    s = compute_stats(session)
    ev = " | ".join("%s %d like/%d dislike" % (m, s["counts"][m]["like"], s["counts"][m]["dislike"]) for m in MEDIA)
    lows = sum(s["counts"][m]["low"] for m in MEDIA)
    dates = re.findall(r"^- (\d{4}-\d{2}-\d{2})", section(text, "Changelog"), flags=re.M)
    print("=== CREATIVE PREFERENCE PROFILE (session: %s) - LEO's taste. Apply before writing any image/video/music prompt or review ===" % session)
    print(apply_first)
    print("Evidence: %s%s. Profile last updated: %s." % (
        ev if s["total"] else "none yet (profile empty)",
        "; %d entries lack a why (low weight)" % lows if lows else "", dates[-1] if dates else "unknown"))
    print("Rules: cite the bullet ids you applied (e.g. AF2, AF5) in your run notes. If a bullet clashes with the brief or a LEARNINGS technical limit, say so; do not silently drop it.")
    print("New LEO yes/no feedback: log it at once with scripts/prefs.py log (his exact words + why). Only LEO's words count.")
    print("=== END PROFILE ===")


# ----------------------------------------------------------------- check
def cmd_check(a):
    session = resolve_session(a)
    problems = []
    for e in load_entries(session):
        f, rel = e["fields"], e["rel"]
        for k in ("date", "bot", "medium", "verdict", "asset", "why", "why_weight"):
            if not f.get(k):
                problems.append("%s: missing field '%s'" % (rel, k))
        if f.get("medium") and f["medium"] != e["medium"]:
            problems.append("%s: medium field %r does not match its folder %r" % (rel, f["medium"], e["medium"]))
        if f.get("verdict") and f["verdict"] != e["verdict"]:
            problems.append("%s: verdict field %r does not match its folder %r" % (rel, f["verdict"], e["verdict"]))
        if not e["quote"]:
            problems.append("%s: no LEO quote (entries must carry his exact words)" % rel)
        if f.get("why") == "not given" and f.get("why_weight") != "low":
            problems.append("%s: 'why: not given' must have why_weight: low" % rel)
    pp = SESSIONS / session / "PROFILE.md"
    if not pp.exists():
        problems.append("PROFILE.md missing")
    else:
        text = pp.read_text(encoding="utf-8")
        for title in ("Apply first", "Emotional", "Stylistic", "Narrative", "Per-medium notes",
                      "Open contradictions", "Evidence counts", "Changelog"):
            if not section(text, title) and not re.search(r"^## " + re.escape(title), text, flags=re.M | re.I):
                problems.append("PROFILE.md: missing section '%s'" % title)
        bullets = [l for l in section(text, "Apply first").splitlines() if re.match(r"^\s*[-*] ", l)]
        if len(bullets) > MAX_APPLY_FIRST:
            problems.append("PROFILE.md: 'Apply first' has %d bullets (max %d)" % (len(bullets), MAX_APPLY_FIRST))
    problems.extend(load_tag_map(session)["problems"])
    if problems:
        print("CHECK FAILED (%d problem(s)):" % len(problems))
        for p in problems:
            print(" - " + p)
        sys.exit(1)
    print("check ok: session %s, %d entries, PROFILE.md structure and size rule fine" % (session, len(load_entries(session))))


def cmd_tags(a):
    session = resolve_session(a)
    tm = load_tag_map(session)
    print("session: %s   tag file: %s" % (session, tm["path"] or "(none: no aliases, every tag counts as itself)"))
    print("\nGLOSSARY (canonical tags)")
    if not tm["glossary"]:
        print("(empty)")
    for c, meaning in sorted(tm["glossary"].items()):
        als = sorted(x for x, y in tm["aliases"].items() if y == c)
        print("- %s: %s%s" % (c, meaning or "(no meaning written)", ("  [aliases: " + ", ".join(als) + "]") if als else ""))
    print("\nALIAS MAP (alias -> canonical)")
    if not tm["aliases"]:
        print("(empty)")
    for x, y in sorted(tm["aliases"].items()):
        print("- %s -> %s" % (x, y))
    if tm["problems"]:
        print("\nPROBLEMS")
        for pr in tm["problems"]:
            print(" - " + pr)
        sys.exit(1)


# ----------------------------------------------------------------- CLI
def build_parser():
    p = argparse.ArgumentParser(prog="prefs.py", description="Creative Preference Learning System (30Tics). Files only; no network.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_session(sp):
        sp.add_argument("--session", help="session name (default: the active session)")

    sp = sub.add_parser("log", help="log one like/dislike entry (LEO's exact words + why)")
    sp.add_argument("--medium", required=True, choices=MEDIA)
    sp.add_argument("--verdict", required=True, choices=VERDICTS)
    sp.add_argument("--bot", required=True, help="bot logging it, e.g. Kotoha")
    sp.add_argument("--asset", required=True, help="asset path or short description")
    sp.add_argument("--quote", required=True, help="LEO's words, exactly as he wrote them")
    sp.add_argument("--why", default="", help="the reason (omit -> 'not given', low weight)")
    sp.add_argument("--tags", default="", help="comma list, e.g. soft-light,warm-palette")
    sp.add_argument("--date", help="YYYY-MM-DD (default today)")
    add_session(sp)
    sp.set_defaults(fn=cmd_log)

    sp = sub.add_parser("list", help="list entries")
    sp.add_argument("--medium", choices=MEDIA)
    sp.add_argument("--verdict", choices=VERDICTS)
    add_session(sp)
    sp.set_defaults(fn=cmd_list)

    sp = sub.add_parser("stats", help="counts, tag frequency like vs dislike, candidate patterns")
    sp.add_argument("--json", action="store_true")
    add_session(sp)
    sp.set_defaults(fn=cmd_stats)

    sp = sub.add_parser("session", help="session new|save|switch|list")
    ss = sp.add_subparsers(dest="scmd", required=True)
    s1 = ss.add_parser("new", help="create a clean session (and make it active)")
    s1.add_argument("name")
    s1.add_argument("--brief", default="")
    s1.add_argument("--no-activate", action="store_true")
    s1.set_defaults(fn=cmd_session_new)
    s2 = ss.add_parser("save", help="snapshot the active session to archive/<name>-<date>/")
    s2.add_argument("name")
    s2.set_defaults(fn=cmd_session_save)
    s3 = ss.add_parser("switch", help="make a session the active one")
    s3.add_argument("name")
    s3.set_defaults(fn=cmd_session_switch)
    s4 = ss.add_parser("list", help="list sessions and snapshots")
    s4.set_defaults(fn=cmd_session_list)

    sp = sub.add_parser("profile-prompt", help="print the compact prompt pack (Apply first + counts)")
    add_session(sp)
    sp.set_defaults(fn=cmd_profile_prompt)

    sp = sub.add_parser("check", help="validate entries, PROFILE.md (<=15 Apply-first bullets) and the tag alias map")
    add_session(sp)
    sp.set_defaults(fn=cmd_check)

    sp = sub.add_parser("tags", help="show the canonical style tags and alias map from TAGS.md")
    add_session(sp)
    sp.set_defaults(fn=cmd_tags)
    return p


if __name__ == "__main__":
    args = build_parser().parse_args()
    args.fn(args)
