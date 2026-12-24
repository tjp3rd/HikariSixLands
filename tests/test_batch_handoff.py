"""Offline tests for the deterministic multi-shot manual-handoff exporter."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.skinning import batch_handoff as bh

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"
COLUMNS = ["shot_id", "provider", "control_mode", "duration_sec", "reference_count", "prompt_file", "status"]


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "project"
    shutil.copytree(FIX, proj)
    base = json.loads((proj / "shot_02_bridge.json").read_text(encoding="utf-8"))

    awaiting = json.loads(json.dumps(base))
    awaiting["shot_id"] = "syn_shot_04_awaiting"
    awaiting["blueprint"].pop("manual_clip_path")
    (proj / "shot_04_awaiting.json").write_text(json.dumps(awaiting, indent=2), encoding="utf-8")

    kling = json.loads(json.dumps(base))
    kling["shot_id"] = "syn_shot_05_kling"
    kling["blueprint"].update(provider="kling", control_mode="start_end_frame")
    kling["blueprint"].pop("gap_bridge_s")
    kling["blueprint"].pop("manual_clip_path")
    kling["duration_s"] = 3.0  # kling-4.0 default floor is 3 <= duration_s <= 30
    (proj / "shot_05_kling.json").write_text(json.dumps(kling, indent=2), encoding="utf-8")

    v2v = json.loads(json.dumps(kling))
    v2v["shot_id"] = "syn_shot_06_v2v"
    v2v["blueprint"].update(control_mode="video_to_video", source_video="manual_handoff/shot2_bridge_raw.mp4")
    (proj / "shot_06_v2v.json").write_text(json.dumps(v2v, indent=2), encoding="utf-8")
    return proj


def _ordered(proj: Path) -> list[Path]:
    return [proj / n for n in (
        "shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json",
        "shot_04_awaiting.json", "shot_05_kling.json", "shot_06_v2v.json",
    )]


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(out: Path) -> list[dict[str, str]]:
    with (out / "upload_checklist.csv").open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_exports_expected_layout(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    manifest = bh.export_batch_handoff(_ordered(proj), out)
    assert (out / "manifest.json").is_file()
    assert (out / "upload_checklist.csv").is_file()
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8")) == manifest
    packs = sorted(p.name for p in (out / "shots").iterdir())
    assert packs == [
        "002_syn_shot_02_bridge", "004_syn_shot_04_awaiting", "005_syn_shot_05_kling", "006_syn_shot_06_v2v",
    ]
    for pack in packs:
        assert (out / "shots" / pack / "prompt.txt").is_file()
        assert (out / "shots" / pack / "handoff_spec.json").is_file()
        assert (out / "shots" / pack / "references").is_dir()


def test_multi_shot_ordering_preserved(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    order = list(reversed(_ordered(proj)))
    manifest = bh.export_batch_handoff(order, out)
    ids = [s["shot_id"] for s in manifest["shots"]]
    assert ids == [
        "syn_shot_06_v2v", "syn_shot_05_kling", "syn_shot_04_awaiting",
        "syn_shot_03_hold", "syn_shot_02_bridge", "syn_shot_01_dialogue",
    ]
    assert [s["index"] for s in manifest["shots"]] == list(range(6))
    assert [r["shot_id"] for r in _rows(out)] == ids
    assert (out / "shots" / "001_syn_shot_06_v2v").is_dir()
    assert (out / "shots" / "005_syn_shot_02_bridge").is_dir()
    assert manifest["shot_count"] == 6
    assert manifest["handoff_shot_count"] == 4


def test_checklist_csv_structure(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff(_ordered(proj), out)
    raw = (out / "upload_checklist.csv").read_bytes()
    assert b"\r" not in raw
    header = raw.decode("utf-8").splitlines()[0].split(",")
    assert header == COLUMNS
    rows = _rows(out)
    assert len(rows) == 6
    by_id = {r["shot_id"]: r for r in rows}
    assert by_id["syn_shot_01_dialogue"]["status"] == "not_applicable"
    assert by_id["syn_shot_01_dialogue"]["prompt_file"] == ""
    bridge = by_id["syn_shot_02_bridge"]
    assert bridge["provider"] == "grok_imagine"
    assert bridge["control_mode"] == "pinned_keyframes"
    assert bridge["duration_sec"] == "1.5"
    assert bridge["reference_count"] == "5"
    assert bridge["prompt_file"] == "shots/002_syn_shot_02_bridge/prompt.txt"
    assert bridge["status"] == "manual_clip_present"
    assert by_id["syn_shot_04_awaiting"]["status"] == "awaiting_manual_handoff"
    assert by_id["syn_shot_05_kling"]["provider"] == "kling"
    assert by_id["syn_shot_05_kling"]["control_mode"] == "start_end_frame"
    assert by_id["syn_shot_06_v2v"]["control_mode"] == "video_to_video"
    for r in rows:
        if r["prompt_file"]:
            assert (out / r["prompt_file"]).is_file()


def test_manifest_json_structure_sorted_keys_and_digests(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff(_ordered(proj), out)
    text = (out / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(text)
    assert text == json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert list(manifest) == sorted(manifest)
    assert manifest["allow_paid"] is False
    assert manifest["cost_usd"] == 0.0
    assert manifest["execution_mode"] == "manual_handoff"
    assert manifest["checklist_file"] == "upload_checklist.csv"
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    on_disk = {p for p in _tree(out) if p not in ("manifest.json", ".batch_handoff_pack")}
    assert set(listed) == on_disk
    for rel, digest in listed.items():
        assert _sha(out / rel) == digest
    for shot, src in zip(manifest["shots"], _ordered(proj)):
        assert shot["contract_sha256"] == _sha(src)
        assert shot["contract_file"] == src.name
        for f in shot["files"]:
            assert _sha(out / f["path"]) == f["sha256"]
    bridge = manifest["shots"][1]
    assert len(bridge["references"]) == bridge["reference_count"] == 5
    for ref in bridge["references"]:
        assert ref["path"].startswith("shots/002_syn_shot_02_bridge/references/")


def test_prompt_packs_contents_and_reference_copies(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff(_ordered(proj), out)
    src = json.loads((proj / "shot_02_bridge.json").read_text(encoding="utf-8"))
    pack = out / "shots" / "002_syn_shot_02_bridge"
    assert (pack / "prompt.txt").read_text(encoding="utf-8").rstrip("\n") == src["blueprint"]["prompt"]
    spec_text = (pack / "handoff_spec.json").read_text(encoding="utf-8")
    spec = json.loads(spec_text)
    assert spec_text == json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert spec["prompt"] == src["blueprint"]["prompt"]
    assert spec["cost_usd"] == 0.0 and spec["allow_paid"] is False
    assert spec["execution_mode"] == "manual_handoff"
    expected = ["hero_slash_start.png", "hero_slash_end.png", "char_angle_front.png",
                "char_expr_neutral.png", "char_prop_blade.png"]
    for img, name in zip(spec["images"], expected):
        rel = img["path"]
        assert not Path(rel).is_absolute()
        assert (out / rel).read_bytes() == (proj / "asset_pack" / name).read_bytes()
    kling_spec = json.loads((out / "shots/005_syn_shot_05_kling/handoff_spec.json").read_text(encoding="utf-8"))
    assert (out / kling_spec["start_frame_path"]).is_file()
    assert (out / kling_spec["end_frame_path"]).is_file()
    v2v_spec = json.loads((out / "shots/006_syn_shot_06_v2v/handoff_spec.json").read_text(encoding="utf-8"))
    assert (out / v2v_spec["source_video_path"]).read_bytes() == (
        proj / "manual_handoff" / "shot2_bridge_raw.mp4").read_bytes()


def test_zero_workspace_or_absolute_paths_in_outputs(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff([p.resolve() for p in _ordered(proj)], out.resolve())
    for rel, data in _tree(out).items():
        if rel.endswith((".json", ".csv", ".txt")):
            text = data.decode("utf-8")
            assert "/workspace/" not in text, rel
            assert str(tmp_path) not in text, rel
            assert str(ROOT) not in text, rel
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            assert not v.startswith("/"), v
    walk(manifest)


def test_repeated_runs_are_byte_identical(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff(_ordered(proj), out)
    first = _tree(out)
    bh.export_batch_handoff(_ordered(proj), out)
    assert _tree(out) == first
    other = tmp_path / "handoff_other"
    bh.export_batch_handoff(_ordered(proj), other)
    assert _tree(other) == first


def test_rerun_drops_stale_files_from_previous_export(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "handoff"
    bh.export_batch_handoff(_ordered(proj), out)
    bh.export_batch_handoff(_ordered(proj)[:2], out)
    assert sorted(p.name for p in (out / "shots").iterdir()) == ["002_syn_shot_02_bridge"]
    assert len(_rows(out)) == 2


def test_byte_identical_from_different_cwd_and_project_copy(tmp_path: Path):
    proj = _project(tmp_path)
    out_a = tmp_path / "a"
    bh.export_batch_handoff(_ordered(proj), out_a)
    copy = tmp_path / "elsewhere" / "moved_project"
    shutil.copytree(proj, copy)
    other_cwd = tmp_path / "cwd"
    other_cwd.mkdir()
    script = (
        "import sys; from pathlib import Path; "
        "from animepipe.skinning.batch_handoff import export_batch_handoff; "
        "proj = Path(sys.argv[1]); out = Path(sys.argv[2]); "
        "export_batch_handoff(sorted(proj.glob('shot_0*.json'), key=lambda p: "
        "['shot_01_dialogue.json','shot_02_bridge.json','shot_03_hold.json','shot_04_awaiting.json',"
        "'shot_05_kling.json','shot_06_v2v.json'].index(p.name)), out)"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, "-B", "-c", script, str(copy), str(other_cwd / "b")],
                          cwd=str(other_cwd), env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert _tree(other_cwd / "b") == _tree(out_a)


def _mutate(proj: Path, name: str, fn) -> Path:
    p = proj / name
    doc = json.loads(p.read_text(encoding="utf-8"))
    fn(doc)
    p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return p


def test_rejects_allow_paid_true_without_writing(tmp_path: Path):
    proj = _project(tmp_path)
    bad = _mutate(proj, "shot_04_awaiting.json", lambda d: d["budget"].update(allow_paid=True))
    out = tmp_path / "handoff"
    with pytest.raises(PermissionError, match="allow_paid"):
        bh.export_batch_handoff([proj / "shot_02_bridge.json", bad], out)
    assert not out.exists()


def test_rejects_positive_estimated_cost(tmp_path: Path):
    proj = _project(tmp_path)
    bad = _mutate(proj, "shot_04_awaiting.json", lambda d: d["budget"].update(estimated_cost_usd=0.5))
    with pytest.raises(PermissionError, match="estimated_cost_usd"):
        bh.export_batch_handoff([bad], tmp_path / "handoff")


def test_rejects_api_live_execution_mode(tmp_path: Path):
    proj = _project(tmp_path)
    bad = _mutate(proj, "shot_04_awaiting.json", lambda d: d["blueprint"].update(execution_mode="api_live"))
    with pytest.raises(PermissionError, match="manual_handoff"):
        bh.export_batch_handoff([bad], tmp_path / "handoff")


def test_rejects_duplicate_shot_ids(tmp_path: Path):
    proj = _project(tmp_path)
    with pytest.raises(ValueError, match="duplicate shot_id"):
        bh.export_batch_handoff([proj / "shot_02_bridge.json", proj / "shot_02_bridge.json"], tmp_path / "h")


def test_rejects_missing_invalid_and_non_object_contracts(tmp_path: Path):
    proj = _project(tmp_path)
    with pytest.raises(FileNotFoundError):
        bh.export_batch_handoff([proj / "nope.json"], tmp_path / "h1")
    (proj / "broken.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        bh.export_batch_handoff([proj / "broken.json"], tmp_path / "h2")
    (proj / "array.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        bh.export_batch_handoff([proj / "array.json"], tmp_path / "h3")
    bad = _mutate(proj, "shot_04_awaiting.json", lambda d: d.update(route="NoSuchRoute"))
    with pytest.raises(ValueError, match="failed validation"):
        bh.export_batch_handoff([bad], tmp_path / "h4")
    assert not any((tmp_path / f"h{i}").exists() for i in range(1, 5))


def test_rejects_missing_reference_media(tmp_path: Path):
    proj = _project(tmp_path)
    (proj / "asset_pack" / "char_prop_blade.png").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        bh.export_batch_handoff([proj / "shot_04_awaiting.json"], tmp_path / "h")
    assert not (tmp_path / "h").exists()


def test_refuses_to_overwrite_unrelated_non_empty_directory(tmp_path: Path):
    proj = _project(tmp_path)
    out = tmp_path / "existing"
    out.mkdir()
    (out / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="not a batch handoff pack"):
        bh.export_batch_handoff(_ordered(proj), out)
    assert (out / "keep.txt").read_text(encoding="utf-8") == "keep"
    f = tmp_path / "file_out"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not a directory"):
        bh.export_batch_handoff(_ordered(proj), f)


def test_relative_output_dir_and_empty_input(tmp_path: Path, monkeypatch):
    proj = _project(tmp_path)
    monkeypatch.chdir(tmp_path)
    manifest = bh.export_batch_handoff([Path("project") / p.name for p in _ordered(proj)], Path("rel_out"))
    assert (tmp_path / "rel_out" / "manifest.json").is_file()
    assert manifest["shot_count"] == 6
    empty = bh.export_batch_handoff([], Path("empty_out"))
    assert empty["shot_count"] == 0 and empty["shots"] == []
    assert (tmp_path / "empty_out" / "upload_checklist.csv").read_text(encoding="utf-8") == ",".join(COLUMNS) + "\n"
    assert not list(tmp_path.glob(".*.batch_handoff_tmp"))


def test_module_has_no_banned_terms_or_lore_markers():
    for path in (ROOT / "animepipe" / "skinning" / "batch_handoff.py", Path(__file__)):
        text = path.read_text(encoding="utf-8")
        import re
        assert not re.search(r"\b" + "anim" + "pipe" + r"\b", text)
        for banned in ("Shot" + "Manifest", "Sheet" + "Manifest"):
            assert banned not in text
        assert not re.search(r"\b" + "I" + "GS" + r"\b", text)
