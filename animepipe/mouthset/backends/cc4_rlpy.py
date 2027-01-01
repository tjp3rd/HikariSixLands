"""Attended Character Creator 4 mouth-set backend.

render() prepares a portable job folder and collects verified results from a
person's CC4 run. It never launches CC4, contacts another computer, or uses the
network. The in-app RLPy API is UNVERIFIED; see cc4_scripts/render_mouths_cc4.py.

Shared mapping format (weights from 0 to 1):
    {"schema_version": 1,
     "shapes": {"open": {"basic_shape": "open",
                         "cc4_rlpy": {"viseme": "Ah", "sliders": {"Jaw_Open": 0.7}},
                         "blender_headless": {"shape_keys": {"Jaw_Open": 0.7}}}}}
A CC4-only format is also accepted:
    {"schema_version": 1,
     "cc4_rlpy": {"open": {"expressions": {"Jaw_Open": 0.7},
                           "visemes": {"Ah": 1.0}}}}
"""

from __future__ import annotations

import io
import os
import tempfile
import types
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from animepipe.contract.validation_gate import load_schema
from animepipe.lipsync.component_registry import ComponentRegistryError, load_component_registry
from animepipe.lipsync.component_registry import (
    ComponentRegistry,
    ComponentRegistryError,
    load_component_registry,
)
from animepipe.mouthset.capability import license_verdict
from animepipe.mouthset.errors import ProductionStopError
from animepipe.mouthset.mapping import load_mapping as load_shared_mapping
from animepipe.mouthset.backend_base import (
    BackendCapabilities,
    MouthSetRequest,
    MouthSetResult,
)

PLUGIN_PATH = Path(__file__).resolve().parent / "cc4_scripts" / "render_mouths_cc4.py"
JOB_NAME = "mouth_job.json"
INSTRUCTIONS_NAME = "cc4_instructions.txt"
RESULTS_NAME = "cc4_results"

_KINDS = {
    ".ccproject": "cc4_project",
    ".cccharacter": "cc4_character",
    ".ccavatar": "cc4_character",
    ".iavatar": "cc4_character",
    ".fbx": "fbx",
}


def _load_plugin() -> Any:
    """Load the standalone plugin without writing bytecode into the package."""
    if not PLUGIN_PATH.is_file():
        raise FileNotFoundError(
            f"CC4 plugin script is missing: animepipe/mouthset/backends/cc4_scripts/{PLUGIN_PATH.name}"
        )
    module = types.ModuleType("_animepipe_render_mouths_cc4")
    module.__file__ = str(PLUGIN_PATH)
    source = PLUGIN_PATH.read_bytes()
    exec(compile(source, str(PLUGIN_PATH), "exec"), module.__dict__)
    return module


_p = _load_plugin()
CC4Error = _p.CC4Error


class CC4ProductionStopError(ProductionStopError, CC4Error):
    """Production stop that remains a CC4Error for direct callers."""


class CC4AwaitingRun(RuntimeError):
    """The attended job is ready; no completed CC4 result exists yet."""

    status = "awaiting_attended_cc4_run"

    def __init__(self, job_path: Path, instructions_path: Path, results_dir: Path):
        self.job_path = job_path
        self.instructions_path = instructions_path
        self.results_dir = results_dir
        super().__init__(
            f"awaiting attended CC4 run: see {instructions_path.name}; "
            f"return results to {results_dir} and render the same request again"
        )


def default_mapping() -> dict:
    """Return the proposed default mapping used when no mapping file is given."""
    return _p.default_mapping()


def _path(value: Any, where: str) -> Path:
    if value is None:
        raise CC4Error(f"{where}: path is required")
    try:
        path = Path(value)
        text = str(path)
    except TypeError as exc:
        raise CC4Error(f"{where}: invalid path") from exc
    if "\x00" in text or not text:
        raise CC4Error(f"{where}: invalid path")
    return path


def _clone(value: Any) -> Any:
    return _p.parse(_p.dump(value), "request")


def _prepare(request: MouthSetRequest) -> dict[str, Any]:
    """Validate a request without writing anything."""
    if not isinstance(request.shapes, (tuple, list)):
        raise CC4Error("shapes: expected a sequence of mouth shapes")
    if not isinstance(request.resolution, (tuple, list)) or len(request.resolution) != 2:
        raise CC4Error("resolution: expected (width, height)")
    if type(request.mic_variant) is not bool:
        raise CC4Error("mic_variant: expected a boolean")
    if any(type(v) is not int or v < 1 for v in request.resolution):
        raise CC4Error("resolution: expected positive integer width and height")

    character = _path(request.character_ref, "character_ref")
    suffix = character.suffix.lower()
    kind = _KINDS.get(suffix)
    if kind is None:
        raise CC4Error(
            f"character_ref: cc4_rlpy does not support file type {suffix or '(none)'!s}"
        )
    character_out = "cc4_inputs/character" + suffix
    mapping_out = "cc4_inputs/mapping.json"

    if request.mapping_file is None:
        mapping_bytes = _p.dump(load_shared_mapping(None).to_dict())
        mapping_doc = _p.parse(mapping_bytes, "default mapping")
    else:
        mapping_doc, mapping_bytes = _p.read_doc(_path(request.mapping_file, "mapping_file"))

    camera = _clone(request.camera)
    if not isinstance(camera, dict):
        raise CC4Error("camera: expected an object")
    camera_id = camera.get("camera_id", f"cam_{request.angle}")

    job: dict[str, Any] = {
        "schema_version": 1,
        "job_id": request.job_id,
        "character_id": request.character_id,
        "angle": request.angle,
        "shapes": list(request.shapes),
        "backend": "cc4_rlpy",
        "resolution": {"width": request.resolution[0], "height": request.resolution[1]},
        "camera_id": camera_id,
        "mic_variant": request.mic_variant,
        "character_ref": {
            "path": character_out,
            "sha256": request.character_sha256,
            "kind": kind,
        },
        "license_record": _clone(request.license_record),
        "mapping_file": {"path": mapping_out, "sha256": _p.sha256(mapping_bytes)},
    }
    for key in ("camera", "lighting", "pose", "look"):
        value = _clone(getattr(request, key))
        if not isinstance(value, dict):
            raise CC4Error(f"{key}: expected an object")
        if value:
            job[key] = value

    _p.require_path_id(request.character_id, "character_id")
    job["output_dir"] = _p.output_dir_for(job)

    validator = Draft202012Validator(load_schema("mouth_job"), format_checker=FormatChecker())
    errors = sorted(
        validator.iter_errors(job),
        key=lambda e: ([str(part) for part in e.absolute_path], e.message),
    )
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in e.absolute_path) or 'mouth_job'}: {e.message}"
            for e in errors
        )
        raise CC4Error(f"invalid mouth job: {details}")

    _p.validate_job(job)
    mapping = _p.parse_mapping(mapping_doc, job["shapes"])
    actual = _p.file_hash(character)
    if actual != request.character_sha256:
        raise CC4Error(
            f"character sha256 mismatch: expected {request.character_sha256}, got {actual}"
        )
    work = _path(request.work_dir, "work_dir")
    _p.check_dir(work)
    return {
        "job": job,
        "job_bytes": _p.dump(job),
        "character": character,
        "mapping_bytes": mapping_bytes,
        "mapping": mapping,
        "work": work,
    }


def _registry_status() -> dict[str, Any]:
    # Report only; the shared renderer owns clearance policy and selection.
    try:
        rows = load_component_registry().list_components()
    except ComponentRegistryError as exc:
        return {"usable": False, "reason": str(exc)}
    for row in rows:
        if row.get("id") == "cc4_rlpy":
            return {
                "usable": bool(row.get("usable")),
                "reason": row.get("unavailable_reason"),
                "version": row.get("version"),
            }
    return {"usable": False, "reason": "cc4_rlpy is not registered"}


def _instructions(job: dict) -> bytes:
    license_data = _p.license_info(job["license_record"])
    tiers = ", ".join(license_data["tiers"]) or "(no store items listed)"
    lines = [
        "Attended Character Creator 4 mouth render",
        "",
        f"Job: {job['job_id']}",
        f"Character: {job['character_id']} ({job['angle']})",
        f"Shapes: {', '.join(job['shapes'])}",
        f"License tiers: {tiers}",
        f"Rights record: {license_data['license_ref']}",
        "",
        "1. Keep this folder private. Copy the whole folder to the computer running CC4.",
        "   Do not change mouth_job.json or the files in cc4_inputs/.",
        "2. Open Character Creator 4 yourself and save any project you are working on.",
        "   Loading a project replaces the current scene. For a character or FBX file,",
        "   start from an empty scene.",
        f"3. Confirm the saved camera {job['camera_id']} and the locked lighting, pose",
        "   and look settings match the following job settings:",
    ]
    for key in ("camera", "lighting", "pose", "look"):
        if key in job:
            compact = _p.dump(job[key]).decode("utf-8").strip().replace("\n", " ")
            lines.append(f"   {key}: {compact}")
    width = job["resolution"]["width"]
    height = job["resolution"]["height"]
    lines += [
        f"4. Set CC4 image rendering to PNG with alpha, {width} x {height} pixels,",
        "   and use a transparent background.",
        (
            "5. Microphone version: place a prop named microphone in front of the mouth."
            if job["mic_variant"]
            else "5. No microphone version: any prop named microphone will be hidden."
        ),
        "6. In CC4, use Script > Load Python to run render_mouths_cc4.py from this folder.",
        "   If CC4 only loads the file, call run_job() on the mouth_job.json path.",
        "   The script uses expression sliders first and falls back to 1:1 visemes.",
        "   If a required control is missing, it stops without saving a result.",
        f"7. Confirm that {job['output_dir']} contains one PNG per shape and that",
        "   cc4_results/cc4_receipt.json exists. Close CC4 without saving changes",
        "   to the original character.",
        "8. Return the whole cc4_results folder to this job folder, then run the same",
        "   animepipe request again to collect and verify the images.",
        "",
        "Render inside CC4 only. Do not export this character to other software.",
        "CC4 scripting support for these calls is UNVERIFIED.",
    ]
    if license_data["contains_unknown"]:
        lines += [
            "",
            "Some items have an unknown license tier. Confirm their rights for rendering",
            "inside CC4 before starting this attended run.",
        ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _walk_results(results: Path) -> set[str]:
    """List regular result files and reject links and special files."""
    import stat

    found: set[str] = set()
    for base, dirs, files in os.walk(results, followlinks=False):
        for name in dirs + files:
            path = Path(base) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise CC4Error(f"results contain a symbolic link: {path.relative_to(results).as_posix()}")
            if stat.S_ISREG(info.st_mode):
                found.add(path.relative_to(results).as_posix())
            elif not stat.S_ISDIR(info.st_mode):
                raise CC4Error(f"results contain a special file: {path.relative_to(results).as_posix()}")
    return found


def _same(a: Any, b: Any) -> bool:
    # Compare canonical JSON so True does not compare equal to 1.
    return _p.dump(a) == _p.dump(b)


def _expected_name(job: dict, shape: str) -> str:
    return job["output_dir"][len("cc4_results/") :] + "/" + _p.shape_name(shape)


def _read_results(prepared: dict, results: Path) -> tuple[dict, dict[str, bytes]] | None:
    _p.check_dir(results)
    if not _p.exists(results):
        return None
    found = _walk_results(results)
    if not found:
        return None
    receipt_path = _p.safe_child(results, _p.RECEIPT_NAME)
    if not _p.exists(receipt_path):
        raise CC4Error(
            "incomplete CC4 results: cc4_receipt.json is missing; "
            "move the partial results aside and rerun the attended job"
        )
    receipt, _ = _p.read_doc(receipt_path)
    if not isinstance(receipt, dict):
        raise CC4Error("CC4 receipt: expected an object")
    if receipt.get("attended") is not True:
        raise CC4Error("CC4 receipt: attended must be true")

    job = prepared["job"]
    metadata = _p.receipt_metadata(job, prepared["job_bytes"])
    expected_keys = set(metadata) | {"software_version", "files"}
    if set(receipt) != expected_keys:
        raise CC4Error("CC4 receipt: unexpected or missing fields")
    for key, value in metadata.items():
        if not _same(receipt[key], value):
            raise CC4Error(f"CC4 receipt: {key} does not match this job")
    version = receipt["software_version"]
    if version is not None and not _p.nonblank(version):
        raise CC4Error("CC4 receipt: invalid software_version")

    entries = receipt["files"]
    if not isinstance(entries, list) or len(entries) != len(job["shapes"]):
        raise CC4Error("CC4 receipt: file list does not match requested shapes")

    images: dict[str, bytes] = {}
    expected_files = {_p.RECEIPT_NAME}
    for shape, entry in zip(job["shapes"], entries):
        if not isinstance(entry, dict):
            raise CC4Error("CC4 receipt: invalid file entry")
        if set(entry) != {"shape", "name", "sha256", "width", "height", "mode", "driver", "controls"}:
            raise CC4Error(f"CC4 receipt: invalid file entry for shape {shape}")
        name = _expected_name(job, shape)
        if entry["shape"] != shape or entry["name"] != name:
            raise CC4Error(f"CC4 receipt: unexpected file for shape {shape}")

        mapped = prepared["mapping"][shape]
        driver = entry["driver"]
        controls = entry["controls"]
        valid_control = False
        if driver == "expressions":
            valid_control = _same(controls, mapped["expressions"])
        elif driver in ("viseme_expressions", "viseme_keys") and mapped["visemes"]:
            viseme, weight = next(iter(mapped["visemes"].items()))
            aliases = _p.VISEME_ALIASES.get(viseme, (viseme,))
            valid_control = any(_same(controls, {alias: weight}) for alias in aliases)
        if not valid_control:
            raise CC4Error(f"CC4 receipt: controls for shape {shape} do not match the mapping")

        path = _p.safe_child(results, name)
        data = _p.read_bytes(path, _p.MAX_IMAGE_BYTES)
        if _p.sha256(data) != entry["sha256"]:
            raise CC4Error(f"{name}: sha256 mismatch")
        width, height = _p.check_image(data, job, name)
        if (
            not _same(entry["width"], width)
            or not _same(entry["height"], height)
            or entry["mode"] != "RGBA"
        ):
            raise CC4Error(f"{name}: receipt image metadata mismatch")
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                if image.format != "PNG" or image.mode != "RGBA" or image.size != (width, height):
                    raise CC4Error(f"{name}: expected a decoded RGBA PNG")
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
            if isinstance(exc, CC4Error):
                raise
            raise CC4Error(f"{name}: cannot decode PNG: {exc}") from exc
        images[shape] = data
        expected_files.add(name)

    extra = sorted(found - expected_files)
    if extra:
        raise CC4Error(f"CC4 results contain unexpected file(s): {', '.join(extra)}")
    return receipt, images


class CC4RLPyBackend:
    """MouthSetBackend for a person-attended Character Creator 4 run.

    results_dir optionally points to a different local folder containing the
    returned cc4_results contents. Verified external results are copied into
    request.work_dir before they are returned.
    """

    name = "cc4_rlpy"

    def __init__(
        self,
        results_dir: str | Path | None = None,
        *,
        run_mode: str = "production",
        registry: ComponentRegistry | str | Path | None = None,
    ):
        if run_mode not in ("production", "test"):
            raise ValueError(f"run_mode must be 'production' or 'test', got {run_mode!r}")
        self.results_dir = None if results_dir is None else _path(results_dir, "results_dir")
        self.run_mode = run_mode
        self.registry = registry

    def _check_registry(self) -> tuple[bool, str]:
        try:
            reg = (
                self.registry
                if isinstance(self.registry, ComponentRegistry)
                else load_component_registry(self.registry)
            )
        except ComponentRegistryError as exc:
            return False, f"registry: {exc}"
        if self.run_mode == "test":
            for comp in reg.components:
                if comp.id == "cc4_rlpy" and comp.license_status == "blocked":
                    return (
                        False,
                        "registry: component 'cc4_rlpy' is not usable (blocked): its license status is blocked",
                    )
            return True, "bypassed_test_mode"
        try:
            reg.require("cc4_rlpy")
            return True, "cleared"
        except ComponentRegistryError as exc:
            return False, f"registry: {exc}"

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        reasons: list[str] = []
        checks: dict[str, Any] = {
            "software": {
                "name": "Character Creator 4",
                "presence": "unknown/attended",
                "api_status": "UNVERIFIED",
            },
            "attended": True,
            "sliders": "checked inside CC4 during the attended run",
            "registry": _registry_status(),
            "run_mode": self.run_mode,
            "test_only": self.run_mode == "test",
        }
        reg_ok, reg_reason = self._check_registry()
        checks["registry_gate"] = reg_ok
        if not reg_ok:
            reasons.append(reg_reason)
        license_ok = False
        try:
            record = _clone(request.license_record)
            license_data = _p.license_info(record)
            if "unknown" in license_data["tiers"]:
                # Unknown tiers may use CC4 only as the attended backup route.
                # Record that no tier clearance is implied.
                license_data["status"] = "unknown_tier_attended_backup"
            else:
                license_data["status"] = "allowed_inside_cc4"
            checks["license"] = license_data
            license_ok = True
        except (ValueError, TypeError, OverflowError) as exc:
            reasons.append(str(exc))
            checks["license"] = {"status": "invalid", "recorded": None}

        try:
            prepared = _prepare(request)
            checks["character"] = {
                "sha256": prepared["job"]["character_ref"]["sha256"],
                "kind": prepared["job"]["character_ref"]["kind"],
                "matches": True,
            }
            checks["mapping_sha256"] = prepared["job"]["mapping_file"]["sha256"]
        except (ValueError, TypeError, OSError, OverflowError) as exc:
            message = str(exc)
            if message not in reasons:
                reasons.append(message)

        return BackendCapabilities(
            backend=self.name,
            capable=not reasons,
            software_version=None,
            license_ok=license_ok,
            unattended=False,
            reasons=tuple(reasons),
            checks=checks,
        )

    def prepare(self, request: MouthSetRequest) -> Path:
        """Write (or reuse) the attended job folder and return mouth_job.json."""
        reg_ok, reg_reason = self._check_registry()
        if not reg_ok:
            raise CC4Error(f"cc4_rlpy cannot prepare in {self.run_mode} mode: {reg_reason}")
        prepared = _prepare(request)
        return self._write(prepared)

    def _write(self, prepared: dict) -> Path:
        work: Path = prepared["work"]
        job = prepared["job"]
        job_path = _p.safe_child(work, JOB_NAME)

        existing_job = _p.exists(job_path)
        if existing_job:
            if _p.read_bytes(job_path) != prepared["job_bytes"]:
                raise CC4Error(
                    "work_dir already contains a different mouth_job.json; use a new work_dir"
                )
        else:
            results = _p.safe_child(work, RESULTS_NAME)
            _p.check_dir(results)
            if _p.exists(results) and any(results.iterdir()):
                raise CC4Error("work_dir contains CC4 results but no matching mouth_job.json")

        contents = {
            job["mapping_file"]["path"]: prepared["mapping_bytes"],
            INSTRUCTIONS_NAME: _instructions(job),
            PLUGIN_PATH.name: PLUGIN_PATH.read_bytes(),
        }
        character_dest_rel = job["character_ref"]["path"]
        character_dest = _p.safe_child(work, character_dest_rel)

        # Check every destination before changing anything.
        for relative, data in contents.items():
            dest = _p.safe_child(work, relative)
            if _p.exists(dest) and _p.read_bytes(dest, max(len(data), 1)) != data:
                raise CC4Error(f"work_dir contains conflicting file: {relative}")
        character_exists = _p.exists(character_dest)
        if character_exists:
            if _p.file_hash(character_dest) != job["character_ref"]["sha256"]:
                raise CC4Error(f"work_dir contains conflicting file: {character_dest_rel}")

        try:
            (work / "cc4_inputs").mkdir(parents=True, exist_ok=True)
            if not character_exists:
                fd, temp = tempfile.mkstemp(prefix=".cc4-", dir=str(work / "cc4_inputs"))
                os.close(fd)
                try:
                    copied = _p.file_hash(prepared["character"], Path(temp))
                    if copied != job["character_ref"]["sha256"]:
                        raise CC4Error("character changed while it was being copied")
                    os.replace(temp, character_dest)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
            for relative, data in contents.items():
                dest = _p.safe_child(work, relative)
                if not _p.exists(dest):
                    _p.write_atomic(dest, data)
            if not existing_job:
                _p.write_atomic(job_path, prepared["job_bytes"])
        except OSError as exc:
            raise CC4Error(f"cannot write attended CC4 job: {exc}") from exc
        return job_path

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        reg_ok, reg_reason = self._check_registry()
        if not reg_ok:
            message = f"cc4_rlpy cannot run in {self.run_mode} mode: {reg_reason}"
            if self.run_mode == "production":
                caps = BackendCapabilities(
                    backend=self.name,
                    capable=False,
                    license_ok=license_verdict(self.name, request.license_record).license_ok,
                    reasons=(reg_reason,),
                    checks={
                        "run_mode": self.run_mode,
                        "test_only": False,
                        "registry_gate": False,
                        "registry_reason": reg_reason,
                    },
                )
                raise CC4ProductionStopError("registry", message, caps)
            raise CC4Error(message)
        prepared = _prepare(request)
        job_path = self._write(prepared)
        work: Path = prepared["work"]
        job = prepared["job"]
        local = _p.safe_child(work, RESULTS_NAME)
        source = self.results_dir if self.results_dir is not None else local

        try:
            collected = _read_results(prepared, source)
            if collected is None:
                raise CC4AwaitingRun(job_path, work / INSTRUCTIONS_NAME, source)
            receipt, images = collected

            if source.absolute() != local.absolute():
                # Validate an existing local result before replacing nothing.
                if _p.exists(local):
                    _p.check_dir(local)
                    if any(local.iterdir()):
                        current = _read_results(prepared, local)
                        if current != collected:
                            raise CC4Error("work_dir already contains different CC4 results")
                    else:
                        self._copy_results(job, local, receipt, images)
                else:
                    self._copy_results(job, local, receipt, images)
        except OSError as exc:
            raise CC4Error(f"cannot collect CC4 results: {exc}") from exc

        files = {
            shape: _p.safe_child(local, _expected_name(job, shape))
            for shape in job["shapes"]
        }
        result_receipt = _clone(receipt)
        result_receipt["capabilities"] = self.capabilities(request).checks
        result_receipt["template_sha256"] = prepared["job"]["character_ref"]["sha256"]
        return MouthSetResult(
            backend=self.name,
            files=files,
            software_version=receipt["software_version"],
            receipt=result_receipt,
        )

    @staticmethod
    def _copy_results(job: dict, local: Path, receipt: dict, images: dict[str, bytes]) -> None:
        for shape, data in images.items():
            dest = _p.safe_child(local, _expected_name(job, shape))
            dest.parent.mkdir(parents=True, exist_ok=True)
            _p.write_atomic(dest, data)
        _p.write_atomic(_p.safe_child(local, _p.RECEIPT_NAME), _p.dump(receipt))


__all__ = [
    "CC4AwaitingRun",
    "CC4Error",
    "CC4RLPyBackend",
    "default_mapping",
]
