"""Offline Montreal Forced Aligner timing adapter.

Real MFA runs are UNVERIFIED: this adapter is tested with fake executables only.
Nothing here installs a tool, downloads a model or contacts the network.

MFA uses the local English MFA acoustic model (english_mfa). Pronunciations
are rendered from the same ARPAbet dictionary and overrides as HubertFA and
converted to MFA's English phone set.
"""

from __future__ import annotations

import os
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters import hubertfa as _shared
from animepipe.lipsync.pronunciation import (
    LyricSegment,
    LyricSegments,
    PronunciationOverrides,
    render_aligner_label,
)

ENGLISH_ACOUSTIC_MODEL = "english_mfa"


def parse_alignment(
    path: str | Path, *, start_sample: int = 0, end_sample: int | None = None
) -> tuple[dict[str, Any], ...]:
    """Convert MFA TextGrid/CSV phones to absolute 48 kHz half-open events."""
    return _shared._parse_alignment(
        path, start_sample=start_sample, end_sample=end_sample, mfa=True
    )


def _model_metadata(path: Path) -> tuple[str | None, str | None]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        for name in ("meta.json", "meta.yaml"):
            if name not in names:
                continue
            info = archive.getinfo(name)
            if info.file_size > j.DEFAULT_MAX_BYTES:
                raise ValueError("model metadata is too large")
            with archive.open(info) as stream:
                text = stream.read(j.DEFAULT_MAX_BYTES + 1).decode("utf-8")
            if name == "meta.json":
                data = j.parse_json(text, name)
                if not isinstance(data, dict):
                    raise ValueError("model metadata is not an object")
                language = data.get("language")
                phones = data.get("phone_set_type")
                return (
                    language if isinstance(language, str) else None,
                    phones if isinstance(phones, str) else None,
                )
            values: dict[str, list[str]] = {"language": [], "phone_set_type": []}
            for line in text.splitlines():
                for key in values:
                    if line.startswith(key + ":"):
                        value = line[len(key) + 1 :].split("#", 1)[0].strip()
                        values[key].append(value.strip("\"'").strip())
            language = values["language"][0] if len(values["language"]) == 1 else None
            phones = (
                values["phone_set_type"][0]
                if len(values["phone_set_type"]) == 1
                else None
            )
            return language, phones
    raise ValueError("model metadata is missing")


class MFAAdapter(_shared._ExternalAligner):
    """Montreal Forced Aligner with the English MFA acoustic model."""

    aligner_id = "mfa"
    registry_component_id: str | None = "mfa"

    def __init__(
        self,
        *,
        registry_path: str | Path | None = None,
        envs_root: str | Path | None = None,
        model_path: str | Path | None = None,
        dictionary_path: str | Path | None = None,
        timeout_s: float = 300.0,
        output_format: str = "csv",
    ) -> None:
        super().__init__(
            registry_path=registry_path,
            envs_root=envs_root,
            model_path=model_path,
            dictionary_path=dictionary_path,
            timeout_s=timeout_s,
        )
        if output_format not in ("csv", "long_textgrid", "short_textgrid"):
            raise ValueError(
                "output_format must be 'csv', 'long_textgrid' or 'short_textgrid'"
            )
        self.output_format = output_format

    def _model(self, install: _shared._Install) -> Path:
        if self.model_path is not None:
            candidates = [self.model_path]
        else:
            filename = ENGLISH_ACOUSTIC_MODEL + ".zip"
            candidates = [install.root / "models" / filename]
            mfa_root = os.environ.get("MFA_ROOT_DIR")
            if mfa_root:
                root = Path(mfa_root).expanduser()
                if root.is_absolute():
                    candidates.append(
                        root / "pretrained_models" / "acoustic" / filename
                    )
            else:
                try:
                    candidates.append(
                        Path.home()
                        / "Documents"
                        / "MFA"
                        / "pretrained_models"
                        / "acoustic"
                        / filename
                    )
                except RuntimeError:
                    pass
        for candidate in candidates:
            if _shared._is_file(candidate):
                try:
                    language, phones = _model_metadata(candidate)
                except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as exc:
                    raise self._unavailable(
                        "model_invalid",
                        f"cannot read MFA model {str(candidate)!r}: {exc}",
                    ) from exc
                if language is None or language.lower() not in ("english", "en"):
                    raise self._unavailable(
                        "model_invalid",
                        f"MFA model language is {language!r}; expected English",
                    )
                if phones is None or phones.upper() != "MFA":
                    raise self._unavailable(
                        "model_invalid",
                        f"MFA model phone set is {phones!r}; expected 'MFA'",
                    )
                return candidate
        raise self._unavailable(
            "model_not_found",
            "local English MFA acoustic model not found; expected "
            + " or ".join(str(p) for p in candidates),
        )

    def _default_dictionary(self, ready: _shared._Ready) -> Path:
        return ready.install.root / "dictionaries" / "en.txt"

    def _pieces_labels(
        self,
        segments: LyricSegments,
        segment: LyricSegment,
        overrides: PronunciationOverrides,
        base: Mapping[str, Sequence[str]] | None,
    ) -> tuple[str, dict[str, tuple[str, ...]]]:
        label = render_aligner_label(segments, segment.segment_id, overrides, base)
        words = segment.words
        entries: dict[str, tuple[str, ...]] = {}
        tokens: list[str] = []
        used = set(words)
        for idx, (word, phones) in enumerate(zip(words, label.phonemes, strict=True)):
            for phone in phones:
                if phone != "SP" and phone not in _shared._ARPABET_TO_MFA:
                    raise _shared.AlignerError(
                        f"cannot convert phone {phone!r} for MFA"
                    )
            # MFA inserts optional silence itself and does not use HubertFA's SP.
            converted = tuple(
                _shared._ARPABET_TO_MFA[phone] for phone in phones if phone != "SP"
            )
            token = word
            if token in entries and entries[token] != converted:
                token = f"animepipevariant{idx}"
                while token in used or token in entries:
                    token += "x"
            entries[token] = converted
            tokens.append(token)
        return " ".join(tokens) + chr(10), entries

    def _command(
        self,
        ready: _shared._Ready,
        corpus: Path,
        output: Path,
        dictionary: Path,
        mode: str,
    ) -> list[str]:
        return [
            *ready.install.command,
            "align",
            str(corpus),
            str(dictionary),
            str(ready.model),
            str(output),
            "--output_format",
            self.output_format,
            "--no_tokenization",
            "--num_jobs",
            "1",
            "--temporary_directory",
            str(corpus.parent / "mfa-temp"),
        ]

    def _output(self, output: Path, name: str) -> Path:
        return output / (
            name + (".csv" if self.output_format == "csv" else ".TextGrid")
        )


__all__ = ["ENGLISH_ACOUSTIC_MODEL", "MFAAdapter", "parse_alignment"]
