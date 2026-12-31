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

Mapping file (JSON, ``request.mapping_file``)::

    {
      "schema_version": 1,
      "shapes": {"closed": {}, "half": {"mouth_half": 1.0}, "open": {"Jaw_Open": 0.8}},
      "cameras": {"front": "cam_front"},          # optional, angle -> camera object
      "mic_object": "mic_placeholder"             # optional, shown for mic_variant
    }

A shape maps to the shape-key values set for it; every mapped key not listed
for that shape is reset to 0. Keys outside the mapping are never touched.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

from animepipe.mouthset.backend_base import (
    BackendCapabilities,
    MouthSetRequest,
    MouthSetResult,
)

BACKEND_NAME = "blender_headless"
BLENDER_ENV_VAR = "ANIMEPIPE_BLENDER"
MIN_BLENDER_VERSION = (4, 5)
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
_VERSION_RE = re.compile(r"^Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", re.MULTILINE)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class BlenderBackendError(RuntimeError):
    """Raised when a render cannot be completed; the backend fails closed."""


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


def parse_blender_version(output: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.search(output or "")
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def check_license(license_record: object) -> tuple[bool, str]:
    """Blender license rule: every store item must be Standard, Enterprise or own_made.

    Any iContent item, any unknown or unrecognised tier, or a missing or
    malformed record means NOT capable (fail closed).
    """
    if not isinstance(license_record, dict) or not license_record:
        return False, "license_record missing or empty"
    items = license_record.get("items")
    if not isinstance(items, list):
        return False, "license_record.items missing"
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return False, f"license_record.items[{index}] is not an object"
        tier = item.get("tier")
        if tier == "iContent":
            return False, f"item {item.get('item_id', index)!r} is iContent (not exportable to Blender)"
        if tier not in EXPORTABLE_TIERS:
            return False, f"item {item.get('item_id', index)!r} has unknown tier {tier!r}"
    return True, "all items Standard, Enterprise or own_made" if items else "no store items listed"


def validate_mapping(mapping: object) -> dict:
    if not isinstance(mapping, dict):
        raise BlenderBackendError("mapping must be a JSON object")
    shapes = mapping.get("shapes")
    if not isinstance(shapes, dict) or not shapes:
        raise BlenderBackendError("mapping.shapes must be a non-empty object")
    for shape, values in shapes.items():
        if shape not in SHAPES:
            raise BlenderBackendError(f"mapping.shapes has unknown shape {shape!r}")
        if not isinstance(values, dict):
            raise BlenderBackendError(f"mapping.shapes[{shape!r}] must be an object")
        for key, value in values.items():
            if not isinstance(key, str) or not key:
                raise BlenderBackendError(f"mapping.shapes[{shape!r}] has an empty shape-key name")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise BlenderBackendError(f"mapping.shapes[{shape!r}][{key!r}] must be a finite number")
    cameras = mapping.get("cameras", {})
    if not isinstance(cameras, dict) or any(
        a not in ANGLES or not isinstance(c, str) or not c for a, c in cameras.items()
    ):
        raise BlenderBackendError("mapping.cameras must map angles to camera object names")
    mic = mapping.get("mic_object")
    if mic is not None and (not isinstance(mic, str) or not mic):
        raise BlenderBackendError("mapping.mic_object must be a non-empty string")
    return mapping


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
    ) -> None:
        self._blender_bin = os.fspath(blender_bin) if blender_bin is not None else None
        self.version_timeout_s = float(version_timeout_s)
        self.list_timeout_s = float(list_timeout_s)
        self.render_timeout_s = float(render_timeout_s)
        self.enable_autoexec = bool(enable_autoexec)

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

    def _run(self, cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout_s,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise BlenderBackendError(
                f"Blender timed out after {timeout_s:g}s; stderr: {_tail(exc.stderr)}"
            ) from exc
        except OSError as exc:
            raise BlenderBackendError(f"could not start Blender: {exc}") from exc

    def _blender_version(self, blender: str) -> tuple[tuple[int, int, int] | None, str, str]:
        try:
            proc = subprocess.run(
                [blender, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=self.version_timeout_s,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return None, "", "blender --version timed out"
        except OSError as exc:
            return None, "", f"could not start Blender: {exc}"
        version = parse_blender_version(proc.stdout)
        first_line = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
        if proc.returncode != 0 or version is None:
            return None, first_line, (
                f"blender --version failed (exit {proc.returncode}): {_tail(proc.stderr, 400)}"
            )
        return version, ".".join(str(v) for v in version), ""

    def _run_job(self, blender: str, template: Path, work_dir: Path, job: dict, timeout_s: float) -> dict:
        work_dir.mkdir(parents=True, exist_ok=True)
        job_path = work_dir / f"blender_job_{job['mode']}.json"
        result_path = work_dir / f"blender_result_{job['mode']}.json"
        if result_path.exists():
            result_path.unlink()
        job = dict(job, result_path=str(result_path))
        job_path.write_text(json.dumps(job, indent=2, sort_keys=True) + "\n", encoding="utf-8")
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
        if request.mapping_file is None:
            return None, None, "mapping_file not provided"
        path = Path(request.mapping_file)
        try:
            mapping = validate_mapping(_read_json_file(path))
        except (BlenderBackendError, ValueError, OSError) as exc:
            return None, None, f"mapping_file invalid: {exc}"
        return mapping, _sha256_file(path), "mapping loaded"

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        reasons: list[str] = []
        checks: dict = {}

        blender, source = self.locate_blender()
        checks["blender_source"] = source
        version_str: str | None = None
        if blender is None:
            checks["software"] = False
            reasons.append(f"Blender not found ({source})")
        else:
            version, version_str, err = self._blender_version(blender)
            if version is None:
                checks["software"] = False
                reasons.append(err or "Blender version unknown")
                version_str = version_str or None
            elif version[:2] < MIN_BLENDER_VERSION:
                checks["software"] = False
                reasons.append(
                    f"Blender {version_str} is older than {MIN_BLENDER_VERSION[0]}.{MIN_BLENDER_VERSION[1]}"
                )
            else:
                checks["software"] = True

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
            elif checks["software"] and template_ok and blender is not None and template is not None:
                required = sorted({k for s in shapes for k in mapping["shapes"][s]})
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
            checks["software"] and license_ok and template_ok and request_ok and shape_keys_ok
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
            raise BlenderBackendError("blender_headless not capable: " + "; ".join(caps.reasons))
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
    "validate_mapping",
]
