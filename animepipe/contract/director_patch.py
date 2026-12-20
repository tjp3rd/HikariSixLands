"""Director-revision patch applier for ShotContract documents.

A :class:`DirectorRevision` is a typed, structured set of director changes for one
shot: timing deltas, camera speed adjustments, a grade shift, hold extensions and
structured prompt / note amendments. :func:`apply_director_revision` applies it to a
deep copy of a `ShotContract`, re-validates the result with the `ValidationGate`,
and returns the schema-valid `ShotContract` vNext together with a deterministic
audit log.

Design notes:

* The `ShotContract` schema sets `additionalProperties: false`, so director notes
  cannot be stored inside the contract. Note amendments are therefore recorded in
  the audit log only; the vNext contract never gains undeclared keys.
* Camera speed is represented by the only schema-declared camera travel field,
  `puppet.camera_pan_px` (a number, or a 2-item `[x, y]` pair). The travel is
  scaled by `camera_speed_factor`.
* Hold extensions add time to `duration_s` and, optionally, frames to
  `post.hit_stop.hold_frames` (schema range 2..3) or seconds to
  `puppet.blink_hold_s`.
* Grade shifts set `post.grade` (`elden_dark_fantasy` or `none`).
* Prompt amendments edit `blueprint.prompt` (replace, append, prepend, remove).

Guarantees: pure offline, deterministic, no network access, inputs never mutated,
and any revision that would produce an invalid `ShotContract` is rejected with
:class:`DirectorPatchError` (fail closed, no partial result).

Canonical terms only: ShotContract, AssetPack, PuppetRoute, BlueprintRoute,
ControlPass, HeroFrame, BeatSheet, Skinning, SkinProvider, PostRecipe,
ValidationGate, Keeper.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from animepipe.contract.validation_gate import ValidationGate

__all__ = [
    "CADENCE_VALUES",
    "CAMERA_PAN_PATH",
    "DirectorPatchError",
    "DirectorPatchResult",
    "DirectorRevision",
    "GRADE_VALUES",
    "NOTE_CATEGORIES",
    "NoteAmendment",
    "PROMPT_MODES",
    "PromptAmendment",
    "apply_director_revision",
    "apply_director_revisions",
    "canonical_contract_json",
    "contract_fingerprint",
    "parse_director_revision",
]

GRADE_VALUES: tuple[str, ...] = ("elden_dark_fantasy", "none")
CADENCE_VALUES: tuple[str, ...] = ("on_1s", "on_2s", "on_3s")
PROMPT_MODES: tuple[str, ...] = ("replace", "append", "prepend", "remove")
NOTE_CATEGORIES: tuple[str, ...] = ("general", "timing", "camera", "grade", "hold", "prompt")
CAMERA_PAN_PATH = "puppet.camera_pan_px"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_DURATION_S = 15.0
_HIT_STOP_MIN_FRAMES = 2
_HIT_STOP_MAX_FRAMES = 3
_ROUND_DIGITS = 6

_REVISION_KEYS = frozenset(
    {
        "revision_id",
        "shot_id",
        "duration_delta_s",
        "cadence",
        "camera_speed_factor",
        "grade",
        "hold_extension_s",
        "hit_stop_hold_frames_delta",
        "blink_hold_delta_s",
        "prompt_amendment",
        "note_amendments",
        "reason",
    }
)
_PROMPT_KEYS = frozenset({"mode", "text", "separator"})
_NOTE_KEYS = frozenset({"note_id", "text", "category"})


class DirectorPatchError(ValueError):
    """Raised when a director revision is malformed or would yield an invalid ShotContract."""


# --------------------------------------------------------------------------- typed model
def _check_id(name: str, value: Any) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise DirectorPatchError(f"{name} must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$, got {value!r}")
    return value


def _check_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DirectorPatchError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise DirectorPatchError(f"{name} must be finite, got {value!r}")
    return fvalue


def _check_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DirectorPatchError(f"{name} must be an integer, got {value!r}")
    return value


def _check_choice(name: str, value: Any, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise DirectorPatchError(f"{name} must be one of {list(choices)}, got {value!r}")
    return value


@dataclass(frozen=True)
class PromptAmendment:
    """Structured edit of `blueprint.prompt`.

    * `replace`: set the prompt to `text`.
    * `append`: add `separator + text` after the current prompt (or just `text` if empty).
    * `prepend`: add `text + separator` before the current prompt (or just `text` if empty).
    * `remove`: delete every occurrence of the non-empty `text` from the current prompt.
    """

    mode: str
    text: str
    separator: str = " "

    def __post_init__(self) -> None:
        _check_choice("prompt_amendment.mode", self.mode, PROMPT_MODES)
        if not isinstance(self.text, str):
            raise DirectorPatchError(f"prompt_amendment.text must be a string, got {self.text!r}")
        if not isinstance(self.separator, str):
            raise DirectorPatchError(f"prompt_amendment.separator must be a string, got {self.separator!r}")
        if self.mode == "remove" and not self.text:
            raise DirectorPatchError("prompt_amendment.text must be non-empty for mode 'remove'")

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "text": self.text, "separator": self.separator}


@dataclass(frozen=True)
class NoteAmendment:
    """Structured director note; recorded in the audit log (never written into the ShotContract)."""

    note_id: str
    text: str
    category: str = "general"

    def __post_init__(self) -> None:
        _check_id("note_amendment.note_id", self.note_id)
        if not isinstance(self.text, str) or not self.text.strip():
            raise DirectorPatchError(f"note_amendment.text must be a non-empty string, got {self.text!r}")
        _check_choice("note_amendment.category", self.category, NOTE_CATEGORIES)

    def to_dict(self) -> dict[str, Any]:
        return {"note_id": self.note_id, "text": self.text, "category": self.category}


@dataclass(frozen=True)
class DirectorRevision:
    """Typed set of director changes addressed to one shot (`shot_id`)."""

    revision_id: str
    shot_id: str
    duration_delta_s: float | None = None
    cadence: str | None = None
    camera_speed_factor: float | None = None
    grade: str | None = None
    hold_extension_s: float | None = None
    hit_stop_hold_frames_delta: int | None = None
    blink_hold_delta_s: float | None = None
    prompt_amendment: PromptAmendment | None = None
    note_amendments: tuple[NoteAmendment, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        _check_id("revision_id", self.revision_id)
        _check_id("shot_id", self.shot_id)
        if self.duration_delta_s is not None:
            object.__setattr__(self, "duration_delta_s", _check_number("duration_delta_s", self.duration_delta_s))
        if self.cadence is not None:
            _check_choice("cadence", self.cadence, CADENCE_VALUES)
        if self.camera_speed_factor is not None:
            factor = _check_number("camera_speed_factor", self.camera_speed_factor)
            if factor <= 0:
                raise DirectorPatchError(f"camera_speed_factor must be > 0, got {self.camera_speed_factor!r}")
            object.__setattr__(self, "camera_speed_factor", factor)
        if self.grade is not None:
            _check_choice("grade", self.grade, GRADE_VALUES)
        if self.hold_extension_s is not None:
            ext = _check_number("hold_extension_s", self.hold_extension_s)
            if ext < 0:
                raise DirectorPatchError(f"hold_extension_s must be >= 0, got {self.hold_extension_s!r}")
            object.__setattr__(self, "hold_extension_s", ext)
        if self.hit_stop_hold_frames_delta is not None:
            _check_int("hit_stop_hold_frames_delta", self.hit_stop_hold_frames_delta)
        if self.blink_hold_delta_s is not None:
            object.__setattr__(self, "blink_hold_delta_s", _check_number("blink_hold_delta_s", self.blink_hold_delta_s))
        if self.prompt_amendment is not None and not isinstance(self.prompt_amendment, PromptAmendment):
            raise DirectorPatchError("prompt_amendment must be a PromptAmendment")
        notes = self.note_amendments
        if isinstance(notes, (str, bytes)) or not isinstance(notes, Sequence):
            raise DirectorPatchError("note_amendments must be a sequence of NoteAmendment")
        notes = tuple(notes)
        seen: set[str] = set()
        for note in notes:
            if not isinstance(note, NoteAmendment):
                raise DirectorPatchError("note_amendments entries must be NoteAmendment")
            if note.note_id in seen:
                raise DirectorPatchError(f"duplicate note_id {note.note_id!r} in note_amendments")
            seen.add(note.note_id)
        object.__setattr__(self, "note_amendments", notes)
        if not isinstance(self.reason, str):
            raise DirectorPatchError(f"reason must be a string, got {self.reason!r}")
        if not self.has_changes():
            raise DirectorPatchError(f"revision {self.revision_id!r} declares no changes")

    def has_changes(self) -> bool:
        return any(
            value is not None
            for value in (
                self.duration_delta_s,
                self.cadence,
                self.camera_speed_factor,
                self.grade,
                self.hold_extension_s,
                self.hit_stop_hold_frames_delta,
                self.blink_hold_delta_s,
                self.prompt_amendment,
            )
        ) or bool(self.note_amendments)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"revision_id": self.revision_id, "shot_id": self.shot_id}
        for name in (
            "duration_delta_s",
            "cadence",
            "camera_speed_factor",
            "grade",
            "hold_extension_s",
            "hit_stop_hold_frames_delta",
            "blink_hold_delta_s",
        ):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.prompt_amendment is not None:
            out["prompt_amendment"] = self.prompt_amendment.to_dict()
        if self.note_amendments:
            out["note_amendments"] = [n.to_dict() for n in self.note_amendments]
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class DirectorPatchResult:
    """Schema-valid ShotContract vNext plus its deterministic audit log."""

    contract: dict[str, Any]
    audit_log: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"contract": copy.deepcopy(self.contract), "audit_log": copy.deepcopy(self.audit_log)}


# --------------------------------------------------------------------------- parsing
def _reject_unknown(where: str, data: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(str(k) for k in data if k not in allowed)
    if unknown:
        raise DirectorPatchError(f"{where}: unknown key(s) {unknown}")


def parse_director_revision(data: Mapping[str, Any]) -> DirectorRevision:
    """Build a :class:`DirectorRevision` from a JSON-style mapping (strict: unknown keys fail)."""
    if not isinstance(data, Mapping):
        raise DirectorPatchError(f"director revision must be an object, got {type(data).__name__}")
    _reject_unknown("director revision", data, _REVISION_KEYS)
    for key in ("revision_id", "shot_id"):
        if key not in data:
            raise DirectorPatchError(f"director revision is missing required key {key!r}")

    prompt: PromptAmendment | None = None
    if data.get("prompt_amendment") is not None:
        raw = data["prompt_amendment"]
        if not isinstance(raw, Mapping):
            raise DirectorPatchError("prompt_amendment must be an object")
        _reject_unknown("prompt_amendment", raw, _PROMPT_KEYS)
        if "mode" not in raw or "text" not in raw:
            raise DirectorPatchError("prompt_amendment requires 'mode' and 'text'")
        prompt = PromptAmendment(mode=raw["mode"], text=raw["text"], separator=raw.get("separator", " "))

    notes: list[NoteAmendment] = []
    raw_notes = data.get("note_amendments")
    if raw_notes is not None:
        if isinstance(raw_notes, (str, bytes)) or not isinstance(raw_notes, Sequence):
            raise DirectorPatchError("note_amendments must be a list")
        for i, raw_note in enumerate(raw_notes):
            if not isinstance(raw_note, Mapping):
                raise DirectorPatchError(f"note_amendments[{i}] must be an object")
            _reject_unknown(f"note_amendments[{i}]", raw_note, _NOTE_KEYS)
            if "note_id" not in raw_note or "text" not in raw_note:
                raise DirectorPatchError(f"note_amendments[{i}] requires 'note_id' and 'text'")
            notes.append(
                NoteAmendment(
                    note_id=raw_note["note_id"],
                    text=raw_note["text"],
                    category=raw_note.get("category", "general"),
                )
            )

    kwargs: dict[str, Any] = {}
    for key in (
        "duration_delta_s",
        "cadence",
        "camera_speed_factor",
        "grade",
        "hold_extension_s",
        "hit_stop_hold_frames_delta",
        "blink_hold_delta_s",
        "reason",
    ):
        if key in data and data[key] is not None:
            kwargs[key] = data[key]
    return DirectorRevision(
        revision_id=data["revision_id"],
        shot_id=data["shot_id"],
        prompt_amendment=prompt,
        note_amendments=tuple(notes),
        **kwargs,
    )


# --------------------------------------------------------------------------- helpers
def canonical_contract_json(contract: Mapping[str, Any]) -> str:
    """Deterministic JSON text for a contract (sorted keys, compact separators)."""
    return json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def contract_fingerprint(contract: Mapping[str, Any]) -> str:
    """SHA-256 hex digest of :func:`canonical_contract_json`."""
    return hashlib.sha256(canonical_contract_json(contract).encode("utf-8")).hexdigest()


def _tidy(value: float) -> float | int:
    rounded = round(float(value), _ROUND_DIGITS)
    if rounded == int(rounded) and abs(rounded) < 2**53:
        return int(rounded)
    return rounded


def _entry(op: str, path: str, before: Any, after: Any, detail: str) -> dict[str, Any]:
    return {
        "op": op,
        "path": path,
        "before": copy.deepcopy(before),
        "after": copy.deepcopy(after),
        "changed": before != after,
        "detail": detail,
    }


def _validate(contract: dict[str, Any], label: str) -> None:
    result = ValidationGate().validate_shot_contract(contract)
    if not result.passed:
        raise DirectorPatchError(f"{label} ShotContract failed ValidationGate: " + "; ".join(result.errors))


def _amend_prompt(current: str, amendment: PromptAmendment) -> str:
    if amendment.mode == "replace":
        return amendment.text
    if amendment.mode == "append":
        return amendment.text if not current else current + amendment.separator + amendment.text
    if amendment.mode == "prepend":
        return amendment.text if not current else amendment.text + amendment.separator + current
    if amendment.text not in current:
        raise DirectorPatchError(f"prompt_amendment remove: {amendment.text!r} not found in blueprint.prompt")
    return current.replace(amendment.text, "")


# --------------------------------------------------------------------------- applier
def apply_director_revision(
    contract: Mapping[str, Any],
    revision: DirectorRevision | Mapping[str, Any],
) -> DirectorPatchResult:
    """Apply one director revision and return the validated ShotContract vNext + audit log.

    The input `contract` is never mutated. Raises :class:`DirectorPatchError` when the
    source contract is invalid, the revision targets another `shot_id`, an operation
    cannot be applied to this contract, or the patched contract fails the ValidationGate.
    """
    if not isinstance(contract, Mapping):
        raise DirectorPatchError(f"contract must be a mapping, got {type(contract).__name__}")
    if isinstance(revision, Mapping):
        revision = parse_director_revision(revision)
    if not isinstance(revision, DirectorRevision):
        raise DirectorPatchError("revision must be a DirectorRevision or mapping")

    source = copy.deepcopy(dict(contract))
    _validate(source, "source")
    if source["shot_id"] != revision.shot_id:
        raise DirectorPatchError(
            f"revision {revision.revision_id!r} targets shot_id {revision.shot_id!r}, "
            f"but contract shot_id is {source['shot_id']!r}"
        )

    patched = copy.deepcopy(source)
    ops: list[dict[str, Any]] = []

    # 1. Timing delta (+ hold extension) on duration_s, applied together.
    if revision.duration_delta_s is not None or revision.hold_extension_s is not None:
        before = patched["duration_s"]
        delta = revision.duration_delta_s or 0.0
        hold = revision.hold_extension_s or 0.0
        after_f = float(before) + delta + hold
        if not (0 < after_f <= _MAX_DURATION_S):
            raise DirectorPatchError(
                f"duration_s would become {after_f} (timing delta {delta}, hold extension {hold}); "
                f"must be > 0 and <= {_MAX_DURATION_S:g}"
            )
        patched["duration_s"] = _tidy(after_f)
        if revision.duration_delta_s is not None:
            ops.append(
                _entry("timing_delta", "duration_s", before, _tidy(float(before) + delta), f"duration_delta_s={delta}")
            )
        if revision.hold_extension_s is not None:
            mid = _tidy(float(before) + delta)
            ops.append(_entry("hold_extension", "duration_s", mid, patched["duration_s"], f"hold_extension_s={hold}"))

    # 2. Cadence timing change.
    if revision.cadence is not None:
        before = patched["cadence"]
        patched["cadence"] = revision.cadence
        ops.append(_entry("timing_cadence", "cadence", before, revision.cadence, "cadence set"))

    # 3. Hold extension on post.hit_stop.hold_frames.
    if revision.hit_stop_hold_frames_delta is not None:
        post = patched.get("post")
        hit_stop = post.get("hit_stop") if isinstance(post, dict) else None
        if not isinstance(hit_stop, dict):
            raise DirectorPatchError("hit_stop_hold_frames_delta requires an existing post.hit_stop object")
        before = hit_stop["hold_frames"]
        after = int(before) + revision.hit_stop_hold_frames_delta
        if not (_HIT_STOP_MIN_FRAMES <= after <= _HIT_STOP_MAX_FRAMES):
            raise DirectorPatchError(
                f"post.hit_stop.hold_frames would become {after}; must stay within "
                f"[{_HIT_STOP_MIN_FRAMES}, {_HIT_STOP_MAX_FRAMES}]"
            )
        hit_stop["hold_frames"] = after
        ops.append(
            _entry(
                "hold_extension",
                "post.hit_stop.hold_frames",
                before,
                after,
                f"hit_stop_hold_frames_delta={revision.hit_stop_hold_frames_delta}",
            )
        )

    # 4. Hold extension on puppet.blink_hold_s.
    if revision.blink_hold_delta_s is not None:
        puppet = patched.get("puppet")
        if not isinstance(puppet, dict) or "blink_hold_s" not in puppet:
            raise DirectorPatchError("blink_hold_delta_s requires an existing puppet.blink_hold_s")
        before = puppet["blink_hold_s"]
        after_f = float(before) + revision.blink_hold_delta_s
        if after_f <= 0:
            raise DirectorPatchError(f"puppet.blink_hold_s would become {after_f}; must be > 0")
        puppet["blink_hold_s"] = _tidy(after_f)
        ops.append(
            _entry("hold_extension", "puppet.blink_hold_s", before, puppet["blink_hold_s"],
                   f"blink_hold_delta_s={revision.blink_hold_delta_s}")
        )

    # 5. Camera speed: scale puppet.camera_pan_px.
    if revision.camera_speed_factor is not None:
        puppet = patched.get("puppet")
        if not isinstance(puppet, dict) or "camera_pan_px" not in puppet:
            raise DirectorPatchError(f"camera_speed_factor requires an existing {CAMERA_PAN_PATH}")
        before = puppet["camera_pan_px"]
        factor = revision.camera_speed_factor
        if isinstance(before, list):
            puppet["camera_pan_px"] = [_tidy(float(v) * factor) for v in before]
        else:
            puppet["camera_pan_px"] = _tidy(float(before) * factor)
        ops.append(_entry("camera_speed", CAMERA_PAN_PATH, before, puppet["camera_pan_px"], f"factor={factor}"))

    # 6. Grade shift.
    if revision.grade is not None:
        before = patched["post"]["grade"]
        patched["post"]["grade"] = revision.grade
        ops.append(_entry("grade_shift", "post.grade", before, revision.grade, "grade set"))

    # 7. Prompt amendment.
    if revision.prompt_amendment is not None:
        blueprint = patched.get("blueprint")
        if not isinstance(blueprint, dict):
            raise DirectorPatchError("prompt_amendment requires a blueprint block (BlueprintRoute)")
        before = blueprint.get("prompt", "")
        if not isinstance(before, str):
            raise DirectorPatchError("blueprint.prompt must be a string")
        blueprint["prompt"] = _amend_prompt(before, revision.prompt_amendment)
        ops.append(
            _entry("prompt_amendment", "blueprint.prompt", before, blueprint["prompt"],
                   f"mode={revision.prompt_amendment.mode}")
        )

    # 8. Note amendments: audit log only.
    notes = [n.to_dict() for n in revision.note_amendments]
    for note in revision.note_amendments:
        ops.append(_entry("note_amendment", "audit_log.notes", None, note.to_dict(), f"note_id={note.note_id}"))

    _validate(patched, "patched")

    audit_log: dict[str, Any] = {
        "audit_kind": "director_revision",
        "revision_id": revision.revision_id,
        "shot_id": revision.shot_id,
        "revision": revision.to_dict(),
        "source_sha256": contract_fingerprint(source),
        "result_sha256": contract_fingerprint(patched),
        "changed": patched != source,
        "operations": [dict(op, index=i) for i, op in enumerate(ops)],
        "notes": notes,
        "reason": revision.reason,
    }
    return DirectorPatchResult(contract=patched, audit_log=audit_log)


def apply_director_revisions(
    contract: Mapping[str, Any],
    revisions: Sequence[DirectorRevision | Mapping[str, Any]],
) -> DirectorPatchResult:
    """Apply revisions in order; return the final vNext and a combined audit log.

    Each step is validated. Duplicate `revision_id`s are rejected. The combined log
    lists every step's log under `steps` in application order.
    """
    if isinstance(revisions, (str, bytes)) or not isinstance(revisions, Sequence):
        raise DirectorPatchError("revisions must be a sequence")
    source = copy.deepcopy(dict(contract)) if isinstance(contract, Mapping) else contract
    current: Any = source
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for revision in revisions:
        result = apply_director_revision(current, revision)
        rid = str(result.audit_log["revision_id"])
        if rid in seen:
            raise DirectorPatchError(f"duplicate revision_id {rid!r} in revisions")
        seen.add(rid)
        steps.append(result.audit_log)
        current = result.contract
    if not isinstance(current, dict):
        raise DirectorPatchError(f"contract must be a mapping, got {type(contract).__name__}")
    if not steps:
        _validate(current, "source")
    audit_log = {
        "audit_kind": "director_revision_sequence",
        "shot_id": current["shot_id"],
        "source_sha256": contract_fingerprint(current if not steps else source),
        "result_sha256": contract_fingerprint(current),
        "changed": current != source,
        "steps": steps,
    }
    return DirectorPatchResult(contract=current, audit_log=audit_log)
