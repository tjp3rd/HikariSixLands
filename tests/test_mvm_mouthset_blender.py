"""Tests for the blender_headless mouth-set backend (Wave 1, W1-E).

Blender-backed tests run headless when Blender is found through
``ANIMEPIPE_BLENDER`` or on PATH; otherwise they are skipped with a clear
reason (never silently passed). Everything is synthetic: a placeholder
sphere head with mouth shape keys, built in tmp_path. No network, $0.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

import pytest

from animepipe.mouthset import mapping as mapping_mod
from animepipe.mouthset.backend_base import MouthSetBackend, MouthSetRequest
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends.blender_headless import (
    BlenderBackendError,
    BlenderHeadlessBackend,
)

PLACEHOLDER_SCRIPT = bh.PLACEHOLDER_SCRIPT
SHAPES = ("closed", "half", "open", "A", "D")
_BLENDER_KEYS = {
    "closed": {},
    "half": {"mouth_half": 1.0},
    "open": {"mouth_open": 1.0},
    "A": {"mouth_A": 1.0},
    "D": {"mouth_open": 1.0, "mouth_half": 0.2},
}


def shared_mapping(blender_keys: dict, **extra: object) -> dict:
    """Build a shared-format mapping (animepipe/mouthset/mapping.py) for the placeholder."""
    base = mapping_mod.load_mapping().to_dict()
    for shape in mapping_mod.SHAPES:
        base["shapes"][shape]["blender_headless"] = {
            "shape_keys": dict(blender_keys.get(shape, {f"mouth_{shape}": 1.0} if shape in "BCEFGHX" else {}))
        }
    base.update(extra)
    return base


MAPPING = shared_mapping(
    _BLENDER_KEYS,
    cameras={
        "front": "cam_front",
        "three_quarter": "cam_three_quarter",
        "profile": "cam_profile",
    },
    mic_object="mic_placeholder",
)
OK_LICENSE = {"cc4_edition": "standard", "items": [{"item_id": "item_a", "tier": "Standard"}]}


def _find_blender() -> str | None:
    env = os.environ.get(bh.BLENDER_ENV_VAR)
    if env:
        return shutil.which(env)
    return shutil.which("blender")


BLENDER = _find_blender()
needs_blender = pytest.mark.skipif(
    BLENDER is None,
    reason=(
        "Blender not found: set ANIMEPIPE_BLENDER to the Blender executable or put "
        "'blender' on PATH; headless mouth-set render tests were NOT run"
    ),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _build_template(directory: Path, name: str = "template", **options: object) -> Path:
    assert BLENDER is not None
    out = directory / f"{name}.blend"
    args = [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(PLACEHOLDER_SCRIPT), "--", str(out)]
    if options:
        args.append(str(_write_json(directory / f"{name}_options.json", options)))
    proc = subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, check=False
    )
    assert proc.returncode == 0 and out.is_file(), proc.stdout[-2000:] + proc.stderr[-2000:]
    return out


def _request(tmp_path: Path, template: Path, work: str = "work", **kw: object) -> MouthSetRequest:
    mapping = kw.pop("mapping", MAPPING)
    mapping_file = kw.pop("mapping_file", None)
    if mapping_file is None and mapping is not None:
        mapping_file = _write_json(tmp_path / "mapping.json", mapping)
    base: dict = dict(
        job_id="job_placeholder_1",
        character_id="placeholder_singer_a",
        character_ref=template,
        character_sha256=_sha256(template) if template.is_file() else "0" * 64,
        angle="front",
        shapes=SHAPES,
        resolution=(64, 64),
        work_dir=tmp_path / work,
        license_record=OK_LICENSE,
        mapping_file=mapping_file,
    )
    base.update(kw)
    return MouthSetRequest(**base)


def _png_info(path: Path) -> dict:
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), path
    chunks = []
    pos = 8
    info: dict = {}
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunks.append(ctype.decode("latin-1"))
        if ctype == b"IHDR":
            w, h, depth, color = struct.unpack(">IIBB", data[pos + 8:pos + 18])
            info.update(width=w, height=h, bit_depth=depth, color_type=color)
        pos += 12 + length
    info["chunks"] = chunks
    return info


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if BLENDER is None:
        pytest.skip("Blender not found; placeholder template cannot be built")
    return _build_template(tmp_path_factory.mktemp("mvm_blender_template"))


# --------------------------------------------------------------------------- #
# Pure checks (no Blender needed)
# --------------------------------------------------------------------------- #
def test_backend_satisfies_frozen_protocol() -> None:
    backend = BlenderHeadlessBackend()
    assert isinstance(backend, MouthSetBackend)
    assert backend.name == "blender_headless"


def test_parse_blender_version() -> None:
    assert bh.parse_blender_version("Blender 5.3.1\n\tbuild date") == (5, 3, 1)
    assert bh.parse_blender_version("Blender 4.5.0 LTS") == (4, 5, 0)
    assert bh.parse_blender_version("not blender") is None


LICENSES = [
    ({"items": [{"item_id": "a", "tier": "Standard"}]}, True),
    ({"items": [{"item_id": "a", "tier": "Enterprise"}]}, True),
    ({"items": [{"item_id": "a", "tier": "own_made"}]}, True),
    ({"items": []}, False),
    ({"items": [{"item_id": "a", "tier": "iContent"}]}, False),
    ({"items": [{"item_id": "a", "tier": "Standard"}, {"item_id": "b", "tier": "iContent"}]}, False),
    ({"items": [{"item_id": "a", "tier": "unknown"}]}, False),
    ({"items": [{"item_id": "a", "tier": "Standard "}]}, False),
    ({"items": [{"item_id": "a"}]}, False),
    ({"items": ["Standard"]}, False),
    ({"cc4_edition": "standard"}, False),
    ({}, False),
    (None, False),
]


def test_license_rule() -> None:
    for record, ok in LICENSES:
        assert bh.check_license(record)[0] is ok, record


def test_locate_order_parameter_then_env_then_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(name: str) -> Path:
        p = tmp_path / name
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    explicit, env_bin, path_bin = fake("explicit_blender"), fake("env_blender"), fake("blender")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv(bh.BLENDER_ENV_VAR, str(env_bin))
    assert BlenderHeadlessBackend(explicit).locate_blender() == (str(explicit), "parameter")
    assert BlenderHeadlessBackend().locate_blender() == (str(env_bin), "env:ANIMEPIPE_BLENDER")
    monkeypatch.delenv(bh.BLENDER_ENV_VAR)
    assert BlenderHeadlessBackend().locate_blender() == (str(path_bin), "PATH")
    # An explicit path that does not exist is not silently replaced by env or PATH.
    monkeypatch.setenv(bh.BLENDER_ENV_VAR, str(env_bin))
    assert BlenderHeadlessBackend(tmp_path / "missing_blender").locate_blender() == (None, "parameter")


def test_command_is_argument_list_with_template_script_and_job(tmp_path: Path) -> None:
    cmd = BlenderHeadlessBackend().build_command("blender", tmp_path / "t.blend", tmp_path / "job.json")
    assert cmd[:2] == ["blender", "-b"]
    assert "-Y" in cmd and "-y" not in cmd
    assert cmd.index(str(tmp_path / "t.blend")) < cmd.index("-P") < cmd.index("--")
    assert Path(cmd[cmd.index("-P") + 1]).name == "render_mouths.py"
    assert cmd[-2:] == ["--", str(tmp_path / "job.json")]
    assert "--python-exit-code" in cmd
    auto = BlenderHeadlessBackend(enable_autoexec=True).build_command(
        "blender", tmp_path / "t.blend", tmp_path / "job.json"
    )
    assert "-y" in auto and "-Y" not in auto


def test_package_does_not_hardcode_box_blender_path() -> None:
    root = Path(bh.__file__).resolve().parent
    for path in [root / "__init__.py", Path(bh.__file__), *sorted(bh.SCRIPT_DIR.glob("*.py"))]:
        assert "/workspace" not in path.read_text(encoding="utf-8"), path.name


def test_missing_blender_is_not_capable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(bh.BLENDER_ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    template = tmp_path / "t.blend"
    template.write_bytes(b"BLENDER")
    caps = BlenderHeadlessBackend().capabilities(_request(tmp_path, template))
    assert caps.capable is False
    assert caps.unattended is True
    assert any("Blender not found" in r for r in caps.reasons)


def test_blender_older_than_4_5_is_not_capable(tmp_path: Path) -> None:
    fake = tmp_path / "old_blender"
    fake.write_text("#!/bin/sh\necho 'Blender 4.4.3'\n", encoding="utf-8")
    fake.chmod(0o755)
    template = tmp_path / "t.blend"
    template.write_bytes(b"BLENDER")
    caps = BlenderHeadlessBackend(fake, run_mode="test").capabilities(_request(tmp_path, template))
    assert caps.capable is False
    assert caps.software_version == "4.4.3"
    assert any("5.2 LTS" in r or "not allowed" in r for r in caps.reasons)


# --------------------------------------------------------------------------- #
# Headless Blender tests
# --------------------------------------------------------------------------- #
@needs_blender
def test_placeholder_template_is_synthetic_and_lists_shape_keys(template: Path, tmp_path: Path) -> None:
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    listing = backend._run_job(BLENDER or "", template, tmp_path / "list", {"mode": "list"}, 120)
    assert {"mouth_half", "mouth_open", "mouth_A", "mouth_X"} <= set(listing["shape_keys"])
    assert {"cam_front", "cam_three_quarter", "cam_profile"} <= set(listing["cameras"])
    assert "mic_placeholder" in listing["objects"]
    assert listing["engine"] == "BLENDER_WORKBENCH"


@needs_blender
def test_capabilities_pass_for_placeholder(template: Path, tmp_path: Path) -> None:
    caps = BlenderHeadlessBackend(BLENDER, run_mode="test").capabilities(_request(tmp_path, template))
    assert caps.capable is True, caps.reasons
    assert caps.license_ok is True
    assert caps.unattended is True
    assert caps.software_version is not None
    assert tuple(int(v) for v in caps.software_version.split(".")[:2]) >= (4, 5)
    assert caps.checks["template_sha256"] == _sha256(template)


@needs_blender
def test_render_writes_one_rgba_png_per_shape(template: Path, tmp_path: Path) -> None:
    result = BlenderHeadlessBackend(BLENDER, run_mode="test").render(_request(tmp_path, template))
    assert result.backend == "blender_headless"
    assert tuple(result.files) == SHAPES
    for shape, path in result.files.items():
        assert path.parent == tmp_path / "work"
        assert path.name == f"mouth_{shape}.png"
        info = _png_info(path)
        assert (info["width"], info["height"]) == (64, 64)
        assert info["bit_depth"] == 8 and info["color_type"] == 6, "PNG must be 8-bit RGBA"
        assert not {"tEXt", "eXIf", "tIME"} & set(info["chunks"]), info["chunks"]
        assert b"/workspace" not in path.read_bytes()
    hashes = {result.receipt["outputs"][s]["sha256"] for s in SHAPES}
    assert len(hashes) == len(SHAPES), "each shape must render differently"
    assert result.receipt["engine"] == "BLENDER_WORKBENCH"
    assert result.receipt["cost_usd"] == 0


@needs_blender
def test_render_twice_gives_identical_png_hashes(template: Path, tmp_path: Path) -> None:
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    first = backend.render(_request(tmp_path, template, work="run1"))
    second = backend.render(_request(tmp_path, template, work="run2"))
    for shape in SHAPES:
        assert first.files[shape].read_bytes() == second.files[shape].read_bytes(), shape
    assert first.receipt == second.receipt


@needs_blender
@pytest.mark.parametrize("engine", ["BLENDER_EEVEE", "CYCLES"])
def test_template_engine_is_kept_and_deterministic(tmp_path: Path, engine: str) -> None:
    template = _build_template(tmp_path, f"template_{engine}", engine=engine)
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    shapes = ("closed", "open")
    first = backend.render(_request(tmp_path, template, work="run1", shapes=shapes))
    second = backend.render(_request(tmp_path, template, work="run2", shapes=shapes))
    assert first.receipt["engine"] == engine
    for shape in shapes:
        assert first.files[shape].read_bytes() == second.files[shape].read_bytes(), shape
    assert first.files["closed"].read_bytes() != first.files["open"].read_bytes()


@needs_blender
def test_missing_shape_key_fails_closed(tmp_path: Path) -> None:
    template = _build_template(tmp_path, "template_missing", shape_keys=["mouth_half", "mouth_A"])
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    caps = backend.capabilities(_request(tmp_path, template))
    assert caps.capable is False
    assert any("missing shape keys" in r and "mouth_open" in r for r in caps.reasons), caps.reasons
    with pytest.raises(BlenderBackendError, match="missing shape keys"):
        backend.render(_request(tmp_path, template))
    assert not list((tmp_path / "work").glob("*.png"))


@needs_blender
def test_script_itself_fails_closed_on_missing_shape_key(tmp_path: Path) -> None:
    """Even if called directly, render_mouths.py refuses a missing key and writes no PNG."""
    assert BLENDER is not None
    template = _build_template(tmp_path, "template_missing", shape_keys=["mouth_half"])
    work = tmp_path / "direct"
    work.mkdir()
    job = _write_json(
        work / "job.json",
        {
            "mode": "render",
            "mapping": MAPPING,
            "shapes": ["closed", "open"],
            "angle": "front",
            "resolution": [64, 64],
            "mic_variant": False,
            "camera": {},
            "output_dir": str(work),
            "result_path": str(work / "result.json"),
        },
    )
    proc = subprocess.run(
        [BLENDER, "-b", "-Y", "--python-exit-code", "3", str(template), "-P", str(bh.RENDER_SCRIPT), "--", str(job)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode != 0
    result = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert result["ok"] is False
    assert "mouth_open" in result["error"]
    assert not list(work.glob("*.png"))


@needs_blender
def test_autoexec_with_and_without_y(tmp_path: Path) -> None:
    """PLAN-v3 section 4.10 $0 test: compare renders with and without -y."""
    template = _build_template(tmp_path, "template_autorun", embedded_script=True)
    marker = Path(str(template) + ".autorun")
    without = BlenderHeadlessBackend(BLENDER, run_mode="test", enable_autoexec=False).render(
        _request(tmp_path, template, work="no_y")
    )
    assert not marker.exists(), "embedded script ran even though auto-run was disabled (-Y)"
    with_y = BlenderHeadlessBackend(BLENDER, run_mode="test", enable_autoexec=True).render(
        _request(tmp_path, template, work="with_y")
    )
    assert marker.exists(), "embedded registered script did not run with -y; comparison is not meaningful"
    for shape in SHAPES:
        assert without.files[shape].read_bytes() == with_y.files[shape].read_bytes(), shape


@needs_blender
def test_license_refusal_blocks_render(template: Path, tmp_path: Path) -> None:
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    for license_record in (
        {"items": [{"item_id": "a", "tier": "iContent"}]},
        {"items": [{"item_id": "a", "tier": "unknown"}]},
        {},
    ):
        request = _request(tmp_path, template, license_record=license_record)
        caps = backend.capabilities(request)
        assert caps.capable is False, license_record
        assert caps.license_ok is False, license_record
        with pytest.raises(BlenderBackendError, match="license"):
            backend.render(request)
    assert not (tmp_path / "work").exists() or not list((tmp_path / "work").glob("*.png"))


@needs_blender
def test_template_hash_mismatch_is_not_capable(template: Path, tmp_path: Path) -> None:
    caps = BlenderHeadlessBackend(BLENDER, run_mode="test").capabilities(
        _request(tmp_path, template, character_sha256="0" * 64)
    )
    assert caps.capable is False
    assert any("sha256" in r for r in caps.reasons)


@needs_blender
def test_angles_use_mapped_cameras_and_mic_variant(template: Path, tmp_path: Path) -> None:
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test")
    front = backend.render(_request(tmp_path, template, work="front"))
    profile = backend.render(_request(tmp_path, template, work="profile", angle="profile"))
    mic = backend.render(_request(tmp_path, template, work="mic", mic_variant=True))
    assert front.receipt["camera"] == "cam_front"
    assert profile.receipt["camera"] == "cam_profile"
    assert front.files["open"].read_bytes() != profile.files["open"].read_bytes()
    assert mic.files["closed"].name == "mouth_mic_closed.png"
    assert mic.files["closed"].read_bytes() != front.files["closed"].read_bytes()


@needs_blender
def test_mic_variant_without_mic_object_fails_closed(tmp_path: Path) -> None:
    template = _build_template(tmp_path, "template_no_mic", omit_mic=True)
    caps = BlenderHeadlessBackend(BLENDER, run_mode="test").capabilities(_request(tmp_path, template, mic_variant=True))
    assert caps.capable is False
    assert any("microphone" in r for r in caps.reasons), caps.reasons


@needs_blender
def test_render_timeout_fails_closed(template: Path, tmp_path: Path) -> None:
    backend = BlenderHeadlessBackend(BLENDER, run_mode="test", render_timeout_s=0.001)
    started = time.monotonic()
    with pytest.raises(BlenderBackendError, match="timed out"):
        backend.render(_request(tmp_path, template))
    assert time.monotonic() - started < 120
