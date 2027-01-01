"""W2-A tests: PuppetRoute LipSyncTrack driver, LEO approval enforcement, line match, mic mask."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from animepipe.lipsync.track import build_lipsync_track, sha256_file
from animepipe.mouthset import pack_writer, post
from animepipe.mouthset.backend_base import (
    BackendCapabilities,
    MouthSetRequest,
    MouthSetResult,
)
from animepipe.mouthset.renderer import (
    MouthSetRenderError,
    RenderOptions,
    render_mouth_set,
)
from animepipe.puppet_2d.extended_mouths import (
    EXTENDED_SHAPES,
    MouthSetApprovalError,
    apply_mic_mask_to_patch,
    verify_approved_mouth_set,
)
from animepipe.puppet_2d.renderer import _render_frames

CHAR = "placeholder_singer_w2a"
FRAME = (64, 48)
CENTER = (32, 24)
PATCH = (24, 16)
STANDARD = {
    "cc4_edition": "standard",
    "items": [{"item_id": "item_body", "tier": "Standard"}],
    "license_ref": "rights_record_w2a",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_rgba(path: Path, arr: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(post.encode_png(arr))
    return path


def _make_plate(w: int = 160, h: int = 120) -> np.ndarray:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., 0] = 200
    arr[..., 1] = 190
    arr[..., 2] = 180
    arr[..., 3] = 255
    return arr


def _make_fg(w: int = 120, h: int = 100) -> np.ndarray:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[10:90, 15:105, :3] = (210, 175, 155)
    arr[10:90, 15:105, 3] = 255
    return arr


def _write_track(path: Path, *, speaker_id: str, events: list[dict[str, Any]], sample_count: int = 96000) -> tuple[Path, str]:
    track = build_lipsync_track(
        track_id=f"trk_{speaker_id}",
        speaker_id=speaker_id,
        mode="dialogue",
        audio_sha256="a" * 64,
        aligner_id="timing_sheet",
        audio_sample_count=sample_count,
        events=events,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(track.to_dict(), indent=2), encoding="utf-8")
    return path, sha256_file(path)


class _FakeBlenderBackend:
    name = "blender_headless"

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        return BackendCapabilities(
            backend=self.name,
            capable=True,
            software_version="5.2.6",
            license_ok=True,
            unattended=True,
            checks={"software_version_full": "Blender 5.2.6 LTS"},
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        request.work_dir.mkdir(parents=True, exist_ok=True)
        w, h = request.resolution
        files: dict[str, Path] = {}
        for idx, shape in enumerate(request.shapes):
            arr = np.zeros((h, w, 4), dtype=np.uint8)
            # Transparent outside the mouth art inside patch, deterministic opaque mouth art
            cy, cx = CENTER[1], CENTER[0]
            ry = 2 + (idx % 4)
            rx = 6
            # Dark border + rose fill
            arr[cy - ry - 1 : cy + ry + 2, cx - rx - 1 : cx + rx + 2, :3] = (20, 18, 22)
            arr[cy - ry - 1 : cy + ry + 2, cx - rx - 1 : cx + rx + 2, 3] = 255
            arr[cy - ry : cy + ry + 1, cx - rx : cx + rx + 1, :3] = (180 + (idx * 5) % 40, 100, 110)
            p = request.work_dir / f"{shape}.png"
            _write_rgba(p, arr)
            files[shape] = p
        return MouthSetResult(
            backend=self.name,
            files=files,
            software_version="5.2.6",
            receipt={"template_sha256": request.character_sha256},
        )


class _UnavailableCC4:
    name = "cc4_rlpy"

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        return BackendCapabilities(
            backend=self.name, capable=False, license_ok=False, reasons=("not used",)
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        raise AssertionError("cc4_rlpy should not be called")



def _cleared_registry(tmp_path: Path) -> Path:
    src = Path(__file__).resolve().parents[1] / "animepipe/lipsync/data/mvm_components.json"
    doc = json.loads(src.read_text(encoding="utf-8"))
    for comp in doc["components"]:
        if comp["id"] == "blender":
            comp["enabled"] = True
            comp["license_status"] = "cleared"
            comp["rights_record_id"] = "test-clearance-w2a"
            comp["version"] = "5.2.6"
        elif comp["id"] == "cc_blender_tools":
            comp["enabled"] = True
            comp["license_status"] = "cleared"
            comp["rights_record_id"] = "test-clearance-w2a"
            comp["version"] = "2.4.4"
    out = tmp_path / "cleared_registry.json"
    out.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return out


def _make_approved_pack(
    tmp_path: Path,
    *,
    shapes: tuple[str, ...] = EXTENDED_SHAPES,
    run_mode: str = "production",
    approve: bool = True,
    mic_variant: bool = False,
    line_match: post.LineMatchOptions | None = None,
    mic_mask_source: Path | None = None,
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    template = tmp_path / "placeholder_template.blend"
    template.write_bytes(b"placeholder-blend-bytes-w2a")
    tpl_sha = _sha(template)
    req = MouthSetRequest(
        job_id="job_w2a",
        character_id=CHAR,
        character_ref=template,
        character_sha256=tpl_sha,
        angle="front",
        shapes=shapes,
        resolution=FRAME,
        work_dir=tmp_path / "work",
        license_record=STANDARD,
        mic_variant=mic_variant,
    )
    opts = RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=CENTER,
        patch_size=PATCH,
        backend="blender_headless",
        allow_fallback=False,
        run_mode=run_mode,
        registry=_cleared_registry(tmp_path) if run_mode == "production" else None,
        line_match=line_match,
        mic_mask_source=mic_mask_source,
    )
    outcome = render_mouth_set(
        req, opts, {"blender_headless": _FakeBlenderBackend(), "cc4_rlpy": _UnavailableCC4()}
    )
    manifest_sha = _sha(outcome.manifest_path)
    if approve and run_mode == "production":
        _, manifest_sha = pack_writer.record_mouth_set_approval(
            outcome.manifest_path,
            approved_by="LEO",
            record_ref="look-test-w2a-001",
        )
    return outcome, manifest_sha


def _base_contract(tmp_path: Path, *, lip_sync: dict[str, Any] | None = None) -> dict[str, Any]:
    bg = _write_rgba(tmp_path / "bg.png", _make_plate())
    fg = _write_rgba(tmp_path / "fg.png", _make_fg())
    c: dict[str, Any] = {
        "shot_id": "shot_w2a",
        "fps": 24,
        "duration_s": 0.5,
        "resolution": {"width": 160, "height": 120},
        "cadence": "on_1s",
        "seed": 7,
        "puppet": {
            "mode": "dialogue",
            "background_path": str(bg),
            "foreground_path": str(fg),
            "mouth_box": {"x": 60, "y": 40, "w": 24, "h": 16},
        },
    }
    if lip_sync is not None:
        c["lip_sync"] = lip_sync
    return c


# --------------------------------------------------------------------------- #
# 1. Track driver, 3-shape default vs extended mouth set
# --------------------------------------------------------------------------- #
def test_no_lipsync_keeps_existing_driver(tmp_path: Path) -> None:
    contract = _base_contract(tmp_path)
    frames, meta = _render_frames(contract, tmp_path)
    assert meta["mouth_driver"] == "seeded_prng"
    assert len(frames) == 12


def test_track_driver_3shape_default_uses_viseme_to_puppet(tmp_path: Path) -> None:
    # 24 fps -> 2000 samples per frame at 48 kHz
    trk_path, trk_sha = _write_track(
        tmp_path / "trk.json",
        speaker_id="placeholder_a",
        events=[
            {"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "A"},      # closed
            {"start_sample": 4000, "end_sample": 8000, "rhubarb_shape": "B"},   # half
            {"start_sample": 8000, "end_sample": 12000, "rhubarb_shape": "D"},  # open
            {"start_sample": 12000, "end_sample": 24000, "rhubarb_shape": "X", "rest": True},
        ],
    )
    contract = _base_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "track_ref": str(trk_path),
            "track_sha256": trk_sha,
        },
    )
    frames, meta = _render_frames(contract, tmp_path)
    assert meta["mouth_driver"] == "lipsync_track"
    assert meta["mouth_detail_level"] == "basic_3"
    assert meta["speakers"][0]["shapes"][:7] == [
        "closed", "closed", "half", "half", "open", "open", "closed"
    ]
    assert len(frames) == 12


def test_extended_mouth_set_used_only_when_optional_paths_exist(tmp_path: Path) -> None:
    trk_path, trk_sha = _write_track(
        tmp_path / "trk.json",
        speaker_id="placeholder_a",
        events=[
            {"start_sample": 0, "end_sample": 4000, "rhubarb_shape": "A"},
            {"start_sample": 4000, "end_sample": 8000, "rhubarb_shape": "E"},
            {"start_sample": 8000, "end_sample": 12000, "rhubarb_shape": "F"},
        ],
    )
    # Requesting extended without paths fails closed
    bad = _base_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "detail_level": "extended",
            "track_ref": str(trk_path),
            "track_sha256": trk_sha,
        },
    )
    with pytest.raises(MouthSetApprovalError, match="extended"):
        _render_frames(bad, tmp_path)

    # With an LEO-approved extended pack, extended shapes A/E/F/X are driven directly
    outcome, manifest_sha = _make_approved_pack(tmp_path, shapes=EXTENDED_SHAPES, approve=True)
    good = _base_contract(
        tmp_path,
        lip_sync={
            "driver": "track",
            "detail_level": "extended",
            "track_ref": str(trk_path),
            "track_sha256": trk_sha,
            "mouth_set_manifest": str(outcome.manifest_path),
            "mouth_set_manifest_sha256": manifest_sha,
        },
    )
    frames, meta = _render_frames(good, tmp_path)
    assert meta["mouth_driver"] == "lipsync_track"
    assert meta["mouth_detail_level"] == "extended"
    assert meta["speakers"][0]["shapes"][:7] == ["A", "A", "E", "E", "F", "F", "X"]
    assert len(frames) == 12


# --------------------------------------------------------------------------- #
# 2. Manifest approval enforcement (C10-2)
# --------------------------------------------------------------------------- #
def test_approval_enforcement_accepts_leo_and_preserves_receipt(tmp_path: Path) -> None:
    outcome, _ = _make_approved_pack(tmp_path, approve=False)
    receipt_before = outcome.receipt_path.read_bytes()

    # Pending pack must fail
    with pytest.raises(MouthSetApprovalError, match="approved"):
        verify_approved_mouth_set(
            outcome.manifest_path,
            expected_manifest_sha256=_sha(outcome.manifest_path),
        )

    # Non-LEO approval writer fails
    for bad_approver in ("character_designer", "panel_member_a", "panel_member_b", "reviewer_c", ""):
        with pytest.raises(pack_writer.PackWriteError, match="LEO"):
            pack_writer.record_mouth_set_approval(
                outcome.manifest_path,
                approved_by=bad_approver,
                record_ref="ref-1",
            )

    # LEO approval succeeds and leaves renderer receipt untouched
    updated, new_sha = pack_writer.record_mouth_set_approval(
        outcome.manifest_path,
        approved_by="LEO",
        record_ref="look-record-42",
    )
    assert updated["approval"] == {
        "status": "approved",
        "approved_by": "LEO",
        "record_ref": "look-record-42",
    }
    assert outcome.receipt_path.read_bytes() == receipt_before

    verified = verify_approved_mouth_set(
        outcome.manifest_path,
        expected_manifest_sha256=new_sha,
    )
    assert verified.manifest_sha256 == new_sha
    assert verified.is_extended


@pytest.mark.parametrize(
    "tamper_kind",
    [
        "missing_approval",
        "pending_approval",
        "rejected_approval",
        "designer_approver",
        "panel_approver",
        "missing_manifest_sha",
        "wrong_manifest_sha",
        "tampered_png",
        "tampered_template_sha",
    ],
)
def test_approval_enforcement_rejects_unapproved_or_tampered(tmp_path: Path, tamper_kind: str) -> None:
    outcome, approved_sha = _make_approved_pack(tmp_path, approve=True)
    mp = outcome.manifest_path
    pack = tmp_path / "pack"
    doc = json.loads(mp.read_text(encoding="utf-8"))

    def _rewrite(new_doc: dict[str, Any]) -> str:
        raw = json.dumps(new_doc, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        mp.write_bytes(raw)
        new_sha = hashlib.sha256(raw).hexdigest()
        pm = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
        rel = mp.relative_to(pack).as_posix()
        pm["files"][rel]["sha256"] = new_sha
        (pack / "manifest.json").write_text(json.dumps(pm, indent=2), encoding="utf-8")
        return new_sha

    if tamper_kind == "missing_approval":
        doc.pop("approval", None)
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="no approval"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)
    elif tamper_kind == "pending_approval":
        doc["approval"] = {"status": "pending"}
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="approved"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)
    elif tamper_kind == "rejected_approval":
        doc["approval"] = {"status": "rejected", "approved_by": "LEO", "record_ref": "rej-1"}
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="approved"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)
    elif tamper_kind == "designer_approver":
        doc["approval"] = {"status": "approved", "approved_by": "character_designer", "record_ref": "ref-1"}
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="LEO"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)
    elif tamper_kind == "panel_approver":
        doc["approval"] = {"status": "approved", "approved_by": "panel_member_a", "record_ref": "ref-1"}
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="LEO"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)
    elif tamper_kind == "missing_manifest_sha":
        with pytest.raises(MouthSetApprovalError, match="mouth_set_manifest_sha256"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=None)
    elif tamper_kind == "wrong_manifest_sha":
        with pytest.raises(MouthSetApprovalError, match="mismatch"):
            verify_approved_mouth_set(mp, expected_manifest_sha256="0" * 64)
    elif tamper_kind == "tampered_png":
        first = mp.parent / doc["files"][0]["name"]
        arr = post.read_rgba_png(first)
        arr[0, 0, 0] = (int(arr[0, 0, 0]) + 1) % 256
        first.write_bytes(post.encode_png(arr))
        with pytest.raises(MouthSetApprovalError, match="(mismatch|byte length)"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=approved_sha)
    elif tamper_kind == "tampered_template_sha":
        doc["template_sha256"] = "f" * 64
        doc["character_sha256"] = "f" * 64
        sha = _rewrite(doc)
        with pytest.raises(MouthSetApprovalError, match="production render receipt"):
            verify_approved_mouth_set(mp, expected_manifest_sha256=sha)


def test_approval_rejects_test_mode_pack(tmp_path: Path) -> None:
    outcome, manifest_sha = _make_approved_pack(tmp_path, run_mode="test", approve=False)
    with pytest.raises(pack_writer.PackWriteError, match="test-mode"):
        pack_writer.record_mouth_set_approval(
            outcome.manifest_path,
            approved_by="LEO",
            record_ref="test-ref",
        )
    # Even if someone manually edits approval in a test-mode pack, consumer still refuses
    doc = json.loads(outcome.manifest_path.read_text(encoding="utf-8"))
    doc["approval"] = {"status": "approved", "approved_by": "LEO", "record_ref": "forged"}
    raw = json.dumps(doc, indent=2).encode("utf-8")
    outcome.manifest_path.write_bytes(raw)
    new_sha = hashlib.sha256(raw).hexdigest()
    with pytest.raises(MouthSetApprovalError, match="test-mode"):
        verify_approved_mouth_set(outcome.manifest_path, expected_manifest_sha256=new_sha)


# --------------------------------------------------------------------------- #
# 3. Line matching: OFF by default, skip path, candidates, determinism
# --------------------------------------------------------------------------- #
def test_line_match_off_by_default_and_skip_leaves_pixels_unchanged(tmp_path: Path) -> None:
    out1, _ = _make_approved_pack(tmp_path / "a", shapes=("closed", "half", "open"), approve=False)
    out2, _ = _make_approved_pack(
        tmp_path / "b",
        shapes=("closed", "half", "open"),
        approve=False,
        line_match=None,
    )
    assert out1.receipt["qc"]["line_match"] is None
    assert out2.receipt["qc"]["line_match"] is None
    for shape in ("closed", "half", "open"):
        p1 = out1.manifest_path.parent / pack_writer.shape_filename(shape)
        p2 = out2.manifest_path.parent / pack_writer.shape_filename(shape)
        assert p1.read_bytes() == p2.read_bytes()


@pytest.mark.parametrize(
    ("operation", "placement"),
    [
        ("recolor_dark_lines", "inside"),
        ("outline_band", "inside"),
        ("outline_band", "outside"),
        ("outline_band", "centered"),
        ("recolor_and_outline", "inside"),
    ],
)
def test_line_match_candidates_deterministic_and_schema_clean(
    tmp_path: Path, operation: str, placement: str
) -> None:
    lm = post.LineMatchOptions(
        operation=operation,
        line_color=(40, 20, 60),
        line_width_px=2,
        band_placement=placement,
    )
    out_plain, _ = _make_approved_pack(tmp_path / "plain", shapes=("closed", "open"), approve=False)
    out_a, _ = _make_approved_pack(
        tmp_path / "run_a", shapes=("closed", "open"), approve=False, line_match=lm
    )
    out_b, _ = _make_approved_pack(
        tmp_path / "run_b", shapes=("closed", "open"), approve=False, line_match=lm
    )
    assert out_a.receipt["qc"]["line_match"] == lm.to_dict()
    assert pack_writer.manifest_errors(out_a.manifest) == []
    for shape in ("closed", "open"):
        pa = out_a.manifest_path.parent / pack_writer.shape_filename(shape)
        pb = out_b.manifest_path.parent / pack_writer.shape_filename(shape)
        pp = out_plain.manifest_path.parent / pack_writer.shape_filename(shape)
        assert pa.read_bytes() == pb.read_bytes()
        assert pa.read_bytes() != pp.read_bytes()
        arr_a = post.read_rgba_png(pa)
        arr_p = post.read_rgba_png(pp)
        assert arr_a.shape == arr_p.shape
        # Corner pixels outside the mouth art stay completely transparent
        assert arr_a[0, 0, 3] == 0
        assert arr_a[-1, -1, 3] == 0


def test_line_match_rejects_unimplemented_base_still_derivation() -> None:
    with pytest.raises(post.PostError, match="OPEN-3"):
        post.LineMatchOptions(
            operation="recolor_dark_lines",
            line_color=(10, 10, 10),
            color_source="base_still",
        )


def test_line_match_and_mic_mask_deterministic_across_1_and_4_cpus(tmp_path: Path) -> None:
    script = (
        "import hashlib, json, sys; from pathlib import Path; "
        "import numpy as np; "
        "from animepipe.mouthset import post; "
        "from scripts.render_line_match_candidates import render_candidates_sheet; "
        "out = Path(sys.argv[1]); "
        "render_candidates_sheet(out / 'sheet.png'); "
        "box = post.PatchBox(x=0, y=0, w=24, h=16); "
        "mask_arr, _ = post.build_mic_mask(box); "
        "print(json.dumps({'sheet': hashlib.sha256((out / 'sheet.png').read_bytes()).hexdigest(), "
        "'mask': hashlib.sha256(post.encode_png(mask_arr)).hexdigest()}))"
    )
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    hashes: list[dict[str, str]] = []
    for cpu_arg, label in (("0", "c1"), ("0-3", "c4")):
        sub = tmp_path / label
        sub.mkdir()
        proc = subprocess.run(
            ["taskset", "-c", cpu_arg, sys.executable, "-c", script, str(sub)],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        hashes.append(json.loads(proc.stdout.strip()))
    assert hashes[0] == hashes[1]


# --------------------------------------------------------------------------- #
# 4. Separate microphone mask (C10-4)
# --------------------------------------------------------------------------- #
def test_mic_mask_produced_only_for_mic_variant_and_verified(tmp_path: Path) -> None:
    # Ordinary set: no mic_mask.png
    plain, _ = _make_approved_pack(tmp_path / "plain", shapes=("closed", "open"), mic_variant=False, approve=False)
    assert plain.receipt["qc"]["mic_mask"] is None
    assert not (plain.manifest_path.parent / pack_writer.MIC_MASK_NAME).exists()

    # Explicit mic mask source on mic_variant=True
    mask_src = np.zeros((PATCH[1], PATCH[0], 4), dtype=np.uint8)
    mask_src[4:12, 8:16, :3] = 255
    mask_src[4:12, 8:16, 3] = 255
    mask_file = _write_rgba(tmp_path / "explicit_mic_mask.png", mask_src)

    mic_out, mic_sha = _make_approved_pack(
        tmp_path / "mic",
        shapes=EXTENDED_SHAPES,
        mic_variant=True,
        approve=True,
        mic_mask_source=mask_file,
    )
    mask_path = mic_out.manifest_path.parent / pack_writer.MIC_MASK_NAME
    assert mask_path.is_file()
    assert pack_writer.manifest_errors(mic_out.manifest) == []
    qc_mask = mic_out.receipt["qc"]["mic_mask"]
    assert qc_mask["source"] == "explicit_mask"
    assert qc_mask["occluded_pixels"] == 8 * 8
    assert qc_mask["patch_size"] == {"width": PATCH[0], "height": PATCH[1]}
    assert qc_mask["sha256"] == _sha(mask_path)

    # Pack-level manifest.json lists mic_mask.png hash
    pack_doc = json.loads((tmp_path / "mic" / "pack" / "manifest.json").read_text(encoding="utf-8"))
    assert pack_doc["files"][qc_mask["path"]]["sha256"] == _sha(mask_path)

    # Consumer verifies mic_mask and loads it
    verified = verify_approved_mouth_set(mic_out.manifest_path, expected_manifest_sha256=mic_sha)
    assert verified.mic_mask is not None
    masked = apply_mic_mask_to_patch(verified.sprites["A"], verified.mic_mask)
    assert int(masked[6, 10, 3]) == 0

    # Tampering mic_mask.png fails consumer verification
    tampered = post.read_rgba_png(mask_path)
    tampered[0, 0, 0] = 255
    mask_path.write_bytes(post.encode_png(tampered))
    with pytest.raises(MouthSetApprovalError, match="mic mask"):
        verify_approved_mouth_set(mic_out.manifest_path, expected_manifest_sha256=mic_sha)


def test_mic_mask_source_rejected_for_non_mic_variant(tmp_path: Path) -> None:
    mask_file = _write_rgba(tmp_path / "m.png", np.full((PATCH[1], PATCH[0], 4), 255, dtype=np.uint8))
    with pytest.raises(MouthSetRenderError, match="mic_variant=True"):
        _make_approved_pack(
            tmp_path / "bad",
            shapes=("closed", "open"),
            mic_variant=False,
            approve=False,
            mic_mask_source=mask_file,
        )
