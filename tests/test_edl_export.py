"""Tests for post/edl_export.py (Wave 3 Slice 6): CMX 3600 EDL and OTIO JSON export.

All inputs are synthetic. Offline and deterministic; files are written only under
tmp_path.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from typing import Any, cast
import pytest

from animepipe.post import timeline
from animepipe.post.edl_export import (
    Cut,
    EdlExportError,
    Transition,
    duration_frames,
    export_cmx3600_edl,
    export_otio_json,
    format_timecode,
    frames_to_seconds,
    seconds_to_frames,
    timecode_to_frames,
)

EVENT_RE = re.compile(
    r"^(\d{3})  (\S+)\s+V     (C        |D    \d{3} )"
    r"(\d{2}:\d{2}:\d{2}:\d{2}) (\d{2}:\d{2}:\d{2}:\d{2}) "
    r"(\d{2}:\d{2}:\d{2}:\d{2}) (\d{2}:\d{2}:\d{2}:\d{2})$"
)


def three_cuts() -> list[dict]:
    return [
        {"shot_id": "shot_a", "duration_s": 2.0},
        {"shot_id": "shot_b", "duration_s": 3.0, "source_in_s": 1.0},
        {"shot_id": "shot_c", "duration_s": 1.5},
    ]


def event_lines(edl: str) -> list[re.Match]:
    out = []
    for line in edl.splitlines():
        m = EVENT_RE.match(line)
        if m:
            out.append(m)
    return out


# --------------------------------------------------------------------------- timecode


@pytest.mark.parametrize(
    ("frames", "expected"),
    [
        (0, "00:00:00:00"),
        (1, "00:00:00:01"),
        (23, "00:00:00:23"),
        (24, "00:00:01:00"),
        (25, "00:00:01:01"),
        (24 * 59 + 23, "00:00:59:23"),
        (24 * 60, "00:01:00:00"),
        (24 * 60 * 59 + 24 * 59 + 23, "00:59:59:23"),
        (24 * 3600, "01:00:00:00"),
        (24 * 3600 * 10 + 24 * 61 + 5, "10:01:01:05"),
        (24 * 3600 * 99 + 24 * 3599 + 23, "99:59:59:23"),
    ],
)
def test_format_timecode_24fps_rollover(frames, expected):
    assert format_timecode(frames) == expected
    assert format_timecode(frames, 24) == expected


def test_timecode_round_trip_every_frame_over_two_hours():
    for frames in range(0, 24 * 7200, 7):
        assert timecode_to_frames(format_timecode(frames)) == frames


def test_format_timecode_rejects_bad_input():
    with pytest.raises(EdlExportError):
        format_timecode(-1)
    with pytest.raises(EdlExportError):
        format_timecode(cast(Any, 1.5))
    with pytest.raises(EdlExportError):
        format_timecode(cast(Any, True))
    with pytest.raises(EdlExportError):
        format_timecode(24 * 3600 * 100)


@pytest.mark.parametrize("bad", ["1:00:00:00", "00:00:00;00", "00:60:00:00", "00:00:60:00", "00:00:00:24", "abc", 5])
def test_timecode_to_frames_rejects_bad_input(bad):
    with pytest.raises(EdlExportError):
        timecode_to_frames(cast(Any, bad))


def test_nominal_rate_for_fractional_fps():
    assert format_timecode(24, 23.976) == "00:00:01:00"
    assert format_timecode(30, 29.97) == "00:00:01:00"


@pytest.mark.parametrize("fps", [0, -24, float("nan"), float("inf"), "24", True])
def test_bad_fps_rejected(fps):
    with pytest.raises(EdlExportError):
        format_timecode(0, fps)
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(three_cuts(), fps=fps)


# --------------------------------------------------------------------------- frame math


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0.0, 0),
        (1.0, 24),
        (0.5, 12),
        (1.5 / 24, 2),  # exactly 1.5 frames rounds half away from zero
        (0.5 / 24, 1),
        (2.0 / 24, 2),
        (1 / 24 * 0.49, 0),
        (10.0, 240),
    ],
)
def test_seconds_to_frames_half_up(seconds, expected):
    assert seconds_to_frames(seconds) == expected


def test_seconds_to_frames_negative_matches_timeline_rounding():
    assert seconds_to_frames(-1.5 / 24) == -1


def test_frame_math_round_trip_and_duration():
    assert frames_to_seconds(48) == 2.0
    assert frames_to_seconds(12) == 0.5
    assert duration_frames(1.0, 3.5) == 60
    for frames in range(0, 500):
        assert seconds_to_frames(frames_to_seconds(frames)) == frames


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "1", None, True])
def test_seconds_to_frames_rejects_non_finite(bad):
    with pytest.raises(EdlExportError):
        seconds_to_frames(cast(Any, bad))


# --------------------------------------------------------------------------- EDL syntax


def test_edl_header_and_cut_events():
    edl = export_cmx3600_edl(three_cuts(), title="My Sequence")
    lines = edl.splitlines()
    assert lines[0] == "TITLE: My Sequence"
    assert lines[1] == "FCM: NON-DROP FRAME"
    assert lines[2] == ""
    assert edl.endswith("\n")
    assert "\r" not in edl
    events = event_lines(edl)
    assert len(events) == 3
    assert [e.group(1) for e in events] == ["001", "002", "003"]
    assert all(e.group(3) == "C        " for e in events)
    assert lines[3].startswith("001  SHOT_A   V     C        ")


def test_edl_default_title_and_title_cleaning():
    assert export_cmx3600_edl(three_cuts()).startswith("TITLE: ANIMEPIPE_SEQ\n")
    assert export_cmx3600_edl(three_cuts(), title="  a \n b ").startswith("TITLE: a b\n")
    assert export_cmx3600_edl(three_cuts(), title="").startswith("TITLE: ANIMEPIPE_SEQ\n")
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(three_cuts(), title=cast(Any, 5))


def test_edl_clip_name_comments_follow_each_event():
    lines = export_cmx3600_edl(three_cuts()).splitlines()
    comments = [line for line in lines if line.startswith("* FROM CLIP NAME: ")]
    assert comments == [
        "* FROM CLIP NAME: shot_a",
        "* FROM CLIP NAME: shot_b",
        "* FROM CLIP NAME: shot_c",
    ]
    for i, line in enumerate(lines):
        if EVENT_RE.match(line):
            assert lines[i + 1].startswith("* FROM CLIP NAME: ")


def test_edl_timecodes_for_sequential_cuts():
    events = event_lines(export_cmx3600_edl(three_cuts()))
    # shot_a: 2 s = 48 frames, record 0..48
    assert events[0].groups()[3:] == ("00:00:00:00", "00:00:02:00", "00:00:00:00", "00:00:02:00")
    # shot_b: source starts at 1 s, 3 s long, record 2..5 s
    assert events[1].groups()[3:] == ("00:00:01:00", "00:00:04:00", "00:00:02:00", "00:00:05:00")
    # shot_c: 1.5 s = 36 frames, record 5..6.5 s
    assert events[2].groups()[3:] == ("00:00:00:00", "00:00:01:12", "00:00:05:00", "00:00:06:12")


def test_edl_record_positions_explicit():
    cuts = [
        {"shot_id": "a", "record_in_s": 0.0, "record_out_s": 1.0},
        {"shot_id": "b", "record_in_s": 1.0, "record_out_s": 2.5},
    ]
    events = event_lines(export_cmx3600_edl(cuts))
    assert events[1].group(6) == "00:00:01:00"
    assert events[1].group(7) == "00:00:02:12"


def test_edl_past_one_minute_and_one_hour():
    cuts = [{"shot_id": "long", "duration_s": 3600.0 + 60.0 + 1.0}]
    events = event_lines(export_cmx3600_edl(cuts))
    assert events[0].group(5) == "01:01:01:00"


def test_edl_matches_timeline_module_for_plain_cuts():
    cuts = three_cuts()
    assert export_cmx3600_edl(cuts, title="Seq") == timeline.export_cmx3600_edl(cuts, 24, title="Seq")


def test_edl_reel_names():
    cuts = [
        {"shot_id": "a", "reel": "reel 1", "duration_s": 1.0},
        {"shot_id": "a-very-long-shot-name", "duration_s": 1.0},
    ]
    events = event_lines(export_cmx3600_edl(cuts))
    assert events[0].group(2) == "REEL_1"
    assert events[1].group(2) == "A_VERY_L"


def test_empty_cuts_give_header_only():
    assert export_cmx3600_edl([]) == "TITLE: ANIMEPIPE_SEQ\nFCM: NON-DROP FRAME\n\n"
    doc = export_otio_json([])
    assert doc["tracks"]["children"][0]["children"] == []


# --------------------------------------------------------------------------- dissolves


def dissolve_cuts(frames: int = 12) -> list[dict]:
    return [
        {"shot_id": "shot_a", "duration_s": 2.0, "source_in_s": 1.0},
        {
            "shot_id": "shot_b",
            "duration_s": 3.0,
            "source_in_s": 2.0,
            "transition": {"type": "dissolve", "duration_frames": frames},
        },
        {"shot_id": "shot_c", "duration_s": 1.0, "transition": "cut"},
    ]


def test_edl_dissolve_two_line_form():
    edl = export_cmx3600_edl(dissolve_cuts(12))
    lines = edl.splitlines()
    events = event_lines(edl)
    # 3 cuts + 1 extra outgoing line for the dissolve
    assert len(events) == 4
    assert [e.group(1) for e in events] == ["001", "002", "002", "003"]
    out_line, in_line = events[1], events[2]
    assert out_line.group(3) == "C        "
    assert in_line.group(3) == "D    012 "
    # cut point at record 2 s = frame 48; centred 12-frame dissolve spans 42..54
    assert out_line.group(6) == "00:00:01:18"
    assert out_line.group(7) == "00:00:02:06"
    assert in_line.group(6) == "00:00:01:18"
    assert in_line.group(7) == "00:00:05:00"
    # outgoing source: shot_a source 24..72, tail half is 6 frames -> 66..78
    assert out_line.group(4) == "00:00:02:18"
    assert out_line.group(5) == "00:00:03:06"
    # incoming source: shot_b starts at 48, minus 6 -> 42
    assert in_line.group(4) == "00:00:01:18"
    assert in_line.group(5) == "00:00:05:00"
    # outgoing line names the outgoing clip, incoming line names the incoming clip
    idx = lines.index(next(line for line in lines if line.startswith("002") and " D " in line))
    assert lines[idx - 1] == "* FROM CLIP NAME: shot_a"
    assert lines[idx + 1] == "* FROM CLIP NAME: shot_b"


def test_edl_odd_length_dissolve_offsets():
    events = event_lines(export_cmx3600_edl(dissolve_cuts(5)))
    # half_in = 2, half_out = 3 around record frame 48 -> 46..51
    assert events[2].group(3) == "D    005 "
    assert events[1].group(6) == format_timecode(46)
    assert events[1].group(7) == format_timecode(51)


def test_dissolve_duration_in_seconds():
    a = dissolve_cuts(12)
    b = dissolve_cuts(12)
    b[1]["transition"] = {"type": "dissolve", "duration_s": 0.5}
    assert export_cmx3600_edl(a) == export_cmx3600_edl(b)


def test_dissolve_type_alias():
    a = dissolve_cuts(12)
    b = dissolve_cuts(12)
    b[1]["transition"] = {"type": "D", "duration_frames": 12}
    assert export_cmx3600_edl(a) == export_cmx3600_edl(b)


def test_consecutive_dissolves():
    cuts = [
        {"shot_id": "a", "duration_s": 4.0, "source_in_s": 1.0},
        {"shot_id": "b", "duration_s": 4.0, "source_in_s": 1.0,
         "transition": {"type": "dissolve", "duration_frames": 10}},
        {"shot_id": "c", "duration_s": 4.0, "source_in_s": 1.0,
         "transition": {"type": "dissolve", "duration_frames": 10}},
    ]
    events = event_lines(export_cmx3600_edl(cuts))
    assert [e.group(1) for e in events] == ["001", "002", "002", "003", "003"]


@pytest.mark.parametrize(
    "transition",
    [
        "dissolve",
        {"type": "dissolve"},
        {"type": "dissolve", "duration_frames": 0},
        {"type": "dissolve", "duration_frames": -3},
        {"type": "dissolve", "duration_frames": 2.5},
        {"type": "dissolve", "duration_frames": True},
        {"type": "dissolve", "duration_frames": 4, "duration_s": 1.0},
        {"type": "dissolve", "duration_s": "1"},
        {"type": "wipe", "duration_frames": 4},
        {"type": 3},
        7,
        ["dissolve"],
    ],
)
def test_bad_transitions_rejected(transition):
    cuts = three_cuts()
    cuts[1]["transition"] = transition
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(cuts)
    with pytest.raises(EdlExportError):
        export_otio_json(cuts)


def test_first_cut_cannot_dissolve():
    cuts = three_cuts()
    cuts[0]["transition"] = {"type": "dissolve", "duration_frames": 4}
    with pytest.raises(EdlExportError, match="first cut"):
        export_cmx3600_edl(cuts)


def test_dissolve_longer_than_neighbour_rejected():
    cuts = [
        {"shot_id": "a", "duration_s": 0.5},
        {"shot_id": "b", "duration_s": 3.0, "source_in_s": 2.0,
         "transition": {"type": "dissolve", "duration_frames": 26}},
    ]
    with pytest.raises(EdlExportError, match="does not fit"):
        export_cmx3600_edl(cuts)


def test_dissolve_without_incoming_handle_rejected():
    cuts = [
        {"shot_id": "a", "duration_s": 2.0},
        {"shot_id": "b", "duration_s": 2.0,
         "transition": {"type": "dissolve", "duration_frames": 12}},
    ]
    with pytest.raises(EdlExportError, match="incoming handle"):
        export_cmx3600_edl(cuts)


def test_dissolve_outgoing_handle_checked_when_available_frames_given():
    cuts = dissolve_cuts(12)
    cuts[0]["source_available_frames"] = 72  # shot_a uses source frames 24..72 exactly
    with pytest.raises(EdlExportError, match="outgoing handle"):
        export_cmx3600_edl(cuts)
    cuts[0]["source_available_frames"] = 78
    assert "D    012" in export_cmx3600_edl(cuts)
    cuts[0]["source_available_frames"] = -1
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(cuts)


def test_dissolve_over_999_frames_rejected_for_edl():
    cuts = [
        {"shot_id": "a", "duration_s": 100.0, "source_in_s": 50.0},
        {"shot_id": "b", "duration_s": 100.0, "source_in_s": 50.0,
         "transition": {"type": "dissolve", "duration_frames": 1000}},
    ]
    with pytest.raises(EdlExportError, match="999"):
        export_cmx3600_edl(cuts)


# --------------------------------------------------------------------------- invalid cuts


@pytest.mark.parametrize(
    "cuts",
    [
        [{"shot_id": "a"}],
        [{"duration_s": 1.0}],
        [{"shot_id": "a", "duration_s": 0.0}],
        [{"shot_id": "a", "duration_s": -1.0}],
        [{"shot_id": "a", "duration_s": "1"}],
        [{"shot_id": "a", "duration_s": 0.01}],
        ["not a dict"],
        [
            {"shot_id": "a", "record_in_s": 0.0, "record_out_s": 1.0},
            {"shot_id": "b", "record_in_s": 2.0, "record_out_s": 3.0},
        ],
        [
            {"shot_id": "a", "record_in_s": 0.0, "record_out_s": 2.0},
            {"shot_id": "b", "record_in_s": 1.0, "record_out_s": 3.0},
        ],
        [{"shot_id": "a", "duration_s": 2.0, "source_in_s": 0.0, "source_out_s": 4.0}],
    ],
)
def test_invalid_cuts_rejected(cuts):
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(cuts)
    with pytest.raises(EdlExportError):
        export_otio_json(cuts)


def test_non_sequence_cuts_rejected():
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(cast(Any, "abc"))
    with pytest.raises(EdlExportError):
        export_otio_json(cast(Any, {"shot_id": "a"}))


def test_more_than_999_events_rejected():
    cuts = [{"shot_id": f"s{i}", "duration_s": 1.0} for i in range(1000)]
    with pytest.raises(EdlExportError, match="999"):
        export_cmx3600_edl(cuts)


def test_error_is_value_error():
    assert issubclass(EdlExportError, ValueError)


# --------------------------------------------------------------------------- OTIO JSON


def test_otio_top_level_structure():
    doc = export_otio_json(three_cuts(), name="Seq One")
    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["name"] == "Seq One"
    assert doc["metadata"] == {}
    assert doc["global_start_time"] is None
    stack = doc["tracks"]
    assert stack["OTIO_SCHEMA"] == "Stack.1"
    assert stack["name"] == "tracks"
    assert len(stack["children"]) == 1
    track = stack["children"][0]
    assert track["OTIO_SCHEMA"] == "Track.1"
    assert track["kind"] == "Video"
    assert track["name"] == "V1"
    assert len(track["children"]) == 3


def test_otio_default_name():
    assert export_otio_json(three_cuts())["name"] == "ANIMEPIPE_SEQ"


def test_otio_clip_structure_and_ranges():
    clips = export_otio_json(three_cuts())["tracks"]["children"][0]["children"]
    for clip in clips:
        assert clip["OTIO_SCHEMA"] == "Clip.2"
        assert clip["enabled"] is True
        assert clip["effects"] == [] and clip["markers"] == []
        assert clip["active_media_reference_key"] == "DEFAULT_MEDIA"
        ref = clip["media_references"]["DEFAULT_MEDIA"]
        assert ref["OTIO_SCHEMA"] == "ExternalReference.1"
        assert ref["available_range"] is None
        rng = clip["source_range"]
        assert rng["OTIO_SCHEMA"] == "TimeRange.1"
        for rt in (rng["start_time"], rng["duration"]):
            assert rt["OTIO_SCHEMA"] == "RationalTime.1"
            assert rt["rate"] == 24.0
            assert isinstance(rt["value"], float)
    assert [c["name"] for c in clips] == ["shot_a", "shot_b", "shot_c"]
    assert clips[0]["source_range"]["start_time"]["value"] == 0.0
    assert clips[0]["source_range"]["duration"]["value"] == 48.0
    assert clips[1]["source_range"]["start_time"]["value"] == 24.0
    assert clips[1]["source_range"]["duration"]["value"] == 72.0
    assert clips[2]["source_range"]["duration"]["value"] == 36.0
    assert clips[0]["media_references"]["DEFAULT_MEDIA"]["target_url"] == "shot_a.mp4"


def test_otio_total_duration_matches_sum_of_cuts():
    clips = export_otio_json(three_cuts())["tracks"]["children"][0]["children"]
    assert sum(c["source_range"]["duration"]["value"] for c in clips) == 48 + 72 + 36


def test_otio_dissolve_becomes_transition_between_clips():
    children = export_otio_json(dissolve_cuts(12))["tracks"]["children"][0]["children"]
    assert [c["OTIO_SCHEMA"] for c in children] == [
        "Clip.2",
        "Transition.1",
        "Clip.2",
        "Clip.2",
    ]
    trans = children[1]
    assert trans["transition_type"] == "SMPTE_Dissolve"
    assert trans["in_offset"] == {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 6.0}
    assert trans["out_offset"] == {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 6.0}


def test_otio_odd_dissolve_offsets():
    children = export_otio_json(dissolve_cuts(5))["tracks"]["children"][0]["children"]
    assert children[1]["in_offset"]["value"] == 2.0
    assert children[1]["out_offset"]["value"] == 3.0


def test_otio_relative_media_paths_kept_and_cleaned():
    cuts = [
        {"shot_id": "a", "duration_s": 1.0, "media_path": "clips/a.mov"},
        {"shot_id": "b", "duration_s": 1.0, "source_path": "./renders/b.mp4"},
        {"shot_id": "c", "duration_s": 1.0, "clip_path": "c.mp4"},
    ]
    clips = export_otio_json(cuts)["tracks"]["children"][0]["children"]
    urls = [c["media_references"]["DEFAULT_MEDIA"]["target_url"] for c in clips]
    assert urls == ["clips/a.mov", "renders/b.mp4", "c.mp4"]


@pytest.mark.parametrize(
    "bad",
    [
        "/abs/a.mp4",
        "/" + "workspace/project/a.mp4",
        "C:/a.mp4",
        "C:\\a.mp4",
        "clips\\a.mp4",
        "../a.mp4",
        "clips/../../a.mp4",
        "~/a.mp4",
        "file:///a.mp4",
        "",
        "   ",
        5,
    ],
)
def test_otio_rejects_non_portable_media_paths(bad):
    cuts = [{"shot_id": "a", "duration_s": 1.0, "media_path": bad}]
    with pytest.raises(EdlExportError):
        export_otio_json(cuts)


def test_otio_json_has_no_absolute_paths():
    text = json.dumps(export_otio_json(three_cuts()))
    assert "/" + "workspace" not in text
    assert "/home" not in text


def test_otio_output_is_json_serializable_and_round_trips():
    doc = export_otio_json(dissolve_cuts())
    assert json.loads(json.dumps(doc)) == doc


# --------------------------------------------------------------------------- files and determinism


def test_output_path_writes_same_bytes(tmp_path: Path):
    edl_path = tmp_path / "seq.edl"
    text = export_cmx3600_edl(dissolve_cuts(), output_path=edl_path)
    assert edl_path.read_bytes() == text.encode("utf-8")

    otio_path = tmp_path / "seq.otio"
    doc = export_otio_json(dissolve_cuts(), output_path=str(otio_path))
    assert json.loads(otio_path.read_text(encoding="utf-8")) == doc
    assert otio_path.read_bytes().endswith(b"\n")


def test_output_path_missing_directory_rejected(tmp_path: Path):
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(three_cuts(), output_path=tmp_path / "missing" / "a.edl")
    with pytest.raises(EdlExportError):
        export_otio_json(three_cuts(), output_path=tmp_path / "missing" / "a.otio")
    with pytest.raises(EdlExportError):
        export_cmx3600_edl(three_cuts(), output_path=cast(Any, 5))


def test_repeated_exports_are_identical(tmp_path: Path):
    cuts = dissolve_cuts()
    assert export_cmx3600_edl(cuts) == export_cmx3600_edl(cuts)
    a = tmp_path / "a.otio"
    b = tmp_path / "b.otio"
    export_otio_json(cuts, output_path=a)
    export_otio_json(cuts, output_path=b)
    assert a.read_bytes() == b.read_bytes()
    assert json.dumps(export_otio_json(cuts)) == json.dumps(export_otio_json(cuts))


def test_exports_identical_across_processes_and_hash_seeds(tmp_path: Path):
    code = (
        "import json\n"
        "from animepipe.post.edl_export import export_cmx3600_edl, export_otio_json\n"
        f"cuts = {dissolve_cuts()!r}\n"
        "import sys\n"
        "sys.stdout.write(export_cmx3600_edl(cuts))\n"
        "sys.stdout.write(json.dumps(export_otio_json(cuts), indent=2))\n"
    )
    root = Path(__file__).resolve().parents[1]
    outputs = []
    for seed in ("0", "1", "12345"):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=root,
            env={"PYTHONPATH": str(root), "PYTHONHASHSEED": seed, "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1] == outputs[2]
    expected = export_cmx3600_edl(dissolve_cuts()) + json.dumps(
        export_otio_json(dissolve_cuts()), indent=2
    )
    assert outputs[0] == expected


def test_input_not_mutated():
    cuts = dissolve_cuts()
    snapshot = json.dumps(cuts, sort_keys=True)
    export_cmx3600_edl(cuts)
    export_otio_json(cuts)
    assert json.dumps(cuts, sort_keys=True) == snapshot


def test_dataclasses_available():
    assert Cut.__dataclass_fields__ and Transition(kind="dissolve", frames=4).frames == 4
