"""blender_headless mouth-set backend (Wave 1, W1-E).

Implements the frozen ``MouthSetBackend`` protocol from
``animepipe.mouthset.backend_base``. The shared layer owns selection, retry,
fallback and pack writing; this backend only reports capabilities and renders
raw RGBA PNGs, one per shape, into ``request.work_dir`` by running

    blender -b -Y --python-exit-code 3 <template.blend> -P render_mouths.py -- <job.json>

as an argument list (never through a shell), with a timeout and captured output.

Blender is located by the explicit ``blender_bin`` argument, then the
``ANIMEPIPE_BLENDER`` environment variable, then ``blender`` on PATH. It must
report version 4.5 or later (the CC/iC Blender Tools minimum).

Mapping file (JSON, ``request.mapping_file``): the shared mouth-set mapping
format owned by ``animepipe/mouthset/mapping.py``::

    {
      "schema_version": 1,
      "shapes": {
        "half": {"basic_shape": "half", "cc4_rlpy": {...},
                 "blender_headless": {"shape_keys": {"mouth_half": 1.0}}},
        ...every one of the 12 shapes...
      },
      "cameras": {"front": "cam_front"},          # optional, angle -> camera object
      "mic_object": "mic_placeholder"             # optional, shown for mic_variant
    }

The file is validated by ``mapping.load_mapping`` and then reduced to the
Blender job form ``{"schema_version": 1, "shapes": {shape: {shape_key: value}},
"cameras"?: ..., "mic_object"?: ...}`` that ``render_mouths.py`` applies.
A shape maps to the shape-key values set for it; every mapped key not listed
for that shape is reset to 0. Keys outside the mapping are never touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import stat
from pathlib import Path

from animepipe.mouthset.mapping import (
    MappingError,
    ShapeMapping,
    load_mapping,
    parse_mapping,
)
from animepipe._mvm_subprocess import (
    BoundedSubprocessResult,
    SubprocessTimeoutError,
    run_bounded_subprocess,
    scrubbed_env,
)
from animepipe.lipsync.component_registry import (
    ComponentRegistry,
    ComponentRegistryError,
    load_component_registry,
)
from animepipe.mouthset.errors import ProductionStopError
from animepipe.mouthset.backend_base import (
    BackendCapabilities,
    MouthSetRequest,
    MouthSetResult,
)

BACKEND_NAME = "blender_headless"
BLENDER_ENV_VAR = "ANIMEPIPE_BLENDER"
MIN_BLENDER_VERSION = (5, 2)
PRODUCTION_BLENDER_SERIES = (5, 2)
TEST_ALLOWED_EXTRA_VERSIONS = ((5, 3, 1),)
RUN_MODES = ("production", "test")
ANGLES = ("front", "three_quarter", "profile")
SHAPES = ("closed", "half", "open", "A", "B", "C", "D", "E", "F", "G", "H", "X")
EXPORTABLE_TIERS = frozenset({"Standard", "Enterprise", "own_made"})
DEFAULT_VERSION_TIMEOUT_S = 60.0
DEFAULT_LIST_TIMEOUT_S = 120.0
DEFAULT_RENDER_TIMEOUT_S = 900.0
MAX_JSON_BYTES = 4 * 1024 * 1024
SCRIPT_DIR = Path(__file__).resolve().parent / "blender_scripts"
RENDER_SCRIPT = SCRIPT_DIR / "render_mouths.py"
PLACEHOLDER_SCRIPT = SCRIPT_DIR / "make_placeholder_template.py"
_VERSION_RE = re.compile(r"^Blender\s+(\d+)\.(\d+)\.(\d+)(?:\s+(LTS))?$")
_PINNED_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class BlenderBackendError(RuntimeError):
    """Raised when a render cannot be completed; the backend fails closed."""


class BlenderProductionStopError(ProductionStopError, BlenderBackendError):
    """Production stop that remains a BlenderBackendError for direct callers."""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _read_json_file(path: Path) -> object:
    if not _is_regular_file(path):
        raise BlenderBackendError(f"not a regular file: {path.name}")
    if path.stat().st_size > MAX_JSON_BYTES:
        raise BlenderBackendError(f"JSON file too large: {path.name}")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _tail(text: str | bytes | None, limit: int = 2000) -> str:
    if text is None:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    return text[-limit:]


def parse_blender_version_detail(output: str) -> tuple[tuple[int, int, int] | None, bool, str]:
    """Parse the first non-empty line of blender --version.

    Returns (version_tuple, is_lts, full_first_line). Rejects prereleases,
    alpha/beta/rc builds, and any trailing tokens other than exact LTS.
    """
    first_line = next((line.strip() for line in (output or "").splitlines() if line.strip()), "")
    match = _VERSION_RE.fullmatch(first_line)
    if match is None:
        return None, False, first_line
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))), match.group(4) == "LTS", first_line


def parse_blender_version(output: str) -> tuple[int, int, int] | None:
    return parse_blender_version_detail(output)[0]


def check_license(license_record: object) -> tuple[bool, str]:
    """Blender license rule: every store item must be Standard, Enterprise or own_made.

    Any iContent item, any unknown or unrecognised tier, or a missing or
    malformed record means NOT capable (fail closed).
    """
    if not isinstance(license_record, dict) or not license_record:
        return False, "license_record missing or empty"
    items = license_record.get("items")
    if not isinstance(items, list) or not items:
        return False, "license_record.items missing or empty"
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return False, f"license_record.items[{index}] is not an object"
        tier = item.get("tier")
        if tier == "iContent":
            return False, f"item {item.get('item_id', index)!r} is iContent (not exportable to Blender)"
        if tier not in EXPORTABLE_TIERS:
            return False, f"item {item.get('item_id', index)!r} has unknown tier {tier!r}"
    return True, "all items Standard, Enterprise or own_made" if items else "no store items listed"


def blender_job_mapping(parsed: ShapeMapping) -> dict:
    """Return the canonical shared mapping dict (including cameras and mic_object)."""
    return parsed.to_dict()


def validate_mapping(mapping: object) -> dict:
    """Validate a decoded shared mapping and return its Blender job form."""
    try:
        parsed = parse_mapping(mapping)
    except MappingError as exc:
        raise BlenderBackendError(str(exc)) from exc
    return blender_job_mapping(parsed)


class BlenderHeadlessBackend:
    """Unattended Blender background renderer for mouth sets."""

    name = BACKEND_NAME

    def __init__(
        self,
        blender_bin: str | os.PathLike[str] | None = None,
        *,
        version_timeout_s: float = DEFAULT_VERSION_TIMEOUT_S,
        list_timeout_s: float = DEFAULT_LIST_TIMEOUT_S,
        render_timeout_s: float = DEFAULT_RENDER_TIMEOUT_S,
        enable_autoexec: bool = False,
        run_mode: str = "production",
        registry: ComponentRegistry | str | Path | None = None,
    ) -> None:
        if run_mode not in RUN_MODES:
            raise ValueError(f"run_mode must be one of {RUN_MODES}, got {run_mode!r}")
        self._blender_bin = os.fspath(blender_bin) if blender_bin is not None else None
        self.version_timeout_s = float(version_timeout_s)
        self.list_timeout_s = float(list_timeout_s)
        self.render_timeout_s = float(render_timeout_s)
        self.enable_autoexec = bool(enable_autoexec)
        self.run_mode = run_mode
        self.registry = registry

    # ------------------------------------------------------------------ #
    # Locating and running Blender
    # ------------------------------------------------------------------ #
    def locate_blender(self) -> tuple[str | None, str]:
        """Return (path, source). An explicit or env path is never silently replaced."""
        if self._blender_bin is not None:
            candidate = self._blender_bin
            source = "parameter"
        elif os.environ.get(BLENDER_ENV_VAR):
            candidate = os.environ[BLENDER_ENV_VAR]
            source = f"env:{BLENDER_ENV_VAR}"
        else:
            found = shutil.which("blender")
            return (found, "PATH") if found else (None, "PATH")
        resolved = shutil.which(candidate)
        return (resolved, source) if resolved else (None, source)

    def build_command(self, blender: str, template: Path, job_path: Path) -> list[str]:
        autoexec = "-y" if self.enable_autoexec else "-Y"
        return [
            blender,
            "-b",
            autoexec,
            "--python-exit-code",
            "3",
            str(template),
            "-P",
            str(RENDER_SCRIPT),
            "--",
            str(job_path),
        ]

    def _child_env(self) -> dict[str, str]:
        return scrubbed_env(overrides={"PYTHONDONTWRITEBYTECODE": "1"})

    def _run(self, cmd: list[str], timeout_s: float) -> BoundedSubprocessResult:
        try:
            return run_bounded_subprocess(
                cmd,
                env=self._child_env(),
                timeout_s=timeout_s,
            )
        except SubprocessTimeoutError as exc:
            raise BlenderBackendError(
                f"Blender timed out after {timeout_s:g}s; stderr: {_tail(exc.stderr)}"
            ) from exc
        except OSError as exc:
            raise BlenderBackendError(f"could not start Blender: {exc}") from exc

    def _blender_version(self, blender: str) -> tuple[tuple[int, int, int] | None, str, str, bool, str]:
        try:
            proc = run_bounded_subprocess(
                [blender, "--version"],
                env=self._child_env(),
                timeout_s=self.version_timeout_s,
            )
        except SubprocessTimeoutError:
            return None, "", "", False, "blender --version timed out"
        except OSError as exc:
            return None, "", "", False, f"could not start Blender: {exc}"
        version, is_lts, first_line = parse_blender_version_detail(proc.stdout)
        if proc.returncode != 0:
            return None, "", first_line, False, (
                f"blender --version failed (exit {proc.returncode}): {_tail(proc.stderr, 400)}"
            )
        if version is None:
            return None, "", first_line, False, (
                f"unacceptable or unparsable Blender version string: {first_line!r}"
            )
        return version, ".".join(str(v) for v in version), first_line, is_lts, ""

    def _run_job(self, blender: str, template: Path, work_dir: Path, job: dict, timeout_s: float) -> dict:
        if work_dir.is_symlink():
            raise BlenderBackendError(f"work_dir must not be a symbolic link: {str(work_dir)!r}")
        work_dir.mkdir(parents=True, exist_ok=True)
        job_path = work_dir / f"blender_job_{job['mode']}.json"
        result_path = work_dir / f"blender_result_{job['mode']}.json"
        if job_path.is_symlink():
            raise BlenderBackendError(f"job file path must not be a symbolic link: {str(job_path)!r}")
        if result_path.is_symlink():
            raise BlenderBackendError(f"result file path must not be a symbolic link: {str(result_path)!r}")
        if result_path.exists():
            result_path.unlink()
        job = dict(job, result_path=str(result_path))
        payload = (json.dumps(job, indent=2, sort_keys=True) + "\n").encode("utf-8")
        fd, tmp_job = tempfile.mkstemp(prefix=".blender-job-", suffix=".tmp", dir=str(work_dir))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_job, job_path)
        except BaseException:
            if os.path.exists(tmp_job):
                os.unlink(tmp_job)
            raise
        cmd = self.build_command(blender, template, job_path)
        proc = self._run(cmd, timeout_s)
        result: object = None
        if result_path.is_file():
            try:
                result = _read_json_file(result_path)
            except (BlenderBackendError, ValueError, OSError) as exc:
                result = {"ok": False, "error": f"unreadable result: {exc}"}
        if proc.returncode != 0 or not isinstance(result, dict) or result.get("ok") is not True:
            detail = result.get("error") if isinstance(result, dict) else "no result written"
            raise BlenderBackendError(
                f"Blender {job['mode']} failed (exit {proc.returncode}): {detail}; "
                f"stderr: {_tail(proc.stderr)}"
            )
        return result

    # ------------------------------------------------------------------ #
    # Protocol
    # ------------------------------------------------------------------ #
    def _load_mapping(self, request: MouthSetRequest) -> tuple[dict | None, str | None, str]:
        try:
            parsed = load_mapping(request.mapping_file)
        except (MappingError, ValueError, OSError) as exc:
            return None, None, f"mapping_file invalid: {exc}"
        sha = parsed.sha256
        if sha is None:
            sha = hashlib.sha256(
                (json.dumps(parsed.to_dict(), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            ).hexdigest()
        return blender_job_mapping(parsed), sha, "mapping loaded"

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        reasons: list[str] = []
        checks: dict = {}

        checks["run_mode"] = self.run_mode
        checks["test_only"] = self.run_mode == "test"
        pinned_version: tuple[int, int, int] | None = None
        registry_ok = False
        try:
            reg = (
                self.registry
                if isinstance(self.registry, ComponentRegistry)
                else load_component_registry(self.registry)
            )
        except ComponentRegistryError as exc:
            reg = None
            checks["registry"] = False
            reasons.append(f"registry: {exc}")

        if reg is not None and self.run_mode == "production":
            reg_failures: list[str] = []
            parsed_pin: tuple[int, int, int] | None = None
            try:
                comp = reg.require("blender")
                _pm = _PINNED_VERSION_RE.fullmatch((comp.version or "").strip())
                parsed_pin = (int(_pm.group(1)), int(_pm.group(2)), int(_pm.group(3))) if _pm else None
                if parsed_pin is None or parsed_pin[:2] != PRODUCTION_BLENDER_SERIES:
                    reg_failures.append(
                        f"blender pinned version {comp.version!r} must be a 5.2 LTS patch (5.2.x)"
                    )
                    parsed_pin = None
            except ComponentRegistryError as exc:
                reg_failures.append(str(exc))
            try:
                reg.require("cc_blender_tools")
            except ComponentRegistryError as exc:
                reg_failures.append(str(exc))
            if reg_failures:
                checks["registry"] = False
                for msg in reg_failures:
                    reasons.append(f"registry: {msg}")
            else:
                registry_ok = True
                checks["registry"] = True
                assert parsed_pin is not None
                checks["pinned_version"] = ".".join(str(v) for v in parsed_pin)
                pinned_version = parsed_pin
        elif reg is not None:
            blocked_msgs: list[str] = []
            for comp_id in ("blender", "cc_blender_tools"):
                for comp in reg.components:
                    if comp.id == comp_id and comp.license_status == "blocked":
                        blocked_msgs.append(
                            f"component {comp_id!r} is not usable (blocked): its license status is blocked"
                        )
            if blocked_msgs:
                checks["registry"] = False
                for msg in blocked_msgs:
                    reasons.append(f"registry: {msg}")
            else:
                registry_ok = True
                checks["registry"] = "bypassed_test_mode"

        blender, source = self.locate_blender()
        checks["blender_source"] = source
        version_str: str | None = None
        full_version_str: str | None = None
        is_lts = False
        checks["version_rejected"] = False
        if blender is None:
            checks["software"] = False
            reasons.append(f"Blender not found ({source})")
        else:
            version, numeric_str, first_line, is_lts, err = self._blender_version(blender)
            version_str = numeric_str or None
            full_version_str = first_line or None
            if version is None:
                checks["software"] = False
                checks["version_rejected"] = True
                reasons.append(err or "Blender version unknown")
            elif self.run_mode == "production":
                if pinned_version is None:
                    checks["software"] = False
                    reasons.append("Blender production version pin is not cleared in registry")
                elif not is_lts or version[:2] != PRODUCTION_BLENDER_SERIES:
                    checks["software"] = False
                    checks["version_rejected"] = True
                    reasons.append(
                        f"Blender {full_version_str!r} is not a Blender 5.2.x LTS release build"
                    )
                elif version != pinned_version:
                    checks["software"] = False
                    checks["version_rejected"] = True
                    expected_str = ".".join(str(v) for v in pinned_version)
                    reasons.append(
                        f"Blender {full_version_str!r} ({version_str}) does not match registered production pin {expected_str} (5.2 LTS)"
                    )
                else:
                    checks["software"] = True
            else:
                allowed_52_lts = version[:2] == PRODUCTION_BLENDER_SERIES and is_lts
                allowed_extra = version in TEST_ALLOWED_EXTRA_VERSIONS and not is_lts
                if allowed_52_lts or allowed_extra:
                    checks["software"] = True
                else:
                    checks["software"] = False
                    checks["version_rejected"] = True
                    reasons.append(
                        f"Blender {full_version_str!r} is not allowed in test mode (allowed: 5.2.x LTS or 5.3.1)"
                    )
        checks["software_version"] = version_str
        checks["software_version_full"] = full_version_str
        checks["is_lts"] = is_lts

        license_ok, license_reason = check_license(request.license_record)
        checks["license"] = license_ok
        checks["license_reason"] = license_reason
        if not license_ok:
            reasons.append(f"license: {license_reason}")

        template = Path(request.character_ref) if request.character_ref is not None else None
        template_ok = False
        template_sha: str | None = None
        if template is None or not _is_regular_file(template):
            template_reason = "template .blend missing or not a regular file"
        elif template.suffix.lower() != ".blend":
            template_reason = "template must be a .blend file"
        else:
            template_sha = _sha256_file(template)
            expected = request.character_sha256
            if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
                template_reason = "character_sha256 missing or not 64 lowercase hex"
            elif template_sha != expected:
                template_reason = "template sha256 does not match character_sha256"
            else:
                template_ok = True
                template_reason = "template sha256 matches"
        checks["template"] = template_ok
        checks["template_reason"] = template_reason
        checks["template_sha256"] = template_sha
        if not template_ok:
            reasons.append(template_reason)

        mapping, mapping_sha, mapping_reason = self._load_mapping(request)
        checks["mapping_sha256"] = mapping_sha
        shapes = tuple(request.shapes or ())
        request_ok = True
        if request.angle not in ANGLES:
            request_ok = False
            reasons.append(f"unknown angle {request.angle!r}")
        if not shapes or len(set(shapes)) != len(shapes) or any(s not in SHAPES for s in shapes):
            request_ok = False
            reasons.append("shapes must be a non-empty unique list of known shapes")
        res = tuple(request.resolution or ())
        if len(res) != 2 or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in res):
            request_ok = False
            reasons.append("resolution must be (width, height) with positive integers")
        checks["request"] = request_ok

        shape_keys_ok = False
        if mapping is None:
            reasons.append(mapping_reason)
        elif request_ok:
            unmapped = [s for s in shapes if s not in mapping["shapes"]]
            if unmapped:
                reasons.append("mapping has no entry for shapes: " + ", ".join(unmapped))
            elif checks["software"] and license_ok and template_ok and blender is not None and template is not None:
                required = sorted({k for s in shapes for k in (mapping["shapes"][s]["blender_headless"].get("shape_keys") or {})})
                try:
                    listing = self._run_job(
                        blender,
                        template,
                        Path(request.work_dir),
                        {"mode": "list"},
                        self.list_timeout_s,
                    )
                    present = set(listing.get("shape_keys") or [])
                    missing = [k for k in required if k not in present]
                    checks["shape_keys_present"] = sorted(present)
                    checks["shape_keys_required"] = required
                    if missing:
                        reasons.append("missing shape keys in template: " + ", ".join(missing))
                    else:
                        shape_keys_ok = True
                    if request.mic_variant:
                        mic = mapping.get("mic_object")
                        if not mic or mic not in (listing.get("objects") or []):
                            shape_keys_ok = False
                            reasons.append("mic_variant requested but microphone object not in template")
                except BlenderBackendError as exc:
                    reasons.append(f"shape-key listing failed: {exc}")
            else:
                reasons.append("shape keys not checked (Blender or template unavailable)")
        checks["mapping"] = mapping is not None
        checks["shape_keys"] = shape_keys_ok

        capable = bool(
            registry_ok and checks["software"] and license_ok and template_ok and request_ok and shape_keys_ok
        )
        return BackendCapabilities(
            backend=self.name,
            capable=capable,
            software_version=version_str,
            license_ok=license_ok,
            unattended=True,
            reasons=tuple(reasons),
            checks=checks,
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        caps = self.capabilities(request)
        if not caps.capable:
            message = "blender_headless not capable: " + "; ".join(caps.reasons)
            if self.run_mode == "production" and caps.checks.get("registry") is False:
                raise BlenderProductionStopError("registry", message, caps)
            if self.run_mode == "production" and caps.checks.get("version_rejected") is True:
                raise BlenderProductionStopError("version", message, caps)
            raise BlenderBackendError(message)
        blender, _source = self.locate_blender()
        if blender is None:
            raise BlenderBackendError("Blender not found")
        mapping, mapping_sha, _ = self._load_mapping(request)
        if mapping is None:
            raise BlenderBackendError("mapping_file invalid")
        work_dir = Path(request.work_dir)
        job = {
            "mode": "render",
            "mapping": mapping,
            "shapes": list(request.shapes),
            "angle": request.angle,
            "resolution": [int(request.resolution[0]), int(request.resolution[1])],
            "mic_variant": bool(request.mic_variant),
            "camera": dict(request.camera or {}),
            "output_dir": str(work_dir),
        }
        result = self._run_job(blender, Path(request.character_ref), work_dir, job, self.render_timeout_s)
        files: dict[str, Path] = {}
        outputs: dict[str, dict] = {}
        for shape in request.shapes:
            info = (result.get("files") or {}).get(shape)
            if not isinstance(info, dict):
                raise BlenderBackendError(f"Blender result missing shape {shape!r}")
            path = work_dir / str(info.get("name"))
            if not _is_regular_file(path):
                raise BlenderBackendError(f"rendered PNG missing for shape {shape!r}")
            digest = _sha256_file(path)
            if digest != info.get("sha256"):
                raise BlenderBackendError(f"rendered PNG for shape {shape!r} changed after Blender wrote it")
            files[shape] = path
            outputs[shape] = {
                "name": path.name,
                "sha256": digest,
                "width": info.get("width"),
                "height": info.get("height"),
            }
        receipt = {
            "backend": self.name,
            "software_version": result.get("blender_version"),
            "software_version_numeric": caps.software_version,
            "software_version_full": caps.checks.get("software_version_full"),
            "engine": result.get("engine"),
            "camera": result.get("camera"),
            "angle": request.angle,
            "mic_variant": bool(request.mic_variant),
            "autoexec": self.enable_autoexec,
            "template_sha256": caps.checks.get("template_sha256"),
            "mapping_sha256": mapping_sha,
            "required_shape_keys": result.get("required_shape_keys"),
            "outputs": outputs,
            "cost_usd": 0,
            "deterministic": True,
        }
        return MouthSetResult(
            backend=self.name,
            files=files,
            software_version=caps.software_version,
            receipt=receipt,
        )


__all__ = [
    "BACKEND_NAME",
    "BLENDER_ENV_VAR",
    "BlenderBackendError",
    "BlenderHeadlessBackend",
    "MIN_BLENDER_VERSION",
    "check_license",
    "parse_blender_version",
    "parse_blender_version_detail",
    "validate_mapping",
]
