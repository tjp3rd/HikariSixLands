"""Full $0 offline end-to-end ecosystem chain over the v1.3 Python APIs.

Chain per workspace (synthetic, non-canon 3-shot brief; synthetic AssetPack fixtures):
brief_intake (brief -> SequenceContract + ShotContracts) -> ValidationGate ->
PuppetRoute render (render_puppet_shot) + fx_particles (deterministic embers composite)
-> social_reframe (9:16) -> teaser_cutdown (15 s) -> thumbnail_picker (hero PNG) ->
caption_burnin (SRT, vertical safe style) -> hook_pacing + safe_zone ->
provenance ledger -> campaign_bridge distribution manifest -> release_packager
(+ archive) -> delivery_audit -> signed event_bus log -> telemetry_summary digest.

The chain runs twice in separate temp workspaces. Rendered media, packaged files and
stage JSON are compared across the two runs, text artifacts must not carry absolute
host paths, private terms or retired terms, and $0 enforcement (allow_paid false,
ledger and digest spend 0.00) is checked throughout. Everything is written under the
pytest temp directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from animepipe.adapter.brief_intake import compile_brief_to_sequence, validate_brief_request
from animepipe.adapter.campaign_bridge import (
    CampaignSlot,
    build_distribution_manifest,
    validate_distribution_manifest,
)
from animepipe.adapter.event_bus import EventBus, emit_stage_event, verify_event_signature
from animepipe.contract.provenance import (
    ProvenanceLedger,
    check_clearance_ready,
    record_asset_provenance,
    verify_provenance_ledger,
)
from animepipe.contract.sequence import SequenceContract
from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.cost_ledger import build_cost_ledger
from animepipe.ops.release_packager import build_release_package, verify_release_package
from animepipe.ops.run_report import build_run_report
from animepipe.ops.telemetry_summary import aggregate_run_reports, render_digest_markdown
from animepipe.post.caption_burnin import CaptionStyle, burn_in_captions, validate_caption_safe_area
from animepipe.post.social_reframe import AspectPreset, ReframeConfig, probe_video_size, reframe_clip
from animepipe.post.teaser_cutdown import CutdownSpec, build_teaser_cutdown
from animepipe.post.thumbnail_picker import pick_hero_thumbnail
from animepipe.puppet_2d.fx_particles import ParticleSpec, composite_particles_on_frame
from animepipe.puppet_2d.renderer import encode_frames_mp4, render_puppet_shot
from animepipe.qa.delivery_audit import audit_delivery_package
from animepipe.qa.hook_pacing import analyze_shot_pacing, evaluate_hook_strength
from animepipe.qa.safe_zone import audit_frame_safe_zones
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
FIX_PACK = ROOT / "tests" / "fixtures" / "synthetic_3shot" / "asset_pack"
HOST_PREFIXES = ("/work" "space/", "/home" "/box/")
RETIRED_TERM = "ani" + "mpipe"

FPS = 24
SRC_W, SRC_H = 640, 360
VERT_W, VERT_H = 360, 640
SHOT_DURATION_S = 5.0
TEASER_TARGET_S = 15.0
SHOT_IDS = ("syn_eco_01", "syn_eco_02", "syn_eco_03")
BRIEF_ID = "syn_eco_brief"
RELEASE_ID = "syn_eco_release"
EVENT_SECRET = "synthetic-e2e-event-key"
STAGES = (
    "brief_intake",
    "validation_gate",
    "puppet_2d",
    "fx_particles",
    "social_reframe",
    "teaser_cutdown",
    "thumbnail_picker",
    "caption_burnin",
    "hook_pacing",
    "safe_zone",
    "provenance",
    "campaign_bridge",
    "release_packager",
    "delivery_audit",
)
SRT_TEXT = (
    "1\n00:00:00,500 --> 00:00:03,000\nThe long road begins\n\n"
    "2\n00:00:06,000 --> 00:00:09,000\nA light in the ruins\n\n"
    "3\n00:00:11,000 --> 00:00:14,000\nKeep walking\n"
)
CAPTION_STYLE = CaptionStyle(
    platform="vertical", margin_v=160, margin_l=40, margin_r=70, font_size=28
)


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def _cwd(path: Path) -> Any:
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def _brief() -> dict[str, Any]:
    return {
        "brief_id": BRIEF_ID,
        "route": "PuppetRoute",
        "fps": FPS,
        "resolution": {"width": SRC_W, "height": SRC_H},
        "shots": [
            {"shot_id": "syn_eco_01", "duration_s": SHOT_DURATION_S, "scene_id": "scene_a", "seed": 11},
            {
                "shot_id": "syn_eco_02",
                "duration_s": SHOT_DURATION_S,
                "scene_id": "scene_a",
                "seed": 22,
                "screen_direction": "L_to_R",
            },
            {"shot_id": "syn_eco_03", "duration_s": SHOT_DURATION_S, "scene_id": "scene_b", "seed": 33},
        ],
    }


def _decode_rgb(video: Path) -> list[np.ndarray]:
    width, height = probe_video_size(video)
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True,
        check=True,
        timeout=300,
    ).stdout
    size = width * height * 3
    return [
        np.frombuffer(raw[i : i + size], dtype=np.uint8).reshape(height, width, 3).copy()
        for i in range(0, len(raw) - size + 1, size)
    ]


def _probe(video: Path) -> dict[str, Any]:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,nb_frames,codec_name:format=duration", "-of", "json", str(video)],
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    )
    doc = json.loads(proc.stdout)
    stream = doc["streams"][0]
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "frames": int(stream["nb_frames"]),
        "codec": stream["codec_name"],
        "duration_s": float(doc["format"]["duration"]),
    }


def run_ecosystem(ws: Path) -> dict[str, Any]:
    """Execute the whole ecosystem chain inside ws and return every stage's JSON output."""
    out: dict[str, Any] = {}
    seq_dir = ws / "sequence"
    seq_dir.mkdir(parents=True)
    shutil.copytree(FIX_PACK, seq_dir / "asset_pack")
    dist = ws / "dist"
    dist.mkdir()
    runs_dir = ws / "runs"
    event_log = ws / "events.jsonl"
    bus = EventBus(event_log, EVENT_SECRET)

    def event(stage: str, payload: dict[str, Any] | None = None, shot_id: str | None = None) -> None:
        emit_stage_event(
            event_log, EVENT_SECRET, stage, "completed",
            shot_id=shot_id, sequence_id=BRIEF_ID, payload=payload,
        )

    # 1. brief_intake
    brief = _brief()
    intake = validate_brief_request(brief)
    assert intake.accepted, intake.errors
    bundle = compile_brief_to_sequence(brief)
    out["intake"] = intake.to_dict()
    out["bundle"] = bundle
    seq_path = seq_dir / "sequence_contract.json"
    _write_json(seq_path, bundle["sequence_contract"])
    for shot_id, contract in bundle["shot_contracts"].items():
        _write_json(seq_dir / bundle["contract_paths"][shot_id], contract)
    event("brief_intake", {"shots": len(bundle["shot_contracts"])})

    # 2. ValidationGate (check_files resolves the relative asset_pack against the cwd)
    gate = ValidationGate()
    out["gate"] = {}
    with _cwd(seq_dir):
        for shot_id in SHOT_IDS:
            contract = _read_json(seq_dir / bundle["contract_paths"][shot_id])
            result = gate.validate_shot_contract(contract, check_files=True)
            out["gate"][shot_id] = result.to_dict()
    seq = SequenceContract.load(seq_path)
    seq_result = seq.validate(check_files=True)
    out["sequence"] = seq_result.to_dict()
    event("validation_gate", {"passed": seq_result.passed})

    # 3. PuppetRoute render + fx_particles
    spec = ParticleSpec(preset="embers", seed=7)
    out["puppet"] = {}
    out["particles"] = {}
    vertical: list[dict[str, Any]] = []
    reframe_cfg = ReframeConfig(
        preset=AspectPreset.VERTICAL_9_16, out_width=VERT_W, out_height=VERT_H
    )
    for shot_id in SHOT_IDS:
        contract = _read_json(seq_dir / bundle["contract_paths"][shot_id])
        assert contract["route"] == "PuppetRoute"
        assert contract["budget"]["allow_paid"] is False
        receipt = render_puppet_shot(contract, runs_dir / shot_id, base_dir=seq_dir)
        assert receipt["passed"], receipt["errors"]
        puppet_mp4 = Path(receipt["output_paths"][0])
        stored = dict(receipt)
        stored["output_paths"] = [puppet_mp4.relative_to(runs_dir).as_posix()]
        _write_json(runs_dir / "receipts" / shot_id / "puppet_2d.receipt.json", stored)
        out["puppet"][shot_id] = stored
        event("puppet_2d", {"passed": True}, shot_id=shot_id)

        frames = _decode_rgb(puppet_mp4)
        composited: list[np.ndarray] = []
        changed = 0
        for idx, frame in enumerate(frames):
            comp = composite_particles_on_frame(frame, idx, spec).convert("RGB")
            again = composite_particles_on_frame(frame, idx, spec).convert("RGB")
            assert comp.tobytes() == again.tobytes()
            arr = np.asarray(comp, dtype=np.uint8)
            if np.any(arr != frame):
                changed += 1
            composited.append(arr)
        fx_mp4 = dist / f"{shot_id}_fx.mp4"
        encode_frames_mp4(composited, FPS, fx_mp4)
        out["particles"][shot_id] = {"frames": len(frames), "changed_frames": changed}
        event("fx_particles", {"frames": len(frames)}, shot_id=shot_id)

        # 4a. social_reframe (9:16 vertical preset)
        vert_mp4 = dist / f"{shot_id}_9x16.mp4"
        reframed = reframe_clip(fx_mp4, vert_mp4, reframe_cfg)
        assert reframed.sha256 == _sha256(vert_mp4)
        out.setdefault("reframe", {})[shot_id] = reframed.to_dict()
        event("social_reframe", {"preset": reframed.preset}, shot_id=shot_id)
        vertical.append(
            {"shot_id": shot_id, "path": str(vert_mp4), "duration_s": float(contract["duration_s"])}
        )

    # 4b. teaser_cutdown
    teaser = dist / "teaser_15s.mp4"
    cutdown = build_teaser_cutdown(
        CutdownSpec(shots=tuple(vertical), target_s=TEASER_TARGET_S, width=VERT_W, height=VERT_H),
        teaser,
    )
    out["cutdown"] = cutdown.to_dict()
    event("teaser_cutdown", {"duration_s": cutdown.duration_s})

    # 4c. thumbnail_picker
    hero = dist / "hero.png"
    thumbs = pick_hero_thumbnail(teaser, hero)
    out["thumbnail"] = thumbs.to_dict()
    event("thumbnail_picker", {"frame_index": thumbs.hero.frame_index})

    # 4d. caption_burnin
    srt = dist / "captions.srt"
    srt.write_text(SRT_TEXT, encoding="utf-8")
    safe_area = validate_caption_safe_area(CAPTION_STYLE, VERT_W, VERT_H)
    captioned = dist / "teaser_captioned.mp4"
    burn = burn_in_captions(teaser, srt, captioned, CAPTION_STYLE)
    out["safe_area"] = safe_area
    out["burnin"] = {
        "engine": burn.engine,
        "width": burn.width,
        "height": burn.height,
        "cue_count": burn.cue_count,
        "fps": burn.fps,
        "has_audio": burn.has_audio,
    }
    event("caption_burnin", {"cues": burn.cue_count})

    # 5a. hook_pacing (segment durations of the rendered teaser)
    segment_durations = [float(s.duration_s) for s in cutdown.segments]
    metrics = analyze_shot_pacing(segment_durations)
    pacing = {kind: evaluate_hook_strength(metrics, kind).to_dict() for kind in ("short", "teaser", "episode")}
    out["pacing"] = {"metrics": metrics.to_dict(), "reports": pacing}
    _write_json(ws / "hook_pacing.json", out["pacing"])
    event("hook_pacing", {"segments": len(segment_durations)})

    # 5b. safe_zone (worst-case caption block from caption_burnin on the vertical frame)
    cx0, cy0, cx1, cy1 = (float(v) for v in safe_area["caption_box"])
    elements = [
        {"element_id": "caption_block", "x": cx0, "y": cy0, "width": cx1 - cx0, "height": cy1 - cy0},
        {"element_id": "subject", "x": 100, "y": 150, "width": 160, "height": 220},
    ]
    safe_zone = audit_frame_safe_zones(elements, "vertical_short", VERT_W, VERT_H)
    out["safe_zone"] = safe_zone.to_dict()
    _write_json(ws / "safe_zone.json", out["safe_zone"])
    event("safe_zone", {"passed": safe_zone.passed})

    # 6a. provenance (deliverables kept flat so ledger paths stay package-relative)
    ledger = ProvenanceLedger(root=str(dist))
    for name in ("teaser_captioned.mp4", "hero.png", "captions.srt"):
        record_asset_provenance(ledger, name, "local synthetic render", "cleared")
    ledger.save(dist / "provenance.json")
    out["provenance_verify"] = verify_provenance_ledger(ledger, dist)
    out["provenance_ready"] = check_clearance_ready(ledger)
    event("provenance", {"ready": out["provenance_ready"]["ready"]})

    # 6b. campaign_bridge
    clearance = {entry.path: entry.clearance for entry in ledger.entries}
    artifacts = [
        {
            "path": "teaser_captioned.mp4",
            "kind": "video",
            "aspect_ratio": "9:16",
            "duration_s": float(cutdown.duration_s),
            "format": "mp4",
            "clearance": clearance["teaser_captioned.mp4"],
        },
        {
            "path": "hero.png",
            "kind": "thumbnail",
            "aspect_ratio": "9:16",
            "format": "png",
            "clearance": clearance["hero.png"],
        },
        {
            "path": "captions.srt",
            "kind": "caption",
            "format": "srt",
            "clearance": clearance["captions.srt"],
        },
    ]
    slots = [
        CampaignSlot(
            slot_id="vertical_teaser",
            aspect_ratio="9:16",
            max_duration_s=TEASER_TARGET_S,
            formats=("mp4",),
            require_thumbnail=True,
            require_captions=True,
        )
    ]
    manifest = build_distribution_manifest(slots, artifacts)
    (dist / "distribution_manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    out["manifest"] = manifest.to_dict()
    out["manifest_validation"] = validate_distribution_manifest(manifest)
    event("campaign_bridge", {"ready": manifest.ready})

    # 6c. release_packager
    release_root = ws / "release"
    package = build_release_package(
        RELEASE_ID,
        {
            "teaser_captioned.mp4": dist / "teaser_captioned.mp4",
            "hero.png": dist / "hero.png",
            "captions.srt": dist / "captions.srt",
            "provenance.json": dist / "provenance.json",
            "distribution_manifest.json": dist / "distribution_manifest.json",
        },
        release_root,
        archive=True,
    )
    package_dir = release_root / package.safe_release_id
    out["package"] = package.to_dict()
    out["package_verify"] = verify_release_package(package_dir)
    event("release_packager", {"files": package.file_count})

    # 6d. delivery_audit
    audit = audit_delivery_package(
        package_dir,
        {"width": VERT_W, "height": VERT_H, "fps": float(FPS), "require_provenance": True},
    )
    out["delivery"] = audit.to_dict()
    _write_json(ws / "delivery_audit.json", out["delivery"])
    event("delivery_audit", {"passed": audit.passed})

    # 6e. event_bus verification
    out["events_verified"] = bus.verify_all()
    out["events"] = [env.to_dict() for env in bus.read()]
    out["event_signature_ok"] = all(verify_event_signature(env, EVENT_SECRET) for env in bus.read())

    # 6f. telemetry_summary (run report + $0 cost ledger + signed event log)
    report = build_run_report(runs_dir)
    _write_json(ws / "run_report.json", report)
    cost = build_cost_ledger(runs_dir, allow_paid=False, budget_cap_usd=0.0)
    (ws / "cost_ledger.json").write_text(cost.to_json(), encoding="utf-8")
    out["cost_ledger"] = cost.to_dict()
    digest = aggregate_run_reports(
        [ws / "run_report.json"],
        ledger_path=ws / "cost_ledger.json",
        event_log_path=event_log,
    )
    out["digest"] = digest.to_dict()
    out["digest_md"] = render_digest_markdown(digest)
    (ws / "weekly_digest.md").write_text(out["digest_md"], encoding="utf-8")
    return out


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[Path, dict[str, Any]]]:
    results = []
    for name in ("eco_a", "eco_b"):
        ws = tmp_path_factory.mktemp(name)
        results.append((ws, run_ecosystem(ws)))
    return results


def test_brief_intake_compiles_sequence_and_contracts(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        bundle = out["bundle"]
        assert out["intake"]["accepted"] is True
        assert bundle["sequence_contract"]["sequence_id"] == BRIEF_ID
        assert [s["shot_id"] for s in bundle["sequence_contract"]["shots"]] == list(SHOT_IDS)
        assert sorted(bundle["shot_contracts"]) == sorted(SHOT_IDS)
        for shot_id, contract in bundle["shot_contracts"].items():
            assert contract["route"] == "PuppetRoute"
            assert contract["budget"] == {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
            assert (ws / "sequence" / bundle["contract_paths"][shot_id]).is_file()


def test_validation_gate_passes_every_contract(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _, out in runs:
        assert sorted(out["gate"]) == sorted(SHOT_IDS)
        for shot_id, result in out["gate"].items():
            assert result["passed"] is True, (shot_id, result["errors"])
        assert out["sequence"]["passed"] is True, out["sequence"]["errors"]


def test_puppet_render_and_particles(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    expected_frames = int(round(SHOT_DURATION_S * FPS))
    for ws, out in runs:
        for shot_id in SHOT_IDS:
            receipt = out["puppet"][shot_id]
            assert receipt["passed"] is True
            assert receipt["stage"] == "puppet_2d"
            assert receipt["cost_usd"] == 0.0
            puppet = ws / "runs" / shot_id / f"{shot_id}_puppet.mp4"
            assert _sha256(puppet) == receipt["output_hashes"][0]
            info = _probe(puppet)
            assert (info["width"], info["height"], info["frames"]) == (SRC_W, SRC_H, expected_frames)
            particles = out["particles"][shot_id]
            assert particles["frames"] == expected_frames
            assert particles["changed_frames"] == expected_frames
            assert _probe(ws / "dist" / f"{shot_id}_fx.mp4")["frames"] == expected_frames


def test_social_reframe_outputs_vertical_9_16(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        for shot_id in SHOT_IDS:
            rr = out["reframe"][shot_id]
            assert rr["preset"] == "9:16"
            assert (rr["src_width"], rr["src_height"]) == (SRC_W, SRC_H)
            assert (rr["out_width"], rr["out_height"]) == (VERT_W, VERT_H)
            # Crops are rounded down to even pixels, so allow up to 2 px of aspect slack.
            assert abs(rr["crop"]["width"] * 16 - rr["crop"]["height"] * 9) <= 2 * 16
            info = _probe(ws / "dist" / f"{shot_id}_9x16.mp4")
            assert (info["width"], info["height"]) == (VERT_W, VERT_H)


def test_teaser_cutdown_is_exactly_target_length(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        cut = out["cutdown"]
        assert cut["target_s"] == TEASER_TARGET_S
        assert cut["duration_s"] == pytest.approx(TEASER_TARGET_S)
        assert (cut["width"], cut["height"], cut["fps"]) == (VERT_W, VERT_H, FPS)
        assert [s["shot_id"] for s in cut["segments"]] == list(SHOT_IDS)
        assert sum(s["frame_count"] for s in cut["segments"]) == int(TEASER_TARGET_S * FPS)
        info = _probe(ws / "dist" / "teaser_15s.mp4")
        assert info["frames"] == int(TEASER_TARGET_S * FPS)
        assert (info["width"], info["height"]) == (VERT_W, VERT_H)


def test_thumbnail_and_caption_burnin(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        thumb = out["thumbnail"]
        assert (thumb["width"], thumb["height"]) == (VERT_W, VERT_H)
        assert thumb["hero"]["frame_index"] == thumb["candidates"][0]["frame_index"]
        with Image.open(ws / "dist" / "hero.png") as img:
            assert img.size == (VERT_W, VERT_H)
        assert out["safe_area"]["ok"] is True, out["safe_area"]["violations"]
        burn = out["burnin"]
        assert (burn["width"], burn["height"]) == (VERT_W, VERT_H)
        assert burn["cue_count"] == 3
        assert burn["engine"] in ("ass", "pil")
        plain = _decode_rgb(ws / "dist" / "teaser_15s.mp4")
        burned = _decode_rgb(ws / "dist" / "teaser_captioned.mp4")
        assert len(plain) == len(burned) == int(TEASER_TARGET_S * FPS)
        # A frame inside the first cue differs once captions are burned in.
        assert np.any(plain[36] != burned[36])


def test_hook_pacing_and_safe_zone_reports(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        metrics = out["pacing"]["metrics"]
        assert metrics["shot_count"] == len(SHOT_IDS)
        assert metrics["total_duration_s"] == pytest.approx(TEASER_TARGET_S)
        for kind, report in out["pacing"]["reports"].items():
            assert report["format_kind"] == kind
            assert 0.0 <= report["hook_score"] <= 100.0
            assert report["hook_strength"] in ("strong", "moderate", "weak")
            assert isinstance(report["passed"], bool)
        zone = out["safe_zone"]
        assert zone["platform"] == "vertical_short"
        assert zone["elements_checked"] == 2
        assert zone["passed"] is True, zone["violations"]
        assert (ws / "hook_pacing.json").is_file() and (ws / "safe_zone.json").is_file()


def test_provenance_ledger_verified_and_cleared(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        assert out["provenance_verify"]["ok"] is True, out["provenance_verify"]["issues"]
        assert out["provenance_verify"]["checked"] == 3
        assert out["provenance_ready"]["ready"] is True
        ledger = ProvenanceLedger.load(ws / "dist" / "provenance.json")
        assert sorted(e.path for e in ledger.entries) == ["captions.srt", "hero.png", "teaser_captioned.mp4"]
        for entry in ledger.entries:
            assert entry.sha256 == _sha256(ws / "dist" / entry.path)


def test_campaign_manifest_matches_vertical_slot(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _, out in runs:
        manifest = out["manifest"]
        assert manifest["ready"] is True
        assert manifest["summary"]["matched"] == 1
        match = manifest["matches"][0]
        assert match["status"] == "matched" and match["missing"] == []
        assert match["video"]["path"] == "teaser_captioned.mp4"
        assert match["video"]["clearance"] == "cleared"
        assert match["thumbnail"]["path"] == "hero.png"
        assert match["caption"]["path"] == "captions.srt"
        assert out["manifest_validation"]["ok"] is True, out["manifest_validation"]["errors"]


def test_release_package_and_delivery_audit_pass(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        package = out["package"]
        assert package["safe_release_id"] == RELEASE_ID
        assert sorted(package["files"]) == [
            "captions.srt", "distribution_manifest.json", "hero.png", "provenance.json", "teaser_captioned.mp4",
        ]
        assert out["package_verify"]["passed"] is True, out["package_verify"]["errors"]
        archive = ws / "release" / f"{RELEASE_ID}.tar.gz"
        assert _sha256(archive) == package["archive_sha256"]
        with tarfile.open(archive, "r:gz") as tar:
            names = tar.getnames()
        assert all(n == RELEASE_ID or n.startswith(RELEASE_ID + "/") for n in names)
        delivery = out["delivery"]
        assert delivery["passed"] is True, [c for c in delivery["checks"] if c["status"] == "fail"]
        names_seen = {c["name"] for c in delivery["checks"]}
        assert {"checksums", "media_spec", "provenance", "stray_files"} <= names_seen
        assert any(c["name"] == "provenance" and c["status"] == "pass" for c in delivery["checks"])


def test_event_bus_log_is_signed_and_complete(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        assert out["events_verified"] is True
        assert out["event_signature_ok"] is True
        stages = [e["event"]["stage"] for e in out["events"]]
        assert set(stages) == set(STAGES)
        assert [e["event"]["seq"] for e in out["events"]] == list(range(len(out["events"])))
        assert all(e["event"]["event_type"] == "stage.completed" for e in out["events"])
        assert EventBus(ws / "events.jsonl", "wrong-key").verify_all() is False


def test_telemetry_digest_reports_zero_spend(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for _, out in runs:
        ledger = out["cost_ledger"]
        assert ledger["allow_paid"] is False and ledger["passed_budget_gate"] is True
        assert ledger["total_actual_usd"] == 0.0
        m = out["digest"]["metrics"]
        assert m["total_shots"] == len(SHOT_IDS) and m["passed_shots"] == len(SHOT_IDS)
        assert m["failed_stages"] == 0
        assert m["zero_spend"] is True and m["total_spend_usd"] == 0.0
        assert m["ledger_present"] is True and m["ledger_entries"] == len(SHOT_IDS)
        events = out["digest"]["events"]
        assert m["event_log_present"] is True
        assert events["event_count"] == len(out["events"])
        assert events["signed_events"] == len(out["events"])
        assert events["invalid_lines"] == 0 and events["failed_events"] == 0
        assert out["digest_md"].startswith("# Weekly Production Digest")


def test_repeat_runs_are_deterministic(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, out_a), (ws_b, out_b) = runs

    def digests(ws: Path) -> dict[str, str]:
        found = {}
        for path in sorted(ws.rglob("*")):
            if path.is_file() and path.suffix in (".mp4", ".png", ".srt", ".gz"):
                found[path.relative_to(ws).as_posix()] = _sha256(path)
        for name in ("provenance.json", "distribution_manifest.json"):
            found[name] = _sha256(ws / "dist" / name)
        found["SHA256SUMS"] = _sha256(ws / "release" / RELEASE_ID / "SHA256SUMS")
        found["release_manifest.json"] = _sha256(ws / "release" / RELEASE_ID / "release_manifest.json")
        return found

    a, b = digests(ws_a), digests(ws_b)
    assert "dist/teaser_captioned.mp4" in a and f"release/{RELEASE_ID}.tar.gz" in a
    assert a == b

    def strip(value: Any, ws: Path) -> Any:
        if isinstance(value, dict):
            return {k: strip(v, ws) for k, v in value.items() if k != "timestamp_utc"}
        if isinstance(value, list):
            return [strip(v, ws) for v in value]
        if isinstance(value, str):
            return value.replace(str(ws.resolve()), "<ws>").replace(ws.as_posix(), "<ws>")
        return value

    for key in ("bundle", "gate", "sequence", "particles", "cutdown", "thumbnail", "burnin",
                "pacing", "safe_zone", "manifest", "package", "package_verify", "delivery",
                "events", "digest", "digest_md", "provenance_verify", "cost_ledger"):
        assert json.dumps(strip(out_a[key], ws_a), sort_keys=True, default=str) == json.dumps(
            strip(out_b[key], ws_b), sort_keys=True, default=str
        ), key


def test_text_artifacts_are_portable_and_clean(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        texts = [p for p in ws.rglob("*") if p.is_file() and p.suffix in (".json", ".md", ".jsonl", ".srt")]
        texts.append(ws / "release" / RELEASE_ID / "SHA256SUMS")
        assert texts
        for path in texts:
            text = path.read_text(encoding="utf-8")
            for prefix in HOST_PREFIXES:
                assert prefix not in text, path
            assert not contains_private_term(text), path
            assert RETIRED_TERM not in text.lower(), path
        source = Path(__file__).read_text(encoding="utf-8")
        assert not contains_private_term(source)
        for prefix in HOST_PREFIXES:
            assert prefix not in json.dumps(out["digest"], default=str)
