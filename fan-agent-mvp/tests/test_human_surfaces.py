"""Unit tests for fan_agent_mvp.human_surfaces (Slice 14)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fan_agent_mvp.config import ConfigError
from fan_agent_mvp.human_surfaces import (
    HOWTO_SCRIPT_NAME,
    HOWTO_SRT_NAME,
    QUICKSTART_NAME,
    HumanSurfaceError,
    SrtCue,
    build_60s_howto_script_and_srt,
    build_human_quickstart_md,
    export_human_surfaces,
    validate_srt_strict,
)

TIMING_RE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")

FORBIDDEN_PATTERNS = (
    r"grant",
    r"partner",
    r"kling",
    r"fairground",
    r"solana foundation",
    r"n8n",
    r"onedrive",
    r"private[\s_-]*key",
    r"seed[\s_-]*phrase",
    r"mnemonic",
    r"BEGIN [A-Z ]*PRIVATE KEY",
    r"\bsk-[A-Za-z0-9]",
    r"xai-",
    r"ghp_",
    r"animpipe\b",
)


def _seconds(stamp: str) -> float:
    h, m, rest = stamp.split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _cue(index: int, start: str, end: str, *lines: str) -> str:
    return "\n".join([str(index), f"{start} --> {end}", *lines])


def _srt(*cues: str) -> str:
    return "\n\n".join(cues) + "\n"


GOOD_SRT = _srt(
    _cue(1, "00:00:00,500", "00:00:04,500", "Hello there."),
    _cue(2, "00:00:05,000", "00:00:09,000", "Second cue line one", "and line two."),
)


# --- quickstart -------------------------------------------------------------


def test_quickstart_renders_cleanly() -> None:
    md = build_human_quickstart_md()
    assert isinstance(md, str)
    assert md.startswith("# ")
    assert md.endswith("\n")
    assert "\r" not in md
    assert not md.startswith("\ufeff")
    assert "animepipe" in md
    assert "Fan Agent Lean MVP" in md


def test_quickstart_covers_one_command_runs() -> None:
    md = build_human_quickstart_md()
    assert "fan-agent-mvp process-once" in md
    assert "fan-agent-mvp kiosk-serve" in md


def test_quickstart_covers_four_gates() -> None:
    md = build_human_quickstart_md()
    for token in ("Elowen", "Tashika", "Mamori", "AI-disclosure", "LEO"):
        assert token in md
    assert md.index("Elowen") < md.index("Tashika") < md.index("Mamori")


def test_quickstart_has_links_section() -> None:
    md = build_human_quickstart_md()
    assert "## Links" in md
    for url in ("https://x.com/", "https://www.youtube.com/", "https://discord.com/"):
        assert url in md


def test_quickstart_default_kiosk_url() -> None:
    assert "http://127.0.0.1:3847" in build_human_quickstart_md()


@pytest.mark.parametrize(
    "url", ["http://localhost:4000", "http://[::1]:3847", "http://127.0.0.1:3847/"]
)
def test_quickstart_accepts_localhost_urls(url: str) -> None:
    md = build_human_quickstart_md(kiosk_url=url)
    assert url.rstrip("/") in md


@pytest.mark.parametrize(
    "url",
    [
        "http://0.0.0.0:3847",
        "http://example.com:3847",
        "https://127.0.0.1:3847",
        "http://user:pw@127.0.0.1:3847",
        "http://127.0.0.1:80",
        "http://127.0.0.1:3847?x=1",
        "http://127.0.0.1:abc",
        "",
        "   ",
    ],
)
def test_quickstart_rejects_unsafe_kiosk_urls(url: str) -> None:
    with pytest.raises(HumanSurfaceError):
        build_human_quickstart_md(kiosk_url=url)


def test_quickstart_rejects_non_string_url() -> None:
    with pytest.raises(HumanSurfaceError):
        build_human_quickstart_md(kiosk_url=3847)


def test_quickstart_is_deterministic() -> None:
    assert build_human_quickstart_md() == build_human_quickstart_md()


# --- 60s how-to -------------------------------------------------------------


def test_howto_returns_script_and_srt() -> None:
    result = build_60s_howto_script_and_srt()
    assert isinstance(result, tuple)
    assert len(result) == 2
    script, srt = result
    assert isinstance(script, str) and isinstance(srt, str)


def test_howto_srt_passes_strict_validation_with_zero_errors() -> None:
    _script, srt = build_60s_howto_script_and_srt()
    assert validate_srt_strict(srt) == []


def test_howto_srt_is_utf8_without_bom() -> None:
    _script, srt = build_60s_howto_script_and_srt()
    assert not srt.startswith("\ufeff")
    assert "\ufeff" not in srt
    assert not srt.encode("utf-8").startswith(b"\xef\xbb\xbf")


def test_howto_srt_structure_limits() -> None:
    _script, srt = build_60s_howto_script_and_srt()
    blocks = [b for b in srt.strip().split("\n\n") if b]
    assert len(blocks) >= 8
    prev_end = 0.0
    for number, block in enumerate(blocks, start=1):
        lines = block.split("\n")
        assert lines[0] == str(number)
        assert TIMING_RE.match(lines[1])
        start_s, end_s = lines[1].split(" --> ")
        start, end = _seconds(start_s), _seconds(end_s)
        assert start >= prev_end
        assert end > start
        assert end <= 60.0
        text_lines = lines[2:]
        assert 1 <= len(text_lines) <= 2
        for line in text_lines:
            assert len(line) <= 42
        cps = sum(len(line) for line in text_lines) / (end - start)
        assert cps <= 17.0
        prev_end = end


def test_howto_shows_before_after_command_and_gates() -> None:
    script, srt = build_60s_howto_script_and_srt()
    for text in (script, srt):
        assert "Before" in text
        assert "After" in text
        assert "GIF" in text
        assert "process-once" in text
        for token in ("Elowen", "Tashika", "Mamori", "AI-disclosure", "LEO"):
            assert token in text


def test_howto_is_deterministic() -> None:
    assert build_60s_howto_script_and_srt() == build_60s_howto_script_and_srt()


def test_srt_cue_dataclass_metrics() -> None:
    cue = SrtCue(index=1, start=0.0, end=2.0, lines=("abcd", "ef"))
    assert cue.duration == 2.0
    assert cue.char_count == 6
    assert cue.cps == 3.0
    zero = SrtCue(index=2, start=1.0, end=1.0, lines=("x",))
    assert zero.cps == float("inf")


# --- strict validator -------------------------------------------------------


def test_validator_accepts_good_srt() -> None:
    assert validate_srt_strict(GOOD_SRT) == []


def test_validator_accepts_crlf_line_endings() -> None:
    assert validate_srt_strict(GOOD_SRT.replace("\n", "\r\n")) == []


def test_validator_catches_overlong_line() -> None:
    bad = _srt(_cue(1, "00:00:00,000", "00:00:10,000", "x" * 43))
    errors = validate_srt_strict(bad)
    assert any("exceeds max 42" in e for e in errors)


def test_validator_allows_exactly_42_chars() -> None:
    ok = _srt(_cue(1, "00:00:00,000", "00:00:10,000", "x" * 42))
    assert validate_srt_strict(ok) == []


def test_validator_custom_max_line_len() -> None:
    srt = _srt(_cue(1, "00:00:00,000", "00:00:10,000", "x" * 30))
    assert validate_srt_strict(srt, max_line_len=20)


def test_validator_catches_too_many_lines() -> None:
    bad = _srt(_cue(1, "00:00:00,000", "00:00:10,000", "one", "two", "three"))
    errors = validate_srt_strict(bad)
    assert any("lines exceeds max 2" in e for e in errors)


def test_validator_catches_high_cps() -> None:
    bad = _srt(_cue(1, "00:00:00,000", "00:00:01,000", "This line is far too fast to read"))
    errors = validate_srt_strict(bad)
    assert any("CPS exceeds max 17.0" in e for e in errors)


def test_validator_allows_exactly_17_cps() -> None:
    ok = _srt(_cue(1, "00:00:00,000", "00:00:02,000", "x" * 34))
    assert validate_srt_strict(ok) == []


def test_validator_catches_overlapping_timestamps() -> None:
    bad = _srt(
        _cue(1, "00:00:00,000", "00:00:05,000", "First."),
        _cue(2, "00:00:04,000", "00:00:08,000", "Second."),
    )
    errors = validate_srt_strict(bad)
    assert any("overlaps previous cue" in e for e in errors)


def test_validator_allows_touching_cues() -> None:
    ok = _srt(
        _cue(1, "00:00:00,000", "00:00:05,000", "First."),
        _cue(2, "00:00:05,000", "00:00:08,000", "Second."),
    )
    assert validate_srt_strict(ok) == []


def test_validator_catches_bom() -> None:
    errors = validate_srt_strict("\ufeff" + GOOD_SRT)
    assert any("BOM" in e for e in errors)


def test_validator_catches_bom_in_middle() -> None:
    errors = validate_srt_strict(GOOD_SRT.replace("Second", "\ufeffSecond"))
    assert any("BOM" in e for e in errors)


@pytest.mark.parametrize(
    "timing",
    [
        "00:00:00.000 --> 00:00:02,000",
        "0:00:00,000 --> 00:00:02,000",
        "00:00:00,000 -> 00:00:02,000",
        "00:60:00,000 --> 00:00:02,000",
        "00:00:61,000 --> 00:01:02,000",
        "hello",
    ],
)
def test_validator_catches_invalid_timestamps(timing: str) -> None:
    bad = f"1\n{timing}\nText.\n"
    errors = validate_srt_strict(bad)
    assert errors


def test_validator_catches_end_before_start() -> None:
    bad = _srt(_cue(1, "00:00:05,000", "00:00:03,000", "Backwards."))
    assert any("after start time" in e for e in validate_srt_strict(bad))


def test_validator_catches_zero_duration() -> None:
    bad = _srt(_cue(1, "00:00:05,000", "00:00:05,000", "Zero."))
    assert any("after start time" in e for e in validate_srt_strict(bad))


def test_validator_catches_past_60_seconds() -> None:
    bad = _srt(_cue(1, "00:00:55,000", "00:01:00,500", "Too late."))
    assert any("60.0s limit" in e for e in validate_srt_strict(bad))


def test_validator_allows_ending_exactly_at_60() -> None:
    ok = _srt(_cue(1, "00:00:55,000", "00:01:00,000", "On time."))
    assert validate_srt_strict(ok) == []


def test_validator_catches_out_of_sequence_index() -> None:
    bad = _srt(
        _cue(1, "00:00:00,000", "00:00:03,000", "First."),
        _cue(5, "00:00:03,500", "00:00:06,000", "Second."),
    )
    assert any("out of sequence" in e for e in validate_srt_strict(bad))


def test_validator_catches_missing_index() -> None:
    bad = "00:00:00,000 --> 00:00:03,000\nFirst.\n"
    assert any("missing numeric index" in e for e in validate_srt_strict(bad))


def test_validator_catches_empty_text() -> None:
    bad = "1\n00:00:00,000 --> 00:00:03,000\n"
    assert validate_srt_strict(bad)


def test_validator_catches_missing_timing() -> None:
    assert any("missing timing line" in e for e in validate_srt_strict("1\n"))


def test_validator_catches_empty_srt() -> None:
    assert validate_srt_strict("") == ["SRT is empty: no subtitle cues found"]
    assert validate_srt_strict("\n\n")


def test_validator_catches_control_characters() -> None:
    bad = _srt(_cue(1, "00:00:00,000", "00:00:03,000", "Bad\x07bell."))
    assert any("control characters" in e for e in validate_srt_strict(bad))


def test_validator_catches_unpaired_surrogate() -> None:
    bad = _srt(_cue(1, "00:00:00,000", "00:00:03,000", "Bad\udcff."))
    assert any("UTF-8" in e for e in validate_srt_strict(bad))


def test_validator_reports_all_errors_not_just_first() -> None:
    bad = "\ufeff" + _srt(
        _cue(1, "00:00:00,000", "00:00:01,000", "x" * 43),
        _cue(2, "00:00:00,500", "00:00:03,000", "a", "b", "c"),
    )
    errors = validate_srt_strict(bad)
    assert any("BOM" in e for e in errors)
    assert any("exceeds max 42" in e for e in errors)
    assert any("lines exceeds" in e for e in errors)
    assert any("overlaps" in e for e in errors)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_line_len": 0},
        {"max_line_len": True},
        {"max_lines": -1},
        {"max_cps": 0},
        {"max_cps": "17"},
    ],
)
def test_validator_rejects_bad_limits(kwargs: dict) -> None:
    with pytest.raises(HumanSurfaceError):
        validate_srt_strict(GOOD_SRT, **kwargs)


def test_validator_rejects_non_string() -> None:
    with pytest.raises(HumanSurfaceError):
        validate_srt_strict(b"1\n")


def test_human_surface_error_is_value_error() -> None:
    assert issubclass(HumanSurfaceError, ValueError)


# --- export -----------------------------------------------------------------


def test_export_writes_three_files(tmp_path: Path) -> None:
    out = tmp_path / "kiosk"
    written = export_human_surfaces(out)
    assert set(written) == {QUICKSTART_NAME, HOWTO_SCRIPT_NAME, HOWTO_SRT_NAME}
    for name, path in written.items():
        assert path == (out / name).resolve()
        assert path.is_file()
    script, srt = build_60s_howto_script_and_srt()
    assert written[QUICKSTART_NAME].read_text(encoding="utf-8") == build_human_quickstart_md()
    assert written[HOWTO_SCRIPT_NAME].read_text(encoding="utf-8") == script
    raw = written[HOWTO_SRT_NAME].read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8") == srt
    assert validate_srt_strict(raw.decode("utf-8")) == []


def test_export_respects_custom_kiosk_url(tmp_path: Path) -> None:
    written = export_human_surfaces(tmp_path / "kiosk", kiosk_url="http://localhost:4000")
    assert "http://localhost:4000" in written[QUICKSTART_NAME].read_text(encoding="utf-8")


def test_export_is_idempotent(tmp_path: Path) -> None:
    out = tmp_path / "kiosk"
    first = export_human_surfaces(out)
    before = {n: p.read_bytes() for n, p in first.items()}
    second = export_human_surfaces(out)
    assert {n: p.read_bytes() for n, p in second.items()} == before
    assert not list(out.glob("*.tmp-*"))


def test_export_accepts_str_path(tmp_path: Path) -> None:
    written = export_human_surfaces(str(tmp_path / "kiosk"))
    assert len(written) == 3


@pytest.mark.parametrize("bad_dir", ["build", "dist", "out", ".cache"])
def test_export_rejects_disposable_or_cache_dirs(tmp_path: Path, bad_dir: str) -> None:
    target = tmp_path / bad_dir / "kiosk"
    with pytest.raises(ConfigError):
        export_human_surfaces(target)
    assert not target.exists()


def test_export_rejects_dotdot(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        export_human_surfaces(tmp_path / "a" / ".." / "kiosk")


def test_export_rejects_symlink_dir(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ConfigError):
        export_human_surfaces(link / "kiosk")
    assert not (real / "kiosk").exists()


def test_export_rejects_symlinked_target_file(tmp_path: Path) -> None:
    out = tmp_path / "kiosk"
    out.mkdir()
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("keep", encoding="utf-8")
    (out / QUICKSTART_NAME).symlink_to(elsewhere)
    with pytest.raises(ConfigError):
        export_human_surfaces(out)
    assert elsewhere.read_text(encoding="utf-8") == "keep"


def test_export_rejects_bad_kiosk_url_before_writing(tmp_path: Path) -> None:
    out = tmp_path / "kiosk"
    with pytest.raises(HumanSurfaceError):
        export_human_surfaces(out, kiosk_url="http://example.com")
    assert not out.exists()


# --- forbidden content ------------------------------------------------------


def _all_artifacts(tmp_path: Path) -> list[str]:
    written = export_human_surfaces(tmp_path / "kiosk")
    return [p.read_text(encoding="utf-8") for p in written.values()]


@pytest.mark.parametrize("pattern", FORBIDDEN_PATTERNS)
def test_no_forbidden_strings_in_artifacts(tmp_path: Path, pattern: str) -> None:
    for text in _all_artifacts(tmp_path):
        assert not re.search(pattern, text, re.IGNORECASE), pattern


def test_artifacts_contain_no_long_secret_like_tokens(tmp_path: Path) -> None:
    for text in _all_artifacts(tmp_path):
        for token in re.findall(r"[A-Za-z0-9+/=]{32,}", text):
            pytest.fail(f"secret-like token found: {token}")
