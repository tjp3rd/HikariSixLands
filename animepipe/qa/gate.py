"""qa/gate: profile-based QA gate that composes frame, audio, and continuity reports.

evaluate_qa_gate takes already-computed reports (ClipQAReport, AudioQAReport,
ContinuityReport, or their to_dict() mappings) and re-judges their metrics against one
of three built-in QAThresholdProfile values: "strict", "dailies" (default), "draft".
evaluate_clip_gate runs the metrics for one video file (its embedded audio track, if
any) and, optionally, compares it with a reference clip.

Each QAGateCheck has a status of PASS, WARN, or FAIL. The report status is the worst
check status; passed is True unless the status is FAIL (WARN still passes).

Every path that reaches QAReport.to_dict() is made portable: paths are written relative
to base_dir (the current working directory by default) and never as an absolute
machine-local workspace path.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from animepipe.qa.audio_metrics import (
    ALLOWED_CHANNELS,
    SILENCE_THRESHOLD_DBFS,
    TARGET_SAMPLE_RATE_HZ,
    AudioQAReport,
    analyze_audio,
)
from animepipe.qa.continuity import ContinuityReport, check_sequence_continuity
from animepipe.qa.frame_metrics import ClipQAError, ClipQAReport, analyze_clip
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "DEFAULT_PROFILE",
    "PROFILES",
    "QAGateCheck",
    "QAReport",
    "QAThresholdProfile",
    "evaluate_clip_gate",
    "evaluate_qa_gate",
    "get_profile",
]

STATUS_PASS = "PASS"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"
_STATUS_ORDER = (STATUS_PASS, STATUS_WARN, STATUS_FAIL)
_STATUS_RANK = {s: i for i, s in enumerate(_STATUS_ORDER)}

DEFAULT_PROFILE = "dailies"

_WORKSPACE_MARKER = "/workspace" "/"
_TOOL_TIMEOUT_S = 300


@dataclass(frozen=True)
class QAThresholdProfile:
    """Named set of QA thresholds.

    Ratio metrics warn when the value is strictly above the warn limit and fail when it
    is at or above the fail limit. frozen_dup_max_run warns/fails at or above its limits.
    Absolute audio/video drift warns above av_drift_warn_s and fails above av_drift_fail_s.
    continuity_warnings_fail makes continuity warning issues fail the gate.
    """

    name: str
    black_frame_ratio_warn: float
    black_frame_ratio_fail: float
    frozen_dup_run_warn: int
    frozen_dup_run_fail: int
    luminance_clipping_ratio_warn: float
    luminance_clipping_ratio_fail: float
    long_silence_warn_s: float
    av_drift_warn_s: float
    av_drift_fail_s: float
    continuity_warnings_fail: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "name": self.name,
            "black_frame_ratio_warn": float(self.black_frame_ratio_warn),
            "black_frame_ratio_fail": float(self.black_frame_ratio_fail),
            "frozen_dup_run_warn": int(self.frozen_dup_run_warn),
            "frozen_dup_run_fail": int(self.frozen_dup_run_fail),
            "luminance_clipping_ratio_warn": float(self.luminance_clipping_ratio_warn),
            "luminance_clipping_ratio_fail": float(self.luminance_clipping_ratio_fail),
            "long_silence_warn_s": float(self.long_silence_warn_s),
            "av_drift_warn_s": float(self.av_drift_warn_s),
            "av_drift_fail_s": float(self.av_drift_fail_s),
            "continuity_warnings_fail": bool(self.continuity_warnings_fail),
        }


# dailies mirrors the thresholds already used by frame_metrics and audio_metrics.
PROFILES: dict[str, QAThresholdProfile] = {
    "strict": QAThresholdProfile(
        name="strict",
        black_frame_ratio_warn=0.01,
        black_frame_ratio_fail=0.20,
        frozen_dup_run_warn=3,
        frozen_dup_run_fail=12,
        luminance_clipping_ratio_warn=0.10,
        luminance_clipping_ratio_fail=0.50,
        long_silence_warn_s=1.0,
        av_drift_warn_s=0.04,
        av_drift_fail_s=0.08,
        continuity_warnings_fail=True,
    ),
    "dailies": QAThresholdProfile(
        name="dailies",
        black_frame_ratio_warn=0.05,
        black_frame_ratio_fail=0.50,
        frozen_dup_run_warn=6,
        frozen_dup_run_fail=24,
        luminance_clipping_ratio_warn=0.25,
        luminance_clipping_ratio_fail=0.90,
        long_silence_warn_s=2.0,
        av_drift_warn_s=0.10,
        av_drift_fail_s=0.10,
        continuity_warnings_fail=False,
    ),
    "draft": QAThresholdProfile(
        name="draft",
        black_frame_ratio_warn=0.10,
        black_frame_ratio_fail=0.75,
        frozen_dup_run_warn=12,
        frozen_dup_run_fail=48,
        luminance_clipping_ratio_warn=0.40,
        luminance_clipping_ratio_fail=0.95,
        long_silence_warn_s=4.0,
        av_drift_warn_s=0.25,
        av_drift_fail_s=0.50,
        continuity_warnings_fail=False,
    ),
}


def get_profile(profile: str | QAThresholdProfile) -> QAThresholdProfile:
    """Resolve a profile name or instance; unknown names raise ValueError."""
    if isinstance(profile, QAThresholdProfile):
        return profile
    if not isinstance(profile, str):
        raise TypeError(
            f"profile must be a str or QAThresholdProfile, got {type(profile).__name__}"
        )
    if profile in PROFILES:
        return PROFILES[profile]
    valid = ", ".join(sorted(PROFILES))
    raise ValueError(f"unknown QA profile {profile!r}; expected one of: {valid}")


@dataclass(frozen=True)
class QAGateCheck:
    """One threshold check performed by the gate."""

    name: str
    category: str
    status: str
    message: str
    value: Any = None
    warn_threshold: Any = None
    fail_threshold: Any = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "name": self.name,
            "category": self.category,
            "status": self.status,
            "message": self.message,
            "value": _jsonable(self.value),
            "warn_threshold": _jsonable(self.warn_threshold),
            "fail_threshold": _jsonable(self.fail_threshold),
        }


@dataclass
class QAReport:
    """Combined QA gate result."""

    profile: str
    passed: bool
    status: str
    checks: list[QAGateCheck] = field(default_factory=list)
    frame_summary: dict[str, Any] | None = None
    audio_summary: dict[str, Any] | None = None
    continuity_summary: dict[str, Any] | None = None
    clip_path: str | None = None
    reference_clip_path: str | None = None
    base_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict whose paths are portable (never absolute)."""
        base = Path(self.base_dir) if self.base_dir else Path.cwd()
        out: dict[str, Any] = {
            "profile": self.profile,
            "passed": bool(self.passed),
            "status": self.status,
            "check_count": len(self.checks),
            "fail_count": sum(1 for c in self.checks if c.status == STATUS_FAIL),
            "warn_count": sum(1 for c in self.checks if c.status == STATUS_WARN),
            "checks": [c.to_dict() for c in self.checks],
            "frame_summary": self.frame_summary,
            "audio_summary": self.audio_summary,
            "continuity_summary": self.continuity_summary,
        }
        if self.clip_path is not None:
            out["clip_path"] = self.clip_path
        if self.reference_clip_path is not None:
            out["reference_clip_path"] = self.reference_clip_path
        return _portable_tree(out, base)


# --------------------------------------------------------------------------- helpers
def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _jsonable(item())
        except (TypeError, ValueError):
            pass
    return str(value)


def _portable_path(text: str, base: Path) -> str:
    p = Path(text)
    if not p.is_absolute():
        rel = p.as_posix()
    else:
        try:
            rel = os.path.relpath(p, base).replace(os.sep, "/")
        except ValueError:
            rel = p.name
    if rel.startswith("/") or _WORKSPACE_MARKER in "/" + rel:
        return p.name
    return rel


def _portable_text(text: str, base: Path) -> str:
    if os.path.isabs(text):
        return _portable_path(text, base)
    if _WORKSPACE_MARKER in text:
        head, _, tail = text.partition(_WORKSPACE_MARKER)
        return head + "<workspace>/" + _portable_text(tail, base)
    return text


def _portable_tree(value: Any, base: Path) -> Any:
    if isinstance(value, str):
        return _portable_text(value, base)
    if isinstance(value, Mapping):
        return {str(k): _portable_tree(v, base) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_portable_tree(v, base) for v in value]
    return _jsonable(value)


def _as_mapping(report: Any, kind: str) -> dict[str, Any] | None:
    if report is None:
        return None
    if isinstance(report, Mapping):
        return dict(report)
    to_dict = getattr(report, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
        if isinstance(data, Mapping):
            return dict(data)
    raise TypeError(f"{kind} must be a report dataclass, a mapping, or None")


def _num(data: Mapping[str, Any], key: str, kind: str) -> float:
    if key not in data:
        raise ValueError(f"{kind} report is missing required field {key!r}")
    raw = data[key]
    if isinstance(raw, bool):
        raise ValueError(f"{kind} report field {key!r} must be numeric")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{kind} report field {key!r} must be numeric") from None
    if not math.isfinite(value):
        raise ValueError(f"{kind} report field {key!r} must be finite")
    return value


def _limit_status(value: float, warn: float, fail: float, *, warn_inclusive: bool) -> str:
    if value >= fail:
        return STATUS_FAIL
    if (value >= warn) if warn_inclusive else (value > warn):
        return STATUS_WARN
    return STATUS_PASS


def _check(
    name: str, category: str, status: str, message: str,
    value: Any = None, warn: Any = None, fail: Any = None,
) -> QAGateCheck:
    return QAGateCheck(name, category, status, message, value, warn, fail)


# --------------------------------------------------------------------------- frame
def _frame_checks(data: Mapping[str, Any], prof: QAThresholdProfile) -> list[QAGateCheck]:
    checks: list[QAGateCheck] = []
    specs = (
        ("black_frame_ratio", prof.black_frame_ratio_warn, prof.black_frame_ratio_fail, False),
        ("frozen_dup_max_run", prof.frozen_dup_run_warn, prof.frozen_dup_run_fail, True),
        (
            "luminance_clipping_ratio",
            prof.luminance_clipping_ratio_warn,
            prof.luminance_clipping_ratio_fail,
            False,
        ),
    )
    for key, warn, fail, inclusive in specs:
        raw = _num(data, key, "frame")
        value: float | int = int(raw) if key == "frozen_dup_max_run" else raw
        status = _limit_status(value, warn, fail, warn_inclusive=inclusive)
        if status == STATUS_FAIL:
            msg = f"{key} {value} >= fail threshold {fail} ({prof.name})"
        elif status == STATUS_WARN:
            op = ">=" if inclusive else ">"
            msg = f"{key} {value} {op} warn threshold {warn} ({prof.name})"
        else:
            msg = f"{key} {value} within {prof.name} thresholds"
        checks.append(_check(key, "frame", status, msg, value, warn, fail))

    if "fps" in data:
        fps = _num(data, "fps", "frame")
        if fps <= 0.0:
            checks.append(_check("fps", "frame", STATUS_WARN, "fps could not be determined", fps))
        else:
            checks.append(_check("fps", "frame", STATUS_PASS, f"fps is {fps}", fps))
    if "frame_count" in data:
        count = int(_num(data, "frame_count", "frame"))
        status = STATUS_PASS if count > 0 else STATUS_FAIL
        checks.append(_check("frame_count", "frame", status, f"frame_count is {count}", count))
    return checks


# --------------------------------------------------------------------------- audio
def _audio_checks(data: Mapping[str, Any], prof: QAThresholdProfile) -> list[QAGateCheck]:
    checks: list[QAGateCheck] = []
    raw_warnings = data.get("warnings", []) or []
    warnings = [str(w) for w in raw_warnings] if isinstance(raw_warnings, (list, tuple)) else []
    not_measured = any("not measured" in w for w in warnings)

    rate = int(_num(data, "sample_rate_hz", "audio"))
    ok = rate == TARGET_SAMPLE_RATE_HZ
    checks.append(_check(
        "sample_rate_hz", "audio", STATUS_PASS if ok else STATUS_FAIL,
        f"sample rate is {rate} Hz" + ("" if ok else f", expected {TARGET_SAMPLE_RATE_HZ} Hz"),
        rate, None, TARGET_SAMPLE_RATE_HZ,
    ))

    channels = int(_num(data, "channels", "audio"))
    ok = channels in ALLOWED_CHANNELS
    checks.append(_check(
        "channels", "audio", STATUS_PASS if ok else STATUS_FAIL,
        f"channel count is {channels}" + ("" if ok else ", expected 1 or 2"),
        channels, None, list(ALLOWED_CHANNELS),
    ))

    duration = _num(data, "duration_s", "audio")
    checks.append(_check(
        "duration_s", "audio", STATUS_PASS if duration > 0.0 else STATUS_FAIL,
        f"audio duration is {duration} s", duration,
    ))

    clipping = int(_num(data, "clipping_sample_count", "audio"))
    checks.append(_check(
        "clipping_sample_count", "audio", STATUS_PASS if clipping == 0 else STATUS_FAIL,
        f"{clipping} clipped sample(s)", clipping, None, 0,
    ))

    if not_measured:
        checks.append(_check(
            "levels_measured", "audio", STATUS_FAIL,
            "audio level metrics were not measured", False,
        ))

    silent = any("entirely silent" in w for w in warnings)
    if not silent and not not_measured and duration > 0.0 and "peak_dbfs" in data:
        silent = _num(data, "peak_dbfs", "audio") <= SILENCE_THRESHOLD_DBFS
    checks.append(_check(
        "entirely_silent", "audio", STATUS_FAIL if silent else STATUS_PASS,
        "audio is entirely silent" if silent else "audio is not entirely silent", silent,
    ))

    for key in ("leading_silence_s", "trailing_silence_s"):
        value = _num(data, key, "audio")
        status = STATUS_WARN if value > prof.long_silence_warn_s else STATUS_PASS
        checks.append(_check(
            key, "audio", status,
            f"{key} is {value} s"
            + (
                f", exceeds warn threshold {prof.long_silence_warn_s} s"
                if status == STATUS_WARN
                else ""
            ),
            value, prof.long_silence_warn_s,
        ))

    drift = data.get("av_duration_drift_s")
    if drift is not None:
        drift_value = _num({"d": drift}, "d", "audio")
        drift_abs = abs(drift_value)
        if drift_abs > prof.av_drift_fail_s:
            status = STATUS_FAIL
        elif drift_abs > prof.av_drift_warn_s:
            status = STATUS_WARN
        else:
            status = STATUS_PASS
        checks.append(_check(
            "av_duration_drift_s", "audio", status,
            f"absolute audio/video duration drift is {drift_abs:.6f} s ({prof.name})",
            drift_value, prof.av_drift_warn_s, prof.av_drift_fail_s,
        ))
    return checks


# --------------------------------------------------------------------------- continuity
def _continuity_checks(data: Mapping[str, Any], prof: QAThresholdProfile) -> list[QAGateCheck]:
    issues = data.get("issues", []) or []
    if not isinstance(issues, (list, tuple)):
        raise ValueError("continuity report field 'issues' must be a list")
    checks: list[QAGateCheck] = []
    for i, issue in enumerate(issues):
        if isinstance(issue, Mapping):
            severity = str(issue.get("severity", "error"))
            code = str(issue.get("code", f"issue_{i}"))
            message = str(issue.get("message", ""))
        else:
            severity = str(getattr(issue, "severity", "error"))
            code = str(getattr(issue, "code", f"issue_{i}"))
            message = str(getattr(issue, "message", ""))
        if severity == "error" or prof.continuity_warnings_fail:
            status = STATUS_FAIL
        else:
            status = STATUS_WARN
        checks.append(_check(code, "continuity", status, message or code, severity))
    if not checks:
        if data.get("passed", True) is False:
            checks.append(_check(
                "continuity", "continuity", STATUS_FAIL,
                "continuity report did not pass and listed no issues",
            ))
        else:
            checks.append(_check("continuity", "continuity", STATUS_PASS, "no continuity issues"))
    return checks


# --------------------------------------------------------------------------- public API
def evaluate_qa_gate(
    frame_report: ClipQAReport | Mapping[str, Any] | None = None,
    audio_report: AudioQAReport | Mapping[str, Any] | None = None,
    continuity_report: ContinuityReport | Mapping[str, Any] | None = None,
    *,
    profile: str | QAThresholdProfile = DEFAULT_PROFILE,
    base_dir: str | Path | None = None,
) -> QAReport:
    """Judge frame, audio, and continuity reports against a named threshold profile.

    At least one report is required. Unknown profile names raise ValueError.
    Paths in the returned report are relative to base_dir (cwd by default).
    """
    prof = get_profile(profile)
    frame = _as_mapping(frame_report, "frame_report")
    audio = _as_mapping(audio_report, "audio_report")
    cont = _as_mapping(continuity_report, "continuity_report")
    if frame is None and audio is None and cont is None:
        raise ValueError(
            "evaluate_qa_gate needs at least one of frame, audio, or continuity report"
        )

    checks: list[QAGateCheck] = []
    if frame is not None:
        checks.extend(_frame_checks(frame, prof))
    if audio is not None:
        checks.extend(_audio_checks(audio, prof))
    if cont is not None:
        checks.extend(_continuity_checks(cont, prof))

    worst = max((_STATUS_RANK.get(c.status, 2) for c in checks), default=0)
    status = _STATUS_ORDER[worst]
    return QAReport(
        profile=prof.name,
        passed=status != STATUS_FAIL,
        status=status,
        checks=checks,
        frame_summary=frame,
        audio_summary=audio,
        continuity_summary=cont,
        base_dir=str(Path(base_dir)) if base_dir is not None else None,
    )


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise ClipQAError(f"required tool not found on PATH: {name}")


def _has_audio_stream(path: Path) -> bool:
    _require_tool("ffprobe")
    proc = subprocess.run(
        pin_ffmpeg_args(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
         "-of", "json", str(path)]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        timeout=_TOOL_TIMEOUT_S,
    )
    if proc.returncode != 0:
        return False
    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return False
    return bool(isinstance(info, dict) and info.get("streams"))


def _extract_audio(path: Path, out: Path) -> bool:
    _require_tool("ffmpeg")
    proc = subprocess.run(
        pin_ffmpeg_args(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(path), "-map", "0:a:0", "-vn",
         "-c:a", "pcm_s16le", str(out)]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=_TOOL_TIMEOUT_S,
    )
    return proc.returncode == 0 and out.is_file() and out.stat().st_size > 0


def _extract_frame(path: Path, out: Path, *, last: bool) -> None:
    _require_tool("ffmpeg")
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    if last:
        cmd += ["-sseof", "-1"]
    cmd += ["-i", str(path), "-map", "0:v:0", "-an"]
    cmd += ["-update", "1"] if last else ["-frames:v", "1"]
    cmd += [str(out)]
    proc = subprocess.run(
        pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=_TOOL_TIMEOUT_S,
    )
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        which = "last" if last else "first"
        raise ClipQAError(f"could not extract {which} frame from: {path.name}")


def _existing_file(value: str | Path, label: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise TypeError(f"{label} must be a str or Path, got {type(value).__name__}")
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{label} must not be empty")
    path = Path(value)
    if not path.exists():
        raise FileNotFoundError(f"{label} not found: {path.name}")
    if not path.is_file():
        raise ValueError(f"{label} is not a file: {path.name}")
    return path


_REF_LAST = "reference_last.png"
_CLIP_FIRST = "clip_first.png"


def _label_reference_text(text: str) -> str:
    return text.replace(_REF_LAST, "reference_clip(last frame)").replace(
        _CLIP_FIRST, "clip(first frame)"
    )


def _label_reference_frames(value: Any) -> Any:
    if isinstance(value, str):
        return _label_reference_text(value)
    if isinstance(value, Mapping):
        return {k: _label_reference_frames(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_label_reference_frames(v) for v in value]
    return value


def evaluate_clip_gate(
    video_path: str | Path,
    *,
    profile: str | QAThresholdProfile = DEFAULT_PROFILE,
    reference_clip: str | Path | None = None,
    base_dir: str | Path | None = None,
) -> QAReport:
    """Run frame QA (plus embedded-audio QA) on one clip and judge it with the gate.

    When reference_clip is given, the last frame of the reference and the first frame of
    video_path are compared as a cut boundary through the continuity check. Paths in the
    returned report are relative to base_dir (cwd by default).
    """
    prof = get_profile(profile)
    clip = _existing_file(video_path, "video_path")
    ref = _existing_file(reference_clip, "reference_clip") if reference_clip is not None else None

    frame_report = analyze_clip(clip)
    audio_dict: dict[str, Any] | None = None
    cont_report: ContinuityReport | None = None

    with tempfile.TemporaryDirectory(prefix="qa_gate_") as tmp:
        tmp_dir = Path(tmp)
        if _has_audio_stream(clip):
            wav = tmp_dir / "clip_audio.wav"
            if _extract_audio(clip, wav):
                audio_dict = analyze_audio(wav, clip).to_dict()
            else:
                audio_dict = {
                    "sample_rate_hz": 0,
                    "channels": 0,
                    "duration_s": 0.0,
                    "clipping_sample_count": 0,
                    "leading_silence_s": 0.0,
                    "trailing_silence_s": 0.0,
                    "av_duration_drift_s": None,
                    "peak_dbfs": 0.0,
                    "passed": False,
                    "warnings": ["level metrics not measured: audio track could not be decoded"],
                }
            audio_dict["audio_path"] = clip.as_posix()
            if audio_dict.get("video_path") is not None:
                audio_dict["video_path"] = clip.as_posix()
        if ref is not None:
            ref_png = tmp_dir / _REF_LAST
            clip_png = tmp_dir / _CLIP_FIRST
            _extract_frame(ref, ref_png, last=True)
            _extract_frame(clip, clip_png, last=False)
            cont_report = check_sequence_continuity([], [(ref_png, clip_png)])

    report = evaluate_qa_gate(
        frame_report, audio_dict, cont_report, profile=prof, base_dir=base_dir
    )
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    report.clip_path = _portable_path(str(clip.resolve()), base)
    if ref is not None:
        report.reference_clip_path = _portable_path(str(ref.resolve()), base)
    if cont_report is not None and report.continuity_summary is not None:
        report.continuity_summary = _label_reference_frames(report.continuity_summary)
        report.checks = [
            replace(c, message=_label_reference_text(c.message))
            if c.category == "continuity"
            else c
            for c in report.checks
        ]
    return report
