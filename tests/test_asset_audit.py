"""Offline tests for animepipe.contract.asset_audit using synthetic PNGs and manifests in tmp_path."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from animepipe.contract.asset_audit import AssetAuditReport, AuditFinding, audit_asset_pack
from animepipe.contract.asset_pack import AssetPack, compile_sheet

VIEWS = ("front", "side", "back")
WS_PREFIX = "/" + "workspace/"


def _png(path: Path, size=(64, 128), mode="RGBA", color=(10, 20, 30, 255)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "P":
        Image.new("RGB", size, color[:3]).convert("P").save(path)
    elif mode == "RGB":
        Image.new("RGB", size, color[:3]).save(path)
    else:
        Image.new(mode, size, color).save(path)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_pack(tmp_path: Path, *, views=VIEWS, mode="RGBA", size=(64, 128), license_ref="CC0", manifest=True,
              extra_slots=None, name="pack") -> Path:
    root = tmp_path / name
    for v in views:
        _png(root / "angles" / f"{v}.png", size=size, mode=mode)
    for cat, slots in (extra_slots or {}).items():
        for slot, kwargs in slots.items():
            _png(root / cat / f"{slot}.png", **kwargs)
    compile_sheet(root, name)
    if manifest:
        files = {
            p.relative_to(root).as_posix(): _sha(p)
            for p in sorted(root.rglob("*.png"))
        }
        doc = {"pack_id": name, "files": files}
        if license_ref is not None:
            doc["license_ref"] = license_ref
        (root / "manifest.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return root


def codes(report: AssetAuditReport, severity: str | None = None) -> list[str]:
    return [f.code for f in report.findings if severity is None or f.severity == severity]


def rewrite_manifest(root: Path, fn) -> None:
    p = root / "manifest.json"
    doc = json.loads(p.read_text())
    fn(doc)
    p.write_text(json.dumps(doc, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- happy path


def test_clean_pack_passes(tmp_path):
    root = make_pack(tmp_path)
    report = audit_asset_pack(root)
    assert isinstance(report, AssetAuditReport)
    assert report.passed is True
    assert report.pack_id == "pack"
    assert report.checked_files == 3
    assert report.findings == []
    # the audited pack is a real, loadable AssetPack
    assert AssetPack.load(root).pack_id == "pack"


def test_report_to_dict_is_json_serialisable(tmp_path):
    report = audit_asset_pack(make_pack(tmp_path))
    d = report.to_dict()
    assert set(d) == {"pack_id", "passed", "checked_files", "findings"}
    assert json.loads(json.dumps(d)) == d


def test_finding_fields_and_severities(tmp_path):
    root = make_pack(tmp_path, views=("front",))
    report = audit_asset_pack(root)
    assert report.findings
    for f in report.findings:
        assert isinstance(f, AuditFinding)
        assert f.severity in ("error", "warning")
        assert f.code and isinstance(f.path, str) and f.message
    assert report.errors and not report.warnings


def test_accepts_sheet_json_or_manifest_path(tmp_path):
    root = make_pack(tmp_path)
    assert audit_asset_pack(root / "sheet.json").passed
    assert audit_asset_pack(root / "manifest.json").passed
    assert audit_asset_pack(str(root)).passed


def test_deterministic_report(tmp_path):
    root = make_pack(tmp_path, views=("front",), license_ref="unknown")
    a = audit_asset_pack(root).to_dict()
    b = audit_asset_pack(root).to_dict()
    assert a == b
    sev = [f["severity"] for f in a["findings"]]
    assert sev == sorted(sev, key=lambda s: 0 if s == "error" else 1)


# --------------------------------------------------------------------------- hash drift


def test_hash_drift_detected(tmp_path):
    root = make_pack(tmp_path)
    _png(root / "angles" / "side.png", color=(200, 0, 0, 255))
    report = audit_asset_pack(root)
    assert not report.passed
    drift = [f for f in report.findings if f.code == "HASH_DRIFT"]
    assert len(drift) == 1 and drift[0].path == "angles/side.png" and drift[0].severity == "error"


def test_manifest_file_missing_on_disk(tmp_path):
    root = make_pack(tmp_path)
    (root / "angles" / "back.png").unlink()
    report = audit_asset_pack(root)
    assert not report.passed
    missing = [f for f in report.findings if f.code == "FILE_MISSING"]
    assert [f.path for f in missing] == ["angles/back.png"]
    assert "TURNAROUND_MISSING" in codes(report)


def test_sheet_file_missing_without_manifest(tmp_path):
    root = make_pack(tmp_path, manifest=False)
    (root / "angles" / "back.png").unlink()
    report = audit_asset_pack(root)
    assert "FILE_MISSING" in codes(report, "error")


def test_manifest_missing_is_warning_only(tmp_path):
    root = make_pack(tmp_path, manifest=False)
    sheet = json.loads((root / "sheet.json").read_text())
    sheet["license_ref"] = "CC0"
    (root / "sheet.json").write_text(json.dumps(sheet))
    report = audit_asset_pack(root)
    assert report.passed
    assert codes(report, "warning") == ["MANIFEST_MISSING"]


def test_invalid_hash_format(tmp_path):
    root = make_pack(tmp_path)
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/front.png", "not-a-hash"))
    report = audit_asset_pack(root)
    assert "HASH_INVALID" in codes(report, "error")


def test_manifest_list_form_and_uppercase_hex(tmp_path):
    root = make_pack(tmp_path)
    def to_list(d):
        d["files"] = [{"path": k, "sha256": v.upper()} for k, v in d["files"].items()]
    rewrite_manifest(root, to_list)
    assert audit_asset_pack(root).passed


def test_manifest_sha256_key_form(tmp_path):
    root = make_pack(tmp_path)
    def rename(d):
        d["sha256"] = d.pop("files")
    rewrite_manifest(root, rename)
    assert audit_asset_pack(root).passed


def test_untracked_sheet_file_warns(tmp_path):
    root = make_pack(tmp_path)
    rewrite_manifest(root, lambda d: d["files"].pop("angles/back.png"))
    report = audit_asset_pack(root)
    assert report.passed
    assert "UNTRACKED_FILE" in codes(report, "warning")


def test_manifest_without_hash_table_warns(tmp_path):
    root = make_pack(tmp_path)
    rewrite_manifest(root, lambda d: d.pop("files"))
    report = audit_asset_pack(root)
    assert report.passed
    assert "MANIFEST_NO_HASHES" in codes(report, "warning")


def test_invalid_manifest_json(tmp_path):
    root = make_pack(tmp_path)
    (root / "manifest.json").write_text("{not json")
    report = audit_asset_pack(root)
    assert not report.passed
    assert "MANIFEST_INVALID" in codes(report, "error")


def test_manifest_root_not_object(tmp_path):
    root = make_pack(tmp_path)
    (root / "manifest.json").write_text("[1, 2]")
    assert "MANIFEST_INVALID" in codes(audit_asset_pack(root), "error")


# --------------------------------------------------------------------------- images


def test_aspect_ratio_mismatch_in_angles_is_error(tmp_path):
    root = make_pack(tmp_path)
    _png(root / "angles" / "side.png", size=(128, 128))
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/side.png", _sha(root / "angles" / "side.png")))
    report = audit_asset_pack(root)
    assert not report.passed
    assert "ASPECT_RATIO_MISMATCH" in codes(report, "error")


def test_resolution_mismatch_same_aspect_is_warning(tmp_path):
    root = make_pack(tmp_path)
    _png(root / "angles" / "side.png", size=(32, 64))
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/side.png", _sha(root / "angles" / "side.png")))
    report = audit_asset_pack(root)
    assert report.passed
    assert "RESOLUTION_MISMATCH" in codes(report, "warning")
    assert "ASPECT_RATIO_MISMATCH" not in codes(report)


def test_props_aspect_difference_only_warns(tmp_path):
    root = make_pack(
        tmp_path,
        extra_slots={"props": {"blade": {"size": (10, 60)}, "backdrop": {"size": (96, 54), "mode": "RGB"}}},
    )
    report = audit_asset_pack(root)
    assert report.passed
    assert "ASPECT_RATIO_MISMATCH" in codes(report, "warning")


def test_alpha_missing_on_sprites_warns(tmp_path):
    root = make_pack(tmp_path, mode="RGB")
    report = audit_asset_pack(root)
    assert report.passed
    assert codes(report, "warning").count("ALPHA_MISSING") == 3


def test_alpha_inconsistent_warns(tmp_path):
    root = make_pack(tmp_path)
    _png(root / "angles" / "back.png", mode="RGB")
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/back.png", _sha(root / "angles" / "back.png")))
    report = audit_asset_pack(root)
    assert report.passed
    inc = [f for f in report.findings if f.code == "ALPHA_INCONSISTENT"]
    assert len(inc) == 1 and inc[0].path == "angles/back.png"


def test_palette_png_with_transparency_counts_as_alpha(tmp_path):
    root = make_pack(tmp_path)
    p = root / "angles" / "front.png"
    img = Image.new("RGBA", (64, 128), (1, 2, 3, 0)).convert("P")
    img.save(p, transparency=0)
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/front.png", _sha(p)))
    report = audit_asset_pack(root)
    assert "ALPHA_MISSING" not in codes(report) and "ALPHA_INCONSISTENT" not in codes(report)


def test_la_mode_counts_as_alpha(tmp_path):
    root = make_pack(tmp_path)
    for v in VIEWS:
        Image.new("LA", (64, 128), (50, 255)).save(root / "angles" / f"{v}.png")
    rewrite_manifest(root, lambda d: d.__setitem__("files", {p.relative_to(root).as_posix(): _sha(p) for p in root.rglob("*.png")}))
    assert "ALPHA_MISSING" not in codes(audit_asset_pack(root))


def test_unreadable_image_is_error(tmp_path):
    root = make_pack(tmp_path)
    (root / "angles" / "front.png").write_bytes(b"this is not a png")
    rewrite_manifest(root, lambda d: d["files"].__setitem__("angles/front.png", _sha(root / "angles" / "front.png")))
    report = audit_asset_pack(root)
    assert not report.passed
    assert "UNREADABLE_IMAGE" in codes(report, "error")


def test_checked_files_counts_decoded_images_once(tmp_path):
    root = make_pack(tmp_path, extra_slots={"expressions": {"neutral": {}}})
    sheet = json.loads((root / "sheet.json").read_text())
    sheet["deltas"]["same_as_front"] = "angles/front.png"
    (root / "sheet.json").write_text(json.dumps(sheet))
    assert audit_asset_pack(root).checked_files == 4


# --------------------------------------------------------------------------- turnarounds


@pytest.mark.parametrize("missing", VIEWS)
def test_missing_turnaround_flagged(tmp_path, missing):
    root = make_pack(tmp_path, views=tuple(v for v in VIEWS if v != missing))
    report = audit_asset_pack(root)
    assert not report.passed
    msgs = [f.message for f in report.findings if f.code == "TURNAROUND_MISSING"]
    assert len(msgs) == 1 and repr(missing) in msgs[0]


def test_turnaround_detected_from_prefixed_slot_or_filename(tmp_path):
    root = tmp_path / "prefixed"
    for v in VIEWS:
        _png(root / "angles" / f"figure_angle_{v}.png")
    compile_sheet(root, "prefixed")
    (root / "manifest.json").write_text(json.dumps({"license_ref": "MIT", "files": {
        p.relative_to(root).as_posix(): _sha(p) for p in root.rglob("*.png")}}))
    assert audit_asset_pack(root).passed


def test_custom_required_turnarounds(tmp_path):
    root = make_pack(tmp_path, views=("front",))
    assert audit_asset_pack(root, required_turnarounds=("front",)).passed
    report = audit_asset_pack(root, required_turnarounds=("front", "three_quarter"))
    assert "TURNAROUND_MISSING" in codes(report, "error")
    assert audit_asset_pack(root, required_turnarounds=()).passed


def test_three_quarter_turnaround_match(tmp_path):
    root = make_pack(tmp_path, views=VIEWS + ("three_quarter",))
    assert audit_asset_pack(root, required_turnarounds=VIEWS + ("three_quarter",)).passed


def test_side_does_not_match_inside_other_words(tmp_path):
    root = make_pack(tmp_path, views=("front", "back", "upside"))
    report = audit_asset_pack(root)
    assert any(f.code == "TURNAROUND_MISSING" and "'side'" in f.message for f in report.findings)


# --------------------------------------------------------------------------- licenses


@pytest.mark.parametrize("lic", ["CC0", "CC-BY-4.0", "MIT", "Apache-2.0", "proprietary-owned", "commercial-cleared"])
def test_allowed_licenses_pass(tmp_path, lic):
    assert audit_asset_pack(make_pack(tmp_path, license_ref=lic)).passed


@pytest.mark.parametrize("lic", ["cc0", "CC BY 4.0", "cc_by_4.0", "apache-2.0", "Proprietary_Owned"])
def test_license_matching_is_normalised(tmp_path, lic):
    assert audit_asset_pack(make_pack(tmp_path, license_ref=lic)).passed


@pytest.mark.parametrize("lic", ["CC-BY-NC-4.0", "CC BY-NC-SA 4.0", "non-commercial", "NonCommercial", "CC-BY-NC-ND-4.0"])
def test_non_commercial_licenses_rejected(tmp_path, lic):
    report = audit_asset_pack(make_pack(tmp_path, license_ref=lic))
    assert not report.passed
    assert "LICENSE_NON_COMMERCIAL" in codes(report, "error")


@pytest.mark.parametrize("lic", ["unknown", "UNKNOWN", "unspecified", "n/a"])
def test_unknown_license_rejected(tmp_path, lic):
    report = audit_asset_pack(make_pack(tmp_path, license_ref=lic))
    assert not report.passed
    assert "LICENSE_UNKNOWN" in codes(report, "error")


@pytest.mark.parametrize("lic", ["", "   "])
def test_blank_license_is_missing(tmp_path, lic):
    report = audit_asset_pack(make_pack(tmp_path, license_ref=lic))
    assert "LICENSE_MISSING" in codes(report, "error")


def test_unrecognised_license_rejected(tmp_path):
    report = audit_asset_pack(make_pack(tmp_path, license_ref="GPL-3.0"))
    assert "LICENSE_NOT_ALLOWED" in codes(report, "error")


def test_non_string_license_rejected(tmp_path):
    report = audit_asset_pack(make_pack(tmp_path, license_ref=5))
    assert "LICENSE_INVALID" in codes(report, "error")


def test_missing_license_rejected(tmp_path):
    report = audit_asset_pack(make_pack(tmp_path, license_ref=None))
    assert not report.passed
    assert "LICENSE_MISSING" in codes(report, "error")


def test_custom_allowed_licenses(tmp_path):
    root = make_pack(tmp_path, license_ref="CC0")
    assert not audit_asset_pack(root, allowed_licenses=("MIT",)).passed
    assert audit_asset_pack(make_pack(tmp_path, license_ref="custom-ok", name="b"), allowed_licenses=("custom-ok",)).passed


def test_per_file_licenses(tmp_path):
    root = make_pack(tmp_path, license_ref=None)
    def tag(d):
        d["files"] = {k: {"sha256": v, "license_ref": "CC0"} for k, v in d["files"].items()}
    rewrite_manifest(root, tag)
    assert audit_asset_pack(root).passed
    rewrite_manifest(root, lambda d: d["files"]["angles/side.png"].__setitem__("license_ref", "CC-BY-NC-4.0"))
    report = audit_asset_pack(root)
    bad = [f for f in report.findings if f.code == "LICENSE_NON_COMMERCIAL"]
    assert len(bad) == 1 and bad[0].path == "angles/side.png"


def test_per_file_license_missing_for_one_file(tmp_path):
    root = make_pack(tmp_path, license_ref=None)
    def tag(d):
        d["files"] = {k: {"sha256": v, "license_ref": "CC0"} for k, v in d["files"].items()}
        del d["files"]["angles/back.png"]["license_ref"]
    rewrite_manifest(root, tag)
    report = audit_asset_pack(root)
    assert any(f.code == "LICENSE_MISSING" and f.path == "angles/back.png" for f in report.findings)


def test_license_key_alias(tmp_path):
    root = make_pack(tmp_path, license_ref=None)
    rewrite_manifest(root, lambda d: d.__setitem__("license", "MIT"))
    assert audit_asset_pack(root).passed


# --------------------------------------------------------------------------- pack / sheet problems


def test_pack_not_found(tmp_path):
    report = audit_asset_pack(tmp_path / "does_not_exist")
    assert not report.passed and report.checked_files == 0
    assert codes(report) == ["PACK_NOT_FOUND"]


def test_sheet_missing(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    report = audit_asset_pack(root)
    assert "SHEET_MISSING" in codes(report, "error")


@pytest.mark.parametrize("content", ["{bad", "[]", '{"pack_id": "x", "angles": []}'])
def test_sheet_invalid(tmp_path, content):
    root = make_pack(tmp_path)
    (root / "sheet.json").write_text(content)
    report = audit_asset_pack(root)
    assert not report.passed
    assert "SHEET_INVALID" in codes(report, "error")


def test_sheet_non_string_slot_path(tmp_path):
    root = make_pack(tmp_path)
    sheet = json.loads((root / "sheet.json").read_text())
    sheet["props"]["bad"] = 3
    (root / "sheet.json").write_text(json.dumps(sheet))
    assert "SHEET_INVALID" in codes(audit_asset_pack(root), "error")


def test_absolute_and_escaping_paths_flagged_without_leaking(tmp_path):
    root = make_pack(tmp_path)
    outside = tmp_path / "outside.png"
    _png(outside)
    sheet = json.loads((root / "sheet.json").read_text())
    sheet["props"]["abs"] = str(outside.resolve())
    sheet["props"]["escape"] = "../outside.png"
    (root / "sheet.json").write_text(json.dumps(sheet))
    rewrite_manifest(root, lambda d: d["files"].__setitem__(str(outside.resolve()), _sha(outside)))
    report = audit_asset_pack(root)
    assert codes(report, "error").count("PATH_NOT_PORTABLE") == 3
    blob = json.dumps(report.to_dict())
    assert str(tmp_path) not in blob and WS_PREFIX not in blob


def test_reports_never_contain_absolute_paths(tmp_path):
    root = make_pack(tmp_path, views=("front",), license_ref="unknown")
    (root / "angles" / "front.png").write_bytes(b"junk")
    (root / "sheet.json").write_text("{bad")
    blob = json.dumps(audit_asset_pack(root.resolve()).to_dict())
    assert str(tmp_path) not in blob
    assert WS_PREFIX not in blob
    assert str(root.resolve()) not in blob


def test_relative_pack_path_from_other_cwd(tmp_path, monkeypatch):
    make_pack(tmp_path)
    monkeypatch.chdir(tmp_path)
    report = audit_asset_pack(Path("pack"))
    assert report.passed and report.checked_files == 3


def test_audit_does_not_modify_pack(tmp_path):
    root = make_pack(tmp_path)
    before = {p.relative_to(root).as_posix(): _sha(p) for p in root.rglob("*") if p.is_file()}
    audit_asset_pack(root)
    after = {p.relative_to(root).as_posix(): _sha(p) for p in root.rglob("*") if p.is_file()}
    assert before == after


def test_real_fixture_pack_is_audited_portably():
    fixture = Path(__file__).parent / "fixtures" / "synthetic_3shot" / "asset_pack"
    if not fixture.is_dir():
        pytest.skip("synthetic fixture not present")
    snapshot = {p.name: _sha(p) for p in fixture.iterdir() if p.is_file()}
    report = audit_asset_pack(fixture)
    assert report.checked_files == len([n for n in snapshot if n.endswith(".png")])
    assert "LICENSE_MISSING" in codes(report, "error")
    blob = json.dumps(report.to_dict())
    assert WS_PREFIX not in blob and str(fixture.resolve()) not in blob
    assert snapshot == {p.name: _sha(p) for p in fixture.iterdir() if p.is_file()}
