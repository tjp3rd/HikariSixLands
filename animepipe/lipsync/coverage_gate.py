"""Dictionary-coverage gate for lip sync timing (PLAN-v3 section 4.3).

Every lyric word must be covered by the base dictionary or by a pronunciation
override before any alignment runs. A missing word stops the run with an error
that names every missing word. Word normalization, override precedence and the
digit rule are those of ``animepipe/lipsync/pronunciation.py``: an
occurrence-specific override wins over a global override, which wins over the
base dictionary, and a word containing digits needs an override.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.pronunciation import (
    Dictionary,
    LyricSegment,
    LyricSegments,
    PronunciationOverrides,
    load_lyric_segments,
    load_pronunciation_overrides,
    normalize_lyrics,
    parse_dictionary,
    validate_override_targets,
)
from animepipe.lipsync.track import LipSyncTrackError, phoneme_to_rhubarb


class CoverageError(LipSyncTrackError):
    """One or more lyric words have no pronunciation."""

    def __init__(self, missing: Sequence[str], message: str) -> None:
        self.missing = tuple(missing)
        super().__init__(message)


@dataclass(frozen=True)
class WordPronunciation:
    segment_id: str
    word_index: int
    word: str
    phonemes: tuple[str, ...]
    source: str  # "override_occurrence" | "override_global" | "dictionary"

    @property
    def shapes(self) -> tuple[str, ...]:
        return tuple(phoneme_to_rhubarb(p) for p in self.phonemes)


def load_base_dictionary(path: str | Path | None) -> dict[str, tuple[str, ...]] | None:
    """Read a HubertFA-format dictionary file (word<TAB>phonemes) or return None."""
    if path is None:
        return None
    source = Path(path)
    try:
        if source.is_symlink() or not source.is_file():
            raise LipSyncTrackError(f"{source.name}: expected a regular dictionary file")
        if source.stat().st_size > j.DEFAULT_MAX_BYTES:
            raise LipSyncTrackError(
                f"{source.name}: dictionary exceeds the {j.DEFAULT_MAX_BYTES}-byte limit"
            )
        text = source.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise LipSyncTrackError(f"{source.name}: dictionary is not valid UTF-8") from exc
    except OSError as exc:
        raise LipSyncTrackError(
            f"{source.name}: cannot read dictionary: {exc.strerror or exc}"
        ) from exc
    try:
        return parse_dictionary(text)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc


def _base(base: Dictionary | None) -> dict[str, tuple[str, ...]]:
    if base is None:
        return {}
    if not isinstance(base, Mapping):
        raise LipSyncTrackError("Base dictionary must be a mapping of words to phonemes")
    # Re-normalize through the pronunciation module's own rules by rendering.
    from animepipe.lipsync.pronunciation import PronunciationOverrides as _PO
    from animepipe.lipsync.pronunciation import render_global_dictionary

    try:
        text = render_global_dictionary(_PO("dictionary", ()), base)
        return parse_dictionary(text) if text else {}
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc


def resolve_words(
    segments: LyricSegments,
    overrides: PronunciationOverrides | None = None,
    base_dictionary: Dictionary | None = None,
    *,
    speaker_id: str | None = None,
) -> tuple[WordPronunciation, ...]:
    """Resolve every lyric word, or raise CoverageError naming the missing words."""
    if not isinstance(segments, LyricSegments):
        raise LipSyncTrackError("segments: expected LyricSegments")
    if overrides is not None and not isinstance(overrides, PronunciationOverrides):
        raise LipSyncTrackError("overrides: expected PronunciationOverrides")
    base = _base(base_dictionary)
    if overrides is not None:
        try:
            validate_override_targets(segments, overrides)
        except j.LipsyncDataError as exc:
            raise LipSyncTrackError(str(exc)) from exc
    globals_: dict[str, tuple[str, ...]] = {}
    local: dict[tuple[str, int], tuple[str, ...]] = {}
    if overrides is not None:
        for item in overrides.overrides:
            if item.segment_id is None:
                globals_[item.word] = item.phonemes
            else:
                local[(item.segment_id, int(item.word_index or 0))] = item.phonemes
    resolved: list[WordPronunciation] = []
    missing: list[str] = []
    missing_where: list[str] = []
    matched_segments = 0
    for segment in segments.segments:
        if speaker_id is not None and segment.speaker_id != speaker_id:
            continue
        matched_segments += 1
        try:
            words = segment.words
        except j.LipsyncDataError as exc:
            raise LipSyncTrackError(str(exc)) from exc
        for idx, word in enumerate(words):
            phones: Sequence[str] | None = None
            source = ""
            if (segment.segment_id, idx) in local:
                phones, source = local[(segment.segment_id, idx)], "override_occurrence"
            elif word in globals_:
                phones, source = globals_[word], "override_global"
            elif word in base and not any(ch.isdigit() for ch in word):
                phones, source = base[word], "dictionary"
            if not phones:
                if word not in missing:
                    missing.append(word)
                missing_where.append(f"{word} ({segment.segment_id})")
                continue
            for phone in phones:
                phoneme_to_rhubarb(phone)
            resolved.append(
                WordPronunciation(segment.segment_id, idx, word, tuple(phones), source)
            )
    if missing:
        numeric = [w for w in missing if any(ch.isdigit() for ch in w)]
        hint = (
            "; words containing digits ("
            + ", ".join(numeric)
            + ") require a pronunciation override supplying phonemes"
            if numeric
            else ""
        )
        raise CoverageError(
            missing,
            "Dictionary-coverage gate stopped the run: missing pronunciation for "
            + ", ".join(missing)
            + " ["
            + "; ".join(missing_where)
            + "]; add a pronunciation override or a dictionary entry for each word"
            + hint,
        )
    if not matched_segments or not resolved:
        who = f"speaker {speaker_id!r}" if speaker_id is not None else "the provided segments"
        raise LipSyncTrackError(
            f"Dictionary-coverage gate stopped the run: {who} has no matching lyric words"
        )
    return tuple(resolved)


def check_coverage(
    segments: LyricSegments | str | Path,
    overrides: PronunciationOverrides | str | Path | None = None,
    base_dictionary: Dictionary | str | Path | None = None,
    *,
    speaker_id: str | None = None,
) -> tuple[WordPronunciation, ...]:
    """Coverage gate accepting loaded objects or file paths."""
    try:
        if not isinstance(segments, LyricSegments):
            segments = load_lyric_segments(segments)
        if overrides is not None and not isinstance(overrides, PronunciationOverrides):
            overrides = load_pronunciation_overrides(overrides)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
    if isinstance(base_dictionary, (str, Path)):
        base_dictionary = load_base_dictionary(base_dictionary)
    return resolve_words(
        segments, overrides, base_dictionary, speaker_id=speaker_id
    )


def check_text_coverage(
    text: str,
    overrides: PronunciationOverrides | None = None,
    base_dictionary: Dictionary | None = None,
) -> tuple[str, ...]:
    """Coverage for free lyric text with no segment file; returns the words."""
    try:
        words = normalize_lyrics(text, "text")
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
    segment = LyricSegment("text", "text", 0, 1, " ".join(words))
    doc = LyricSegments(1, (segment,))
    return tuple(w.word for w in resolve_words(doc, overrides, base_dictionary))


__all__ = [
    "CoverageError",
    "WordPronunciation",
    "check_coverage",
    "check_text_coverage",
    "load_base_dictionary",
    "resolve_words",
]
