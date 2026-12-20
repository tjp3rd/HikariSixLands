"""Full $0 offline end-to-end studio chain over the Wave 6 (v1.4) Python APIs.

Chain per workspace (synthetic, non-canon inputs):
fan_loop (audience prompt triage + response pack) -> cast_sheet + dialogue_timing +
camera_blocking -> cel_shading + motion_blur + lighting_rig + depth_composite +
end_card -> gif_preview + audio_stems_export + chapter_markers + localization ->
audio_clipping + flicker_detect + prompt_ab -> playbook_export + job_scheduler +
snapshot_verify.

The chain runs twice in separate temp workspaces. Media and JSON artifacts are
compared across the two runs, text artifacts must not carry absolute host paths,
private terms or retired terms, and $0 enforcement (allow_paid false, zero budgets)
is checked. Everything is written under the pytest temp directory.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import os
import math
import shutil
import struct
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animepipe.adapter.fan_loop import build_fan_response_pack, triage_fan_prompt
from animepipe.adapter.job_scheduler import (
    SchedulerState,
    dequeue_next_job,
    enqueue_job,
    record_job_outcome,
)
from animepipe.adapter.playbook_export import build_playbook_bundle, validate_playbook_bundle
from animepipe.blueprint_3d.depth_composite import (
    DepthCompSpec,
    apply_depth_dof,
    apply_depth_fog,
)
from animepipe.blueprint_3d.lighting_rig import build_lighting_rig, export_blender_lighting_script
from animepipe.contract.cast_sheet import build_cast_sheet, resolve_shot_cast, validate_cast_sheet
from animepipe.contract.chapter_markers import (
    build_chapter_track,
    export_ffmetadata_chapters,
    export_youtube_chapters,
    validate_chapter_track,
)
from animepipe.contract.localization import (
    build_localization_pack,
    check_locale_parity,
    validate_localization_pack,
)
from animepipe.ops import hygiene
from animepipe.ops.snapshot_verify import (
    build_snapshot_inventory,
    compare_snapshot_inventories,
    load_snapshot_inventory,
    write_snapshot_inventory,
)
from animepipe.performance.camera_blocking import (
    StageActor,
    plan_dialogue_blocking,
    validate_blocking_plan,
)
from animepipe.performance.dialogue_timing import (
    DialogueLine,
    build_dialogue_timeline,
    estimate_line_duration_s,
)
from animepipe.post.audio_stems_export import (
    StemSpec,
    export_me_and_dialogue_stems,
    validate_stem_set,
)
from animepipe.post.end_card import EndCardSpec, render_end_card_frame, render_end_card_video
from animepipe.post.gif_preview import PreviewSpec, render_gif_preview, render_webp_preview
from animepipe.puppet_2d.cel_shading import CelShadeSpec, apply_cel_quantization, apply_rim_light
from animepipe.puppet_2d.motion_blur import (
    MotionBlurSpec,
    apply_directional_blur,
    blend_shutter_frames,
)
from animepipe.puppet_2d.renderer import encode_frames_mp4
from animepipe.qa.audio_clipping import audit_audio_clipping
from animepipe.qa.flicker_detect import audit_video_flicker, measure_frame_flicker
from animepipe.skinning.prompt_ab import diff_prompt_variants, generate_prompt_variants
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
HOST_PREFIXES = ("/work" "space/", "/home" "/box/")
RETIRED_TERMS = ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest")
SUPPRESSIONS = ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma")
NETWORK_MODULES = frozenset({"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp"})

FPS = 24
W, H = 160, 96
FRAME_COUNT = 168
SAMPLE_RATE = 48000
END_CARD_DURATION_S = 2.0

FAN_PROMPTS: tuple[dict[str, Any], ...] = (
    {
        "prompt_id": "p_0001",
        "author_id": "viewer_01",
        "text": "two travelers talk at the gate while a lantern swings",
        "submitted_at_s": 10_000.0,
    },
    {
        "prompt_id": "p_0002",
        "author_id": "viewer_02",
        "text": "mail me at fan@example.com about the next scene",
        "submitted_at_s": 10_010.0,
    },
    {
        "prompt_id": "p_0003",
        "author_id": "viewer_03",
        "text": "a premium render please",
        "submitted_at_s": 10_020.0,
        "allow_paid": True,
    },
)

CAST_ENTRIES: tuple[dict[str, Any], ...] = (
    {"entry_id": "char_a", "kind": "character", "label": "Traveler A", "aliases": ["lead"]},
    {"entry_id": "char_b", "kind": "character", "label": "Traveler B"},
    {"entry_id": "prop_lantern", "kind": "prop", "aliases": ["lantern"]},
    {"entry_id": "loc_gate", "kind": "location", "reference_paths": ["locations/gate/bg.png"]},
)

DIALOGUE_LINES: tuple[DialogueLine, ...] = (
    DialogueLine("Is the gate still open?", speaker="char_a", line_id="L1"),
    DialogueLine("Only until the lantern goes out.", speaker="char_b", line_id="L2"),
    DialogueLine("Then we should hurry.", speaker="char_a", line_id="L3"),
)

STAGE_JOBS: tuple[tuple[str, int], ...] = (
    ("cast_and_timing", 5),
    ("look_and_composite", 4),
    ("finishing_and_export", 3),
    ("qa_audit", 2),
    ("playbook_and_snapshot", 1),
)


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rgb(img: Image.Image | np.ndarray) -> np.ndarray:
    if isinstance(img, Image.Image):
        return np.asarray(img.convert("RGB"), dtype=np.uint8).copy()
    arr = np.asarray(img, dtype=np.uint8)
    return arr[..., :3].copy()


def _write_tone(path: Path, freq: float, seconds: float, amp: float = 0.25, channels: int = 1) -> Path:
    n = int(round(seconds * SAMPLE_RATE))
    frames = bytearray()
    for i in range(n):
        v = int(round(amp * 32767 * math.sin(2 * math.pi * freq * i / SAMPLE_RATE)))
        frames += struct.pack("<h", v) * channels
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(frames))
    return path


def _scene_frame(index: int) -> np.ndarray:
    """Synthetic gate scene: gradient sky, ground band and a moving lantern disc."""
    img = Image.new("RGB", (W, H), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    for y in range(H):
        shade = 40 + int(120 * y / H)
        draw.line([(0, y), (W, y)], fill=(shade // 2, shade // 2, shade))
    draw.rectangle([0, H - 24, W, H], fill=(60, 48, 36))
    draw.rectangle([W // 2 - 18, H - 70, W // 2 + 18, H - 24], fill=(30, 26, 24))
    x = 20 + index * 2
    draw.ellipse([x - 6, 40 - 6, x + 6, 40 + 6], fill=(240, 190, 90))
    return np.asarray(img, dtype=np.uint8).copy()


def _depth_map() -> np.ndarray:
    row = np.linspace(0.0, 1.0, H)
    return np.tile(row[:, None], (1, W)).astype(np.float64)


def run_studio(ws: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ws.mkdir(parents=True, exist_ok=True)

    # 1. fan_loop: triage audience prompts and build response packs.
    packs = []
    for prompt in FAN_PROMPTS:
        decision = triage_fan_prompt(prompt)
        packs.append(build_fan_response_pack(decision))
    out["fan_decisions"] = [triage_fan_prompt(p).to_dict() for p in FAN_PROMPTS]
    out["fan_packs"] = [p.to_dict() for p in packs]
    (ws / "fan").mkdir(parents=True, exist_ok=True)
    for pack in packs:
        (ws / "fan" / f"{pack.pack_id}.json").write_text(pack.to_json(), encoding="utf-8")
    accepted = [p for p in packs if p.decision == "accept"]

    # 2. cast_sheet + dialogue_timing + camera_blocking.
    sheet = build_cast_sheet("studio_sheet", [dict(e) for e in CAST_ENTRIES])
    out["cast_sheet"] = sheet
    out["cast_valid"] = validate_cast_sheet(sheet)
    out["shot_cast"] = resolve_shot_cast(
        sheet,
        {"shot_id": "sh010", "location": "loc_gate", "cast": ["lead", "char_b", "lantern"]},
    )
    _write_json(ws / "plan" / "cast_sheet.json", sheet)
    beats = build_dialogue_timeline(DIALOGUE_LINES, fps=FPS)
    out["beats"] = [dataclasses.asdict(b) for b in beats]
    out["line_durations"] = [estimate_line_duration_s(line) for line in DIALOGUE_LINES]
    _write_json(ws / "plan" / "dialogue_timeline.json", out["beats"])
    actors = [StageActor("char_a", 0.0, 0.0), StageActor("char_b", 2.0, 0.0)]
    plan = plan_dialogue_blocking(actors, scene_id="scene_gate", primary_pair=("char_a", "char_b"))
    out["blocking"] = plan.to_dict()
    out["blocking_valid"] = validate_blocking_plan(plan)
    _write_json(ws / "plan" / "blocking.json", plan.to_dict())

    # 3. cel_shading + motion_blur + lighting_rig + depth_composite.
    cel = CelShadeSpec(levels=4)
    depth_spec = DepthCompSpec(fog_strength=0.0, max_blur_radius=3.0)
    depth = _depth_map()
    raw_frames = [_scene_frame(i) for i in range(FRAME_COUNT)]
    shaded = [apply_rim_light(apply_cel_quantization(f, cel), cel) for f in raw_frames]
    blurred = blend_shutter_frames(shaded, MotionBlurSpec(shutter_angle_deg=180.0))
    final_frames: list[np.ndarray] = []
    for frame in blurred:
        streaked = apply_directional_blur(frame, MotionBlurSpec(length_px=2.0, angle_deg=0.0))
        fogged = apply_depth_fog(streaked, depth, depth_spec)
        dof = apply_depth_dof(fogged, depth, depth_spec)
        final_frames.append(_rgb(dof))
    out["frames"] = final_frames
    out["fog_identity"] = bool(
        np.array_equal(_rgb(apply_depth_fog(final_frames[0], depth, depth_spec)), final_frames[0])
    )
    for i, frame in enumerate(final_frames):
        (ws / "frames").mkdir(parents=True, exist_ok=True)
        Image.fromarray(frame, "RGB").save(ws / "frames" / f"f_{i:03d}.png")
    rig = build_lighting_rig("moody_low_key", rig_id="studio_rig", allow_paid=False)
    out["lighting"] = rig.to_dict()
    script = export_blender_lighting_script(rig, allow_paid=False)
    out["lighting_script"] = script
    (ws / "plan" / "lighting.py.txt").write_text(script, encoding="utf-8")
    _write_json(ws / "plan" / "lighting_rig.json", rig.to_dict())

    # 3b. end_card.
    end_spec = EndCardSpec(
        aspect_ratio="16:9",
        width=320,
        height=180,
        title="Next Chapter",
        subtitle="Studio preview",
        cta_text="Watch more",
        duration_s=END_CARD_DURATION_S,
        fps=float(FPS),
        fade_in_s=0.25,
        fade_out_s=0.25,
        allow_paid=False,
    )
    end_frame = render_end_card_frame(end_spec)
    (ws / "finish").mkdir(parents=True, exist_ok=True)
    end_frame.save(ws / "finish" / "end_card.png")
    out["end_card_frame_size"] = end_frame.size
    out["end_card"] = render_end_card_video(end_spec, ws / "finish" / "end_card.mp4")

    # 4. Encode the shot, then gif_preview + audio_stems_export + chapters + localization.
    shot_path = ws / "finish" / "shot.mp4"
    encode_frames_mp4(final_frames, FPS, shot_path)
    (ws / "preview").mkdir(parents=True, exist_ok=True)
    preview = PreviewSpec(source_path=str(shot_path), fps=12.0, width=80, allow_paid=False)
    out["gif"] = render_gif_preview(preview, ws / "preview" / "shot.gif")
    out["webp"] = render_webp_preview(preview, ws / "preview" / "shot.webp")

    shot_duration_s = FRAME_COUNT / FPS
    src = ws / "audio_src"
    dialogue = _write_tone(src / "dx.wav", 440.0, shot_duration_s, amp=0.3)
    music = _write_tone(src / "music.wav", 220.0, shot_duration_s, amp=0.2, channels=2)
    sfx = _write_tone(src / "sfx.wav", 880.0, 0.5, amp=0.2)
    stems = [
        StemSpec("dx01", dialogue, "dialogue"),
        StemSpec("mus01", music, "music"),
        StemSpec("sfx01", sfx, "sfx", start_s=0.5),
    ]
    out["stem_problems"] = validate_stem_set(stems, check_files=True)
    stems_result = export_me_and_dialogue_stems(
        stems, ws / "stems", duration_s=shot_duration_s, allow_paid=False
    )
    out["stems"] = stems_result

    total_duration_s = shot_duration_s + END_CARD_DURATION_S
    chapters = [
        {"title": "At the Gate", "start_s": 0.0},
        {"title": "The Lantern", "start_s": shot_duration_s / 2},
        {"title": "Next Chapter", "start_s": shot_duration_s},
    ]
    track = build_chapter_track(chapters, duration_s=total_duration_s, track_id="studio_chapters")
    out["chapters_errors"] = validate_chapter_track(track)
    out["ffmetadata"] = export_ffmetadata_chapters(track)
    out["youtube"] = export_youtube_chapters(track, strict=False)
    (ws / "finish" / "chapters.ffmeta").write_text(out["ffmetadata"], encoding="utf-8")
    (ws / "finish" / "chapters.txt").write_text(out["youtube"] + "\n", encoding="utf-8")

    line_ids = [line.line_id for line in DIALOGUE_LINES]
    loc_tracks = [
        {"locale": "en-US", "kind": "subtitle", "path": "loc/en/subs.srt", "line_ids": line_ids,
         "duration_s": shot_duration_s, "format": "srt"},
        {"locale": "en-US", "kind": "dub", "path": "loc/en/dialogue.wav",
         "duration_s": shot_duration_s},
        {"locale": "es-419", "kind": "subtitle", "path": "loc/es/subs.srt", "line_ids": line_ids,
         "duration_s": shot_duration_s, "format": "srt"},
        {"locale": "es-419", "kind": "dub", "path": "loc/es/dialogue.wav",
         "duration_s": shot_duration_s},
    ]
    loc_pack = build_localization_pack("studio_ep", "en-US", loc_tracks)
    out["localization"] = loc_pack
    out["localization_valid"] = validate_localization_pack(loc_pack)
    out["locale_parity"] = check_locale_parity(loc_pack, required_kinds=["subtitle", "dub"])
    _write_json(ws / "finish" / "localization_pack.json", loc_pack)

    # 5. audio_clipping + flicker_detect + prompt_ab.
    stems_dir = ws / "stems"
    out["clip_dialogue"] = audit_audio_clipping(stems_dir / stems_result.dialogue_path)
    out["clip_me"] = audit_audio_clipping(stems_dir / stems_result.me_path)
    out["flicker_frames"] = measure_frame_flicker(final_frames, fps=float(FPS))
    out["flicker_video"] = audit_video_flicker(shot_path)
    variants = generate_prompt_variants(accepted[0].request_text)
    out["prompt_variants"] = [dataclasses.asdict(v) for v in variants]
    ab = diff_prompt_variants(variants)
    out["prompt_ab"] = dataclasses.asdict(ab)
    _write_json(ws / "qa" / "prompt_ab.json", out["prompt_ab"])
    _write_json(ws / "qa" / "flicker.json", out["flicker_video"].to_dict())
    clipping_doc = out["clip_dialogue"].to_dict()
    # The auditor labels its input with a cwd-relative path; store the workspace-relative one.
    clipping_doc["audio_path"] = (stems_dir / stems_result.dialogue_path).relative_to(ws).as_posix()
    _write_json(ws / "qa" / "clipping_dialogue.json", clipping_doc)

    # 6. playbook_export + job_scheduler + snapshot_verify.
    channels = [
        {"channel_id": "wide-main", "aspect_ratios": ["16:9"], "max_duration_s": 600,
         "formats": ["mp4"]},
        {"channel_id": "preview-loop", "aspect_ratios": ["16:9"], "formats": ["gif", "webp"]},
    ]
    items = [
        {"path": "finish/shot.mp4", "aspect_ratio": "16:9", "duration_s": shot_duration_s,
         "clearance": "cleared", "title": "Studio shot", "target_channels": ["wide-main"]},
        {"path": "preview/shot.gif", "aspect_ratio": "16:9", "duration_s": shot_duration_s,
         "clearance": "cleared", "target_channels": ["preview-loop"]},
        {"path": "preview/shot.webp", "aspect_ratio": "16:9", "duration_s": shot_duration_s,
         "clearance": "cleared", "target_channels": ["preview-loop"]},
    ]
    bundle = build_playbook_bundle(channels, items, bundle_id="studio_playbook")
    out["playbook"] = bundle.to_dict()
    out["playbook_valid"] = validate_playbook_bundle(bundle.to_dict())
    (ws / "dist").mkdir(parents=True, exist_ok=True)
    (ws / "dist" / "playbook.json").write_text(bundle.to_json(), encoding="utf-8")

    state = SchedulerState()
    for job_id, priority in STAGE_JOBS:
        state = enqueue_job(state, job_id, priority=priority, max_attempts=2, now=0)
    order: list[str] = []
    retried = False
    while True:
        state, job = dequeue_next_job(state)
        if job is None:
            break
        order.append(job.job_id)
        if job.job_id == "qa_audit" and not retried:
            retried = True
            state = record_job_outcome(
                state, job.job_id, False, error="synthetic retry", now=state.clock
            )
            state, again = dequeue_next_job(state, now=state.clock + 100)
            assert again is not None and again.job_id == job.job_id
            state = record_job_outcome(state, again.job_id, True)
            continue
        state = record_job_outcome(state, job.job_id, True)
    out["scheduler_order"] = order
    out["scheduler"] = state.to_dict()
    (ws / "dist" / "scheduler_state.json").write_text(state.to_json(), encoding="utf-8")

    baseline = build_snapshot_inventory(ws)
    inv_path = write_snapshot_inventory(baseline, ws.parent / f"{ws.name}_baseline.json")
    out["snapshot_roundtrip_equal"] = load_snapshot_inventory(inv_path) == baseline
    out["snapshot_same"] = compare_snapshot_inventories(baseline, build_snapshot_inventory(ws))
    (ws / "dist" / "drift_probe.txt").write_text("drift\n", encoding="utf-8")
    out["snapshot_drift"] = compare_snapshot_inventories(baseline, build_snapshot_inventory(ws))
    (ws / "dist" / "drift_probe.txt").unlink()
    out["snapshot_baseline"] = baseline
    return out


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[Path, dict[str, Any]]]:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.fail("ffmpeg/ffprobe required for the studio end-to-end chain")
    result = []
    for name in ("run_a", "run_b"):
        ws = tmp_path_factory.mktemp(name) / "ws"
        result.append((ws, run_studio(ws)))
    return result


def test_fan_loop_triage_and_response_packs(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        decisions = [d["decision"] for d in out["fan_decisions"]]
        assert decisions == ["accept", "reject", "reject"]
        assert "paid_requested" in out["fan_decisions"][2]["safety_flags"]
        packs = out["fan_packs"]
        assert packs[0]["status"] == "queued_for_production"
        assert packs[1]["status"] == "declined" and packs[1]["request_text"] == ""
        for pack in packs:
            assert pack["budget"] == {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
        assert sorted(p.name for p in (ws / "fan").iterdir()) == [
            "fan_response_p_0001.json",
            "fan_response_p_0002.json",
            "fan_response_p_0003.json",
        ]


def test_cast_sheet_dialogue_timing_and_blocking(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _ws, out in runs:
        assert out["cast_valid"].passed is True
        resolved = [r["entry_id"] for r in out["shot_cast"]["resolved"]]
        assert resolved == ["char_a", "char_b", "prop_lantern", "loc_gate"] or set(resolved) == {
            "char_a", "char_b", "prop_lantern", "loc_gate"
        }
        assert out["shot_cast"]["unresolved"] == []
        beats = out["beats"]
        assert [b["line_id"] for b in beats] == ["L1", "L2", "L3"]
        assert beats[0]["start_s"] == 0.0
        for prev, cur in zip(beats, beats[1:], strict=False):
            assert cur["start_s"] >= prev["end_s"]
        for beat, est in zip(beats, out["line_durations"], strict=True):
            assert est > 0
            assert beat["end_s"] - beat["start_s"] >= est - 1e-9
        assert beats[-1]["end_s"] <= FRAME_COUNT / FPS
        blocking = out["blocking"]
        assert out["blocking_valid"]["passed"] is True
        assert blocking["allow_paid"] is False
        assert blocking["primary_pair"] in (["char_a", "char_b"], ("char_a", "char_b"))
        assert len(blocking["setups"]) == 3


def test_look_composite_lighting_and_end_card(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        frames = out["frames"]
        assert len(frames) == FRAME_COUNT
        assert all(f.shape == (H, W, 3) and f.dtype == np.uint8 for f in frames)
        assert out["fog_identity"] is True
        assert len(list((ws / "frames").glob("*.png"))) == FRAME_COUNT
        lighting = out["lighting"]
        assert lighting["preset"] == "moody_low_key"
        assert lighting["rig_id"] == "studio_rig"
        assert len(lighting["lights"]) >= 1
        assert "bpy" in out["lighting_script"]
        assert out["end_card_frame_size"] == (320, 180)
        end = out["end_card"]
        assert (end.width, end.height) == (320, 180)
        assert end.frame_count == round(END_CARD_DURATION_S * FPS)
        assert (ws / "finish" / "end_card.mp4").is_file()


def test_previews_stems_chapters_and_localization(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        gif, webp = out["gif"], out["webp"]
        assert gif.format == "gif" and webp.format == "webp"
        assert gif.width == 80 and webp.width == 80
        assert gif.frame_count > 0 and webp.frame_count > 0
        assert (ws / "preview" / "shot.gif").stat().st_size > 0
        assert (ws / "preview" / "shot.webp").stat().st_size > 0
        assert out["stem_problems"] == ()
        stems = out["stems"]
        assert stems.sample_rate_hz == SAMPLE_RATE
        assert stems.dialogue_stem_ids == ("dx01",) or list(stems.dialogue_stem_ids) == ["dx01"]
        assert set(stems.me_stem_ids) == {"mus01", "sfx01"}
        assert stems.duration_s == pytest.approx(FRAME_COUNT / FPS, abs=0.01)
        for p in (stems.dialogue_path, stems.me_path, stems.manifest_path):
            assert not Path(p).is_absolute()
            assert (ws / "stems" / p).is_file()
        assert out["chapters_errors"] == []
        assert out["ffmetadata"].startswith(";FFMETADATA1")
        assert out["youtube"].splitlines()[0] == "0:00 At the Gate"
        loc = out["localization"]
        assert out["localization_valid"].passed is True
        assert out["locale_parity"].passed is True
        assert loc["track_count"] == 4
        assert loc["locales"] == ["en-US", "es-419"]


def test_audio_clipping_flicker_and_prompt_ab(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _ws, out in runs:
        for key in ("clip_dialogue", "clip_me"):
            report = out[key]
            assert report.passed is True, (key, report.findings)
            assert report.clipped_sample_count == 0
            assert report.sample_rate_hz == SAMPLE_RATE
        fm = out["flicker_frames"]
        assert fm.frame_count == FRAME_COUNT
        fv = out["flicker_video"]
        assert fv.metrics.frame_count == FRAME_COUNT
        assert fv.passed is True and fv.flags == ()
        assert fm.luma_flicker_count == 0 and fm.chroma_flicker_count == 0
        variants = out["prompt_variants"]
        assert variants[0]["is_baseline"] is True
        assert variants[0]["prompt"] == FAN_PROMPTS[0]["text"]
        assert len(variants) >= 2
        ab = out["prompt_ab"]
        assert ab["reference_id"] == variants[0]["variant_id"]
        assert ab["most_similar_id"] != variants[0]["variant_id"]


def test_playbook_scheduler_and_snapshot(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _ws, out in runs:
        assert out["playbook_valid"]["ok"] is True, out["playbook_valid"]
        entries = {e["channel_id"]: e for e in out["playbook"]["entries"]}
        assert len(entries["wide-main"]["posts"]) == 1
        assert len(entries["preview-loop"]["posts"]) == 2
        assert out["scheduler_order"] == [
            "cast_and_timing",
            "look_and_composite",
            "finishing_and_export",
            "qa_audit",
            "playbook_and_snapshot",
        ]
        jobs = {j["job_id"]: j for j in out["scheduler"]["jobs"]}
        assert all(j["status"] == "succeeded" for j in jobs.values())
        assert jobs["qa_audit"]["attempts"] == 2
        assert jobs["cast_and_timing"]["attempts"] == 1
        assert out["snapshot_roundtrip_equal"] is True
        assert out["snapshot_same"].drifted is False
        drift = out["snapshot_drift"]
        assert drift.drifted is True
        assert list(drift.added) == ["dist/drift_probe.txt"]
        assert out["snapshot_baseline"].total_bytes > 0


def _roots(ws: Path) -> tuple[str, ...]:
    """Workspace path spellings, including cwd-relative portable labels, longest first."""
    cwd = Path.cwd().resolve()
    forms = {str(ws.resolve()), ws.as_posix()}
    for form in list(forms):
        forms.add(Path(os.path.relpath(form, cwd)).as_posix())
    return tuple(sorted(forms, key=len, reverse=True))


def _strip(value: Any, roots: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v, roots) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strip(v, roots) for v in value]
    if isinstance(value, str):
        for root in roots:
            value = value.replace(root, "<ws>")
    return value


def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return value


def test_repeat_runs_are_deterministic(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, out_a), (ws_b, out_b) = runs
    media_suffixes = {".mp4", ".png", ".gif", ".webp", ".wav"}

    def digests(ws: Path) -> dict[str, str]:
        return {
            p.relative_to(ws).as_posix(): _sha256(p)
            for p in sorted(ws.rglob("*"))
            if p.is_file() and p.suffix in media_suffixes
        }

    a, b = digests(ws_a), digests(ws_b)
    assert "finish/shot.mp4" in a and "preview/shot.gif" in a and "stems/dialogue.wav" in a
    assert "finish/end_card.mp4" in a
    assert a == b
    for key in sorted(set(out_a) - {"frames"}):
        left = json.dumps(_strip(_plain(out_a[key]), _roots(ws_a)), sort_keys=True, default=str)
        right = json.dumps(_strip(_plain(out_b[key]), _roots(ws_b)), sort_keys=True, default=str)
        assert left == right, key
    for fa, fb in zip(out_a["frames"], out_b["frames"], strict=True):
        assert np.array_equal(fa, fb)


def test_text_artifacts_are_portable_and_clean(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, _out in runs:
        texts = [
            p for p in ws.rglob("*")
            if p.is_file() and p.suffix in (".json", ".txt", ".ffmeta")
        ]
        assert texts
        for path in texts:
            text = path.read_text(encoding="utf-8")
            for prefix in HOST_PREFIXES:
                assert prefix not in text, path
            assert not contains_private_term(text), path
            for term in RETIRED_TERMS:
                assert term not in text.lower(), path


def test_this_file_has_no_network_suppressions_or_private_terms() -> None:
    text = Path(__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & NETWORK_MODULES
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in NETWORK_MODULES
    low = text.lower()
    for token in SUPPRESSIONS:
        assert token not in low
    for prefix in HOST_PREFIXES:
        assert prefix not in text
    assert not contains_private_term(text)
    for term in hygiene.RETIRED_TERMS:
        assert term.lower() not in low
