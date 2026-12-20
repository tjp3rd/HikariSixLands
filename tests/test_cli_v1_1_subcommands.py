"""End-to-end tests for animepipe v1.1 CLI subcommands and multi-provider Skinning dispatch."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from animepipe.cache.dag_cache import build_receipt, hash_bytes, write_receipt
from animepipe.cli import main

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot"


def _run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict]:
    code = main(argv)
    out = capsys.readouterr().out
    return code, json.loads(out)


def _write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _make_png(path: Path, color: tuple[int, int, int] = (40, 80, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _make_clip(path: Path, width: int = 320, height: int = 180, duration: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"color=c=0x334455:s={width}x{height}:d={duration}:r=24",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    return path


def _base_blueprint_contract() -> dict:
    doc = json.loads((FIXTURES / "shot_02_bridge.json").read_text(encoding="utf-8"))
    doc.pop("audio", None)
    doc["asset_pack"] = str(FIXTURES / "asset_pack")
    return copy.deepcopy(doc)


def _kling_contract(hero: Path, *, shot_id: str = "kling_s01", manual_clip: Path | None = None) -> dict:
    doc = _base_blueprint_contract()
    doc["shot_id"] = shot_id
    doc["duration_s"] = 2.0
    doc["blueprint"] = {
        "provider": "kling",
        "execution_mode": "manual_handoff",
        "control_mode": "ref_image",
        "prompt": "clean-room geometric motion test",
        "hero_frame": str(hero),
    }
    if manual_clip is not None:
        doc["blueprint"]["manual_clip_path"] = str(manual_clip)
    doc["post"]["upscale"] = "none"
    doc["post"]["hit_stop"] = None
    doc["post"]["impact_flash"] = None
    return doc


def _seedance_contract(hero: Path, *, shot_id: str = "seed_s01", manual_clip: Path | None = None) -> dict:
    doc = _base_blueprint_contract()
    doc["shot_id"] = shot_id
    doc["duration_s"] = 2.0
    doc["resolution"] = {"width": 1280, "height": 720}
    doc["blueprint"] = {
        "provider": "seedance",
        "execution_mode": "manual_handoff",
        "control_mode": "image_to_video",
        "prompt": "clean-room seedance test",
        "image": str(hero),
        "resolution": "720p",
    }
    if manual_clip is not None:
        doc["blueprint"]["manual_clip_path"] = str(manual_clip)
    doc["post"]["upscale"] = "ffmpeg_lanczos"
    doc["post"]["hit_stop"] = None
    doc["post"]["impact_flash"] = None
    return doc


# --------------------------------------------------------------------------- #
# 1. Multi-provider prompt-batch and run dispatch (Kling & Seedance)
# --------------------------------------------------------------------------- #
def test_prompt_batch_dispatches_kling_and_seedance(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    hero = _make_png(tmp_path / "hero.png")
    kling_path = _write_json(tmp_path / "kling.json", _kling_contract(hero))
    seed_path = _write_json(tmp_path / "seedance.json", _seedance_contract(hero))

    code_k, res_k = _run_cli(capsys, ["prompt-batch", "--contract", str(kling_path), "--output-dir", str(tmp_path / "k_out")])
    assert code_k == 0 and res_k["passed"] is True, res_k
    assert res_k["provider"] == "kling"
    assert res_k["handoff_spec"]["provider"] == "kling"
    assert res_k["cost_usd"] == 0.0

    code_s, res_s = _run_cli(capsys, ["prompt-batch", "--contract", str(seed_path), "--output-dir", str(tmp_path / "s_out")])
    assert code_s == 0 and res_s["passed"] is True, res_s
    assert res_s["provider"] == "seedance"
    assert res_s["handoff_spec"]["provider"] == "seedance"
    assert "prompt.txt" in res_s["files"]
    assert "handoff_manifest.json" in res_s["files"]
    assert res_s["cost_usd"] == 0.0


def test_run_dispatches_kling_and_seedance_manual_handoff(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    hero = _make_png(tmp_path / "hero.png")
    clip = _make_clip(tmp_path / "manual.mp4")

    kling_path = _write_json(tmp_path / "kling.json", _kling_contract(hero, manual_clip=clip))
    code_k, res_k = _run_cli(capsys, ["run", "--contract", str(kling_path), "--runs-dir", str(tmp_path / "runs_k")])
    assert code_k == 0 and res_k["passed"] is True, res_k
    assert Path(res_k["final_output"]).is_file()

    seed_path = _write_json(tmp_path / "seedance.json", _seedance_contract(hero, manual_clip=clip))
    code_s, res_s = _run_cli(capsys, ["run", "--contract", str(seed_path), "--runs-dir", str(tmp_path / "runs_s")])
    assert code_s == 0 and res_s["passed"] is True, res_s
    assert Path(res_s["final_output"]).is_file()


def test_cross_provider_control_mode_mismatch_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    hero = _make_png(tmp_path / "hero.png")
    bad = _kling_contract(hero)
    bad["blueprint"]["control_mode"] = "pinned_keyframes"
    bad_path = _write_json(tmp_path / "bad.json", bad)
    code, res = _run_cli(capsys, ["validate", "--contract", str(bad_path)])
    assert code == 1 and res["passed"] is False
    errs = res.get("errors") or res.get("contract", {}).get("errors") or []
    assert any("control_mode" in e for e in errs), res


# --------------------------------------------------------------------------- #
# 2. v1.1 CLI subcommands
# --------------------------------------------------------------------------- #
def test_batch_handoff_subcommand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.chdir(tmp_path)
    hero = _make_png(tmp_path / "hero.png")
    k = _write_json(tmp_path / "k.json", _kling_contract(hero, shot_id="b_kling"))
    s = _write_json(tmp_path / "s.json", _seedance_contract(hero, shot_id="b_seed"))
    code, res = _run_cli(capsys, ["batch-handoff", "--contracts", str(k), str(s), "--output-dir", "rel_batch"])
    assert code == 0 and res["passed"] is True, res
    assert (tmp_path / "rel_batch" / "upload_checklist.csv").is_file()
    assert (tmp_path / "rel_batch" / "manifest.json").is_file()


def test_edl_subcommand_cmx3600_and_otio_and_bad_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    cuts = [
        {"shot_id": "shot_01", "duration_s": 2.0},
        {"shot_id": "shot_02", "duration_s": 1.5},
    ]
    seq = _write_json(tmp_path / "seq.json", {"cuts": cuts})
    edl_out = tmp_path / "exports" / "seq.edl"
    code1, res1 = _run_cli(capsys, ["edl", "--sequence", str(seq), "--output", str(edl_out), "--format", "cmx3600"])
    assert code1 == 0 and res1["passed"] is True and res1["cut_count"] == 2
    assert "TITLE: ANIMEPIPE_SEQ" in edl_out.read_text(encoding="utf-8")

    otio_out = tmp_path / "exports" / "seq.otio"
    code2, res2 = _run_cli(capsys, ["edl", "--sequence", str(seq), "--output", str(otio_out), "--format", "otio"])
    assert code2 == 0 and res2["passed"] is True and otio_out.is_file()

    bad_seq = _write_json(tmp_path / "bad.json", {"oops": 1})
    code3, res3 = _run_cli(capsys, ["edl", "--sequence", str(bad_seq), "--output", str(tmp_path / "x.edl")])
    assert code3 == 1 and res3["passed"] is False


def test_qa_gate_and_diff_keeper_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    clip = _make_clip(tmp_path / "clip.mp4", width=1920, height=1080, duration=1.0)
    code, res = _run_cli(capsys, ["qa-gate", "--clip", str(clip), "--profile", "dailies"])
    assert res["command"] == "qa-gate"
    assert isinstance(res["passed"], bool) and code in (0, 1)

    base = _write_json(tmp_path / "base.json", {"shot_id": "s01", "status": "passed", "duration_s": 2.0, "fps": 24.0})
    cand = _write_json(tmp_path / "cand.json", {"shot_id": "s01", "status": "passed", "duration_s": 2.0, "fps": 24.0})
    code_d, res_d = _run_cli(capsys, ["diff-keeper", "--baseline", str(base), "--candidate", str(cand)])
    assert code_d == 0 and res_d["passed"] is True


def test_audit_pack_subcommand(capsys: pytest.CaptureFixture[str]):
    code, res = _run_cli(capsys, ["audit-pack", "--pack", str(FIXTURES / "asset_pack")])
    assert res["command"] == "audit-pack"
    assert isinstance(res["passed"], bool) and code in (0, 1)


def test_cost_ledger_cache_bundle_dailies_index_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    cache = tmp_path / "runs"
    shot_dir = cache / "s01" / "post"
    shot_dir.mkdir(parents=True)
    out_file = shot_dir / "s01_post.mp4"
    out_file.write_bytes(b"synthetic-mp4-bytes")
    receipt = build_receipt("s01", "post", hash_bytes(b"in"), [str(out_file)], stochastic=False, passed=True, cost_usd=0.0)
    write_receipt(cache / "receipts" / "s01_post.receipt.json", receipt)

    code_c, res_c = _run_cli(capsys, ["cost-ledger", "--run-dir", str(cache)])
    assert code_c == 0 and res_c["passed"] is True and res_c["total_actual_usd"] == 0.0

    code_v, res_v = _run_cli(capsys, ["cache-bundle", "--verify", "--cache-dir", str(cache)])
    assert code_v == 0 and res_v["passed"] is True

    bundle = tmp_path / "bundle.tar.gz"
    code_e, res_e = _run_cli(capsys, ["cache-bundle", "--export", "--cache-dir", str(cache), "--bundle", str(bundle)])
    assert code_e == 0 and res_e["passed"] is True and bundle.is_file()

    dest = tmp_path / "imported_cache"
    code_i, res_i = _run_cli(capsys, ["cache-bundle", "--import", "--cache-dir", str(dest), "--bundle", str(bundle)])
    assert code_i == 0 and res_i["passed"] is True

    code_di, res_di = _run_cli(capsys, ["dailies-index", "--runs-dir", str(cache), "--output-dir", str(tmp_path / "dailies_html")])
    assert code_di == 0 and res_di["passed"] is True
    assert (tmp_path / "dailies_html" / "dailies.html").is_file() and (tmp_path / "dailies_html" / "dailies.md").is_file()


def test_contact_sheet_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    img = _make_png(tmp_path / "tiles" / "f1.png")
    tiles_json = _write_json(
        tmp_path / "tiles" / "tiles.json",
        [{"image_path": img.name, "shot_id": "s01", "qa_status": "PASS", "beat_label": "intro"}],
    )
    out_png = tmp_path / "sheets" / "sheet.png"
    code, res = _run_cli(capsys, ["contact-sheet", "--tiles", str(tiles_json), "--output", str(out_png), "--columns", "2"])
    assert code == 0 and res["passed"] is True and res["tile_count"] == 1, res
    assert out_png.is_file()

def test_1080p_seedance_contract_without_blueprint_resolution_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]):
    from animepipe.skinning.seedance_provider import SeedanceProvider

    hero = _make_png(tmp_path / "hero.png")
    doc = _seedance_contract(hero, shot_id="seed_1080")
    doc["resolution"] = {"width": 1920, "height": 1080}
    doc["blueprint"].pop("resolution")
    doc["post"]["upscale"] = "none"
    path = _write_json(tmp_path / "seed1080.json", doc)

    code_v, res_v = _run_cli(capsys, ["validate", "--contract", str(path)])
    assert code_v == 0 and res_v["passed"] is True, res_v

    code_p, res_p = _run_cli(capsys, ["prompt-batch", "--contract", str(path), "--output-dir", str(tmp_path / "pb")])
    assert code_p == 0 and res_p["passed"] is True, res_p
    assert res_p["provider"] == "seedance"
    assert res_p["handoff_spec"]["resolution"] == "480p"

    result = SeedanceProvider().execute(doc, tmp_path / "exec")
    assert not result.get("errors"), result
    assert result["resolution"] == "480p"


def test_prompt_batch_handoff_spec_path_is_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]):
    hero = _make_png(tmp_path / "hero.png")
    kling_path = _write_json(tmp_path / "kling.json", _kling_contract(hero))
    seed_path = _write_json(tmp_path / "seedance.json", _seedance_contract(hero))
    monkeypatch.chdir(tmp_path)
    for contract, out in ((kling_path, "k_out"), (seed_path, "s_out")):
        code, res = _run_cli(capsys, ["prompt-batch", "--contract", contract.name, "--output-dir", out])
        assert code == 0 and res["passed"] is True, res
        assert not Path(res["handoff_spec_path"]).is_absolute()
        assert res["handoff_spec_path"].startswith(out + "/")
        assert (tmp_path / res["handoff_spec_path"]).is_file()


def test_cli_type_error_returns_json_not_traceback(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    import animepipe.cli as cli_mod

    def boom(args):
        raise TypeError("bad type guard")

    monkeypatch.setitem(cli_mod.HANDLERS, "doctor", boom)
    code, res = _run_cli(capsys, ["doctor"])
    assert code == 1 and res["passed"] is False
    assert res["errors"] == ["TypeError: bad type guard"]

