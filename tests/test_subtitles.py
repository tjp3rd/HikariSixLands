"""Tests for post/subtitles.py: cue extraction, SRT / ASS rendering, burn-in filter.

Offline and deterministic. The optional FFmpeg checks run only when ffmpeg with
libass is installed and only read files written under tmp_path.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.post import subtitles
from animepipe.post.subtitles import (
    DialogueCue,
    SubtitleError,
    build_burnin_filter,
    escape_ass_text,
    extract_dialogue_cues,
    render_ass,
    render_srt,
    write_ass,
    write_srt,
)
from animepipe.post.timeline import export_srt_subtitles

ZWSP = "\u200b"


def cue(index=1, start=0.0, end=1.0, text="line", **kw) -> DialogueCue:
    return DialogueCue(index=index, start_sec=start, end_sec=end, text=text, **kw)


def two_shots() -> list[dict]:
    return [
        {"shot_id": "s1", "duration_s": 3,
         "beats": [{"dialogue": "hi", "start_s": 0.5, "end_s": 2, "speaker": "Narrator"},
                   {"action": "walk"}]},
        {"shot_id": "s2", "duration_s": 2, "beats": [{"dialogue": "x\r\ny"}]},
    ]


def ass_events(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Dialogue: ")]


# --------------------------------------------------------------------------- dataclass / api


def test_public_api():
    assert set(subtitles.__all__) == {
        "DialogueCue", "SubtitleError", "build_burnin_filter", "escape_ass_text",
        "extract_dialogue_cues", "render_ass", "render_srt", "write_ass", "write_srt",
    }
    assert issubclass(SubtitleError, ValueError)


def test_dialogue_cue_defaults_and_frozen():
    c = DialogueCue(1, 0.0, 1.0, "a")
    assert (c.speaker, c.style) == ("", "Default")
    with pytest.raises(AttributeError):
        setattr(c, "text", "b")


# --------------------------------------------------------------------------- extraction


def test_extract_sequence_lays_shots_end_to_end():
    cues = extract_dialogue_cues(two_shots())
    assert cues == [
        DialogueCue(1, 0.5, 2.0, "hi", speaker="Narrator"),
        DialogueCue(2, 3.0, 5.0, "x\ny"),
    ]


def test_extract_single_contract_and_offset():
    contract = two_shots()[0]
    assert extract_dialogue_cues(contract, shot_offset_sec=10) == [
        DialogueCue(1, 10.5, 12.0, "hi", speaker="Narrator")
    ]


def test_multi_shot_offset_applies_to_every_shot():
    cues = extract_dialogue_cues(two_shots(), shot_offset_sec=60.25)
    assert [(c.start_sec, c.end_sec) for c in cues] == [(60.75, 62.25), (63.25, 65.25)]


def test_explicit_shot_start_is_relative_to_offset():
    shots = [{"duration_s": 2}, {"duration_s": 4, "start_s": 10, "beats": [{"dialogue": " late "}]}]
    assert extract_dialogue_cues(shots, shot_offset_sec=1) == [DialogueCue(1, 11.0, 15.0, "late")]


def test_shot_after_explicit_start_continues_from_it():
    shots = [{"duration_s": 2, "start_s": 5}, {"duration_s": 1, "beats": [{"dialogue": "n"}]}]
    assert extract_dialogue_cues(shots)[0].start_sec == 7.0


def test_contract_wrapper_entries():
    entry = {"contract": {"shot_id": "s1", "duration_s": 2}, "beats": [{"dialogue": "w"}]}
    assert extract_dialogue_cues([entry]) == [DialogueCue(1, 0.0, 2.0, "w")]


def test_speaker_and_style_are_read_and_trimmed():
    shots = [{"duration_s": 2, "beats": [{"dialogue": "a", "speaker": " Guide ", "style": " Shout "},
                                         {"dialogue": "b", "speaker": None, "style": "  "}]}]
    a, b = extract_dialogue_cues(shots)
    assert (a.speaker, a.style) == ("Guide", "Shout")
    assert (b.speaker, b.style) == ("", "Default")


def test_matches_timeline_srt_export_for_shared_shape():
    shots = [
        {"duration_s": 3, "beats": [{"dialogue": "hi", "start_s": 0.5, "end_s": 2}]},
        {"duration_s": 2, "beats": [{"dialogue": "x\r\ny"}]},
        {"duration_s": 4, "start_s": 10, "beats": [{"dialogue": "z"}]},
    ]
    assert render_srt(extract_dialogue_cues(shots)) == export_srt_subtitles(shots)


def test_empty_inputs_give_no_cues():
    assert extract_dialogue_cues([]) == []
    assert extract_dialogue_cues([{"duration_s": 2}, {"duration_s": 2, "beats": None}]) == []
    assert extract_dialogue_cues(
        [{"duration_s": 2, "beats": [{"action": "x"}, {"dialogue": "  "}, {"dialogue": 3}]}]
    ) == []


def test_beat_sheet_without_dialogue_gives_no_cues():
    fixture = Path(__file__).parent / "fixtures" / "synthetic_3shot" / "beat_sheet.json"
    import json

    sheet = json.loads(fixture.read_text(encoding="utf-8"))
    assert extract_dialogue_cues(sheet) == []


def test_beat_sheet_single_shot_timed_dialogue_uses_offset():
    sheet = {"beat_sheet_id": "bs", "beats": [
        {"beat_id": "b1", "shot_id": "s1", "dialogue": "one", "start_s": 0, "end_s": 1},
        {"beat_id": "b2", "shot_id": "s1", "dialogue": "two", "start_s": 1, "end_s": 2.5},
    ]}
    assert extract_dialogue_cues(sheet, shot_offset_sec=4) == [
        DialogueCue(1, 4.0, 5.0, "one"), DialogueCue(2, 5.0, 6.5, "two")]


@pytest.mark.parametrize("beats", [
    [{"beat_id": "b1", "shot_id": "s1", "dialogue": "a"}],
    [{"beat_id": "b1", "shot_id": "s1", "dialogue": "a", "start_s": 0, "end_s": 1},
     {"beat_id": "b2", "shot_id": "s2", "dialogue": "b", "start_s": 0, "end_s": 1}],
])
def test_beat_sheet_alone_refuses_to_guess_timing(beats):
    with pytest.raises(SubtitleError, match="without shot durations"):
        extract_dialogue_cues({"beat_sheet_id": "bs", "beats": beats})


def test_beat_sheet_with_contracts_places_beats_by_shot_id():
    sheet = {"beat_sheet_id": "bs", "beats": [
        {"beat_id": "b1", "shot_id": "s2", "dialogue": "second", "start_s": 0.25, "end_s": 1},
        {"beat_id": "b2", "shot_id": "s1", "dialogue": "first"},
        {"beat_id": "b3", "shot_id": "s3", "label": "no line"},
    ]}
    contracts = [{"shot_id": "s1", "duration_s": 2}, {"shot_id": "s2", "duration_s": 3}]
    cues = extract_dialogue_cues({"beat_sheet": sheet, "contracts": contracts}, shot_offset_sec=1)
    assert cues == [DialogueCue(1, 1.0, 3.0, "first"), DialogueCue(2, 3.25, 4.0, "second")]


@pytest.mark.parametrize("key", ["shot_contracts", "shots"])
def test_bundle_contract_key_aliases(key):
    sheet = {"beat_sheet_id": "bs", "beats": [{"beat_id": "b", "shot_id": "s", "dialogue": "a"}]}
    doc = {"beat_sheet": sheet, key: [{"shot_id": "s", "duration_s": 1}]}
    assert extract_dialogue_cues(doc) == [DialogueCue(1, 0.0, 1.0, "a")]


def test_bundle_keeps_contract_own_beats():
    sheet = {"beat_sheet_id": "bs", "beats": [{"beat_id": "b", "shot_id": "s", "dialogue": "sheet"}]}
    contracts = [{"shot_id": "s", "duration_s": 1, "beats": [{"dialogue": "own"}]}]
    assert [c.text for c in extract_dialogue_cues({"beat_sheet": sheet, "contracts": contracts})] == ["own"]


def test_bundle_unknown_shot_id_with_dialogue_raises():
    sheet = {"beat_sheet_id": "bs", "beats": [{"beat_id": "b", "shot_id": "zz", "dialogue": "a"}]}
    with pytest.raises(SubtitleError, match="unknown shot_id 'zz'"):
        extract_dialogue_cues({"beat_sheet": sheet, "contracts": [{"shot_id": "s", "duration_s": 1}]})


def test_extraction_is_deterministic():
    assert extract_dialogue_cues(two_shots()) == extract_dialogue_cues(two_shots())


@pytest.mark.parametrize("bad", ["x", b"x", 5, None])
def test_extract_rejects_non_document(bad):
    with pytest.raises(SubtitleError, match="expected a BeatSheet"):
        extract_dialogue_cues(bad)


@pytest.mark.parametrize("offset", [-1, float("nan"), float("inf"), "1", True])
def test_extract_rejects_bad_offset(offset):
    with pytest.raises(SubtitleError, match="shot_offset_sec"):
        extract_dialogue_cues([], shot_offset_sec=offset)


@pytest.mark.parametrize(("shots", "fragment"), [
    ([5], "expected a dict"),
    ([{}], "missing required key 'duration_s'"),
    ([{"duration_s": 0}], "positive number"),
    ([{"duration_s": "2"}], "positive number"),
    ([{"duration_s": 2, "start_s": -1}], "'start_s' must be a non-negative"),
    ([{"duration_s": 2, "beats": "x"}], "'beats' must be a list"),
    ([{"duration_s": 2, "beats": [1]}], "expected a dict"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 0}]}], "missing 'end_s'"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "end_s": 1}]}], "missing 'start_s'"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": "0", "end_s": 1}]}], "finite numbers"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": -1, "end_s": 1}]}], "negative 'start_s'"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 1, "end_s": 1}]}], "zero or negative"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": 0, "end_s": 3}]}], "past the shot duration"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "speaker": 3}]}], "'speaker' must be a string"),
    ([{"duration_s": 2, "beats": [{"dialogue": "a", "style": ["x"]}]}], "'style' must be a string"),
])
def test_extract_malformed_input_raises(shots, fragment):
    with pytest.raises(SubtitleError) as exc:
        extract_dialogue_cues(shots)
    assert fragment in str(exc.value)


# --------------------------------------------------------------------------- SRT


def test_render_srt_basic():
    assert render_srt(extract_dialogue_cues(two_shots())) == (
        "1\n00:00:00,500 --> 00:00:02,000\nhi\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nx\ny\n\n"
    )


def test_render_srt_empty():
    assert render_srt([]) == ""


@pytest.mark.parametrize(("seconds", "expected"), [
    (0.0, "00:00:00,000"),
    (0.0004, "00:00:00,000"),
    (0.0005, "00:00:00,001"),
    (1.2345, "00:00:01,235"),
    (59.9996, "00:01:00,000"),
    (3661.25, "01:01:01,250"),
    (360000.0, "100:00:00,000"),
])
def test_srt_timestamp_rounding(seconds, expected):
    assert subtitles._srt_time(seconds) == expected


def test_srt_uses_cue_index_and_collapses_blank_lines():
    out = render_srt([cue(index=7, text="a\n\n\nb  \r\nc")])
    assert out == "7\n00:00:00,000 --> 00:00:01,000\na\nb\nc\n\n"


def test_srt_sub_millisecond_cue_raises():
    with pytest.raises(SubtitleError, match="one millisecond"):
        render_srt([cue(start=1.0, end=1.0002)])


@pytest.mark.parametrize(("bad", "fragment"), [
    (cue(index=0), "'index'"),
    (cue(index=True), "'index'"),
    (cue(start=-0.5), "negative 'start_sec'"),
    (cue(start=2, end=1), "greater than"),
    (cue(end=float("inf")), "finite"),
    (cue(text="  "), "'text'"),
    (cue(speaker=None), "'speaker'"),
    (cue(style=1), "'style'"),
])
def test_render_rejects_bad_cues(bad, fragment):
    for render in (render_srt, render_ass):
        with pytest.raises(SubtitleError, match=fragment):
            render([bad])


@pytest.mark.parametrize("bad", ["x", {"a": 1}, 3, [("not", "a", "cue")]])
def test_render_rejects_non_cue_iterables(bad):
    with pytest.raises(SubtitleError):
        render_srt(bad)


def test_write_srt_round_trip(tmp_path):
    cues = extract_dialogue_cues(two_shots())
    path = write_srt(cues, tmp_path / "out.srt")
    assert path == tmp_path / "out.srt"
    assert path.read_bytes() == render_srt(cues).encode("utf-8")
    assert b"\r" not in path.read_bytes()


def test_write_rejects_directory(tmp_path):
    with pytest.raises(SubtitleError, match="directory"):
        write_srt([cue()], tmp_path)
    with pytest.raises(SubtitleError, match="directory"):
        write_ass([cue()], tmp_path)


# --------------------------------------------------------------------------- ASS


@pytest.mark.parametrize(("seconds", "expected"), [
    (0.0, "0:00:00.00"),
    (0.004, "0:00:00.00"),
    (0.005, "0:00:00.01"),
    (1.234, "0:00:01.23"),
    (59.996, "0:01:00.00"),
    (3661.25, "1:01:01.25"),
    (36000.0, "10:00:00.00"),
])
def test_ass_timestamp_rounding(seconds, expected):
    assert subtitles._ass_time(seconds) == expected


def test_render_ass_structure_and_events():
    out = render_ass(extract_dialogue_cues(two_shots()))
    assert out.startswith("[Script Info]\nTitle: animepipe\nScriptType: v4.00+\n")
    assert "PlayResX: 1920\nPlayResY: 1080\n" in out
    assert "\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize," in out
    assert "\nStyle: Default," in out
    assert "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" in out
    assert ass_events(out) == [
        "Dialogue: 0,0:00:00.50,0:00:02.00,Default,Narrator,0,0,0,,hi",
        "Dialogue: 0,0:00:03.00,0:00:05.00,Default,,0,0,0,,x\\Ny",
    ]
    assert out.endswith("\n") and "\r" not in out


def test_render_ass_style_line_matches_format_field_count():
    out = render_ass([cue(style="Shout")])
    fmt = next(line for line in out.splitlines() if line.startswith("Format: Name"))
    styles = [line for line in out.splitlines() if line.startswith("Style: ")]
    assert [s.split(":", 1)[1].split(",")[0].strip() for s in styles] == ["Default", "Shout"]
    for s in styles:
        assert len(s.split(",")) == len(fmt.split(","))


def test_render_ass_empty_keeps_header():
    out = render_ass([])
    assert ass_events(out) == []
    assert out.rstrip("\n").endswith("Effect, Text")


def test_render_ass_title_and_play_res():
    out = render_ass([], title="  My \n Title ", play_res_x=1280, play_res_y=720)
    assert "Title: My Title\n" in out
    assert "PlayResX: 1280\nPlayResY: 720\n" in out


@pytest.mark.parametrize("kw", [{"play_res_x": 0}, {"play_res_y": -1}, {"play_res_x": 1.5},
                                {"play_res_y": True}, {"title": 5}])
def test_render_ass_rejects_bad_options(kw):
    with pytest.raises(SubtitleError):
        render_ass([], **kw)


@pytest.mark.parametrize(("text", "expected"), [
    ("plain", "plain"),
    ("{\\b1}bold", "\\{\\" + ZWSP + "b1\\}bold"),
    ("a\nb", "a\\Nb"),
    ("a\r\nb\rc", "a\\Nb\\Nc"),
    ("C:\\new", "C:\\" + ZWSP + "new"),
    ("end\\", "end\\" + ZWSP),
    ("  pad  ", "pad"),
    ("comma, ok", "comma, ok"),
])
def test_escape_ass_text(text, expected):
    assert escape_ass_text(text) == expected


def test_ass_escaped_text_cannot_add_override_tags():
    event = ass_events(render_ass([cue(text="{\\pos(0,0)}x")]))[0]
    text_field = event.split(",", 9)[9]
    assert "{\\" not in text_field.replace("\\{", "")


@pytest.mark.parametrize("field", ["speaker", "style"])
def test_ass_rejects_commas_in_name_fields(field):
    with pytest.raises(SubtitleError, match="commas"):
        render_ass([cue(**{field: "a,b"})])


def test_ass_sub_centisecond_cue_raises():
    with pytest.raises(SubtitleError, match="centisecond"):
        render_ass([cue(start=1.0, end=1.004)])


def test_write_ass_round_trip(tmp_path):
    cues = extract_dialogue_cues(two_shots())
    path = write_ass(cues, tmp_path / "out.ass", title="T", play_res_x=640, play_res_y=360)
    assert path.read_text(encoding="utf-8") == render_ass(cues, title="T", play_res_x=640, play_res_y=360)


# --------------------------------------------------------------------------- burn-in filter


@pytest.mark.parametrize(("path", "expected"), [
    ("subs.srt", "subtitles=filename=subs.srt"),
    ("subs.ass", "ass=filename=subs.ass"),
    ("SUBS.SSA", "ass=filename=SUBS.SSA"),
    ("dir/my subs.srt", "subtitles=filename=dir/my subs.srt"),
    ("a,b.srt", "subtitles=filename=a\\,b.srt"),
    ("a;b.srt", "subtitles=filename=a\\;b.srt"),
    ("a[1].srt", "subtitles=filename=a\\[1\\].srt"),
    ("C:/x.srt", "subtitles=filename=C\\\\:/x.srt"),
    ("it's.srt", "subtitles=filename=it\\\\\\'s.srt"),
    ("back\\slash.srt", "subtitles=filename=back\\\\\\\\slash.srt"),
])
def test_burnin_filter_escaping(path, expected):
    assert build_burnin_filter(path) == expected


def test_burnin_filter_accepts_pathlike():
    assert build_burnin_filter(Path("x") / "y.ass") == "ass=filename=x/y.ass"


def test_burnin_filter_force_style():
    assert build_burnin_filter("s.srt", force_style="FontSize=24,Bold=1") == (
        "subtitles=filename=s.srt:force_style=FontSize=24\\,Bold=1"
    )
    assert build_burnin_filter("s.srt", force_style="  ") == "subtitles=filename=s.srt"
    assert build_burnin_filter("s.srt", force_style=None) == "subtitles=filename=s.srt"


@pytest.mark.parametrize(("path", "kw"), [
    ("", {}), ("  ", {}), ("a\nb.srt", {}), ("a\x00.srt", {}), (5, {}), (b"x.srt", {}),
    ("s.srt", {"force_style": 3}), ("s.srt", {"force_style": "a\nb"}),
])
def test_burnin_filter_rejects_bad_input(path, kw):
    with pytest.raises(SubtitleError):
        build_burnin_filter(path, **kw)


def _ffmpeg_has_libass() -> bool:
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    out = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, check=False)
    return " subtitles " in out.stdout and " ass " in out.stdout


@pytest.mark.skipif(not _ffmpeg_has_libass(), reason="ffmpeg with libass not installed")
@pytest.mark.parametrize(("name", "writer", "force_style"), [
    ("odd, name: it's [v1];.srt", write_srt, "FontSize=24,Bold=1"),
    ("odd, name: it's [v1];.ass", write_ass, None),
])
def test_burnin_filter_is_accepted_by_ffmpeg(tmp_path, name, writer, force_style):
    sub = writer([cue(text="{\\b1} C:\\new, ok")], tmp_path / name)
    spec = build_burnin_filter(sub, force_style=force_style)
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
         "-i", "color=black:s=320x240:d=1", "-vf", spec, "-frames:v", "1", "-f", "null", "-"],
        capture_output=True, text=True, check=False, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


# --------------------------------------------------------------------------- added edge cases


def test_null_timing_fields_are_errors_like_timeline():
    with pytest.raises(SubtitleError, match="finite numbers"):
        extract_dialogue_cues([{"duration_s": 2, "beats": [{"dialogue": "a", "start_s": None, "end_s": None}]}])
    with pytest.raises(SubtitleError):
        extract_dialogue_cues([{"duration_s": 2, "start_s": None}])


def test_tuple_sequence_is_accepted():
    assert extract_dialogue_cues(tuple(two_shots())) == extract_dialogue_cues(two_shots())


def test_generator_of_cues_renders():
    assert render_srt(c for c in [cue()]) == "1\n00:00:00,000 --> 00:00:01,000\nline\n\n"


def test_empty_style_on_cue_falls_back_to_default():
    event = ass_events(render_ass([cue(style="  ")]))[0]
    assert event.split(",")[3] == "Default"


def test_written_files_are_utf8(tmp_path):
    text = "caf\u00e9 \u2014 \u2603"
    srt = write_srt([cue(text=text)], tmp_path / "u.srt")
    ass = write_ass([cue(text=text)], tmp_path / "u.ass")
    assert text in srt.read_text(encoding="utf-8")
    assert text in ass.read_text(encoding="utf-8")
