"""qa: deterministic clip, audio, A/V sync, continuity, screen direction, QA gate, and Keeper regression diff checks."""

from animepipe.qa.audio_metrics import AudioQAError, AudioQAReport, analyze_audio
from animepipe.qa.av_sync import (
    AvSyncError,
    AvSyncReport,
    SpeechWindow,
    cross_correlation_lag,
    load_audio,
    measure_av_sync,
    mouth_motion_energy,
    resolve_mouth_region,
    speech_activity_envelope,
    speech_activity_mask,
    speech_windows_from_mask,
)
from animepipe.qa.continuity import ContinuityIssue, ContinuityReport, check_sequence_continuity
from animepipe.qa.frame_metrics import ClipQAError, ClipQAReport, analyze_clip
from animepipe.qa.gate import (
    DEFAULT_PROFILE,
    PROFILES,
    QAGateCheck,
    QAReport,
    QAThresholdProfile,
    evaluate_clip_gate,
    evaluate_qa_gate,
    get_profile,
)
from animepipe.qa.regression_diff import (
    DEFAULT_TOLERANCES,
    MetricDrift,
    RegressionDiffError,
    RegressionDiffReport,
    diff_against_keeper,
    diff_receipt_files,
)
from animepipe.qa.screen_direction import (
    AXIS_BRIDGE_TRANSITIONS,
    ContinuityFinding,
    ScreenDirectionError,
    check_screen_direction,
    normalize_axis_side,
)
from animepipe.qa.screen_direction import ContinuityReport as ScreenDirectionReport
from animepipe.qa.hook_pacing import (
    PacingMetrics,
    PacingReport,
    analyze_shot_pacing,
    evaluate_hook_strength,
)
from animepipe.qa.safe_zone import (
    PLATFORM_SAFE_ZONES,
    SafeZoneReport,
    SafeZoneSpec,
    SafeZoneViolation,
    audit_frame_safe_zones,
    check_box_safe_zone,
)
from animepipe.qa.delivery_audit import DeliveryCheck, DeliveryAuditReport, audit_delivery_package
from animepipe.qa.audio_clipping import (
    ClippingReport,
    analyze_pcm_clipping,
    audit_audio_clipping,
)
from animepipe.qa.flicker_detect import (
    FlickerMetrics,
    FlickerReport,
    measure_frame_flicker,
    audit_video_flicker,
)

from animepipe.qa.subtitle_qa import (
    SubtitleQaError,
    SubtitleQaIssue,
    SubtitleQaReport,
    audit_subtitles,
)
from animepipe.qa.aspect_audit import (
    AspectAuditError,
    AspectAuditReport,
    audit_clip_aspect,
    detect_letterbox_bars,
)

__all__ = [
    "AXIS_BRIDGE_TRANSITIONS",
    "AspectAuditError",
    "AspectAuditReport",
    "AudioQAError",
    "AudioQAReport",
    "AvSyncError",
    "AvSyncReport",
    "ClipQAError",
    "ClipQAReport",
    "ClippingReport",
    "ContinuityFinding",
    "ContinuityIssue",
    "ContinuityReport",
    "DEFAULT_PROFILE",
    "DEFAULT_TOLERANCES",
    "DeliveryAuditReport",
    "DeliveryCheck",
    "FlickerMetrics",
    "FlickerReport",
    "MetricDrift",
    "PLATFORM_SAFE_ZONES",
    "PROFILES",
    "PacingMetrics",
    "PacingReport",
    "QAGateCheck",
    "QAReport",
    "QAThresholdProfile",
    "RegressionDiffError",
    "RegressionDiffReport",
    "SafeZoneReport",
    "SafeZoneSpec",
    "SafeZoneViolation",
    "ScreenDirectionError",
    "ScreenDirectionReport",
    "SpeechWindow",
    "SubtitleQaError",
    "SubtitleQaIssue",
    "SubtitleQaReport",
    "analyze_audio",
    "analyze_clip",
    "analyze_pcm_clipping",
    "analyze_shot_pacing",
    "audit_audio_clipping",
    "audit_clip_aspect",
    "audit_delivery_package",
    "audit_frame_safe_zones",
    "audit_subtitles",
    "audit_video_flicker",
    "check_box_safe_zone",
    "check_screen_direction",
    "check_sequence_continuity",
    "cross_correlation_lag",
    "detect_letterbox_bars",
    "diff_against_keeper",
    "diff_receipt_files",
    "evaluate_clip_gate",
    "evaluate_hook_strength",
    "evaluate_qa_gate",
    "get_profile",
    "load_audio",
    "measure_av_sync",
    "measure_frame_flicker",
    "mouth_motion_energy",
    "normalize_axis_side",
    "resolve_mouth_region",
    "speech_activity_envelope",
    "speech_activity_mask",
    "speech_windows_from_mask",
]
