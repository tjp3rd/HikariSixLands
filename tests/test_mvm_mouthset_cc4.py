"""Offline tests for the attended CC4 mouth-set backend and its in-app plugin."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from PIL import Image, ImageDraw

from animepipe.contract.validation_gate import load_schema
from animepipe.mouthset.backend_base import MouthSetBackend, MouthSetRequest
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.backends.cc4_rlpy import (
    CC4AwaitingRun,
    CC4Error,
    CC4RLPyBackend,
)

ALL_SHAPES = ("closed", "half", "open", "A", "B", "C", "D", "E", "F", "G", "H", "X")


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _load_plugin(path: Path | None = None):
    path = path or cc4_rlpy.PLUGIN_PATH
    module = types.ModuleType("cc4_plugin_under_test")
    module.__file__ = str(path)
    # Compile directly to avoid writing bytecode beside the plugin.
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    return module


class Status:
    def __init__(self, error=False):
        self.error = error

    def IsError(self):
        return self.error


class Obj:
    def __init__(self, name):
        self.name = name
        self.visible = True

    def GetName(self):
        return self.name

    def SetVisible(self, time, visible):
        self.visible = visible
        return Status()


class VisemeKey:
    id = None
    weight = 0
    time = None

    def SetID(self, value):
        self.id = value

    def SetWeight(self, value):
        self.weight = value

    def SetTime(self, value):
        self.time = value


@pytest.fixture
def rlpy(monkeypatch):
    module = types.ModuleType("RLPy")
    mapping = cc4_rlpy.default_mapping()["shapes"]
    names = sorted(
        {name for entry in mapping.values() for name in entry["cc4_rlpy"]["sliders"]}
        | {"Eye_Blink_L"}
    )
    state = types.SimpleNamespace(
        names=names,
        weights={"Eye_Blink_L": 0.25, "Jaw_Open": 0.9},
        visemes={},
        loaded=[],
        avatars=[],
        camera=None,
        cameras=[Obj("cam_front"), Obj("cam_three_quarter"), Obj("cam_profile"), Obj("cam_custom")],
        props=[Obj("microphone")],
        rendered=[],
        mode="RGBA",
        size=None,
        fail_render_at=None,
        viseme_component=True,
        editing=False,
    )

    class Face:
        def GetExpressionNames(self, kind):
            assert kind == ""
            return list(state.names)

        def BeginKeyEditing(self):
            state.editing = True
            return Status()

        def EndKeyEditing(self):
            state.editing = False
            return Status()

        def AddExpressionKeys(self, time, expressions, strengths, interval):
            assert state.editing
            assert len(expressions) == len(strengths)
            state.weights.update(dict(zip(expressions, strengths)))
            return Status()

    class Visemes:
        def AddVisemeKey(self, key):
            state.visemes[key.id] = key.weight
            return Status()

    class Avatar:
        def GetFaceComponent(self):
            return Face()

        def GetVisemeComponent(self):
            return Visemes() if state.viseme_component else None

    class FileIO:
        @staticmethod
        def LoadProject(path):
            state.loaded.append(("project", path))
            state.avatars = [Avatar()]
            return Status()

        @staticmethod
        def LoadFile(path):
            state.loaded.append(("file", path))
            state.avatars = [Avatar()]
            return Status()

    class Scene:
        @staticmethod
        def GetAvatars():
            return list(state.avatars)

        @staticmethod
        def FindObjects(kind):
            return list(state.cameras if kind == "camera" else state.props)

        @staticmethod
        def SetCurrentCamera(camera):
            state.camera = camera.GetName()
            return Status()

    class Global:
        @staticmethod
        def GetTime():
            return 0

        @staticmethod
        def SetTime(time):
            return Status()

        @staticmethod
        def RenderImage(path):
            if state.fail_render_at is not None and len(state.rendered) == state.fail_render_at:
                return Status(error=True)
            active = {k: v for k, v in state.weights.items() if v}
            active_visemes = {k: v for k, v in state.visemes.items() if v}
            snapshot = {
                "weights": active,
                "visemes": active_visemes,
                "camera": state.camera,
                "mic": [p.visible for p in state.props],
            }
            payload = json.dumps(snapshot, sort_keys=True).encode("utf-8")
            digest = hashlib.sha256(payload).digest()
            size = state.size or (32, 24)
            if state.mode == "RGB":
                image = Image.new("RGB", size, tuple(digest[:3]))
            else:
                image = Image.new("RGBA", size, (0, 0, 0, 0))
                ImageDraw.Draw(image).rectangle((4, 4, 12, 12), fill=(*digest[:3], 255))
            image.save(path, format="PNG")
            state.rendered.append(snapshot)
            return Status()

    module.RFileIO = FileIO
    module.RScene = Scene
    module.RGlobal = Global
    module.RTime = types.SimpleNamespace(FromValue=lambda value: value)
    module.RVisemeKey = VisemeKey
    module.EObjectType_Camera = "camera"
    module.EObjectType_Prop = "prop"
    module.state = state
    monkeypatch.setitem(sys.modules, "RLPy", module)
    return module


@pytest.fixture
def request_cc4(tmp_path):
    character = tmp_path / "placeholder_singer_a.ccProject"
    character.write_bytes(b"synthetic placeholder character")
    return MouthSetRequest(
        job_id="mouth_job_001",
        character_id="placeholder_singer_a",
        character_ref=character,
        character_sha256=_hash(character),
        angle="front",
        shapes=ALL_SHAPES,
        resolution=(32, 24),
        work_dir=tmp_path / "work",
        license_record={
            "cc4_edition": "placeholder_edition",
            "items": [{"item_id": "item_placeholder_01", "tier": "iContent"}],
            "license_ref": "record_placeholder_01",
        },
    )


def _await(backend, request):
    with pytest.raises(CC4AwaitingRun, match="awaiting attended CC4 run") as caught:
        backend.render(request)
    assert caught.value.status == "awaiting_attended_cc4_run"
    return caught.value


def _job(request):
    return json.loads((request.work_dir / "mouth_job.json").read_text(encoding="utf-8"))


def _run(request, api=None):
    plugin = _load_plugin(request.work_dir / "render_mouths_cc4.py")
    return plugin.run_job(request.work_dir / "mouth_job.json", api=api)


def _roundtrip(request, api=None):
    backend = CC4RLPyBackend(run_mode="test")
    _await(backend, request)
    _run(request, api=api)
    return backend.render(request)


def test_job_and_instructions_are_written_without_launching(request_cc4, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the attended backend must not launch processes")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.delitem(sys.modules, "RLPy", raising=False)
    backend = CC4RLPyBackend(run_mode="test")
    assert isinstance(backend, MouthSetBackend)

    request = replace(
        request_cc4,
        angle="three_quarter",
        camera={"camera_id": "cam_custom", "lens_mm": 85},
        lighting={"rig_id": "rig_locked_01"},
        pose={"pose_id": "pose_locked_01"},
        look={"tone_steps": 3},
    )
    waiting = _await(backend, request)
    job = _job(request)
    assert list(Draft202012Validator(load_schema("mouth_job")).iter_errors(job)) == []
    assert type(job["schema_version"]) is int and job["schema_version"] == 1
    assert job["backend"] == "cc4_rlpy"
    assert job["camera_id"] == "cam_custom"
    assert job["shapes"] == list(ALL_SHAPES)
    assert job["character_ref"]["sha256"] == request.character_sha256

    for key in ("character_ref", "mapping_file"):
        copied = request.work_dir / job[key]["path"]
        assert not Path(job[key]["path"]).is_absolute()
        assert _hash(copied) == job[key]["sha256"]

    instructions = waiting.instructions_path.read_text(encoding="utf-8")
    assert "render_mouths_cc4.py" in instructions
    assert "cam_custom" in instructions
    assert "cc4_results" in instructions
    assert "32 x 24" in instructions
    assert (request.work_dir / "render_mouths_cc4.py").is_file()
    assert str(request.work_dir) not in (request.work_dir / "mouth_job.json").read_text()

    before = _snapshot(request.work_dir)
    _await(backend, request)
    assert _snapshot(request.work_dir) == before


@pytest.mark.parametrize("tier", ["iContent", "Standard", "Enterprise", "own_made", "unknown"])
def test_capabilities_record_license_tiers(request_cc4, tier):
    record = {
        **request_cc4.license_record,
        "items": [{"item_id": "item_placeholder_01", "tier": tier}],
    }
    caps = CC4RLPyBackend(run_mode="test").capabilities(replace(request_cc4, license_record=record))
    assert caps.backend == "cc4_rlpy"
    assert caps.capable is True
    assert caps.license_ok is True
    assert caps.unattended is False
    assert caps.reasons == ()
    assert caps.checks["software"]["presence"] == "unknown/attended"
    assert caps.checks["license"]["tiers"] == [tier]
    assert caps.checks["license"]["contains_icontent"] is (tier == "iContent")
    assert caps.checks["license"]["contains_unknown"] is (tier == "unknown")
    assert not request_cc4.work_dir.exists()


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"cc4_edition": "x", "items": [], "license_ref": "   "},
        {"cc4_edition": "x", "items": [{"item_id": "i", "tier": "Other"}], "license_ref": "r"},
        {"cc4_edition": "x", "license_ref": "r"},
    ],
)
def test_invalid_license_fails_closed(request_cc4, record):
    request = replace(request_cc4, license_record=record)
    backend = CC4RLPyBackend(run_mode="test")
    caps = backend.capabilities(request)
    assert not caps.capable and not caps.license_ok and caps.reasons
    with pytest.raises(CC4Error):
        backend.render(request)
    assert not request.work_dir.exists()


def test_plugin_renders_each_shape_and_backend_collects(request_cc4, rlpy):
    result = _roundtrip(request_cc4)
    assert result.backend == "cc4_rlpy"
    assert list(result.files) == list(ALL_SHAPES)
    assert rlpy.state.loaded[0][0] == "project"

    base = request_cc4.work_dir / "cc4_results/mouths/placeholder_singer_a/front"
    expected = {
        "closed": "mouth_closed.png",
        "half": "mouth_half.png",
        "open": "mouth_open.png",
    }
    for shape, path in result.files.items():
        assert path == base / expected.get(shape, f"mouth_rhubarb_{shape}.png")
        with Image.open(path) as image:
            assert image.format == "PNG"
            assert image.mode == "RGBA"
            assert image.size == (32, 24)

    receipt = json.loads(
        (request_cc4.work_dir / "cc4_results/cc4_receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["attended"] is True
    assert receipt["cost_usd"] == 0
    assert receipt["job_sha256"] == _hash(request_cc4.work_dir / "mouth_job.json")
    assert receipt["license"]["tiers"] == ["iContent"]
    assert result.receipt["attended"] is True
    for entry in receipt["files"]:
        assert entry["sha256"] == _hash(result.files[entry["shape"]])
        assert entry["driver"] == "expressions"

    mapping = cc4_rlpy.default_mapping()["shapes"]
    for shape, rendered in zip(ALL_SHAPES, rlpy.state.rendered):
        # Every shape starts from a reset mouth; non-mouth controls are preserved.
        assert rendered["weights"] == {
            "Eye_Blink_L": 0.25, **mapping[shape]["cc4_rlpy"]["sliders"]
        }
        assert rendered["camera"] == "cam_front"
        assert rendered["mic"] == [False]


@pytest.mark.parametrize(
    "suffix,kind,loader",
    [
        (".ccCharacter", "cc4_character", "file"),
        (".fbx", "fbx", "file"),
    ],
)
def test_loads_character_files_with_microphone(request_cc4, tmp_path, rlpy, suffix, kind, loader):
    character = tmp_path / ("placeholder_singer_b" + suffix)
    character.write_bytes(b"second synthetic character")
    request = replace(
        request_cc4,
        character_id="placeholder_singer_b",
        character_ref=character,
        character_sha256=_hash(character),
        shapes=("closed", "open"),
        angle="profile",
        mic_variant=True,
    )
    result = _roundtrip(request)
    assert _job(request)["character_ref"]["kind"] == kind
    assert rlpy.state.loaded[0][0] == loader
    expected = request.work_dir / "cc4_results/mouths/placeholder_singer_b/profile/mic"
    assert result.files["open"] == expected / "mouth_open.png"
    assert all(r["mic"] == [True] and r["camera"] == "cam_profile" for r in rlpy.state.rendered)


@pytest.mark.parametrize("channel", ["direct", "keys"])
def test_falls_back_to_one_to_one_visemes(request_cc4, rlpy, channel):
    visemes = ["M_B_P", "EE", "AE", "Ah", "Oh", "W_OO", "F_V", "T_L_D_N"]
    rlpy.state.names = []
    rlpy.state.weights = {}
    if channel == "direct":
        rlpy.state.names = list(visemes)
    else:
        for index, name in enumerate(visemes):
            setattr(rlpy, "EVisemeID_" + name.upper(), index)

    result = _roundtrip(request_cc4)
    entries = {entry["shape"]: entry for entry in result.receipt["files"]}
    expected = "viseme_expressions" if channel == "direct" else "viseme_keys"
    for shape in ALL_SHAPES:
        if shape not in ("closed", "X"):
            assert entries[shape]["driver"] == expected
    a_index = ALL_SHAPES.index("A")
    d_index = ALL_SHAPES.index("D")
    if channel == "direct":
        assert rlpy.state.rendered[a_index]["weights"] == {"M_B_P": 1.0}
        assert rlpy.state.rendered[d_index]["weights"] == {"Ah": 1.0}
    else:
        assert rlpy.state.rendered[a_index]["visemes"] == {0: 100.0}
        assert rlpy.state.rendered[d_index]["visemes"] == {3: 100.0}
    assert rlpy.state.rendered[-1]["visemes"] == {}


def test_b_m_p_alias_and_custom_mapping(request_cc4, tmp_path, rlpy):
    mapping = cc4_rlpy._p.default_mapping()
    mapping["shapes"]["A"]["cc4_rlpy"] = {"viseme": "M_B_P", "sliders": {"Custom_Missing": 0.5}}
    mapping["shapes"]["open"]["cc4_rlpy"] = {"sliders": {"Custom_Open": 0.3}}
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(mapping), encoding="utf-8")
    rlpy.state.names = ["B_M_P", "Custom_Open"]
    rlpy.state.weights = {}
    request = replace(request_cc4, shapes=("A", "open"), mapping_file=path)
    result = _roundtrip(request)
    assert result.receipt["mapping_sha256"] == _hash(path)
    assert rlpy.state.rendered[0]["weights"] == {"B_M_P": 1.0}
    assert rlpy.state.rendered[1]["weights"] == {"Custom_Open": 0.3}


def test_missing_sliders_fail_before_any_render(request_cc4, rlpy):
    backend = CC4RLPyBackend(run_mode="test")
    _await(backend, request_cc4)
    rlpy.state.names = [n for n in rlpy.state.names if n != "Mouth_Pucker"]
    with pytest.raises(ValueError, match="Mouth_Pucker.*W_OO"):
        _run(request_cc4)
    assert rlpy.state.rendered == []
    assert not (request_cc4.work_dir / "cc4_results").exists()
    assert list(request_cc4.work_dir.glob(".cc4-render-*")) == []
    _await(backend, request_cc4)


@pytest.mark.parametrize("problem", ["render", "rgb", "size", "camera", "microphone"])
def test_plugin_failure_publishes_nothing(request_cc4, rlpy, problem):
    request = replace(request_cc4, mic_variant=problem == "microphone")
    _await(CC4RLPyBackend(run_mode="test"), request)
    if problem == "render":
        rlpy.state.fail_render_at = 2
    elif problem == "rgb":
        rlpy.state.mode = "RGB"
    elif problem == "size":
        rlpy.state.size = (10, 10)
    elif problem == "camera":
        rlpy.state.cameras = []
    elif problem == "microphone":
        rlpy.state.props = []
    with pytest.raises(ValueError):
        _run(request)
    assert not (request.work_dir / "cc4_results").exists()
    assert list(request.work_dir.glob(".cc4-render-*")) == []


def test_adapter_can_be_replaced(request_cc4, rlpy):
    plugin = _load_plugin()

    class FakeApi(plugin.RLPyAdapter):
        def software_version(self):
            return "placeholder-version"

    result = _roundtrip(request_cc4, api=FakeApi(rlpy))
    assert result.software_version == "placeholder-version"


def test_outputs_are_deterministic(request_cc4, tmp_path, rlpy):
    first = _roundtrip(request_cc4)
    first_files = _snapshot(request_cc4.work_dir)

    rlpy.state.weights = {"Eye_Blink_L": 0.25, "Jaw_Open": 0.9}
    rlpy.state.visemes = {}
    second_request = replace(request_cc4, work_dir=tmp_path / "work2")
    second = _roundtrip(second_request)

    assert _snapshot(second_request.work_dir) == first_files
    assert first.receipt == second.receipt
    again = CC4RLPyBackend(run_mode="test").render(request_cc4)
    assert again == first
    assert _snapshot(request_cc4.work_dir) == first_files


@pytest.mark.parametrize(
    "tamper",
    ["image", "missing", "extra", "attended", "job", "symlink", "no_receipt", "controls"],
)
def test_collection_rejects_invalid_results(request_cc4, rlpy, tamper):
    result = _roundtrip(request_cc4)
    results = request_cc4.work_dir / "cc4_results"
    receipt_path = results / "cc4_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    image = result.files["open"]

    if tamper == "image":
        Image.new("RGBA", (32, 24), (1, 2, 3, 4)).save(image)
    elif tamper == "missing":
        image.unlink()
    elif tamper == "extra":
        (results / "extra.png").write_bytes(b"extra")
    elif tamper == "attended":
        receipt["attended"] = 1
    elif tamper == "job":
        receipt["job_sha256"] = "0" * 64
    elif tamper == "symlink":
        target = request_cc4.work_dir / "saved.png"
        image.rename(target)
        image.symlink_to(target)
    elif tamper == "no_receipt":
        receipt_path.unlink()
    elif tamper == "controls":
        receipt["files"][0]["controls"] = {"Jaw_Open": 1.0}
    if tamper != "no_receipt":
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    with pytest.raises(CC4Error):
        CC4RLPyBackend(run_mode="test").render(request_cc4)


def test_collects_from_alternate_results_directory(request_cc4, tmp_path, rlpy):
    _roundtrip(request_cc4)
    local = request_cc4.work_dir / "cc4_results"
    alternate = tmp_path / "returned"
    local.rename(alternate)
    expected = _snapshot(alternate)
    backend = CC4RLPyBackend(run_mode="test", results_dir=alternate)
    result = backend.render(request_cc4)
    assert _snapshot(local) == expected
    assert all(local in path.parents for path in result.files.values())
    assert backend.render(request_cc4) == result


def test_changed_inputs_do_not_replace_existing_job(request_cc4, rlpy):
    backend = CC4RLPyBackend(run_mode="test")
    _await(backend, request_cc4)
    before = _snapshot(request_cc4.work_dir)
    with pytest.raises(CC4Error, match="different mouth_job"):
        backend.render(replace(request_cc4, shapes=("open",)))
    assert _snapshot(request_cc4.work_dir) == before

    character = request_cc4.work_dir / _job(request_cc4)["character_ref"]["path"]
    character.write_bytes(b"changed")
    with pytest.raises(ValueError, match="character sha256 mismatch"):
        _run(request_cc4)
    assert rlpy.state.loaded == []


@pytest.mark.parametrize(
    "changes",
    [
        {"character_sha256": "0" * 64},
        {"shapes": ()},
        {"shapes": ("open", "open")},
        {"shapes": ("unknown",)},
        {"angle": "back"},
        {"resolution": (0, 24)},
        {"resolution": (True, 24)},
        {"character_id": "../escape"},
        {"character_id": "CON"},
        {"camera": {"lens_mm": float("nan")}},
        {"character_ref": Path("missing.ccProject")},
        {"character_ref": Path("placeholder.blend")},
    ],
)
def test_invalid_requests_fail_closed(request_cc4, changes):
    request = replace(request_cc4, **changes)
    backend = CC4RLPyBackend(run_mode="test")
    caps = backend.capabilities(request)
    assert not caps.capable and caps.reasons
    with pytest.raises(CC4Error):
        backend.render(request)
    assert not request_cc4.work_dir.exists()


@pytest.mark.parametrize(
    "content",
    [
        '{"schema_version": 1, "cc4_rlpy": {}}',
        '{"schema_version": 1, "schema_version": 1, "cc4_rlpy": {}}',
        '{"schema_version": 1, "cc4_rlpy": {"open": {"expressions": {"Jaw_Open": 2}}}}',
        '{"schema_version": 1, "cc4_rlpy": {"open": {"expressions": {"Jaw_Open": true}}}}',
    ],
)
def test_invalid_mapping_fails_closed(request_cc4, tmp_path, content):
    path = tmp_path / "mapping.json"
    path.write_text(content, encoding="utf-8")
    request = replace(request_cc4, shapes=("open",), mapping_file=path)
    with pytest.raises(CC4Error):
        CC4RLPyBackend(run_mode="test").render(request)
    assert not request.work_dir.exists()


def test_scripts_are_standalone_and_do_not_run_on_startup(request_cc4, rlpy, monkeypatch):
    backend_source = Path(cc4_rlpy.__file__).read_text(encoding="utf-8")
    plugin_source = cc4_rlpy.PLUGIN_PATH.read_text(encoding="utf-8")
    assert "UNVERIFIED" in ast.get_docstring(ast.parse(plugin_source))

    plugin_tree = ast.parse(plugin_source, feature_version=(3, 8))
    imported = set()
    for node in ast.walk(plugin_tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"animepipe", "PIL", "jsonschema", "socket", "subprocess", "urllib"}

    backend_tree = ast.parse(backend_source)
    backend_imports = {
        alias.name.split(".")[0]
        for node in ast.walk(backend_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not backend_imports & {"socket", "subprocess", "urllib", "requests"}

    _await(CC4RLPyBackend(run_mode="test"), request_cc4)
    plugin = _load_plugin(request_cc4.work_dir / "render_mouths_cc4.py")
    plugin.initialize_plugin()
    assert rlpy.state.loaded == []
    plugin.main()
    assert (request_cc4.work_dir / "cc4_results/cc4_receipt.json").is_file()

def test_shared_mapping_file_is_preserved(request_cc4, tmp_path, rlpy):
    mapping = cc4_rlpy.default_mapping()
    mapping["shapes"]["open"]["cc4_rlpy"] = {
        "viseme": "Oh",
        "sliders": {"Custom_Missing": 0.5},
    }
    path = tmp_path / "shared_mapping.json"
    path.write_text(json.dumps(mapping), encoding="utf-8")
    rlpy.state.names.append("Oh")
    request = replace(request_cc4, shapes=("closed", "open"), mapping_file=path)
    result = _roundtrip(request)
    assert result.receipt["mapping_sha256"] == _hash(path)
    assert result.receipt["files"][1]["driver"] == "viseme_expressions"
    assert result.receipt["files"][1]["controls"] == {"Oh": 1.0}


@pytest.mark.parametrize(
    "entry",
    [
        {"basic_shape": "open"},
        {"basic_shape": "open", "cc4_rlpy": {"sliders": {}, "viseme": "Ah"}},
        {"basic_shape": "open", "cc4_rlpy": {"sliders": {"Jaw_Open": 0.5}, "viseme": ""}},
        {"basic_shape": "open", "cc4_rlpy": {"sliders": {"Jaw_Open": 0.5}, "other": 1}},
    ],
)
def test_invalid_shared_mapping_fails_closed(request_cc4, tmp_path, entry):
    path = tmp_path / "shared_mapping.json"
    path.write_text(json.dumps({"schema_version": 1, "shapes": {"open": entry}}), encoding="utf-8")
    with pytest.raises(CC4Error):
        CC4RLPyBackend(run_mode="test").render(replace(request_cc4, shapes=("open",), mapping_file=path))
    assert not request_cc4.work_dir.exists()
