"""Deterministic 20-check Pre-Roll Lint Pack (12 Fail + 8 Warn) for Kling 4.x/4.5.

Pure standard library, $0, offline, zero network calls, zero circular imports.
Imported by prompt_compiler.py, validation_gate.py, and kling_provider.py.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

SEVERITY_FAIL = "fail"
SEVERITY_WARN = "warn"

ENUMERATED_MUSIC_EXCLUSIONS: tuple[str, ...] = (
    "no background music",
    "no orchestral score",
    "no choir",
    "no synth drone",
    "no trailer braams",
)
QUALITY_SLOP_TOKENS = ("masterpiece", "best quality", "8k", "ultra detailed", "trending on artstation", "award winning")
LIVE_ACTION_TOKENS = (
    "photorealism", "photorealistic", "photoreal", "live-action", "live action texture", "live-action", "live action", "35mm film stock", "arri alexa",
    "red camera", "dslr", "raw photo", "hyperrealistic", "3d cgi", "unreal engine",
)
OPTICAL_FINISHING_TOKENS = ("film grain", "chromatic aberration", "halation", "oval bokeh", "vignette")
SAKUGA_ANTI_IDLE_TOKENS = ("no standing around", "no idle breathing", "no static pauses")
SLOW_MO_TOKENS = ("slow motion", "slow-mo", "bullet time", "super slow")
RELATIVE_TIME_TOKENS = ("meanwhile", "later that", "flashback", "cut back to")
MELODIC_AUDIO_TOKENS = ("melody", "orchestral", "symphony", "soundtrack", "musical swell", "choir swell")
HIGH_ENTROPY_LAYERS = (
    "explosion", "fireball", "lava", "rain", "sparks", "embers", "smoke", "water spray", "blood spray", "debris",
)

# Split fragments so this source never contains copyrighted IP names literally.
_COPYRIGHTED_IP_FRAGMENTS: tuple[tuple[str, ...], ...] = (
    ("star", " wars"), ("darth", " vader"), ("sky", "walker"), ("light", "saber"),
    ("sith", " lord"), ("je", "di"), ("kylo", " ren"), ("darth", " maul"),
    ("nar", "uto"), ("go", "ku"), ("poke", "mon"), ("bat", "man"),
    ("spider", "-man"), ("aven", "gers"), ("harry", " potter"),
)
_COPYRIGHTED_IP_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    ("".join(p), re.compile(r"\b" + re.escape("".join(p)) + r"\b", re.IGNORECASE))
    for p in _COPYRIGHTED_IP_FRAGMENTS
)

_TIMELINE_RE = re.compile(
    r"(?:^|\b)(?:\d{1,2}\s*\|\s*)?(\d{1,2}(?:\.\d+)?)\s*(?:–|-|to)\s*(\d{1,2}(?:\.\d+)?)\s*s?\b"
)
_HARD_CUT_SHOT_RE = re.compile(
    r"HARD\s+CUT\s+to\s+a\s+(\d{2,3}mm)\s+([a-z][a-z\- ]{2,28}?)(?:\.|,|;|\n|$)",
    re.IGNORECASE,
)
_PROMPT_RES_RE = re.compile(r"\b(480p|720p|1080p|4k)\b", re.IGNORECASE)
_PROMPT_ASPECT_RE = re.compile(r"\b(16:9|9:16|21:9|4:3|1:1)\b")

ALL_PREROLL_CODES: tuple[str, ...] = (
    "PREROLL_01_DURATION_AND_PARAMS",
    "PREROLL_02_REFERENCE_BOARD_POLICY",
    "PREROLL_03_CONTINUITY_CONTRADICTION",
    "PREROLL_04_MOOD_TEMPO_CONFLICT",
    "PREROLL_05_AUDIO_POLICY",
    "PREROLL_06_CONSTRAINTS_HYGIENE",
    "PREROLL_07_ENTITY_CARDINALITY_LOCK",
    "PREROLL_08_SCREEN_DIRECTION_LOCK",
    "PREROLL_09_COPYRIGHTED_IP",
    "PREROLL_10_MEDIUM_TOKEN_CONFLICT",
    "PREROLL_11_BAND_AID_EXCLUSION",
    "PREROLL_12_TIMELINE_CONTINUITY",
    "PREROLL_13_EDITORIAL_CUT_GUARD",
    "PREROLL_14_BEAT_DURATION_BOUNDS",
    "PREROLL_15_PERSISTENT_LANDMARKS",
    "PREROLL_16_HIGH_RISK_MOTION_ENTROPY",
    "PREROLL_17_OPTICAL_FINISHING_IN_POST",
    "PREROLL_18_SAKUGA_EMPTY_FOLEY",
    "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD",
    "PREROLL_20_CAMERA_CUE_COVERAGE",
)


@dataclass(frozen=True)
class PreRollLintFinding:
    """One deterministic finding from the 20-check Pre-Roll Lint Pack."""

    code: str
    severity: str
    message: str
    field: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "severity": self.severity, "message": self.message, "field": self.field}


@dataclass(frozen=True)
class PreRollLintReport:
    """Aggregate result of the Pre-Roll Lint Pack (plus non-blocking telemetry)."""

    findings: tuple[PreRollLintFinding, ...] = ()
    telemetry: Mapping[str, Any] = field(default_factory=dict)

    @property
    def fail_findings(self) -> tuple[PreRollLintFinding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_FAIL)

    @property
    def warn_findings(self) -> tuple[PreRollLintFinding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_WARN)

    @property
    def passed(self) -> bool:
        return len(self.fail_findings) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "fail_count": len(self.fail_findings),
            "warn_count": len(self.warn_findings),
            "findings": [f.to_dict() for f in self.findings],
            "telemetry": dict(self.telemetry),
        }


def _extract_block(prompt: str, header: str) -> str:
    pattern = re.compile(
        re.escape(header) + r"\s*(.*?)(?=\n\[(?:Asset Roles|Overall Settings|Sequence of Events|Audio)\]|\nCONSTRAINTS:|\Z)",
        re.DOTALL | re.IGNORECASE,
    )
    match = pattern.search(prompt)
    return match.group(1).strip() if match else ""


def _extract_constraints(prompt: str) -> tuple[str, int]:
    match = re.search(r"(?:^|\n)CONSTRAINTS:\s*(.*)", prompt, re.DOTALL | re.IGNORECASE)
    return (match.group(1).strip(), match.start()) if match else ("", -1)


def _parse_timeline(seq_block: str) -> list[tuple[float, float, str]]:
    spans: list[tuple[float, float, str]] = []
    for line in seq_block.splitlines():
        m = _TIMELINE_RE.search(line)
        if m:
            spans.append((float(m.group(1)), float(m.group(2)), line.strip()))
    return spans


def normalize_continuity_mode(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    return "continuous_single_take" if raw == "unbroken_long_take" else raw


def _finite_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    try:
        out = float(value)
    except (OverflowError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _split_clauses(text: str) -> list[str]:
    """Split CONSTRAINTS into clauses on commas/newlines and on semicolons, except inside the
    Entity Cardinality Lock sentence (which may legacy-use '; never duplicate')."""
    protected = re.sub(
        r";\s*(never duplicate)", lambda m: "\x00 " + m.group(1), text, flags=re.IGNORECASE
    )
    return [c.replace("\x00", ";").strip() for c in re.split(r"[,;\n]+", protected) if c.strip()]


_PROSE_DURATION_RE = re.compile(
    r"(?:\b(?P<qual>over|more than|at least|under|less than|up to)\s+)?"
    r"(?:\bduration\s*(?:of\s*)?|[(\[]\s*)?"
    r"\b(?P<num>\d{1,3}(?:\.\d+)?)\s*(?:-\s*)?(?:seconds?|secs?|s)\b",
    re.IGNORECASE,
)


def _prose_duration_conflicts(text: str, duration_s: float) -> list[str]:
    out: list[str] = []
    for m in _PROSE_DURATION_RE.finditer(text):
        phrase = m.group(0)
        # Only treat as a duration declaration when it carries a duration cue or unit word.
        if not re.search(r"duration|second|sec|-\s*s\b|\ds\b", phrase, re.IGNORECASE):
            continue
        num = float(m.group("num"))
        qual = (m.group("qual") or "").lower()
        if qual in ("over", "more than", "at least"):
            conflict = duration_s <= num if qual != "at least" else duration_s < num
        elif qual in ("under", "less than", "up to"):
            conflict = duration_s >= num if qual != "up to" else duration_s > num
        else:
            conflict = abs(num - duration_s) > 0.05
        if conflict:
            out.append(phrase.strip())
    return out


# Timestamp ranges ("0.0-4.0s", "40.5-45.0s", "01 | 0.00-5.50") and clock stamps ("0:05")
# are beat markers, never prompt-level duration declarations.
# Dash class: hyphen-minus, en dash, em dash, unicode minus, horizontal bar.
_RANGE_DASH = r"[-\u2013\u2014\u2212\u2015]"
_TIMESTAMP_RANGE_RE = re.compile(
    rf"\b\d{{1,3}}(?:\.\d+)?\s*s?\s*{_RANGE_DASH}\s*\d{{1,3}}(?:\.\d+)?\s*s?\b",
    re.IGNORECASE,
)
# "to" ranges are beat markers only on a timeline beat line ("01 | 0.00 to 5.50"); prose such as
# "runs 0 to 30 seconds" or "Range 5 to 10 seconds." stays a duration declaration.
_BEAT_TO_RANGE_RE = re.compile(
    r"(?:^|(?<=\n))[ \t]*\d{1,2}\s*\|\s*\d{1,3}(?:\.\d+)?\s*s?\s*to\s*\d{1,3}(?:\.\d+)?\s*s?\b",
    re.IGNORECASE,
)
_CLOCK_STAMP_RE = re.compile(r"\b\d{1,2}:\d{2}(?:\.\d+)?\b")


def _mask_timestamps(text: str) -> str:
    """Blank beat timestamp ranges and clock stamps so they cannot read as durations."""
    masked = _TIMESTAMP_RANGE_RE.sub(lambda m: " " * len(m.group(0)), text)
    masked = _BEAT_TO_RANGE_RE.sub(lambda m: " " * len(m.group(0)), masked)
    return _CLOCK_STAMP_RE.sub(lambda m: " " * len(m.group(0)), masked)


_SPEED_RAMP_RE = re.compile(r"speed[\s-]?ramp", re.IGNORECASE)
# Affirmative single-climax exception only: "except the single brief climax speed-ramp".
# Bare ("except speed-ramp"), plural/universal ("every", "all", "two", "multiple", "any"),
# negated ("except no ..."), and plural "speed-ramps" forms never qualify.
_REALTIME_EXCEPTION_RE = re.compile(
    r"\b(?:real[\s-]?time|full[\s-]?speed|normal[\s-]?speed)\b[^.;\n]{0,80}?"
    r"(?<!\bnot\s)(?<!\bnever\s)\bexcept(?:ing)?\s+"
    r"(?:(?:a|the|one)\s+)?(?:(?:single|brief)\s+){0,2}climax\s+speed[\s-]?ramp\b(?!s)",
    re.IGNORECASE,
)


def _slow_motion_hits(text: str) -> list[str]:
    """Slow-motion tokens that are not negated ("no slow motion") mentions."""
    low = text.lower()
    hits: list[str] = []
    for tok in SLOW_MO_TOKENS:
        for m in re.finditer(re.escape(tok), low):
            before = low[max(0, m.start() - 12):m.start()]
            # Strict adjacency (matches the pre-upgrade behavior): "no slow motion" is negated,
            # but "no hero slow motion" still describes a slow-motion beat.
            if re.search(r"\b(?:no|zero|without|never)[\s-]+$", before):
                continue
            hits.append(tok)
    return hits


THIN_ARTICULATED_PROP_RE = re.compile(r"\b(?:chains?|whips?|tassels?|flails?)\b", re.IGNORECASE)
_PROP_NEGATION_RE = re.compile(
    r"(?:\b(?:no|zero|without|never|not|avoid|avoids|avoiding)\b|\bfree\s+(?:of|from)\b)"
    r"\s*[:\-]?\s*(?:[\w-]+\s+){0,2}$",
    re.IGNORECASE,
)
# Post-mention negation: "chains are absent", "the whip is missing".
_PROP_ABSENT_AFTER_RE = re.compile(
    r"^\s*(?:(?:is|are|was|were|be)\s+)?(?:absent|missing)\b|^\s*(?:is|are|was|were)\s+(?:not\s+present|gone)\b",
    re.IGNORECASE,
)
HIGH_VELOCITY_RE = re.compile(
    r"\b(?:high[\s-]velocity|high[\s-]speed|fast|rapid(?:ly)?|violent(?:ly)?|explosive(?:ly)?|"
    r"lash(?:es|ing|ed)?|whips|whipping|swings?|swinging|spins?|spinning|snaps?|snapping|"
    r"flies|flying|hurls?|hurling|dash(?:es|ing)?|shoots|shooting|flings?|flinging|"
    r"thrash(?:es|ing)?|combat|clash(?:es|ing)?|strikes?|slash(?:es|ing)?)\b",
    re.IGNORECASE,
)
# Genuine prop-rigidity / anchor language only. Bare "solid" counts only before a prop material
# or prop noun ("solid steel blade", "solid iron"); terrain ("solid ground/stone/floor") never counts.
_PROP_ANCHOR_RE = re.compile(
    r"\b(?:rigid(?:ly)?|single[\s-]piece|one[\s-]piece|anchored|anchors|anchoring|(?:fixed|rigid|locked)\s+anchor|anchor\s+(?:lock|point)|locked\s+to|"
    r"firmly\s+attached|fixed\s+to|stiff|"
    r"solid[\s-](?:steel|iron|metal|wooden|wood|brass|bronze|blade|shaft|haft|hilt|rod|staff|spear|prop))\b",
    re.IGNORECASE,
)
_ANCHOR_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|without|zero|non|un)\b[\s-]*$|\bnon-$",
    re.IGNORECASE,
)


def _has_prop_anchor(text: str) -> bool:
    """True when an un-negated, genuine prop-rigidity or anchor phrase is present."""
    for m in _PROP_ANCHOR_RE.finditer(text):
        before = text[max(0, m.start() - 16):m.start()]
        if _ANCHOR_NEGATION_RE.search(before):
            continue
        return True
    return False


# Noun-phrase determiners for the plural noun "whips". Lowercase only, so a
# capitalized entity label such as "Hero A whips the spear" stays a verb.
_WHIP_NOUN_DETERMINER_RE = re.compile(
    r"(?:\b(?:a|an|the|its|his|her|their|two|three|several|many)\s+|(?:^|[.!?]\s+|[\n|]\s*)(?:A|An|The)\s+)$"
)


def _thin_prop_mentions(text: str) -> list[str]:
    """Non-negated thin articulated prop mentions (camera whip-pans and chiburi flicks excluded)."""
    out: list[str] = []
    for m in THIN_ARTICULATED_PROP_RE.finditer(text):
        word = m.group(0).lower()
        before = text[max(0, m.start() - 40):m.start()]
        after = text[m.end():m.end() + 12]
        if _PROP_NEGATION_RE.search(before):
            continue
        if _PROP_ABSENT_AFTER_RE.search(text[m.end():m.end() + 24]):
            continue
        if word.startswith("whip"):
            if re.match(r"[\s-]*(?:pan|tilt|zoom)", after, re.IGNORECASE):
                continue
            if re.search(r"chiburi[\s-]+$", before, re.IGNORECASE):
                continue
            # Verb uses ("streaks whip across", "camera whips past") are motion, not a prop.
            if word == "whip" and re.match(
                r"\s+(?:across|past|through|around|over|into|toward|towards|by|behind|along)\b", after, re.IGNORECASE
            ):
                continue
            if re.search(r"\b(?:camera|wind)\s+$", before, re.IGNORECASE):
                continue
            if word == "whips" and not _WHIP_NOUN_DETERMINER_RE.search(before):
                continue
        out.append(word)
    return out


CAMERA_CUE_RE = re.compile(
    r"\b(?:cameras?|framing|framed|close[\s-]?ups?|wide\s+shot|medium\s+shot|medium-wide|"
    r"low[\s-]angle|high[\s-]angle|worm'?s[\s-]eye|bird'?s[\s-]eye|overhead\s+shot|"
    r"crash[\s-]?zooms?|whip[\s-]?pans?|handheld|dolly|tracking\s+shot|rack\s+focus|"
    r"lens(?:[\s-]plane)?|push[\s-]in|pull[\s-]back|pulls?\s+(?:slowly\s+)?back|"
    r"crane\s+shot|over[\s-]the[\s-]shoulder)\b",
    re.IGNORECASE,
)


# Compiler boilerplate "Camera continuity: <mode>" is a continuity-mode label, never camera direction.
_CAMERA_CONTINUITY_BOILERPLATE_RE = re.compile(r"\bcameras?\s+continuity\b", re.IGNORECASE)


def _camera_cue_text(text: str) -> str:
    """Blank the ``Camera continuity`` boilerplate so it cannot count as a camera cue."""
    return _CAMERA_CONTINUITY_BOILERPLATE_RE.sub(lambda m: " " * len(m.group(0)), text)


def prompt_telemetry(prompt: str) -> dict[str, Any]:
    """Non-blocking prompt telemetry: block char shares, timed beats, camera cues, speed-ramps.

    ``camera_cue_count`` ignores the compiler's ``Camera continuity:`` boilerplate. Non-``str``
    input raises ``ValueError``, the same convention ``run_preroll_lint`` uses.
    """
    if not isinstance(prompt, str):
        raise ValueError(f"prompt must be a string, got {type(prompt).__name__}")
    seq_block = _extract_block(prompt, "[Sequence of Events]")
    overall_block = _extract_block(prompt, "[Overall Settings]")
    constraints_text, constraints_pos = _extract_constraints(prompt)
    total = len(prompt)
    spans = _parse_timeline(seq_block)
    seq_chars = len(seq_block)
    body_end = constraints_pos if constraints_pos >= 0 else total
    setup_chars = max(0, body_end - seq_chars)
    camera_hits = CAMERA_CUE_RE.findall(_camera_cue_text(overall_block) + "\n" + _camera_cue_text(seq_block))
    beats_with_camera = sum(1 for _, _, line in spans if CAMERA_CUE_RE.search(_camera_cue_text(line)))
    return {
        "char_count": total,
        "sequence_chars": seq_chars,
        "sequence_share": round(seq_chars / total, 4) if total else 0.0,
        "setup_share": round(setup_chars / total, 4) if total else 0.0,
        "timed_beat_count": len(spans),
        "camera_cue_count": len(camera_hits),
        "beats_with_camera_cue": beats_with_camera,
        "speed_ramp_mentions": len(_SPEED_RAMP_RE.findall(prompt)),
        "slow_motion_banned": "no slow motion" in constraints_text.lower(),
    }


def run_preroll_lint(
    prompt: str,
    shot_contract: Mapping[str, Any],
    *,
    asset_pack: Mapping[str, Any] | None = None,
    prompt_brief: Mapping[str, Any] | None = None,
    model: str | None = None,
    extra_ip_terms: Iterable[str] = (),
) -> PreRollLintReport:
    """Run all deterministic Pre-Roll Lint checks (12 Fail + 8 Warn) and attach telemetry."""
    if not isinstance(prompt, str):
        raise ValueError(f"prompt must be a string, got {type(prompt).__name__}")
    if not isinstance(shot_contract, Mapping):
        raise ValueError(f"shot_contract must be a mapping, got {type(shot_contract).__name__}")
    findings: list[PreRollLintFinding] = []

    def add(code: str, severity: str, message: str, field: str) -> None:
        findings.append(PreRollLintFinding(code, severity, message, field))

    bp = shot_contract.get("blueprint") if isinstance(shot_contract.get("blueprint"), Mapping) else {}
    post = shot_contract.get("post") if isinstance(shot_contract.get("post"), Mapping) else {}
    brief = prompt_brief if isinstance(prompt_brief, Mapping) else {}
    pack = asset_pack if isinstance(asset_pack, Mapping) else {}

    eff_model = str(model or bp.get("model") or brief.get("model") or "").strip().lower()
    raw_dur = bp.get("duration_s", shot_contract.get("duration_s"))
    duration_s = _finite_or_none(raw_dur)
    duration_invalid = raw_dur is not None and duration_s is None
    continuity = normalize_continuity_mode(
        shot_contract.get("camera_continuity_mode") or brief.get("camera_continuity_mode")
    )
    audio_map = shot_contract.get("audio") if isinstance(shot_contract.get("audio"), Mapping) else {}
    audio_mode = str(
        shot_contract.get("audio_mode") or audio_map.get("audio_mode") or brief.get("audio_mode") or "diegetic_foley_only"
    )
    medium = str(brief.get("medium") or pack.get("medium") or "2d_anime").lower()
    shot_mood = str(brief.get("shot_mood") or brief.get("direction_mode") or "").lower()
    res = shot_contract.get("resolution") if isinstance(shot_contract.get("resolution"), Mapping) else {}
    res_h = int(res.get("height", 1080)) if isinstance(res.get("height"), int) else 1080
    res_w = int(res.get("width", 1920)) if isinstance(res.get("width"), int) else 1920

    overall_block = _extract_block(prompt, "[Overall Settings]")
    seq_block = _extract_block(prompt, "[Sequence of Events]")
    audio_block = _extract_block(prompt, "[Audio]")
    constraints_text, constraints_pos = _extract_constraints(prompt)
    body_no_constraints = prompt[:constraints_pos] if constraints_pos >= 0 else prompt
    lower_prompt = prompt.lower()
    spans = _parse_timeline(seq_block)

    # 1. Fail: Missing explicit duration on Kling 4.5 Preview, or prompt-vs-param conflict
    if duration_invalid:
        add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, "duration_s must be a finite number", "duration_s")
    if duration_s is not None:
        for phrase in _prose_duration_conflicts(_mask_timestamps(body_no_constraints), duration_s):
            add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"prompt duration {phrase!r} conflicts with contract duration_s {duration_s}", "duration_s")
            break
    if eff_model == "kling-4.5-preview":
        if duration_s is None:
            add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, "Kling 4.5 Preview requires explicit duration_s (3-45s)", "duration_s")
        elif not (3.0 <= duration_s <= 45.0):
            add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"Kling 4.5 Preview duration_s {duration_s} outside [3, 45]", "duration_s")
    elif eff_model == "kling-4.0" and duration_s is not None and not (3.0 <= duration_s <= 30.0):
        add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"Kling 4.0 duration_s {duration_s} outside [3, 30]", "duration_s")
    if duration_s is not None and spans and max(e for _, e, _ in spans) > duration_s + 0.5:
        add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"timeline end exceeds contract duration_s {duration_s}s", "sequence_of_events")
    if m := _PROMPT_RES_RE.search(overall_block):
        exp_h = {"480p": 480, "720p": 720, "1080p": 1080, "4k": 2160}[m.group(1).lower()]
        if abs(res_h - exp_h) > 8:
            add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"prompt resolution {m.group(1)} conflicts with {res_h}p", "resolution")
    if (m := _PROMPT_ASPECT_RE.search(overall_block)) and res_w > 0 and res_h > 0:
        aw, ah = (int(x) for x in m.group(1).split(":"))
        if abs((res_w / res_h) - (aw / ah)) > 0.15:
            add("PREROLL_01_DURATION_AND_PARAMS", SEVERITY_FAIL, f"prompt aspect {m.group(1)} conflicts with {res_w}x{res_h}", "resolution")

    # 2. Fail: Reference Board Policy
    board = bp.get("reference_board") if isinstance(bp.get("reference_board"), Mapping) else brief.get("reference_board")
    board_failed = False
    if isinstance(board, Mapping):
        panels = board.get("panels") if isinstance(board.get("panels"), Sequence) else []
        limit = 6 if res_h <= 480 or bp.get("conversion_target") == "480p_draft" else 8
        if len(panels) > limit:
            board_failed = True
            add("PREROLL_02_REFERENCE_BOARD_POLICY", SEVERITY_FAIL, f"reference board has {len(panels)} panels; max {limit} at {res_h}p", "blueprint.reference_board.panels")
        for p in panels:
            if isinstance(p, Mapping):
                q, pid = str(p.get("quadrant") or "").lower(), str(p.get("panel_id") or "").lower()
                if q and q not in lower_prompt and pid and pid not in lower_prompt:
                    board_failed = True
                    add("PREROLL_02_REFERENCE_BOARD_POLICY", SEVERITY_FAIL, f"unmapped board panel {p.get('panel_id')!r}", "blueprint.reference_board.panels")
        if (brief.get("hero_weapons") or pack.get("signature_props")) and not any(isinstance(p, Mapping) and p.get("kind") == "prop" for p in panels):
            board_failed = True
            add("PREROLL_02_REFERENCE_BOARD_POLICY", SEVERITY_FAIL, "declared hero weapon missing dedicated prop panel", "blueprint.reference_board.panels")
        if brief.get("differing_scales"):
            sp = [p for p in panels if isinstance(p, Mapping) and p.get("kind") == "scale"]
            if not sp or not any(len(p.get("landmarks") or []) >= 2 for p in sp):
                board_failed = True
                add("PREROLL_02_REFERENCE_BOARD_POLICY", SEVERITY_FAIL, "differing scales require scale panel with >=2 landmarks", "blueprint.reference_board.panels")

    # 3. Fail: continuous_single_take mixed with mid-sequence HARD CUT or relative-time phrasing
    if continuity == "continuous_single_take":
        for line in seq_block.splitlines():
            if "hard cut" in line.lower():
                m = _TIMELINE_RE.search(line)
                if not (m and float(m.group(1)) <= 0.25 and float(m.group(2)) <= 0.35):
                    add("PREROLL_03_CONTINUITY_CONTRADICTION", SEVERITY_FAIL, "continuous_single_take cannot contain mid-sequence HARD CUT", "camera_continuity_mode")
                    break
        for tok in RELATIVE_TIME_TOKENS:
            if tok in seq_block.lower():
                add("PREROLL_03_CONTINUITY_CONTRADICTION", SEVERITY_FAIL, f"relative-time phrasing {tok!r} contradicts continuous_single_take", "sequence_of_events")
                break

    # 4. Fail: dramatic shot carrying sakuga anti-idle tokens, or slow-mo vs real-time conflict
    if shot_mood == "dramatic":
        for tok in SAKUGA_ANTI_IDLE_TOKENS:
            if tok in lower_prompt:
                add("PREROLL_04_MOOD_TEMPO_CONFLICT", SEVERITY_FAIL, f"dramatic shot carries sakuga anti-idle token {tok!r}", "constraints")
                break
    slow_hits = _slow_motion_hits(seq_block)
    banned = "no slow motion" in constraints_text.lower() or "no slow-mo" in constraints_text.lower()
    realtime_setting = "real-time" in overall_block.lower() or "real time" in overall_block.lower()
    ramp_exception = bool(_REALTIME_EXCEPTION_RE.search(overall_block))
    if slow_hits and (banned or (realtime_setting and not ramp_exception)):
        add("PREROLL_04_MOOD_TEMPO_CONFLICT", SEVERITY_FAIL, "beat requests slow motion against real-time setting", "sequence_of_events")

    # 5. Fail: [Audio] music exclusion, diegetic_foley_only violations, orphan foley cues
    if not audio_block:
        add("PREROLL_05_AUDIO_POLICY", SEVERITY_FAIL, "[Audio] block is missing or empty", "audio")
    else:
            al = audio_block.lower()
            missing = [ex for ex in ENUMERATED_MUSIC_EXCLUSIONS if ex not in al]
            if missing:
                add("PREROLL_05_AUDIO_POLICY", SEVERITY_FAIL, f"[Audio] missing music exclusion(s): {', '.join(missing)}", "audio")
            if audio_mode == "diegetic_foley_only":
                apos = re.sub(r"no\s+[a-z0-9\- ]+", "", al)
                if any(t in apos for t in MELODIC_AUDIO_TOKENS):
                    add("PREROLL_05_AUDIO_POLICY", SEVERITY_FAIL, "diegetic_foley_only prompt contains melodic descriptor in [Audio]", "audio")
                if "no spoken dialogue" not in al or any(d in apos for d in ("spoken dialogue", "voiceover", "narration")):
                    add("PREROLL_05_AUDIO_POLICY", SEVERITY_FAIL, "diegetic_foley_only prompt must forbid spoken dialogue", "audio")
            cues = brief.get("foley_cues")
            if isinstance(cues, Sequence) and not isinstance(cues, (str, bytes)) and seq_block:
                sl = seq_block.lower()
                for cue in cues:
                    obj = str(cue.get("object") or "").strip().lower() if isinstance(cue, Mapping) else ""
                    if obj and obj not in sl:
                        add("PREROLL_05_AUDIO_POLICY", SEVERITY_FAIL, f"orphan foley cue object {obj!r} not in [Sequence of Events]", "audio")
                        break

    # 6. Fail: CONSTRAINTS > 12 clauses / > 75 words, not tail-placed, quality slop, or repetition
    if constraints_pos < 0 or not constraints_text:
        add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, "CONSTRAINTS block is missing or empty", "constraints")
    else:
            audio_idx = prompt.lower().find("[audio]")
            if audio_idx >= 0 and constraints_pos < audio_idx:
                add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, "CONSTRAINTS must be tail-placed after [Audio]", "constraints")
            clauses = _split_clauses(constraints_text)
            words = constraints_text.split()
            if len(clauses) > 12 or len(words) > 75:
                add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, f"CONSTRAINTS over cap ({len(clauses)} clauses, {len(words)} words)", "constraints")
            cl = constraints_text.lower()
            for slop in QUALITY_SLOP_TOKENS:
                if slop in cl:
                    add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, f"CONSTRAINTS contains quality slop {slop!r}", "constraints")
                    break
            if any(ex in cl for ex in ENUMERATED_MUSIC_EXCLUSIONS) or "no spoken dialogue" in cl:
                add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, "CONSTRAINTS repeats audio exclusions (keep in [Audio] only)", "constraints")

            body_clauses = {
                x.strip(" .").lower()
                for x in re.split(r"[,;\n.]+", body_no_constraints)
                if len(x.strip(" .")) >= 6
            }
            for clause in clauses:
                key = clause.strip(" .").lower()
                if len(key) >= 6 and key in body_clauses:
                    add("PREROLL_06_CONSTRAINTS_HYGIENE", SEVERITY_FAIL, f"CONSTRAINTS repeats clause {clause!r} from an earlier block", "constraints")
                    break


    # 7. Fail: >=2 named characters without Entity Cardinality Lock
    chars = brief.get("named_characters")
    if isinstance(chars, Sequence) and not isinstance(chars, (str, bytes)) and len(chars) >= 2:
        if not ("exactly one " in lower_prompt and "never duplicate" in lower_prompt):
            add("PREROLL_07_ENTITY_CARDINALITY_LOCK", SEVERITY_FAIL, ">=2 named characters require Entity Cardinality Lock", "constraints")

    # 8. Fail: hard_cut_multi_shot clash missing or contradicting screen_direction_lock
    sdl = shot_contract.get("screen_direction_lock") or brief.get("screen_direction_lock")
    if continuity == "hard_cut_multi_shot" or sdl is not None:
        if continuity == "hard_cut_multi_shot" and (not isinstance(sdl, Mapping) or not (sdl.get("entity_a") and sdl.get("entity_b"))):
            add("PREROLL_08_SCREEN_DIRECTION_LOCK", SEVERITY_FAIL, "hard_cut_multi_shot requires screen_direction_lock with entity_a and entity_b", "screen_direction_lock")
        elif sdl is not None and not isinstance(sdl, Mapping):
            add("PREROLL_08_SCREEN_DIRECTION_LOCK", SEVERITY_FAIL, "screen_direction_lock must be an object of {side, vector} entries", "screen_direction_lock")
        elif isinstance(sdl, Mapping):
            entries: dict[str, Mapping[str, Any]] = {}
            shape_bad = False
            for key, entry in sdl.items():
                if key == "axis_note":
                    continue
                if not isinstance(entry, Mapping) or entry.get("side") not in ("left", "right") or entry.get("vector") not in ("left", "right"):
                    shape_bad = True
                    add("PREROLL_08_SCREEN_DIRECTION_LOCK", SEVERITY_FAIL, f"screen_direction_lock.{key} must be an object with side and vector in ['left', 'right']", "screen_direction_lock")
                else:
                    entries[key] = entry
            ea, eb = entries.get("entity_a"), entries.get("entity_b")
            if not shape_bad and ea is not None and eb is not None and ea.get("side") == eb.get("side"):
                add("PREROLL_08_SCREEN_DIRECTION_LOCK", SEVERITY_FAIL, "screen_direction_lock entity_a and entity_b share the same side", "screen_direction_lock")
            prompt_lines = [ln.lower() for ln in (overall_block + "\n" + seq_block).splitlines()]
            for idx, (key, entry) in enumerate(sorted(entries.items())):
                names = {str(entry.get("name") or "").strip().lower()}
                names.add("entity a" if key == "entity_a" else "entity b" if key == "entity_b" else key.lower())
                names.discard("")
                locked = str(entry.get("side"))
                opposite = "right" if locked == "left" else "left"
                for ln in prompt_lines:
                    for nm in names:
                        pat = re.compile(
                            re.escape(nm) + r"[^.;|\n]{0,40}?\b(?:on|at)\s+(?:the\s+)?screen[\s-]+" + opposite + r"\b"
                            + r"|" + re.escape(nm) + r"\s*\(\s*screen[\s-]+" + opposite + r"\s*\)"
                            + r"|" + re.escape(nm) + r"[^.;|\n]{0,40}?\b(?:on|at)\s+(?:the\s+)?" + opposite
                            + r"\s+side\s+of\s+(?:the\s+)?frame\b"
                            + r"|" + re.escape(nm) + r"[^.;|\n]{0,40}?\b(?:on|at)\s+(?:the\s+)?frame[\s-]+" + opposite + r"\b"
                            + r"|" + re.escape(nm) + r"[^.;|\n]{0,40}?\bframe-" + opposite + r"\b"
                            + r"|" + re.escape(nm) + r"\s*\(\s*(?:frame[\s-]+)?" + opposite + r"(?:\s+side(?:\s+of\s+(?:the\s+)?frame)?)?\s*\)"
                            + r"|" + re.escape(nm) + r"[^.;|\n]{0,40}?\bon\s+the\s+" + opposite
                            + r"\b(?!\s+(?:hand|side\s+of\s+(?:his|her|their|its)\b))"
                        )
                        if pat.search(ln):
                            add("PREROLL_08_SCREEN_DIRECTION_LOCK", SEVERITY_FAIL, f"prompt places {nm!r} on screen-{opposite}, contradicting screen_direction_lock side {locked!r}", "screen_direction_lock")
                            break
                    else:
                        continue
                    break

    # 9. Fail: Copyrighted character/franchise names anywhere in prompt
    for label, pat in _COPYRIGHTED_IP_RES:
        if pat.search(prompt):
            add("PREROLL_09_COPYRIGHTED_IP", SEVERITY_FAIL, f"copyrighted IP term detected ({label!r})", "prompt")
            break
    for term in extra_ip_terms:
        t = str(term).strip()
        if t and re.search(r"\b" + re.escape(t) + r"\b", prompt, re.IGNORECASE):
            add("PREROLL_09_COPYRIGHTED_IP", SEVERITY_FAIL, f"restricted IP term detected ({t!r})", "prompt")
            break

    # 10. Fail: Live-action/photoreal tokens when medium is 2d_anime (outside CONSTRAINTS)
    if medium == "2d_anime":
        bl = body_no_constraints.lower()
        for tok in LIVE_ACTION_TOKENS:
            if tok in bl:
                add("PREROLL_10_MEDIUM_TOKEN_CONFLICT", SEVERITY_FAIL, f"live-action token {tok!r} forbidden for 2d_anime", "overall_settings")
                break

    # 11. Fail: Band-aid exclusions ('no extra limbs'/'no morphing') masking a structural failure
    if (board_failed or bool(brief.get("structural_check_failed"))) and any(b in constraints_text.lower() for b in ("no extra limbs", "no morphing")):
        add("PREROLL_11_BAND_AID_EXCLUSION", SEVERITY_FAIL, "band-aid exclusion used instead of fixing structural check", "constraints")

    # 12. Fail: Any gap or overlap in [Sequence of Events] timeline, or incomplete 0.00 -> duration_s coverage
    beat_lines = [ln.strip() for ln in seq_block.splitlines() if ln.strip()]
    untimed = [ln for ln in beat_lines if not _TIMELINE_RE.search(ln)]
    if not beat_lines:
        add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, "[Sequence of Events] has no timed beats", "sequence_of_events")
    elif untimed:
        add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, f"untimestamped beat in [Sequence of Events]: {untimed[0][:60]!r}", "sequence_of_events")
    if spans:
        if spans[0][0] > 0.05:
            add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, f"timeline starts late at {spans[0][0]:.2f}s (must start at 0.00s)", "sequence_of_events")
        if duration_s is not None and abs(spans[-1][1] - duration_s) > 0.05:
            add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, f"timeline ends at {spans[-1][1]:.2f}s but contract duration_s is {duration_s}", "sequence_of_events")
        for i in range(len(spans) - 1):
            if abs(spans[i + 1][0] - spans[i][1]) > 0.05:
                kind = "gap" if spans[i + 1][0] > spans[i][1] else "overlap"
                add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, f"timeline {kind} between {spans[i][1]:.2f}s and {spans[i + 1][0]:.2f}s", "sequence_of_events")
                break
        for st, en, _ in spans:
            if en <= st:
                add("PREROLL_12_TIMELINE_CONTINUITY", SEVERITY_FAIL, f"timeline beat {st:.2f}-{en:.2f}s has non-positive length", "sequence_of_events")
                break

    # 13. Warn: Editorial Cut Guard
    cuts = [(m.group(1).lower(), m.group(2).strip().lower()) for m in _HARD_CUT_SHOT_RE.finditer(seq_block)]
    for i in range(len(cuts) - 1):
        if cuts[i] == cuts[i + 1]:
            add("PREROLL_13_EDITORIAL_CUT_GUARD", SEVERITY_WARN, f"adjacent hard cuts share {cuts[i][0]} {cuts[i][1]}", "sequence_of_events")
            break
    if "cut to black" in seq_block.lower() or "cut instantaneously to pure black" in seq_block.lower() or (spans and (spans[-1][1] - spans[-1][0]) < 1.0):
        add("PREROLL_13_EDITORIAL_CUT_GUARD", SEVERITY_WARN, "terminal cut-to-black or <1.0s beat in prompt; defer to OTIO/PostRecipe", "sequence_of_events")

    # 14. Warn: Beat < 1.5s or dense combat beat > 6.0s
    for start, end, _ in spans:
        dur = end - start
        if start == 0.0 and end <= 0.35:
            continue
        if dur < 1.5:
            add("PREROLL_14_BEAT_DURATION_BOUNDS", SEVERITY_WARN, f"beat {start:.2f}-{end:.2f}s shorter than 1.5s", "sequence_of_events")
        elif shot_mood in ("sakuga", "combat") and dur > 6.0:
            add("PREROLL_14_BEAT_DURATION_BOUNDS", SEVERITY_WARN, f"dense combat beat {start:.2f}-{end:.2f}s exceeds 6.0s", "sequence_of_events")

    # 15. Warn: Fewer than 3 persistent landmarks on clips > 10s or continuous_single_take
    if (duration_s is not None and duration_s > 10.0) or continuity == "continuous_single_take":
        lms = brief.get("persistent_landmarks")
        lm_count = len(lms) if isinstance(lms, Sequence) and not isinstance(lms, (str, bytes)) else sum(1 for k in ("far:", "mid:", "ground:") if k in overall_block.lower())
        if lm_count < 3:
            add("PREROLL_15_PERSISTENT_LANDMARKS", SEVERITY_WARN, f"only {lm_count} persistent landmarks; recommend >=3 (far, mid, ground)", "overall_settings")

    # 16. Warn: High-Risk Motion & Fluid/Entropy Guard
    sl = seq_block.lower()
    if sum(1 for t in HIGH_ENTROPY_LAYERS if t in sl) > 2 or (medium == "2d_anime" and "volumetric fluid" in lower_prompt) or "blade twirl" in sl or "bare hand on blade" in sl:
        add("PREROLL_16_HIGH_RISK_MOTION_ENTROPY", SEVERITY_WARN, "high-risk motion/fluid entropy detected", "sequence_of_events")

    # 17. Warn: Optical-finishing tokens when PostRecipe is active
    if post:
        bl = body_no_constraints.lower()
        for tok in OPTICAL_FINISHING_TOKENS:
            if tok in bl:
                add("PREROLL_17_OPTICAL_FINISHING_IN_POST", SEVERITY_WARN, f"optical-finishing token {tok!r} while PostRecipe is active", "overall_settings")
                break

    # 18. Warn: Sakuga combat shot with empty foley list
    if shot_mood in ("sakuga", "combat"):
        foley = brief.get("foley_cues")
        has_foley = (isinstance(foley, Sequence) and not isinstance(foley, (str, bytes)) and len(foley) > 0) or (
            bool(audio_block) and "foley:" in audio_block.lower() and not audio_block.lower().endswith("foley:")
        )
        if not has_foley:
            add("PREROLL_18_SAKUGA_EMPTY_FOLEY", SEVERITY_WARN, "sakuga combat shot has empty foley list", "audio")

    # 19. Warn: thin articulated multi-link / trailing prop under high-velocity motion without a rigid anchor
    props = _thin_prop_mentions(body_no_constraints)
    if props and HIGH_VELOCITY_RE.search(seq_block or body_no_constraints) and not _has_prop_anchor(body_no_constraints):
        add(
            "PREROLL_19_THIN_ARTICULATED_PROP_HAZARD",
            SEVERITY_WARN,
            f"thin articulated prop ({', '.join(sorted(set(props)))}) under high-velocity motion without a rigid/single-piece or anchor lock",
            "sequence_of_events",
        )

    # 20. Warn: multi-beat prompt (>=3 timed beats) with zero camera/framing cues
    telemetry = prompt_telemetry(prompt)
    if telemetry["timed_beat_count"] >= 3 and telemetry["camera_cue_count"] == 0:
        add(
            "PREROLL_20_CAMERA_CUE_COVERAGE",
            SEVERITY_WARN,
            f"{telemetry['timed_beat_count']} timed beats with zero camera/framing cues",
            "sequence_of_events",
        )

    return PreRollLintReport(findings=tuple(findings), telemetry=telemetry)


__all__ = [
    "ALL_PREROLL_CODES",
    "ENUMERATED_MUSIC_EXCLUSIONS",
    "SEVERITY_FAIL",
    "SEVERITY_WARN",
    "PreRollLintFinding",
    "PreRollLintReport",
    "prompt_telemetry",
    "normalize_continuity_mode",
    "run_preroll_lint",
]
