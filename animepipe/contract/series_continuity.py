"""SeriesLedger: generic multi-episode continuity ledger contract (zero story content).

A SeriesLedger records, per episode, continuity facts: the value of one attribute of one
entity (character, prop or location, referred to only by a caller-supplied id) as observed in
one shot. Facts may be locked, meaning the value must never change again in any later shot.

Guarantees:
- deterministic: episodes are tracked in recording order, facts are stored sorted by
  (episode position, shot_id, entity_id, attribute, value, locked, notes), and audit
  findings are emitted in a fixed order, so equal inputs give byte-identical JSON;
- episode tracking is unique (an episode is recorded at most once) and monotonic (each new
  episode_id must sort after the last recorded one in natural order, so 'ep_2' < 'ep_10');
- strict validation: non-empty ids, scalar JSON values, booleans for 'locked', no unknown keys.

audit_series_continuity reports three kinds of error finding:
- 'same_shot_conflict': one entity attribute has two or more different values in the same
  episode and shot;
- 'locked_fact_violation': a fact disagrees with a locked fact for the same entity
  attribute, at any timeline position (a locked value holds for the whole series);
- 'unexplained_state_flip': an entity attribute changes value between consecutive timeline
  positions where the new state carries no explanatory notes (a non-empty 'notes' on the
  new state explains the change).

Standard library only; offline, $0.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

SERIES_LEDGER_VERSION = "1.0"
FINDING_CODES: tuple[str, ...] = (
    "invalid_episode_tracking",
    "unknown_episode",
    "same_shot_conflict",
    "locked_fact_violation",
    "unexplained_state_flip",
)
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_DIGITS_RE = re.compile(r"(\d+)")
_FACT_KEYS = frozenset({"entity_id", "attribute", "value", "episode_id", "shot_id", "locked", "notes"})
_LEDGER_KEYS = frozenset({"ledger_version", "series_id", "episodes", "facts"})
_SCALARS = (str, int, float, bool)

__all__ = [
    "ContinuityAuditReport",
    "ContinuityFact",
    "ContinuityFinding",
    "FINDING_CODES",
    "SERIES_LEDGER_VERSION",
    "SeriesContinuityError",
    "SeriesLedger",
    "audit_series_continuity",
    "record_episode_state",
    "series_ledger_to_json",
]


class SeriesContinuityError(ValueError):
    """Raised when a continuity fact, ledger or recording request is invalid."""


def _natural_key(text: str) -> tuple[tuple[int, int, str], ...]:
    parts: list[tuple[int, int, str]] = []
    for chunk in _DIGITS_RE.split(text):
        if not chunk:
            continue
        if chunk.isdigit():
            parts.append((1, int(chunk), ""))
        else:
            parts.append((0, 0, chunk))
    return tuple(parts)


def _id_problem(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    if not _ID_RE.match(value):
        return f"must be a non-empty id matching {_ID_RE.pattern}"
    return None


def _value_problem(value: Any) -> str | None:
    if not isinstance(value, _SCALARS):
        return "must be a JSON scalar (string, number or boolean)"
    if isinstance(value, float) and not math.isfinite(value):
        return "must be finite"
    return None


def _value_key(value: Any) -> tuple[str, str]:
    """Type-aware, orderable key so True, 1 and 1.0 are distinct values."""
    if isinstance(value, bool):
        return ("bool", "true" if value else "false")
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, int):
        return ("int", str(value))
    if isinstance(value, float):
        return ("float", repr(value))
    return ("other", repr(value))


def _same_value(a: Any, b: Any) -> bool:
    return _value_key(a) == _value_key(b)


@dataclass(frozen=True)
class ContinuityFact:
    """One observed attribute value of one entity in one shot of one episode."""

    entity_id: str
    attribute: str
    value: Any
    episode_id: str
    shot_id: str
    locked: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "attribute": self.attribute,
            "entity_id": self.entity_id,
            "episode_id": self.episode_id,
            "locked": self.locked,
            "notes": self.notes,
            "shot_id": self.shot_id,
            "value": self.value,
        }

    @classmethod
    def from_dict(cls, data: Any, default_episode_id: str | None = None) -> "ContinuityFact":
        """Coerce a ContinuityFact or mapping into a ContinuityFact (raises SeriesContinuityError)."""
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise SeriesContinuityError(
                f"fact must be a ContinuityFact or mapping, got {type(data).__name__}"
            )
        if not all(isinstance(k, str) for k in data):
            raise SeriesContinuityError("fact keys must be strings")
        unknown = sorted(set(data) - _FACT_KEYS)
        if unknown:
            raise SeriesContinuityError(f"fact has unknown keys: {', '.join(unknown)}")
        for key in ("entity_id", "attribute", "value", "shot_id"):
            if key not in data:
                raise SeriesContinuityError(f"fact missing required key {key!r}")
        if "episode_id" in data:
            episode_id = data["episode_id"]
        elif default_episode_id is not None:
            episode_id = default_episode_id
        else:
            raise SeriesContinuityError("fact missing required key 'episode_id'")
        return cls(
            entity_id=data["entity_id"],
            attribute=data["attribute"],
            value=data["value"],
            episode_id=episode_id,
            shot_id=data["shot_id"],
            locked=data.get("locked", False),
            notes=data.get("notes", ""),
        )


def _fact_errors(fact: Any, label: str) -> list[str]:
    if not isinstance(fact, ContinuityFact):
        return [f"{label}: must be a ContinuityFact"]
    errs: list[str] = []
    for key in ("entity_id", "attribute", "episode_id", "shot_id"):
        problem = _id_problem(getattr(fact, key))
        if problem:
            errs.append(f"{label}: {key} {problem}")
    problem = _value_problem(fact.value)
    if problem:
        errs.append(f"{label}: value {problem}")
    if not isinstance(fact.locked, bool):
        errs.append(f"{label}: locked must be a boolean")
    if not isinstance(fact.notes, str):
        errs.append(f"{label}: notes must be a string")
    return errs


def _require_valid_fact(fact: ContinuityFact, label: str) -> None:
    errs = _fact_errors(fact, label)
    if errs:
        raise SeriesContinuityError("; ".join(errs))


def _episode_positions(episodes: tuple[str, ...]) -> dict[str, int]:
    return {ep: idx for idx, ep in enumerate(episodes)}


def _fact_sort_key(positions: Mapping[str, int]) -> Any:
    def key(f: ContinuityFact) -> tuple[Any, ...]:
        ep = str(f.episode_id)
        return (
            positions.get(ep, len(positions)),
            ep,
            _natural_key(str(f.shot_id)),
            str(f.shot_id),
            str(f.entity_id),
            str(f.attribute),
            _value_key(f.value),
            bool(f.locked) if isinstance(f.locked, bool) else False,
            str(f.notes),
        )

    return key


@dataclass(frozen=True)
class SeriesLedger:
    """Ordered episodes and their continuity facts for one series."""

    series_id: str
    episodes: tuple[str, ...] = ()
    facts: tuple[ContinuityFact, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "episodes": list(self.episodes),
            "facts": [f.to_dict() for f in self.facts],
            "ledger_version": SERIES_LEDGER_VERSION,
            "series_id": self.series_id,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "SeriesLedger":
        """Rebuild a SeriesLedger from to_dict output (raises SeriesContinuityError)."""
        if not isinstance(data, Mapping):
            raise SeriesContinuityError(f"ledger must be a mapping, got {type(data).__name__}")
        if not all(isinstance(k, str) for k in data):
            raise SeriesContinuityError("ledger keys must be strings")
        unknown = sorted(set(data) - _LEDGER_KEYS)
        if unknown:
            raise SeriesContinuityError(f"ledger has unknown keys: {', '.join(unknown)}")
        version = data.get("ledger_version", SERIES_LEDGER_VERSION)
        if version != SERIES_LEDGER_VERSION:
            raise SeriesContinuityError(f"ledger_version must be {SERIES_LEDGER_VERSION!r}")
        problem = _id_problem(data.get("series_id"))
        if problem:
            raise SeriesContinuityError(f"series_id {problem}")
        episodes = data.get("episodes", [])
        if not isinstance(episodes, list):
            raise SeriesContinuityError("episodes must be a list")
        for idx, ep in enumerate(episodes):
            problem = _id_problem(ep)
            if problem:
                raise SeriesContinuityError(f"episodes[{idx}] {problem}")
        raw_facts = data.get("facts", [])
        if not isinstance(raw_facts, list):
            raise SeriesContinuityError("facts must be a list")
        facts: list[ContinuityFact] = []
        for idx, raw in enumerate(raw_facts):
            fact = ContinuityFact.from_dict(raw)
            _require_valid_fact(fact, f"facts[{idx}]")
            facts.append(fact)
        return cls(series_id=data["series_id"], episodes=tuple(episodes), facts=tuple(facts))


def new_series_ledger(series_id: str) -> SeriesLedger:
    """Create an empty, validated SeriesLedger."""
    problem = _id_problem(series_id)
    if problem:
        raise SeriesContinuityError(f"series_id {problem}")
    return SeriesLedger(series_id=series_id)


def _coerce_ledger(ledger: Any) -> SeriesLedger:
    if isinstance(ledger, SeriesLedger):
        return ledger
    if isinstance(ledger, Mapping):
        return SeriesLedger.from_dict(ledger)
    raise SeriesContinuityError(f"ledger must be a SeriesLedger or mapping, got {type(ledger).__name__}")


def _ledger_structure_errors(ledger: SeriesLedger) -> list[str]:
    errs: list[str] = []
    problem = _id_problem(ledger.series_id)
    if problem:
        errs.append(f"series_id {problem}")
    if not isinstance(ledger.episodes, tuple):
        errs.append("episodes must be a tuple")
        return errs
    seen: set[str] = set()
    prev: str | None = None
    for idx, ep in enumerate(ledger.episodes):
        problem = _id_problem(ep)
        if problem:
            errs.append(f"episodes[{idx}] {problem}")
            continue
        if ep in seen:
            errs.append(f"episodes[{idx}]: duplicate episode_id {ep!r}")
        elif prev is not None and _natural_key(ep) <= _natural_key(prev):
            errs.append(f"episodes[{idx}]: episode_id {ep!r} is not after {prev!r}")
        seen.add(ep)
        prev = ep
    if not isinstance(ledger.facts, tuple):
        errs.append("facts must be a tuple")
        return errs
    for idx, fact in enumerate(ledger.facts):
        errs.extend(_fact_errors(fact, f"facts[{idx}]"))
    return errs


def record_episode_state(
    ledger: SeriesLedger | Mapping[str, Any],
    episode_id: str,
    facts: Iterable[ContinuityFact | Mapping[str, Any]],
) -> SeriesLedger:
    """Return a new SeriesLedger with episode_id and its facts recorded.

    episode_id must be new (unique) and sort after the last recorded episode in natural
    order (monotonic). Each fact may be a ContinuityFact or mapping; a fact without
    'episode_id' takes episode_id, and a fact naming a different episode is rejected.
    The input ledger is never modified. Raises SeriesContinuityError on invalid input.
    """
    base = _coerce_ledger(ledger)
    problems = _ledger_structure_errors(base)
    if problems:
        raise SeriesContinuityError("invalid ledger: " + "; ".join(problems))
    problem = _id_problem(episode_id)
    if problem:
        raise SeriesContinuityError(f"episode_id {problem}")
    if episode_id in base.episodes:
        raise SeriesContinuityError(f"episode_id {episode_id!r} is already recorded")
    if base.episodes:
        last = base.episodes[-1]
        if _natural_key(episode_id) <= _natural_key(last):
            raise SeriesContinuityError(
                f"episode_id {episode_id!r} must come after the last recorded episode {last!r}"
            )
    if isinstance(facts, (str, bytes, Mapping)) or not isinstance(facts, Iterable):
        raise SeriesContinuityError("facts must be an iterable of ContinuityFact or mappings")
    new_facts: list[ContinuityFact] = []
    for idx, raw in enumerate(facts):
        fact = ContinuityFact.from_dict(raw, default_episode_id=episode_id)
        _require_valid_fact(fact, f"facts[{idx}]")
        if fact.episode_id != episode_id:
            raise SeriesContinuityError(
                f"facts[{idx}]: episode_id {fact.episode_id!r} does not match {episode_id!r}"
            )
        new_facts.append(fact)
    episodes = base.episodes + (episode_id,)
    positions = _episode_positions(episodes)
    merged = tuple(sorted(base.facts + tuple(new_facts), key=_fact_sort_key(positions)))
    return SeriesLedger(series_id=base.series_id, episodes=episodes, facts=merged)


@dataclass(frozen=True)
class ContinuityFinding:
    """One audit finding."""

    code: str
    severity: str
    message: str
    entity_id: str = ""
    attribute: str = ""
    episode_id: str = ""
    shot_id: str = ""
    expected: Any = None
    observed: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attribute": self.attribute,
            "code": self.code,
            "entity_id": self.entity_id,
            "episode_id": self.episode_id,
            "expected": self.expected,
            "message": self.message,
            "observed": self.observed,
            "severity": self.severity,
            "shot_id": self.shot_id,
        }


@dataclass(frozen=True)
class ContinuityAuditReport:
    """Structured, deterministic result of audit_series_continuity."""

    series_id: str
    passed: bool
    findings: tuple[ContinuityFinding, ...]
    episodes_checked: int
    facts_checked: int

    def to_dict(self) -> dict[str, Any]:
        counts = {code: 0 for code in FINDING_CODES}
        for f in self.findings:
            if f.code in counts:
                counts[f.code] += 1
        return {
            "counts": counts,
            "episodes_checked": self.episodes_checked,
            "facts_checked": self.facts_checked,
            "findings": [f.to_dict() for f in self.findings],
            "passed": self.passed,
            "series_id": self.series_id,
        }


@dataclass(frozen=True)
class _State:
    """All facts for one (entity, attribute) at one timeline position."""

    position: tuple[int, tuple[tuple[int, int, str], ...], str]
    episode_id: str
    shot_id: str
    facts: tuple[ContinuityFact, ...]

    @property
    def values(self) -> list[Any]:
        out: list[Any] = []
        for f in self.facts:
            if not any(_same_value(f.value, v) for v in out):
                out.append(f.value)
        return sorted(out, key=_value_key)

    @property
    def explained(self) -> bool:
        return any(f.notes.strip() for f in self.facts)


def _show(values: list[Any]) -> str:
    return ", ".join(json.dumps(v, ensure_ascii=False) for v in values)


def audit_series_continuity(ledger: SeriesLedger | Mapping[str, Any]) -> ContinuityAuditReport:
    """Audit a SeriesLedger for continuity problems. Never raises for ledger content.

    A ledger of the wrong type raises SeriesContinuityError; structural problems inside a
    ledger (bad ids, duplicate or non-monotonic episodes, facts for unrecorded episodes)
    are reported as error findings.
    """
    base = _coerce_ledger(ledger)
    findings: list[tuple[tuple[Any, ...], ContinuityFinding]] = []
    code_rank = {code: i for i, code in enumerate(FINDING_CODES)}

    def add(finding: ContinuityFinding, pos: tuple[Any, ...] = ()) -> None:
        findings.append(((code_rank.get(finding.code, len(code_rank)),) + pos + (finding.message,), finding))

    episodes = base.episodes if isinstance(base.episodes, tuple) else ()
    facts = base.facts if isinstance(base.facts, tuple) else ()
    positions = _episode_positions(tuple(e for e in episodes if isinstance(e, str)))

    for err in _ledger_structure_errors(base):
        code = "invalid_episode_tracking" if err.startswith(("episodes", "series_id")) else "unknown_episode"
        add(ContinuityFinding(code=code, severity="error", message=err))

    groups: dict[tuple[str, str], dict[tuple[int, tuple[tuple[int, int, str], ...], str], list[ContinuityFact]]] = {}
    for idx, fact in enumerate(facts):
        if _fact_errors(fact, f"facts[{idx}]"):
            continue
        if fact.episode_id not in positions:
            add(
                ContinuityFinding(
                    code="unknown_episode",
                    severity="error",
                    message=f"facts[{idx}]: episode_id {fact.episode_id!r} is not a recorded episode",
                    entity_id=fact.entity_id,
                    attribute=fact.attribute,
                    episode_id=fact.episode_id,
                    shot_id=fact.shot_id,
                )
            )
            continue
        pos = (positions[fact.episode_id], _natural_key(fact.shot_id), fact.shot_id)
        groups.setdefault((fact.entity_id, fact.attribute), {}).setdefault(pos, []).append(fact)

    for entity_id, attribute in sorted(groups):
        timeline = [
            _State(
                position=pos,
                episode_id=episodes[pos[0]],
                shot_id=pos[2],
                facts=tuple(sorted(items, key=lambda f: (_value_key(f.value), f.locked, f.notes))),
            )
            for pos, items in sorted(groups[(entity_id, attribute)].items())
        ]
        where = f"entity {entity_id!r} attribute {attribute!r}"

        for state in timeline:
            values = state.values
            if len(values) > 1:
                add(
                    ContinuityFinding(
                        code="same_shot_conflict",
                        severity="error",
                        message=(
                            f"{where}: conflicting values [{_show(values)}] in episode "
                            f"{state.episode_id!r} shot {state.shot_id!r}"
                        ),
                        entity_id=entity_id,
                        attribute=attribute,
                        episode_id=state.episode_id,
                        shot_id=state.shot_id,
                        expected=values[0],
                        observed=values[1],
                    ),
                    state.position,
                )

        locks: list[tuple[tuple[Any, ...], ContinuityFact]] = [
            (s.position, f) for s in timeline for f in s.facts if f.locked
        ]
        reported_locked: set[tuple[Any, ...]] = set()
        for lock_pos, lock in locks:
            for state in timeline:
                for f in state.facts:
                    if _same_value(f.value, lock.value):
                        continue
                    key = (state.position, _value_key(f.value), _value_key(lock.value))
                    if key in reported_locked:
                        continue
                    reported_locked.add(key)
                    lock_state_ep = episodes[lock_pos[0]]
                    add(
                        ContinuityFinding(
                            code="locked_fact_violation",
                            severity="error",
                            message=(
                                f"{where}: value {json.dumps(f.value, ensure_ascii=False)} in episode "
                                f"{state.episode_id!r} shot {state.shot_id!r} contradicts locked value "
                                f"{json.dumps(lock.value, ensure_ascii=False)} from episode "
                                f"{lock_state_ep!r} shot {lock_pos[2]!r}"
                            ),
                            entity_id=entity_id,
                            attribute=attribute,
                            episode_id=state.episode_id,
                            shot_id=state.shot_id,
                            expected=lock.value,
                            observed=f.value,
                        ),
                        state.position,
                    )

        prev: _State | None = None
        for state in timeline:
            if prev is not None:
                pv, cv = prev.values, state.values
                changed = len(pv) == 1 and len(cv) == 1 and not _same_value(pv[0], cv[0])
                if changed and not state.explained:
                    add(
                        ContinuityFinding(
                            code="unexplained_state_flip",
                            severity="error",
                            message=(
                                f"{where}: changed from {json.dumps(pv[0], ensure_ascii=False)} to "
                                f"{json.dumps(cv[0], ensure_ascii=False)} at episode "
                                f"{state.episode_id!r} shot {state.shot_id!r} without explanatory notes"
                            ),
                            entity_id=entity_id,
                            attribute=attribute,
                            episode_id=state.episode_id,
                            shot_id=state.shot_id,
                            expected=pv[0],
                            observed=cv[0],
                        ),
                        state.position,
                    )
            prev = state

    ordered = tuple(f for _, f in sorted(findings, key=lambda item: item[0]))
    series_id = base.series_id if isinstance(base.series_id, str) else ""
    return ContinuityAuditReport(
        series_id=series_id,
        passed=not any(f.severity == "error" for f in ordered),
        findings=ordered,
        episodes_checked=len(episodes),
        facts_checked=len(facts),
    )


def series_ledger_to_json(ledger: SeriesLedger | Mapping[str, Any]) -> str:
    """Serialise a structurally valid ledger to deterministic JSON text (trailing newline)."""
    base = _coerce_ledger(ledger)
    problems = _ledger_structure_errors(base)
    if problems:
        raise SeriesContinuityError("invalid ledger: " + "; ".join(problems))
    return json.dumps(base.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# Keep new_series_ledger exported alongside the required symbols.
__all__.append("new_series_ledger")
__all__.sort()
