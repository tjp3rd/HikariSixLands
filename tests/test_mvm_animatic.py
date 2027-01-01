"""W2-C full-song animatic with synthetic story intercuts (BUILD-WAVES section 3.4 row W2-C)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from animepipe.lipsync.animatic import AnimaticError, plan_animatic_cuts
from animepipe.post.song_assembly import build_song_animatic
from test_mvm_song_assembly import TOTAL, Song, _frames, _pcm_from_video

pytest_plugins = ["test_mvm_song_assembly"]

SHOTS = [
    {"cut_id": "shot_a1", "clip": "shot_a.mp4", "start_sample": 0, "end_sample": 480000},
    {"cut_id": "shot_b1", "clip": "shot_b.mp4", "start_sample": 480000, "end_sample": TOTAL},
]
STORY = {"story_x": {"clip_id": "story_x", "path": "story_x.mp4", "sha256": "0" * 64}}


def test_intercut_inside_a_shot_splits_it_and_keeps_song_clock() -> None:
    cuts = plan_animatic_cuts(SHOTS, [{"clip_id": "story_x", "start_sample": 240000, "end_sample": 400000}],
                              STORY, TOTAL)
    assert [(c["cut_id"], c["kind"], c["start_sample"], c["end_sample"]) for c in cuts] == [
        ("shot_a1__part1", "shot", 0, 240000),
        ("story_x", "story_intercut", 240000, 400000),
        ("shot_a1__part2", "shot", 400000, 480000),
        ("shot_b1", "shot", 480000, TOTAL),
    ]
    assert cuts[1]["lip_sync_enabled"] is False
    assert cuts[2]["source_in_frame"] == 200  # 400000 / 2000: the kept tail stays on the song clock
    assert cuts[0]["lip_sync_enabled"] is True


def test_intercut_across_a_shot_boundary_is_inserted_once() -> None:
    cuts = plan_animatic_cuts(SHOTS, [{"clip_id": "story_x", "start_sample": 400000, "end_sample": 560000}],
                              STORY, TOTAL)
    assert [(c["cut_id"], c["start_sample"], c["end_sample"]) for c in cuts] == [
        ("shot_a1__part1", 0, 400000),
        ("story_x", 400000, 560000),
        ("shot_b1__part1", 560000, TOTAL),
    ]
    assert cuts[2]["source_in_frame"] == 40  # (560000 - 480000) / 2000


def test_intercut_without_any_leaves_shots_unchanged() -> None:
    cuts = plan_animatic_cuts(SHOTS, [], STORY, TOTAL)
    assert [c["cut_id"] for c in cuts] == ["shot_a1", "shot_b1"]


@pytest.mark.parametrize("intercuts,match", [
    ([{"clip_id": "story_missing", "start_sample": 0, "end_sample": 2000}], "story_clips"),
    ([{"clip_id": "story_x", "start_sample": 100000, "end_sample": 300000},
      {"clip_id": "story_x", "start_sample": 200000, "end_sample": 400000}], "overlap|only once"),
    ([{"clip_id": "story_x", "start_sample": 100000, "end_sample": TOTAL + 1}], "end_sample"),
])
def test_invalid_intercuts_are_rejected(intercuts, match) -> None:
    with pytest.raises(AnimaticError, match=match):
        plan_animatic_cuts(SHOTS, intercuts, STORY, TOTAL)


def test_full_song_animatic_renders_with_intercut_as_finished_clip(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "animatic"
    receipt = build_song_animatic(
        SHOTS, [{"clip_id": "story_x", "start_sample": 240000, "end_sample": 400000}],
        song.master, song.sidecar, out, base_dir=song.dir,
    )
    assert receipt["passed"], receipt["errors"]
    assert _frames(out / "song_assembly.mp4") == 576
    assert _pcm_from_video(out / "song_assembly.mp4", 1).shape[0] == TOTAL
    cuts = json.loads((out / "song_cut_list.json").read_text())["cuts"]
    intercuts = [c for c in cuts if c["kind"] == "story_intercut"]
    assert len(intercuts) == 1
    assert intercuts[0]["lip_sync_enabled"] is False
    assert intercuts[0]["clip_sha256"] == json.loads(song.sidecar.read_text())["story_clips"][0]["sha256"]
    assert (out / "song_assembly_receipt.json").is_file()


def test_animatic_is_deterministic(song: Song, tmp_path: Path) -> None:
    hashes = []
    for name in ("a", "b"):
        build_song_animatic(SHOTS, [{"clip_id": "story_x", "start_sample": 240000, "end_sample": 400000}],
                            song.master, song.sidecar, tmp_path / name, base_dir=song.dir)
        hashes.append([(tmp_path / name / n).read_bytes() for n in ("song_assembly.mp4", "song_cut_list.json")])
    assert hashes[0] == hashes[1]
