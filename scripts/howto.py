#!/usr/bin/env python3
"""howto.py - search and maintain the living how-to library (stdlib only).

Run from anywhere:  python3 howto.py <command> ...
Library root: $HOWTO_DIR, else the folder above this script if it holds pages/,
else <above this script>/docs/howto (the GitHub repo layout).

Commands
  search [query...]        ranked search (intent phrases stripped, synonyms, typo-tolerant)
                           empty query or "list" lists every page. Flags: --limit N, --json
  show <slug>              print a page
  new <slug> "<title>"     scaffold a page (--owner, --tags a,b)
  update <slug> "<what>"   bump version, set updated date, add change-log lines (--by, --status)
  supersede <old> <new>    mark <old> superseded by <new> (page is kept)
  lint [--strict]          check pages; exit 1 on errors (--strict: warnings too)
  index                    regenerate INDEX.md (also runs after new/update/supersede)
"""
import datetime
import difflib
import json
import os
import re
import sys
from pathlib import Path

STATUSES = ("draft", "active", "superseded")
REQUIRED = ("title", "aliases", "tags", "owner", "status", "version", "updated", "related")
SECTIONS = ("Purpose", "When to use", "Steps", "Checks", "Gotchas", "Change log")
STALE_DAYS = 30
MIN_ALIASES = 4


def find_root():
    env = os.environ.get("HOWTO_DIR")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve().parent.parent
    if (here / "pages").is_dir():
        return here
    if (here / "docs" / "howto" / "pages").is_dir():
        return here / "docs" / "howto"
    return here


ROOT = find_root()
PAGES = ROOT / "pages"


def today():
    t = os.environ.get("HOWTO_TODAY")
    return datetime.date.fromisoformat(t) if t else datetime.date.today()


# ---------- front matter ----------

def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _parse_inline_list(v):
    inner = v.strip()[1:-1]
    out, cur, q = [], "", None
    for ch in inner:
        if q:
            if ch == q:
                q = None
            else:
                cur += ch
        elif ch in "\"'":
            q = ch
        elif ch == ",":
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return [x for x in out if x]


def split_page(text):
    """Return (front_matter_dict, front_matter_raw_lines, body) or (None, [], text)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, [], text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            raw = lines[1:i]
            body = "\n".join(lines[i + 1:])
            return parse_fm(raw), raw, body
    return None, [], text


def parse_fm(raw):
    fm, key = {}, None
    for line in raw:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m and not line.startswith(" ") and not line.startswith("-"):
            key, val = m.group(1), m.group(2).strip()
            if val == "":
                fm[key] = []
            elif val.startswith("["):
                fm[key] = _parse_inline_list(val)
            else:
                fm[key] = _unquote(val)
        elif line.lstrip().startswith("- ") and key is not None:
            if not isinstance(fm.get(key), list):
                fm[key] = []
            fm[key].append(_unquote(line.lstrip()[2:]))
    return fm


class Page:
    def __init__(self, path):
        self.path = path
        self.slug = path.stem
        self.text = path.read_text(encoding="utf-8")
        self.fm, self.raw, self.body = split_page(self.text)
        self.ok = self.fm is not None
        fm = self.fm or {}
        self.title = str(fm.get("title", self.slug))
        self.aliases = _as_list(fm.get("aliases"))
        self.tags = _as_list(fm.get("tags"))
        self.related = _as_list(fm.get("related"))
        self.status = str(fm.get("status", "draft"))
        self.version = str(fm.get("version", "?"))
        self.updated = str(fm.get("updated", ""))
        self.owner = str(fm.get("owner", ""))


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    return [str(v)]


def load_pages():
    if not PAGES.is_dir():
        sys.exit("No pages folder at %s" % PAGES)
    return [Page(p) for p in sorted(PAGES.glob("*.md"))]


def get_page(slug):
    p = PAGES / (slug + ".md")
    if not p.exists():
        sys.exit("No such page: %s (try: search %s)" % (slug, slug))
    return Page(p)


# ---------- text normalisation ----------

INTENT = [
    r"how (?:do|can|should|would|could|does|did|to) (?:i|we|you|one|a bot|the bots?|bots?|they)?",
    r"how (?:to|do|does|is|are)",
    r"what(?:'s|s| is| are) the (?:way|steps?|process|procedure|rule|rules) (?:to|for|of)",
    r"what(?:'s|s| is| are)",
    r"directions? (?:for|to|on|about|of)",
    r"directions?",
    r"steps? (?:to|for|on|of|in)",
    r"(?:step[- ]by[- ]step|walk[- ]?through|tutorial|how[- ]?tos?|guide(?:line)?s?|instructions?|procedures?|processes|process|playbook|runbook|manual|docs?|documentation)",
    r"(?:help|assist(?:ance)?) (?:with|on|for)",
    r"where (?:do|can|should|does|is|are|would) (?:i|we|you|they|the|a|bots?)?",
    r"(?:i|we) (?:need|want) (?:to|a|the)?",
    r"(?:can|could|should|would|must) (?:i|we|you|the|a|bots?)?",
    r"who (?:does|do|is|are|handles?|owns?|makes?|runs?|checks?|writes?|approves?|should|can|will)(?: the| a| an)?",
    r"which (?:bot|agent|assistant|person|team|one)(?: does| handles| should| is| can)?",
    r"what (?:do|should|must|can) (?:i|we|you|the bots?) do(?: if| when| about)?",
    r"(?:is there|do we have|do you have|are there|i(?:'m| am) looking for|looking for|find me|need help|i need to know|let me know|tell me about|about)",
    r"(?:please|pls|tell me|show me|explain|learn|teach me|way to|ways to|tips? (?:for|on)|rules? (?:for|on|about))",
]
STOP = set("a an the to of for on in at by is are was were be do does did i we you it its my our your and or with from as into this that these those if then so can how what where when which who whom there their they them me us not".split())

_intent_re = [re.compile(r"\b" + p + r"\b", re.I) for p in INTENT]


def strip_intent(q):
    s = " " + q.lower() + " "
    for rx in _intent_re:
        s = rx.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def stem(w):
    w = w.lower()
    if len(w) <= 3:
        return w
    for suf, rep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: len(w) - len(suf)] + rep
            break
    if w.endswith("e") and len(w) > 3:
        w = w[:-1]
    return w


def words(text):
    return [t for t in re.findall(r"[a-z0-9]+", text.lower())]


def stems(text, drop_stop=True):
    out = []
    for t in words(text):
        if drop_stop and t in STOP:
            continue
        out.append(stem(t))
    return out


def load_synonyms():
    """SYNONYMS.yaml: each line '- a, b, c phrase' is one group of interchangeable terms."""
    groups = []
    for name in ("SYNONYMS.yaml", "SYNONYMS.yml"):
        p = ROOT / name
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("- "):
                    terms = [t.strip().strip("\"'").lower() for t in line[2:].split(",") if t.strip()]
                    if terms:
                        groups.append(terms)
            break
    return groups


# ---------- search ----------

def page_index(pages):
    idx = []
    for p in pages:
        idx.append({
            "page": p,
            "title": set(stems(p.title)),
            "aliases": set(s for a in p.aliases for s in stems(a)),
            "alias_text": [" ".join(stems(a, False)) for a in p.aliases],
            "tags": set(s for t in p.tags for s in stems(t.replace("-", " "))),
            "body": stems(p.body),
        })
    return idx


ORIGMAP = {}


def expand(query_norm, vocab, groups):
    """Return {stem: weight} for the query terms, synonyms and typo fixes."""
    qs = stems(query_norm)
    weights = {}
    origmap = {}
    for s in qs:
        weights[s] = max(weights.get(s, 0), 1.0)
        origmap[s] = [s]
    # typo fixes for stems not in vocabulary
    for s in list(qs):
        if s not in vocab and len(s) >= 3:
            for m in difflib.get_close_matches(s, vocab, n=2, cutoff=0.78):
                weights[m] = max(weights.get(m, 0), 0.95)
                origmap[s].append(m)
    # synonym groups (single words and phrases)
    qjoin = " " + " ".join(words(query_norm)) + " "
    for g in groups:
        hit = False
        for term in g:
            tt = words(term)
            if not tt:
                continue
            if len(tt) == 1:
                if stem(tt[0]) in weights and weights[stem(tt[0])] >= 0.8:
                    hit = True
            elif " " + " ".join(tt) + " " in qjoin:
                hit = True
        if hit:
            for term in g:
                for s in stems(term):
                    weights[s] = max(weights.get(s, 0), 0.4)
    ORIGMAP.clear()
    ORIGMAP.update(origmap)
    return weights


def search(query, limit=8):
    """Return (results, normalised query, term weights, is_list). results = [(score, page, matched)]."""
    pages = load_pages()
    q = (query or "").strip()
    norm = strip_intent(q)
    if not norm or norm in ("list", "all", "everything", "index", "ls"):
        return pages, norm, {}, True
    idx = page_index(pages)
    vocab = sorted({s for e in idx for s in (e["title"] | e["aliases"] | e["tags"] | set(e["body"]))})
    weights = expand(norm, vocab, load_synonyms())
    qstems = [s for s in stems(norm)]
    n_pages = len(idx)
    df = {}
    for e in idx:
        for t in (e["title"] | e["aliases"] | e["tags"] | set(e["body"])):
            df[t] = df.get(t, 0) + 1

    def rarity(t):  # common words (in nearly every page) count less
        import math
        return 0.4 + math.log((n_pages + 1) / (df.get(t, 0) + 0.5)) / math.log(n_pages + 1)

    who_q = bool(re.match(r"\s*(who|which (?:bot|agent|assistant))\b", q.lower()))
    scored = []
    for e in idx:
        p = e["page"]
        score = 0.0
        matched = set()
        for s, w in weights.items():
            f = 0.0
            if s in e["title"]:
                f = max(f, 6)
            if s in e["aliases"]:
                f = max(f, 4)
            if s in e["tags"]:
                f = max(f, 3)
            n = e["body"].count(s)
            if n:
                f = max(f, min(1.0 + 0.25 * (n - 1), 2.0))
            if f:
                matched.add(s)
            score += f * w * rarity(s)
        if who_q and ("directory" in p.tags or "team" in p.tags):
            score += 12
        phrase = " ".join(qstems)
        if phrase:
            for a in e["alias_text"]:
                if phrase == a:
                    score += 12
                elif len(qstems) > 1 and (phrase in a or a in phrase):
                    score += 6
            if len(qstems) > 1 and phrase in " ".join(stems(p.title, False)):
                score += 6
        core = [s for s in qstems if s]
        if core:
            cov = sum(1 for s in core if any(c in matched for c in ORIGMAP.get(s, [s]))) / len(core)
            score *= (0.5 + cov)
        if p.status == "superseded":
            score *= 0.4
        elif p.status == "draft":
            score *= 0.9
        if score > 0:
            scored.append((score, p, matched))
    scored.sort(key=lambda x: (-x[0], x[1].slug))
    if scored:
        top = scored[0][0]
        scored = [x for x in scored if x[0] >= top * 0.1]  # drop faint noise
    return scored[:limit], norm, weights, False


def snippet(page, weights):
    best, bestn = None, 0
    section = ""
    for line in page.body.split("\n"):
        if line.startswith("#"):
            section = line.lstrip("# ").strip()
            continue
        if not line.strip() or section == "Change log":
            continue
        n = sum(1 for s in stems(line) if s in weights)
        if n > bestn:
            best, bestn = line.strip(), n
    if best is None:
        m = re.search(r"## Purpose\s+(.+?)(\n\n|$)", page.body, re.S)
        best = m.group(1).strip() if m else ""
    best = re.sub(r"\s+", " ", best)
    return best if len(best) <= 160 else best[:157] + "..."


def rel(p):
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def cmd_search(args):
    limit, as_json, words = 8, False, []
    it = iter(args)
    for a in it:
        if a == "--limit":
            limit = int(next(it))
        elif a == "--json":
            as_json = True
        else:
            words.append(a)
    query = " ".join(words)
    res, norm, weights, is_list = search(query, limit=limit)
    if is_list:
        pages = res
        print("%d pages in the library (%s):" % (len(pages), rel(PAGES)))
        for p in pages:
            print("  %-34s [%s v%s] %s" % (p.slug, p.status, p.version, p.title))
        return
    if as_json:
        print(json.dumps([{"slug": p.slug, "score": round(s, 2), "title": p.title, "path": rel(p.path),
                           "status": p.status} for s, p, _ in res], indent=2))
        return
    shown = "" if norm == query.strip().lower() else '  (searched for: "%s")' % norm
    print('Results for "%s"%s' % (query, shown))
    if not res:
        pages = load_pages()
        near = difflib.get_close_matches(norm, [a.lower() for p in pages for a in p.aliases + [p.title]], n=3, cutoff=0.4)
        print("  No match. Try other words, or run: search list")
        for n in near:
            print("  did you mean: %s" % n)
        print("  Missing page? Add it: new <slug> \"<title>\" (see pages/add-or-update-a-howto.md)")
        return
    for i, (s, p, _) in enumerate(res, 1):
        flag = "" if p.status == "active" else "  <-- %s" % p.status.upper()
        print("%d. %s  (score %.1f, v%s, updated %s)%s" % (i, p.title, s, p.version, p.updated, flag))
        print("   %s" % rel(p.path))
        sn = snippet(p, weights)
        if sn:
            print("   > %s" % sn)
        if p.status == "superseded" and p.fm.get("superseded_by"):
            print("   superseded by: %s" % p.fm["superseded_by"])


# ---------- writing ----------

TEMPLATE = """---
title: %(title)s
aliases:
  - how to %(lower)s
  - %(lower)s instructions
  - %(lower)s steps
  - directions for %(lower)s
tags: [%(tags)s]
owner: %(owner)s
status: draft
version: 1.0
updated: %(date)s
related: []
---

## Purpose
One or two sentences: what this procedure achieves.

## When to use
- The situation that triggers it.

## Steps
1. First step.
2. Second step.

## Checks
- How to tell it worked.

## Gotchas
- A mistake that already happened (a mistake that happens twice becomes a Gotcha or a lint check).

## Change log
- %(date)s v1.0: page created (status draft).
"""


def valid_slug(s):
    return bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", s))


def cmd_new(args):
    owner, tags, pos = "unassigned", "general", []
    it = iter(args)
    for a in it:
        if a == "--owner":
            owner = next(it)
        elif a == "--tags":
            tags = next(it)
        else:
            pos.append(a)
    if len(pos) < 2:
        sys.exit('usage: new <slug> "<title>" [--owner X] [--tags a,b]')
    slug, title = pos[0], " ".join(pos[1:])
    if not valid_slug(slug):
        sys.exit("slug must be lowercase letters, digits and hyphens")
    path = PAGES / (slug + ".md")
    if path.exists():
        sys.exit("Page already exists: %s" % rel(path))
    PAGES.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE % {"title": title, "lower": title.lower(), "tags": ", ".join(t.strip() for t in tags.split(",")),
                                "owner": owner, "date": today().isoformat()}, encoding="utf-8")
    append_changelog(slug, "1.0", "page created (status draft)", "")
    print("Created %s (status draft). Fill it in, add 4+ aliases, then run: lint" % rel(path))
    write_index()


def bump(v):
    parts = v.split(".")
    try:
        parts[-1] = str(int(parts[-1]) + 1)
        return ".".join(parts) if len(parts) > 1 else parts[0] + ".1"
    except ValueError:
        return "1.1"


def set_fm(raw_lines, key, value):
    out, done = [], False
    for line in raw_lines:
        if re.match(r"^%s:" % re.escape(key), line):
            out.append("%s: %s" % (key, value))
            done = True
        else:
            out.append(line)
    if not done:
        out.append("%s: %s" % (key, value))
    return out


def add_changelog_line(body, line):
    if re.search(r"^## Change log\s*$", body, re.M):
        body = body.rstrip("\n") + "\n- " + line + "\n"
    else:
        body = body.rstrip("\n") + "\n\n## Change log\n- " + line + "\n"
    return body



def append_changelog(slug, version, what, by):
    p = ROOT / "CHANGELOG.md"
    if not p.exists():
        p.write_text("# How-to changelog\n\nNewest last. One line per change; the same line is in the page's own Change log.\n\n", encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write("- %s | %s | v%s | %s%s\n" % (today().isoformat(), slug, version, what, (" | by " + by) if by else ""))


def cmd_update(args):
    by, status, pos = "", None, []
    it = iter(args)
    for a in it:
        if a == "--by":
            by = next(it)
        elif a == "--status":
            status = next(it)
        else:
            pos.append(a)
    if len(pos) < 2:
        sys.exit('usage: update <slug> "<what changed>" [--by name] [--status draft|active]')
    page = get_page(pos[0])
    what = " ".join(pos[1:]).strip()
    if status and status not in STATUSES:
        sys.exit("status must be one of %s" % ", ".join(STATUSES))
    if not page.ok:
        sys.exit("Page has no front matter; fix it first.")
    newv = bump(page.version)
    raw = set_fm(page.raw, "version", newv)
    raw = set_fm(raw, "updated", today().isoformat())
    if status:
        raw = set_fm(raw, "status", status)
    line = "%s v%s: %s%s" % (today().isoformat(), newv, what, (" (by %s)" % by) if by else "")
    body = add_changelog_line("\n" + page.body.lstrip("\n"), line)
    page.path.write_text("---\n" + "\n".join(raw) + "\n---\n" + body.lstrip("\n"), encoding="utf-8")
    append_changelog(page.slug, newv, what, by)
    print("Updated %s to v%s (%s). Logged in the page and CHANGELOG.md." % (page.slug, newv, today().isoformat()))
    write_index()


def cmd_supersede(args):
    if len(args) != 2:
        sys.exit("usage: supersede <old-slug> <new-slug>")
    old, new = get_page(args[0]), get_page(args[1])
    raw = set_fm(old.raw, "status", "superseded")
    raw = set_fm(raw, "superseded_by", new.slug)
    raw = set_fm(raw, "updated", today().isoformat())
    newv = bump(old.version)
    raw = set_fm(raw, "version", newv)
    line = "%s v%s: superseded by %s (page kept for history)" % (today().isoformat(), newv, new.slug)
    body = add_changelog_line("\n" + old.body.lstrip("\n"), line)
    if not body.lstrip().startswith("> SUPERSEDED"):
        body = "\n> SUPERSEDED: use [%s](%s.md) instead. Kept for history only.\n" % (new.title, new.slug) + body
    old.path.write_text("---\n" + "\n".join(raw) + "\n---\n" + body.lstrip("\n"), encoding="utf-8")
    if old.slug not in new.related:
        rel_raw = set_fm(new.raw, "related", "[" + ", ".join(new.related + [old.slug]) + "]")
        new.path.write_text("---\n" + "\n".join(rel_raw) + "\n---\n" + new.body.lstrip("\n"), encoding="utf-8")
    append_changelog(old.slug, newv, "superseded by " + new.slug, "")
    print("%s is now superseded by %s." % (old.slug, new.slug))
    write_index()


# ---------- lint ----------

def cmd_lint(args):
    strict = "--strict" in args
    pages = load_pages()
    slugs = {p.slug: p for p in pages}
    errors, warns = [], []
    titles = {}
    for p in pages:
        name = p.slug
        if not valid_slug(name):
            errors.append("%s: file name is not a lowercase-hyphen slug" % name)
        if not p.ok:
            errors.append("%s: missing or unterminated front matter" % name)
            continue
        for k in REQUIRED:
            if k not in p.fm:
                errors.append("%s: missing front matter field '%s'" % (name, k))
        if p.status not in STATUSES:
            errors.append("%s: status '%s' not in %s" % (name, p.status, "/".join(STATUSES)))
        if not re.fullmatch(r"\d+(\.\d+)*", p.version):
            errors.append("%s: version '%s' is not like 1.0" % (name, p.version))
        try:
            d = datetime.date.fromisoformat(p.updated)
            age = (today() - d).days
            if age < 0:
                errors.append("%s: updated date %s is in the future" % (name, p.updated))
            elif age > STALE_DAYS and p.status != "superseded":
                warns.append("%s: stale, not updated for %d days (review it, then run: update %s \"reviewed, still correct\")" % (name, age, name))
        except ValueError:
            errors.append("%s: updated '%s' is not YYYY-MM-DD" % (name, p.updated))
        if len(p.aliases) < MIN_ALIASES:
            warns.append("%s: only %d aliases (add alternate phrasings; want %d+)" % (name, len(p.aliases), MIN_ALIASES))
        if not p.tags:
            warns.append("%s: no tags" % name)
        if not p.owner or p.owner == "unassigned":
            warns.append("%s: no owner" % name)
        for r in p.related:
            if r not in slugs:
                errors.append("%s: related '%s' is not a page" % (name, r))
            elif slugs[r].status == "superseded" and p.status != "superseded" and slugs[r].fm.get("superseded_by") != p.slug:
                warns.append("%s: related page '%s' is superseded" % (name, r))
        if p.status == "superseded":
            sb = p.fm.get("superseded_by")
            if not sb:
                errors.append("%s: superseded but no superseded_by field" % name)
            elif sb not in slugs:
                errors.append("%s: superseded_by '%s' is not a page" % (name, sb))
        heads = set(re.findall(r"^## (.+?)\s*$", p.body, re.M))
        for s in SECTIONS:
            if s not in heads:
                errors.append("%s: missing section '## %s'" % (name, s))
        if re.search(r"^## Change log", p.body, re.M) and not re.search(r"^- \d{4}-\d{2}-\d{2}", p.body.split("## Change log")[-1], re.M):
            errors.append("%s: Change log has no dated line" % name)
        if len(p.body.split("\n")) > 90:
            warns.append("%s: long page (%d lines); keep pages short, split it" % (name, len(p.body.split("\n"))))
        key = p.title.strip().lower()
        if key in titles:
            errors.append("duplicate title '%s': %s and %s" % (p.title, titles[key], name))
        titles[key] = name
    # alias collisions: same alias on two active pages
    seen = {}
    for p in pages:
        if p.status == "superseded":
            continue
        for a in p.aliases:
            k = a.strip().lower()
            if k in seen and seen[k] != p.slug:
                warns.append("alias '%s' is on both %s and %s" % (a, seen[k], p.slug))
            seen[k] = p.slug
    if not (ROOT / "SYNONYMS.yaml").exists():
        warns.append("SYNONYMS.yaml is missing (search loses synonym expansion)")
    for e in errors:
        print("ERROR  " + e)
    for w in warns:
        print("WARN   " + w)
    print("lint: %d pages, %d errors, %d warnings" % (len(pages), len(errors), len(warns)))
    if errors or (strict and warns):
        sys.exit(1)
    print("lint: clean" if not warns else "lint: ok (warnings only)")


# ---------- index ----------

def write_index():
    pages = load_pages()
    out = ["# How-to index", "",
           "Generated by %s; do not edit by hand. %d pages. Search first: %s." % ("scripts/howto.py index", len(pages),
                                                                                  "python3 howto.py search \"<what you want to do>\""),
           "", "Legend: status draft = unverified or awaiting LEO; active = in use; superseded = kept for history.", ""]
    bytag = {}
    for p in pages:
        for t in (p.tags or ["untagged"]):
            bytag.setdefault(t, []).append(p)
    for t in sorted(bytag):
        out += ["## %s" % t, "", "| Page | Status | Ver | Updated | Owner | Also known as |", "|---|---|---|---|---|---|"]
        for p in sorted(bytag[t], key=lambda x: x.title.lower()):
            al = "; ".join(p.aliases[:6]) + (" ..." if len(p.aliases) > 6 else "")
            out.append("| [%s](pages/%s.md) | %s | %s | %s | %s | %s |" % (p.title.replace("|", "/"), p.slug, p.status, p.version,
                                                                         p.updated, p.owner.replace("|", "/"), al.replace("|", "/")))
        out.append("")
    (ROOT / "INDEX.md").write_text("\n".join(out), encoding="utf-8")
    return len(pages)


def cmd_index(_):
    n = write_index()
    print("Wrote %s (%d pages)" % (rel(ROOT / "INDEX.md"), n))


def cmd_show(args):
    if not args:
        sys.exit("usage: show <slug>")
    print(get_page(args[0]).text)


COMMANDS = {"search": cmd_search, "find": cmd_search, "new": cmd_new, "update": cmd_update, "supersede": cmd_supersede,
            "lint": cmd_lint, "index": cmd_index, "show": cmd_show}


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd = argv[1]
    if cmd not in COMMANDS:
        # treat any other words as a search, so "howto.py how to save output" just works
        cmd_search(argv[1:])
        return
    COMMANDS[cmd](argv[2:])


if __name__ == "__main__":
    main(sys.argv)
