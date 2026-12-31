"""Locked version-1 JSON formats for lyric segments and pronunciation overrides.

Pronunciation file:
  {"schema_version": 1, "language": "en", "phoneme_set": "arpabet",
   "mode": "dictionary", "overrides": [{"word": "zavolu", "phonemes": [...]}]}
An override may add both "segment_id" and zero-based "word_index" to change one
occurrence only. Mode "phoneme" renders a HubertFA --g2p phoneme label; mode
"dictionary" renders a word label and a HubertFA --dictionary file.

Segment file:
  {"schema_version": 1, "language": "en", "sample_rate_hz": 48000,
   "total_samples": ..., "segments": [{"segment_id": ..., "speaker_id": ...,
   "start_sample": ..., "end_sample": ..., "text": ..., "section_id": ...}]}
Times are absolute master-audio samples covering [start_sample, end_sample).
"section_id" is optional. Gaps are allowed, as are overlaps between different
speakers. Segments are ordered by start time.

Speaker IDs use the same characters as lipsync_track.schema.json: an ASCII
letter or digit followed by ASCII letters, digits, underscores, periods or
hyphens. Words and base-dictionary entries are normalized identically. ASCII
digits are allowed in a word, but rendering that word requires a pronunciation
override supplying its phonemes; a base-dictionary entry alone is not enough.
Symbol characters are rejected before Unicode normalization.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j

MASTER_SAMPLE_RATE = 48000

# Lowercase tokens observed in the HubertFA v0.0.7 English dictionary ds_cmudict-07b:
# the 39 CMU ARPAbet phonemes plus the extensions _r, ax and dx.
ARPABET: tuple[str, ...] = tuple(
    "_r aa ae ah ao aw ax ay b ch d dh dx eh er ey f g hh ih iy jh k l m n ng "
    "ow oy p r s sh t th uh uw v w y z zh".split()
)
_PHONEMES = frozenset(ARPABET)
_WORD = re.compile(r"'?[a-z0-9]+(?:['-][a-z0-9]+)*'?")
_DIGITS = re.compile(r"[0-9]")
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SPEAKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_TOKEN = re.compile(r"[^\s\x00-\x1f\x7f-\x9f]+")
_EDGE_PUNCTUATION = '.,!?;:"()[]{}…“”–—-'
_APOSTROPHES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'"})
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(1, 10)}
)
OVERRIDE_MODES = ("dictionary", "phoneme")


def _prepare(text: Any, where: str) -> str:
    value = j.string(text, where)
    for ch in value:
        category = unicodedata.category(ch)
        if category.startswith("S") or category in ("Nl", "No"):
            raise j.LipsyncDataError(
                f"{where}: unsupported symbol {ch!r} (U+{ord(ch):04X}); "
                "remove the symbol or write it out in words"
            )
    value = unicodedata.normalize("NFKC", value).translate(_APOSTROPHES).lower()
    return j.string(value, where)


def normalize_word(word: Any, where: str = "word") -> str:
    """Normalize one word made of English letters or digits; refuse multiple words."""
    value = _prepare(word, where)
    if not _WORD.fullmatch(value):
        raise j.LipsyncDataError(
            f"{where}: invalid word {word!r}; expected one English word using a-z, "
            "0-9, apostrophes or internal hyphens"
        )
    return value


def normalize_lyrics(text: Any, where: str = "text") -> tuple[str, ...]:
    """Lowercase lyric text and strip punctuation around words.

    Internal and edge apostrophes and internal hyphens are preserved. Tokens
    made only of punctuation are ignored. Any other unsupported token raises an
    error instead of being dropped.
    """
    if isinstance(text, str):
        # Check the original text first so trimming cannot hide control characters.
        j.string(text, where, empty=True)
        text = text.strip()
    value = _prepare(text, where)
    words: list[str] = []
    for idx, token in enumerate(value.split()):
        stripped = token.strip(_EDGE_PUNCTUATION)
        if not stripped:
            continue
        words.append(normalize_word(stripped, f"{where} token {idx}"))
    if not words:
        raise j.LipsyncDataError(f"{where}: expected at least one word")
    return tuple(words)


def _safe_id(value: Any, where: str) -> str:
    result = j.identifier(value, where, _ID)
    if result in _WINDOWS_RESERVED:
        raise j.LipsyncDataError(f"{where}: {result!r} is a reserved file name")
    return result


def _language(value: Any, where: str) -> str:
    return j.choice(value, f"{where}.language", ("en",))


@dataclass(frozen=True)
class PronunciationOverride:
    word: str
    phonemes: tuple[str, ...]
    segment_id: str | None = None
    word_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"word": self.word, "phonemes": list(self.phonemes)}
        if self.segment_id is not None:
            result["segment_id"] = self.segment_id
            result["word_index"] = self.word_index
        return result


@dataclass(frozen=True)
class PronunciationOverrides:
    mode: str
    overrides: tuple[PronunciationOverride, ...]
    language: str = "en"
    phoneme_set: str = "arpabet"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "language": self.language,
            "phoneme_set": self.phoneme_set,
            "mode": self.mode,
            "overrides": [item.to_dict() for item in self.overrides],
        }

    def to_json(self) -> str:
        return j.dump_json(self.to_dict())


def _phoneme_list(value: Any, where: str) -> tuple[str, ...]:
    items = j.array(value, where)
    if not items:
        raise j.LipsyncDataError(f"{where}: expected at least one phoneme")
    result = []
    for idx, item in enumerate(items):
        if not isinstance(item, str) or item not in _PHONEMES:
            raise j.LipsyncDataError(
                f"{where}[{idx}]: unknown phoneme {item!r}; expected lowercase ARPAbet "
                "without stress digits or language prefixes"
            )
        result.append(item)
    return tuple(result)


def parse_pronunciation_overrides(data: Any) -> PronunciationOverrides:
    where = "pronunciation"
    doc = j.document(data, where, ("language", "phoneme_set", "mode", "overrides"))
    language = _language(doc["language"], where)
    phoneme_set = j.choice(doc["phoneme_set"], f"{where}.phoneme_set", ("arpabet",))
    mode = j.choice(doc["mode"], f"{where}.mode", OVERRIDE_MODES)
    entries: list[PronunciationOverride] = []
    seen: set[tuple[Any, ...]] = set()
    for idx, raw in enumerate(j.array(doc["overrides"], f"{where}.overrides")):
        loc = f"{where}.overrides[{idx}]"
        item = j.obj(raw, loc, ("word", "phonemes"), ("segment_id", "word_index"))
        word = normalize_word(item["word"], f"{loc}.word")
        phones = _phoneme_list(item["phonemes"], f"{loc}.phonemes")
        scoped = "segment_id" in item or "word_index" in item
        segment_id = None
        word_index = None
        if scoped:
            if "segment_id" not in item or "word_index" not in item:
                raise j.LipsyncDataError(
                    f"{loc}: segment_id and word_index must be supplied together"
                )
            segment_id = _safe_id(item["segment_id"], f"{loc}.segment_id")
            word_index = j.integer(item["word_index"], f"{loc}.word_index")
        key = (segment_id, word_index) if scoped else (word,)
        if key in seen:
            raise j.LipsyncDataError(f"{loc}: duplicate override for {word!r}")
        seen.add(key)
        entries.append(PronunciationOverride(word, phones, segment_id, word_index))
    return PronunciationOverrides(mode, tuple(entries), language, phoneme_set)


def parse_pronunciation_overrides_json(text: str) -> PronunciationOverrides:
    return parse_pronunciation_overrides(j.parse_json(text))


def load_pronunciation_overrides(
    path: str | Path, *, max_bytes: int = j.DEFAULT_MAX_BYTES
) -> PronunciationOverrides:
    return parse_pronunciation_overrides(j.read_json(path, max_bytes=max_bytes))


@dataclass(frozen=True)
class LyricSegment:
    segment_id: str
    speaker_id: str
    start_sample: int
    end_sample: int
    text: str
    section_id: str | None = None

    @property
    def words(self) -> tuple[str, ...]:
        return normalize_lyrics(self.text)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "segment_id": self.segment_id,
            "speaker_id": self.speaker_id,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "text": self.text,
        }
        if self.section_id is not None:
            result["section_id"] = self.section_id
        return result


def _seconds(value: Any, where: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise j.LipsyncDataError(
            f"{where}: expected a number of seconds, got {value!r}"
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise j.LipsyncDataError(f"{where}: expected finite seconds, got {value!r}")
    if value < 0:
        raise j.LipsyncDataError(f"{where}: seconds must be >= 0")
    return Fraction(str(value))


@dataclass(frozen=True)
class LyricSegments:
    total_samples: int
    segments: tuple[LyricSegment, ...]
    sample_rate_hz: int = MASTER_SAMPLE_RATE
    language: str = "en"

    def get(self, segment_id: str) -> LyricSegment:
        for segment in self.segments:
            if segment.segment_id == segment_id:
                return segment
        raise j.LipsyncDataError(f"Unknown segment {segment_id!r}")

    def absolute_sample(self, segment_id: str, offset_samples: int) -> int:
        """Map an integer offset within a segment, including its end boundary."""
        segment = self.get(segment_id)
        offset = j.integer(offset_samples, f"{segment_id}.offset_samples")
        duration = segment.end_sample - segment.start_sample
        if offset > duration:
            raise j.LipsyncDataError(
                f"{segment_id}: offset {offset} exceeds segment duration {duration} samples"
            )
        return segment.start_sample + offset

    def seconds_to_absolute_sample(self, segment_id: str, seconds: float | int) -> int:
        """Convert segment-relative seconds once; ties round to the nearest even sample."""
        segment = self.get(segment_id)
        value = _seconds(seconds, f"{segment_id}.seconds")
        samples = value * self.sample_rate_hz
        if samples > segment.end_sample - segment.start_sample:
            raise j.LipsyncDataError(
                f"{segment_id}: time {seconds!r} s exceeds the end of the segment"
            )
        return self.absolute_sample(segment_id, round(samples))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "language": self.language,
            "sample_rate_hz": self.sample_rate_hz,
            "total_samples": self.total_samples,
            "segments": [segment.to_dict() for segment in self.segments],
        }

    def to_json(self) -> str:
        return j.dump_json(self.to_dict())


def parse_lyric_segments(data: Any) -> LyricSegments:
    where = "segments document"
    if isinstance(data, Mapping) and "sample_rate" in data:
        raise j.LipsyncDataError(
            f"{where}: 'sample_rate' was renamed to 'sample_rate_hz'; use sample_rate_hz"
        )
    doc = j.document(
        data, where, ("language", "sample_rate_hz", "total_samples", "segments")
    )
    language = _language(doc["language"], where)
    rate = j.integer(doc["sample_rate_hz"], f"{where}.sample_rate_hz", minimum=1)
    if rate != MASTER_SAMPLE_RATE:
        raise j.LipsyncDataError(
            f"{where}.sample_rate_hz: expected {MASTER_SAMPLE_RATE} Hz master audio, got {rate}"
        )
    total = j.integer(doc["total_samples"], f"{where}.total_samples", minimum=1)
    segments: list[LyricSegment] = []
    ids: set[str] = set()
    speaker_ends: dict[str, int] = {}
    previous_start = 0
    for idx, raw in enumerate(j.array(doc["segments"], f"{where}.segments")):
        loc = f"segments[{idx}]"
        item = j.obj(
            raw,
            loc,
            ("segment_id", "speaker_id", "start_sample", "end_sample", "text"),
            ("section_id",),
        )
        sid = _safe_id(item["segment_id"], f"{loc}.segment_id")
        if sid in ids:
            raise j.LipsyncDataError(f"{loc}: duplicate segment_id {sid!r}")
        ids.add(sid)
        speaker = j.identifier(item["speaker_id"], f"{loc}.speaker_id", _SPEAKER_ID)
        start = j.integer(item["start_sample"], f"{loc}.start_sample")
        end = j.integer(item["end_sample"], f"{loc}.end_sample")
        if end <= start:
            raise j.LipsyncDataError(
                f"{loc}: end_sample must be greater than start_sample"
            )
        if end > total:
            raise j.LipsyncDataError(
                f"{loc}: end_sample {end} exceeds total_samples {total}"
            )
        if start < previous_start:
            raise j.LipsyncDataError(f"{loc}: segments must be ordered by start_sample")
        if speaker in speaker_ends and start < speaker_ends[speaker]:
            raise j.LipsyncDataError(
                f"{loc}: overlaps an earlier segment of speaker {speaker!r}"
            )
        text = j.string(item["text"], f"{loc}.text")
        normalize_lyrics(text, f"{loc}.text")
        section = None
        if "section_id" in item:
            section = j.identifier(item["section_id"], f"{loc}.section_id", _ID)
        segments.append(LyricSegment(sid, speaker, start, end, text, section))
        previous_start = start
        speaker_ends[speaker] = end
    return LyricSegments(total, tuple(segments), rate, language)


def parse_lyric_segments_json(text: str) -> LyricSegments:
    return parse_lyric_segments(j.parse_json(text))


def load_lyric_segments(
    path: str | Path, *, max_bytes: int = j.DEFAULT_MAX_BYTES
) -> LyricSegments:
    return parse_lyric_segments(j.read_json(path, max_bytes=max_bytes))


Dictionary = Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class AlignerLabel:
    """In-memory contents of one aligner label and, for dictionary mode, its dictionary."""

    segment_id: str
    mode: str
    language: str
    lab: str
    dictionary: str | None
    phonemes: tuple[tuple[str, ...], ...]


def validate_override_targets(
    segments: LyricSegments, overrides: PronunciationOverrides
) -> None:
    """Fail if an occurrence-specific override does not match the segment file."""
    index = {segment.segment_id: segment for segment in segments.segments}
    for item in overrides.overrides:
        if item.segment_id is None:
            continue
        segment = index.get(item.segment_id)
        if segment is None:
            raise j.LipsyncDataError(
                f"Pronunciation override refers to unknown segment {item.segment_id!r}"
            )
        words = segment.words
        pos = item.word_index
        if pos is None or pos < 0 or pos >= len(words) or words[pos] != item.word:
            raise j.LipsyncDataError(
                f"Pronunciation override for {item.word!r} does not match "
                f"segment {item.segment_id!r} word_index {pos!r}"
            )


def _base_dictionary(base: Dictionary | None) -> dict[str, tuple[str, ...]]:
    """Normalize base-dictionary words exactly as lyric words are normalized."""
    result: dict[str, tuple[str, ...]] = {}
    if base is None:
        return result
    if not isinstance(base, Mapping):
        raise j.LipsyncDataError(
            "Base dictionary must be a mapping of words to phonemes"
        )
    for word, phones in base.items():
        j.string(word, "base dictionary word")
        if not _TOKEN.fullmatch(word):
            raise j.LipsyncDataError(
                f"Base dictionary word {word!r} contains whitespace"
            )
        if not isinstance(phones, (list, tuple)) or not phones:
            raise j.LipsyncDataError(
                f"Base dictionary entry {word!r}: expected a non-empty list of phonemes"
            )
        for phone in phones:
            j.string(phone, f"base dictionary entry {word!r}")
            if not _TOKEN.fullmatch(phone):
                raise j.LipsyncDataError(
                    f"Base dictionary entry {word!r}: invalid phoneme {phone!r}"
                )
        if phones[0] == "SP" or phones[-1] == "SP":
            raise j.LipsyncDataError(
                f"Base dictionary entry {word!r}: cannot start or end with SP"
            )
        normalized = _prepare(word, "base dictionary word").strip(_EDGE_PUNCTUATION)
        if not normalized:
            raise j.LipsyncDataError(
                f"Base dictionary word {word!r}: expected at least one word"
            )
        normalized = normalize_word(normalized, f"base dictionary word {word!r}")
        if normalized in result:
            raise j.LipsyncDataError(
                f"Base dictionary: duplicate word {word!r} after normalization "
                f"to {normalized!r}"
            )
        result[normalized] = tuple(phones)
    return result


def parse_dictionary(text: str) -> dict[str, tuple[str, ...]]:
    """Read HubertFA dictionary text: one 'word<TAB>phoneme phoneme' entry per line."""
    if not isinstance(text, str):
        raise j.LipsyncDataError("Dictionary: expected text")
    result: dict[str, tuple[str, ...]] = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise j.LipsyncDataError(
                f"Dictionary line {lineno}: expected a word and phonemes separated by one tab"
            )
        word = parts[0].strip()
        if word in result:
            raise j.LipsyncDataError(
                f"Dictionary line {lineno}: duplicate word {word!r}"
            )
        result[word] = tuple(parts[1].split())
    return _base_dictionary(result)


def _dictionary_text(entries: Mapping[str, Sequence[str]]) -> str:
    return "".join(f"{word}\t{' '.join(entries[word])}\n" for word in sorted(entries))


def render_global_dictionary(
    overrides: PronunciationOverrides, base_dictionary: Dictionary | None = None
) -> str:
    """Merge global overrides over a base dictionary.

    Occurrence-specific overrides cannot be represented globally; use
    render_aligner_label for a single segment instead.
    """
    overrides = parse_pronunciation_overrides(overrides.to_dict())
    merged = _base_dictionary(base_dictionary)
    for item in overrides.overrides:
        if item.segment_id is not None:
            raise j.LipsyncDataError(
                "Global dictionary cannot represent an occurrence-specific override; "
                "render a segment instead"
            )
        merged[item.word] = item.phonemes
    return _dictionary_text(merged)


def render_aligner_label(
    segments: LyricSegments,
    segment_id: str,
    overrides: PronunciationOverrides,
    base_dictionary: Dictionary | None = None,
) -> AlignerLabel:
    """Resolve every word of a segment or fail, naming all missing words.

    Precedence: occurrence-specific override, global override, base dictionary.
    The returned dictionary contains only this segment's words.
    """
    segments = parse_lyric_segments(segments.to_dict())
    overrides = parse_pronunciation_overrides(overrides.to_dict())
    validate_override_targets(segments, overrides)
    segment = segments.get(segment_id)
    base = _base_dictionary(base_dictionary)
    global_map = {
        o.word: o.phonemes for o in overrides.overrides if o.segment_id is None
    }
    local_map = {
        o.word_index: o.phonemes
        for o in overrides.overrides
        if o.segment_id == segment_id
    }
    words = segment.words
    resolved: list[tuple[str, ...]] = []
    missing: list[str] = []
    for idx, word in enumerate(words):
        phones = local_map.get(idx) or global_map.get(word)
        if not phones and not _DIGITS.search(word):
            phones = base.get(word)
        if phones is None:
            if word not in missing:
                missing.append(word)
            resolved.append(())
        else:
            resolved.append(tuple(phones))
    if missing:
        numeric = [word for word in missing if _DIGITS.search(word)]
        hint = (
            f"; words containing digits ({', '.join(numeric)}) require a pronunciation "
            "override supplying phonemes, or must be spelled out in words"
            if numeric
            else ""
        )
        raise j.LipsyncDataError(
            f"Segment {segment_id!r}: missing pronunciation for {', '.join(missing)}; "
            "add an override or a dictionary entry" + hint
        )
    dictionary = None
    if overrides.mode == "dictionary":
        entries: dict[str, tuple[str, ...]] = {}
        for word, phones in zip(words, resolved, strict=True):
            if word in entries and entries[word] != phones:
                raise j.LipsyncDataError(
                    f"Segment {segment_id!r}: word {word!r} has different pronunciations "
                    "within one segment; use phoneme mode or split the segment"
                )
            entries[word] = phones
        dictionary = _dictionary_text(entries)
        lab = " ".join(words) + "\n"
    else:
        lab = " ".join(phone for phones in resolved for phone in phones) + "\n"
    return AlignerLabel(
        segment_id, overrides.mode, segments.language, lab, dictionary, tuple(resolved)
    )
