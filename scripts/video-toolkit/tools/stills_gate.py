#!/usr/bin/env python3
"""stills_gate.py <call-manifest> [--approvals FILE] [--source KEYSTILLS] [--record-approvals]

Hard stills gate (G-85). Owner rule, 2026-12-17 3:34 AM ET: every still must be done and approved before the video is made.
Owner rule, 2026-12-17 3:35 AM ET: fix the process so this mistake is not made again.
Anatomy wording, owner rule 2026-12-17 3:37 AM ET: body parts do not have to be whole in every image, because sometimes parts of a body are behind something.
Anatomy line (exact): "Anatomy: PASS/FAIL - every visible body part on both characters connects naturally to the body; parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show."

Passes (exit 0, prints "GATE OK <manifest sha256>") only when:
 (a) every still in the scene's full sequence is in the call manifest, and in the call itself
     (image_path = first frame, last_frame_path = last frame, keyframes, or reference_image_paths).
     The sequence = start, mid and end stills of every segment in the key-stills manifest the call manifest
     names as source_manifest (or --source). Any non-empty excluded / dropped / omitted field fails.
 (b) every such still file, by its sha256 on disk now, has a latest video and image reviewer record in the approvals record
     (default: reviewer-reports/stills-approvals.jsonl, append-only) with verdict PASS and anatomy PASS,
     and the manifest's recorded sha256 for that still equals the sha256 on disk.
 Anything else exits 1 and prints every reason. Stdlib only. Generates nothing, sends nothing.

--record-approvals: the video and image reviewer's helper. Reads per-still verdict lines from her card:
    STILL-VERDICT: <Kxx> | <path> | <sha256> | <PASS|FIX|FAIL> | Anatomy: <PASS|FAIL>
  checks each sha256 against the file on disk, and appends one json line per still to the approvals record.
  It records only what the card says; it never writes a verdict of its own.
"""
import argparse, datetime, hashlib, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TK = os.path.dirname(HERE)
BA = os.path.dirname(TK)
DEFAULT_APPROVALS = os.path.join(BA, "reviewer-reports", "stills-approvals.jsonl")
ANATOMY_LINE = ("Anatomy: PASS/FAIL - every visible body part on both characters connects naturally to the body; "
                "parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show.")
EXCL_RE = re.compile(r"exclu|drop|omit", re.I)
KID = re.compile(r"^(K\d+)")
VERDICT_LINE = re.compile(r"^\s*(?:[-*]\s*)?STILL-VERDICT:\s*(K\d+)\s*\|\s*([^|]+?)\s*\|\s*([0-9a-fA-F]{64})\s*\|\s*(PASS|FIX|FAIL)\s*\|\s*Anatomy:\s*(PASS|FAIL)\s*$")


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def abspath(p):
    if os.path.isabs(p):
        return p
    for base in (BA, TK, os.getcwd()):
        c = os.path.join(base, p)
        if os.path.exists(c):
            return c
    return os.path.join(BA, p)


def kid(path_or_id):
    m = KID.match(os.path.basename(str(path_or_id)))
    return m.group(1) if m else None


def sequence(src):
    """Ordered unique still ids (start, mid, end of every segment) and their paths, from a key-stills manifest."""
    d = json.load(open(src))
    base = d.get("base_dir", BA)
    out, paths = [], {}
    for b in d.get("beats", []) or []:
        for s in b.get("segments", []) or []:
            for st in [s.get("start")] + list(s.get("mid", []) or []) + [s.get("end")]:
                if isinstance(st, dict) and st.get("still"):
                    p = st["still"] if os.path.isabs(st["still"]) else os.path.join(base, st["still"])
                    k = kid(p)
                    if k and k not in out:
                        out.append(k)
                        paths[k] = p
    return out, paths


def call_entries(man):
    """[(role, entry)] for first, last, keyframes, references. Entries may be dicts or plain paths."""
    ents = []
    for role in ("image_path", "last_frame_path"):
        if man.get(role):
            ents.append((role, man[role]))
    for role in ("keyframes", "reference_image_paths"):
        for e in man.get(role) or []:
            ents.append((role, e))
    out = []
    for role, e in ents:
        if isinstance(e, str):
            out.append((role, {"path": e}))
        elif isinstance(e, dict):
            out.append((role, e))
    return out


def excl_fields(o, where=""):
    hits = []
    if isinstance(o, dict):
        for k, v in o.items():
            if EXCL_RE.search(str(k)) and v not in (None, [], {}, "", False):
                hits.append((where + str(k), v))
            hits += excl_fields(v, where + str(k) + ".")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            hits += excl_fields(v, where + "[%d]." % i)
    return hits


def load_approvals(path):
    recs, bad = [], []
    if not os.path.exists(path):
        return recs, ["approvals record not found: %s" % path]
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception as e:
            bad.append("approvals record line %d is not valid JSON (%s)" % (n, e))
            continue
        r["_line"] = n
        recs.append(r)
    return recs, bad


def latest_by_sha(recs):
    last = {}
    for r in recs:
        s = str(r.get("sha256", "")).lower()
        if s:
            last[s] = r  # file order = append order; the latest line per sha counts
    return last


# ------------------------------------------------------------------ G-86 sources check
SRC_LEDGER = os.path.join(TK, "scenes", "<scene>", "stills", "sources-ledger.jsonl")
ALLOWLIST = os.path.join(TK, "rules", "source-allowlist.json")
GRANDFATHER = os.path.join(TK, "rules", "source-grandfather-pending.json")
KEPT_LABEL = "base kept per owner ruling 3:45, lineage recorded"


def _load_json(p, default):
    try:
        return json.load(open(p))
    except Exception:
        return default


def allowed_shas(path=ALLOWLIST):
    out = {}
    for a in _load_json(path, {}).get("allowed", []):
        p = a.get("path")
        if p and os.path.isfile(p):
            out[sha(p)] = a
    return out


def kept_set(path=GRANDFATHER):
    return {x["sha256"]: x for x in _load_json(path, {}).get("stills", [])}


def load_sources(path=SRC_LEDGER):
    last = {}
    if os.path.exists(path):
        for n, line in enumerate(open(path, encoding="utf-8"), 1):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            r["_line"] = n
            last[str(r.get("sha256", "")).lower()] = r
    return last


TAKE_RE = re.compile(r"generator-runs|\bn\s*=?\s*\d+\b|\bS\d{2}[a-z]?[-_ ]?r\d+|\btakes?\b|\broll\w*|\brolled\b|\bv\d+s\d+|\bchunk|\bsplice|\busable[- ]pieces|\bpieces?\b|\bframes?\b", re.I)
# Shared take-name normalizer (review agent G-86 recheck FIX, 2026-12-17 ~4:08 AM ET; confusables hardening ~4:52 AM ET).
# Used by stills_gate.py and record_sources.py. Look-alikes follow Unicode confusables.txt (UTS #39) for Latin targets.
import unicodedata
CONFUSABLES = {
    # Cyrillic -> Latin
    "\u0430": "a", "\u0410": "A", "\u04d9": "e", "\u0435": "e", "\u0415": "E", "\u04bd": "e", "\u043e": "o", "\u041e": "O",
    "\u04e9": "o", "\u04e8": "O", "\u0440": "p", "\u0420": "P", "\u0441": "c", "\u0421": "C", "\u0443": "y", "\u0423": "Y",
    "\u04af": "y", "\u0445": "x", "\u0425": "X", "\u04b3": "x", "\u0456": "i", "\u0406": "I", "\u0457": "i", "\u0458": "j",
    "\u0408": "J", "\u0455": "s", "\u0405": "S", "\u04bb": "h", "\u04ba": "h", "\u04c0": "l", "\u04cf": "l", "\u0501": "d",
    "\u051b": "q", "\u051d": "w", "\u051c": "W", "\u043a": "k", "\u041a": "K", "\u043c": "m", "\u041c": "M", "\u043d": "H",
    "\u041d": "H", "\u0442": "T", "\u0422": "T", "\u0432": "B", "\u0412": "B", "\u0433": "r", "\u0491": "r", "\u0431": "b",
    "\u0454": "e", "\u0404": "E",
    # named by the review agent: Cyrillic pe (looks like n) and soft sign (looks like b)
    "\u043f": "n", "\u041f": "N", "\u044c": "b", "\u042c": "B", "\u044b": "bl", "\u042b": "Bl", "\u043b": "n", "\u041b": "N",
    "\u0438": "u", "\u0437": "3", "\u0447": "4", "\u044f": "R",
    # Greek -> Latin
    "\u03b1": "a", "\u0391": "A", "\u03bf": "o", "\u039f": "O", "\u03c1": "p", "\u03a1": "P", "\u03bd": "v", "\u039d": "N",
    "\u03ba": "k", "\u039a": "K", "\u03c4": "t", "\u03a4": "T", "\u03b9": "i", "\u0399": "I", "\u03b5": "e", "\u0395": "E",
    "\u03c7": "x", "\u03a7": "X", "\u03b3": "y", "\u0392": "B", "\u0397": "H", "\u039c": "M", "\u0396": "Z", "\u03c5": "u",
    "\u03a5": "Y", "\u03f2": "c", "\u03f9": "C", "\u03f3": "j",
    # named by the review agent: Greek eta (looks like n) and lambda (looks like l)
    "\u03b7": "n", "\u03bb": "l", "\u039b": "L",
    # Latin small capitals and other Latin look-alikes
    "\u0274": "n", "\u0299": "B", "\u1d04": "c", "\u1d05": "D", "\u1d07": "E", "\u0262": "G", "\u029c": "H", "\u026a": "I",
    "\u1d0a": "J", "\u1d0b": "K", "\u029f": "L", "\u1d0d": "M", "\u1d0f": "o", "\u1d18": "P", "\u0280": "R", "\ua731": "s",
    "\u1d1b": "T", "\u1d1c": "U", "\u1d20": "V", "\u1d21": "W", "\u028f": "Y", "\u1d22": "Z", "\u0261": "g", "\u0251": "a",
    "\u00f8": "o", "\u0111": "d", "\u0142": "l", "\u0131": "i",
    # Armenian / Cherokee / other common look-alikes
    "\u0585": "o", "\u0578": "n", "\u057d": "u", "\u13aa": "A", "\u13a0": "D", "\u13cf": "b", "\u13df": "i", "\u13de": "L",
    "\u13a2": "R", "\u13d2": "R", "\u13d4": "W", "\u0501": "d",
}
# Any run of non-alphanumeric characters between a letter and a digit, or before an r-number, counts as a separator.
_SEP = r"[^\w]|_"
SEP_RE = re.compile(r"(?<=[^\W\d_])(?:" + _SEP + r")+[\s]*(?=\d)|(?<=\d)(?:" + _SEP + r")+(?=[^\W\d_])|(?<=[^\W\d_])(?:" + _SEP + r")+(?=r\d)", re.I)


def normalize_take_text(s):
    """NFKC; drop Cf/zero-width chars; NFD and drop combining marks (Mn); map look-alikes to ASCII; NFKC again."""
    s = unicodedata.normalize("NFKC", str(s))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = "".join(CONFUSABLES.get(ch, ch) for ch in s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFKC", s)


# Greek rho and nu, and Cyrillic el, are read two ways (p/r, v/n, n/l); both readings are checked.
AMBIGUOUS = [{"\u03c1": "r", "\u03a1": "R", "\u03bd": "n", "\u043b": "l", "\u041b": "L"}]


def _hit_one(n):
    if TAKE_RE.search(n):
        return True
    sep = SEP_RE.sub(" ", n)
    sep = re.sub(r"generator[\s\-]*runs", "generator-runs", sep, flags=re.I)
    return bool(TAKE_RE.search(sep))


def take_name_hit(s):
    """True if s names a take or rolled frame, before or after separator normalization, in any look-alike reading."""
    n = normalize_take_text(s)
    if _hit_one(n):
        return True
    raw = unicodedata.normalize("NFKC", str(s))
    for alt in AMBIGUOUS:
        m = "".join(alt.get(ch, ch) for ch in raw)
        if m != raw and _hit_one(normalize_take_text(m)):
            return True
    return False


CANONICAL_LEDGER_RE = re.compile(r"/scenes/[^/]+/stills/sources-ledger\.jsonl$")


def canonical_ledger_refusal(ledger):
    """None if ledger resolves to a canonical scene ledger scenes/<scene>/stills/sources-ledger.jsonl, else refusal text."""
    rp = os.path.realpath(ledger)
    root = os.path.realpath(TK) + os.sep
    if rp.startswith(root) and CANONICAL_LEDGER_RE.search(rp.replace(os.sep, "/")):
        return None
    return ("REFUSED: --sources-ledger/--ledger %s resolves to %s, not a canonical sources ledger "
            "(video-toolkit/scenes/<scene>/stills/sources-ledger.jsonl). Only that ledger counts (G-86)." % (ledger, rp))


def _lin_list(x):
    if x is None:
        return []
    if isinstance(x, str):
        x = [x]
    return [str(v) for v in x if str(v).strip()]


def _prior_pass(bp, k, approvals):
    bh = sha(bp)
    return kid(bp) == k and str((latest_by_sha(load_approvals(approvals)[0]).get(bh) or {}).get("verdict", "")).upper() == "PASS"


def check_sources_for(fp, ledger=SRC_LEDGER, approvals=DEFAULT_APPROVALS, allowlist=ALLOWLIST, grandfather=GRANDFATHER, k=None,
                      _seen=None, _depth=0):
    """G-86: (problems, notes) for one still file fp. problems block; notes are informational.
    Record fields: refs (allowlisted), base {path, sha256, base_lineage | legacy lineage}, new_pixel_sources [{path, sha256}].
    Pixel sources (L2, 2026-12-17 ~3:55 AM ET): every pixel source other than the base is allowlist-checked like a ref,
    or is a generated edit image whose own sources record passes this check (recursive)."""
    probs, notes = [], []
    disk = sha(fp)
    k = k or kid(fp) or os.path.basename(fp)
    allow = allowed_shas(allowlist)
    kept = kept_set(grandfather)
    if disk in allow:
        notes.append("%s is itself an allowlisted original source file" % k)
        return probs, notes
    rec = load_sources(ledger).get(disk)
    if rec is None:
        if disk in kept:
            notes.append("%s (sha256 %s...): pre-rule v13/v14 still, kept per owner ruling 3:45 AM ET (keep the existing bases and record their history); not blocked retroactively" % (k, disk[:12]))
        else:
            probs.append("(G-86) %s has no sources record for its sha256 %s... (record it: tools/record_sources.py <still> --ref ... [--base ...]) (%s)" % (k, disk[:12], fp))
        return probs, notes
    seen = set(_seen or ())
    if disk in seen or _depth > 8:
        probs.append("(G-86) %s sources record is circular or too deep" % k)
        return probs, notes
    seen.add(disk)

    def relp(x):
        return x if not os.path.realpath(x).startswith(os.path.realpath(BA) + os.sep) else os.path.relpath(x, BA)

    def check_inputs(items, label):
        for r in items:
            rp = abspath(r.get("path", ""))
            if not os.path.isfile(rp):
                probs.append("(G-86) %s %s file not found: %s" % (k, label, r.get("path"))); continue
            h = sha(rp)
            if r.get("sha256") and str(r["sha256"]).lower() != h:
                probs.append("(G-86) %s %s %s changed since it was recorded (sha mismatch)" % (k, label, r.get("path")))
            if h in allow:
                continue
            sub = load_sources(ledger).get(h)
            if label == "pixel source" and sub is not None and h not in kept:
                sp, sn = check_sources_for(rp, ledger, approvals, allowlist, grandfather, k=os.path.basename(rp), _seen=seen, _depth=_depth + 1)
                if sp:
                    probs.append("(G-86) %s pixel source %s (sha256 %s...) is a generated image whose own sources record does not pass:" % (k, relp(rp), h[:12]))
                    probs.extend("    " + x for x in sp)
                else:
                    notes.append("%s pixel source %s is a generated edit image whose own sources record passes (allowlisted refs, kept or allowlisted base)" % (k, relp(rp)))
                continue
            probs.append("(G-86) %s %s is not on the allowlist: %s (sha256 %s...). Only original source material may be a %s (owner rule 3:42/3:43 AM ET); pixels copied from a take are blocked" % (k, label, r.get("path"), h[:12], label))

    refs = rec.get("refs") or []
    check_inputs(refs, "ref")
    pix = rec.get("new_pixel_sources") or []
    check_inputs(pix, "pixel source")
    base = rec.get("base")
    base_kept = False
    if base:
        bp = abspath(base.get("path", ""))
        if not os.path.isfile(bp):
            probs.append("(G-86) %s base file not found: %s" % (k, base.get("path")))
            return probs, notes
        bh = sha(bp)
        if base.get("sha256") and str(base["sha256"]).lower() != bh:
            probs.append("(G-86) %s base %s changed since it was recorded (sha mismatch)" % (k, base.get("path")))
        lin = _lin_list(base.get("base_lineage")) + _lin_list(base.get("lineage"))
        if bh in allow:
            notes.append("%s base is an allowlisted original source file" % k)
        elif _prior_pass(bp, k, approvals):
            notes.append("%s base is a prior version of the same still with a video and image reviewer PASS record (sha256 %s...)" % (k, bh[:12]))
        elif bh in kept:
            base_kept = True
            if lin:
                notes.append("%s %s: base %s (sha256 %s...); lineage: %s" % (k, KEPT_LABEL, relp(bp), bh[:12], " | ".join(lin)))
            else:
                probs.append("(G-86) %s base %s is a kept pre-rule v13/v14 still but its lineage is not recorded (owner ruling 3:45 AM ET: keep the existing bases and record their history)" % (k, base.get("path")))
        elif bh not in kept and load_sources(ledger).get(bh) is not None:
            sp, sn = check_sources_for(bp, ledger, approvals, allowlist, grandfather, k=os.path.basename(bp), _seen=seen, _depth=_depth + 1)
            if sp:
                probs.append("(G-86) %s base %s is a generated image whose own sources record does not pass:" % (k, base.get("path")))
                probs.extend("    " + x for x in sp)
            else:
                notes.append("%s base %s is a generated image whose own sources record passes" % (k, relp(bp)))
        else:
            probs.append("(G-86) %s base is not allowed: %s (sha256 %s...). A base must be allowlisted, a prior version of the same still with a PASS record, a kept pre-rule v13/v14 still with its lineage recorded, or a generated image whose own sources record passes" % (k, base.get("path"), bh[:12]))
    # Take names in free text (coordinator ruling per owner rule 3:42, review agent re-check FIX 1, 2026-12-17 ~4:02 AM ET): blocked in ANY lineage
    # or free-text field, whatever the base's K id, including a prior version or kept version of the same still.
    STRUCT_KEYS = {"sha256", "still", "time_et", "_line", "card_sha256"}  # "by" and "path" are scanned (path only if not allowlisted)
    def free_texts(o, key=None, where=""):
        if isinstance(o, dict):
            for kk, vv in o.items():
                yield from free_texts(vv, kk, (where + "." + kk) if where else kk)
        elif isinstance(o, list):
            for i, vv in enumerate(o):
                yield from free_texts(vv, key, "%s[%d]" % (where, i))
        elif isinstance(o, str) and key not in STRUCT_KEYS:
            if key == "path" or where.endswith("path"):
                rp = abspath(o)
                if os.path.isfile(rp) and sha(rp) in allow:
                    return
                o = os.path.basename(o)  # scan the file name only; folder names such as generator-runs are not take claims
            yield where, o
    seen_hits = set()
    for where, x in free_texts({kk: vv for kk, vv in rec.items()}):
        if take_name_hit(x) and (where, x) not in seen_hits:
            seen_hits.add((where, x))
            probs.append("(G-86) %s sources record field %s names a take or rolled frame: %s. Take or rolled-frame names are blocked in any lineage or free-text field, whatever the base (owner rule 3:42 AM ET)" % (k, where, x))
    if not refs and not base and not pix:
        probs.append("(G-86) %s sources record lists neither refs, pixel sources nor a base" % k)
    return probs, notes


def draft_refusal(manifest):
    """Draft lock (LTO, 2026-12-17 ~3:51 AM ET): a call manifest marked "draft": true or named with "-DRAFT" is never rollable."""
    why = []
    if "-DRAFT" in os.path.basename(str(manifest)) or "-DRAFT" in os.path.basename(os.path.realpath(str(manifest))):
        why.append('its file name contains "-DRAFT"')
    try:
        with open(manifest, encoding="utf-8") as f:
            m = json.load(f)
        if isinstance(m, dict) and m.get("draft") is True:
            why.append('it has "draft": true')
    except Exception:
        pass
    if why:
        return "DRAFT REFUSED: %s is a draft (%s). A draft manifest is never rolled or built on; build the final manifest first." % (manifest, "; ".join(why))
    return None


def run_gate(manifest, approvals=DEFAULT_APPROVALS, source=None, out=sys.stdout, ledger=SRC_LEDGER):
    reasons = []
    if not os.path.exists(manifest):
        out.write("GATE BLOCKED: call manifest not found: %s\n" % manifest)
        return 1
    why_draft = draft_refusal(manifest)
    if why_draft:
        out.write(why_draft + "\n")
        return 1
    msha = sha(manifest)
    try:
        man = json.load(open(manifest))
    except Exception as e:
        out.write("GATE BLOCKED: call manifest is not valid JSON: %s\n" % e)
        return 1
    src = source or man.get("source_manifest")
    if not src:
        reasons.append("the call manifest names no source_manifest (the key-stills manifest that holds the full sequence)")
        seq, spaths = [], {}
    else:
        srcp = abspath(src)
        if not os.path.exists(srcp):
            reasons.append("source key-stills manifest not found: %s" % src)
            seq, spaths = [], {}
        else:
            seq, spaths = sequence(srcp)
            if not seq:
                reasons.append("no sequence stills found in %s" % src)
            if man.get("source_manifest_sha256") and man["source_manifest_sha256"] != sha(srcp):
                reasons.append("source_manifest_sha256 in the call manifest (%s...) differs from %s on disk now (%s...): the sequence changed after the call manifest was built"
                               % (man["source_manifest_sha256"][:12], src, sha(srcp)[:12]))
    # (a) exclusions
    for where, v in excl_fields(man):
        names = sorted({kid(x.get("still", "")) or str(x.get("still")) for x in v if isinstance(x, dict)} - {None}) if isinstance(v, list) else []
        reasons.append("exclusion field %r is present%s: no still may be excluded, dropped or omitted" % (where, (" (names %s)" % ", ".join(names)) if names else ""))
    entries = call_entries(man)
    in_call = {}
    for role, e in entries:
        p = e.get("path") or e.get("still_path")
        k = e.get("still") if isinstance(e.get("still"), str) and KID.match(e["still"]) else (kid(p) if p else None)
        if k:
            k = kid(k)
            in_call.setdefault(k, []).append((role, e, p))
    listed = set(in_call)
    for x in man.get("stills") or []:
        k = kid(x.get("still", "") if isinstance(x, dict) else x)
        if k:
            listed.add(k)
    absent = []
    for k in seq:
        if k not in listed:
            reasons.append("(a) sequence still %s is missing from the call manifest" % k); absent.append(k)
        elif k not in in_call:
            reasons.append("(a) sequence still %s is listed but not in the call (first, last, keyframes or references)" % k); absent.append(k)
    # (b) approvals
    recs, abad = load_approvals(approvals)
    reasons += abad
    last = latest_by_sha(recs)
    checked = []
    for k in seq:
        if k not in in_call:
            continue
        for role, e, p in in_call[k]:
            if not p:
                reasons.append("(b) %s (%s) has no path in the call manifest" % (k, role)); continue
            fp = abspath(p)
            if not os.path.isfile(fp):
                reasons.append("(b) %s file not found: %s" % (k, p)); continue
            disk = sha(fp)
            if e.get("sha256") and str(e["sha256"]).lower() != disk:
                reasons.append("(b) %s sha mismatch: manifest records %s..., file on disk is %s... (%s)" % (k, str(e["sha256"])[:12], disk[:12], p))
            r = last.get(disk)
            if r is None:
                reasons.append("(b) %s has no video and image reviewer approvals record for its exact sha256 %s... (%s)" % (k, disk[:12], p))
            else:
                v = str(r.get("verdict", "")).upper()
                an = str(r.get("anatomy", "")).upper()
                rev = str(r.get("reviewer", "")).lower()
                probs = []
                if v != "PASS":
                    probs.append("latest verdict is %s" % (v or "missing"))
                if an != "PASS":
                    probs.append("anatomy is %s" % (an or "not recorded"))
                if "video and image reviewer" not in rev:
                    probs.append("reviewer is %r, not the video and image reviewer" % r.get("reviewer"))
                if probs:
                    reasons.append("(b) %s (sha256 %s...) is not approved: %s (approvals line %d, card %s)" % (k, disk[:12], "; ".join(probs), r["_line"], r.get("card")))
                else:
                    checked.append(k)
            break  # one entry per still id is enough; duplicates share the path
    # (G-86) sources: refs allowlist-only; base rules; pre-rule v13/v14 stills kept
    src_notes = []
    for k in seq:
        cands = [p for _, _, p in in_call.get(k, [])] or ([spaths.get(k)] if k in absent else [])
        for p in cands[:1]:
            if not p:
                continue
            fp = abspath(p)
            if not os.path.isfile(fp):
                continue
            pr, nt = check_sources_for(fp, ledger, approvals, k=k)
            reasons += pr
            src_notes += nt
    for k in absent:  # report the approval state of a still that was left out, from its source file
        fp = spaths.get(k)
        if fp and os.path.isfile(fp):
            r = last.get(sha(fp))
            if r is None:
                reasons.append("(b) left-out sequence still %s has no video and image reviewer approvals record for its exact sha256 %s... (%s)" % (k, sha(fp)[:12], fp))
            else:
                reasons.append("(b) left-out sequence still %s (sha256 %s...): latest verdict %s, anatomy %s (approvals line %d, card %s)"
                               % (k, sha(fp)[:12], r.get("verdict"), r.get("anatomy", "not recorded"), r["_line"], r.get("card")))
    if reasons:
        out.write("GATE BLOCKED %s (sha256 %s)\n" % (manifest, msha))
        for x in reasons:
            out.write("  - %s\n" % x)
        for x in src_notes:
            out.write("  note: %s\n" % x)
        out.write("GATE BLOCKED: %d reason(s). No manifest build, no roll. G-85/G-86.\n" % len(reasons))
        return 1
    out.write("GATE OK %s\n" % msha)
    out.write("  sequence %d stills, all in the call and video and image reviewer PASS with anatomy PASS for their exact sha256 (%s)\n" % (len(seq), approvals))
    for x in src_notes:
        out.write("  note: %s\n" % x)
    return 0


def canonical_refusal(approvals):
    """None if approvals resolves to the canonical record, else the refusal text. Compared as resolved real paths."""
    if os.path.realpath(approvals) != os.path.realpath(DEFAULT_APPROVALS):
        return ("REFUSED: --approvals %s resolves to %s, not the canonical approvals record %s. "
                "Only that record counts (G-85)." % (approvals, os.path.realpath(approvals), os.path.realpath(DEFAULT_APPROVALS)))
    return None


def record_approvals(card, approvals, reviewer):
    if str(reviewer).strip().lower() != "video and image reviewer":
        print("NOT RECORDED: --reviewer must be the video and image reviewer id (got %r). Only the video and image reviewer records still verdicts." % reviewer); return 1
    if not os.path.exists(card):
        print("NOT RECORDED: card not found:", card); return 1
    rows, bad = [], []
    for n, line in enumerate(open(card, encoding="utf-8"), 1):
        if "STILL-VERDICT:" not in line:
            continue
        m = VERDICT_LINE.match(line.rstrip("\n"))
        if not m:
            bad.append("card line %d is not a valid STILL-VERDICT line: %s" % (n, line.strip()[:160])); continue
        k, p, s, v, an = m.groups()
        fp = abspath(p)
        if not os.path.isfile(fp):
            bad.append("card line %d: still file not found: %s" % (n, p)); continue
        if sha(fp) != s.lower():
            bad.append("card line %d: %s sha256 %s... does not match the file on disk (%s...)" % (n, k, s[:12].lower(), sha(fp)[:12])); continue
        if kid(fp) != k:
            bad.append("card line %d: still id %s does not match file name %s" % (n, k, os.path.basename(fp))); continue
        rows.append((k, p, s.lower(), v, an))
    if not rows and not bad:
        bad.append("the card has no STILL-VERDICT lines (format: STILL-VERDICT: Kxx | path | sha256 | PASS|FIX|FAIL | Anatomy: PASS|FAIL)")
    if bad:
        print("NOT RECORDED:")
        for b in bad:
            print("  -", b)
        return 1
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    with open(approvals, "a", encoding="utf-8") as f:
        for k, p, s, v, an in rows:
            f.write(json.dumps({"still": k, "path": p, "sha256": s, "verdict": v, "anatomy": an, "card": card,
                                "card_sha256": sha(card), "reviewer": reviewer, "time_et": now}, ensure_ascii=False) + "\n")
    print("RECORDED %d still verdict(s) from %s -> %s" % (len(rows), card, approvals))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Hard stills gate (G-85): every sequence still in the call, each video and image reviewer PASS + anatomy PASS for its exact sha256.")
    ap.add_argument("manifest", nargs="?")
    ap.add_argument("--approvals", default=DEFAULT_APPROVALS)
    ap.add_argument("--sources-ledger", default=SRC_LEDGER)
    ap.add_argument("--source", help="key-stills manifest holding the sequence (default: the call manifest's source_manifest)")
    ap.add_argument("--record-approvals", metavar="CARD", help="append the card's STILL-VERDICT lines to the approvals record")
    ap.add_argument("--reviewer", default="video and image reviewer")
    a = ap.parse_args()
    why = canonical_refusal(a.approvals)
    if why:
        sys.stderr.write(why + "\n"); sys.exit(2)
    why = canonical_ledger_refusal(a.sources_ledger)
    if why:
        sys.stderr.write(why + "\n"); sys.exit(2)
    if a.record_approvals:
        sys.exit(record_approvals(a.record_approvals, a.approvals, a.reviewer))
    if not a.manifest:
        ap.error("give the call manifest")
    sys.exit(run_gate(a.manifest, a.approvals, a.source, ledger=a.sources_ledger))


if __name__ == "__main__":
    main()
