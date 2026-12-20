# How to package and audit a release

This guide covers the steps that turn finished exports into a release folder
that can be checked before it leaves the pipeline: recording asset provenance
and clearance, rolling scenes up into an episode manifest, building a
reproducible release package with checksums, auditing the release folder, and
checking safe zones and returned manual-handoff clips.

Every module here is a Python API. The v1.3 modules are not wired into the
`animepipe` command line yet, so the examples below are Python snippets.
Everything runs locally and costs `$0`. Nothing here publishes or uploads a
release; sharing a release requires explicit user authorization.

Use `WS/` below as a placeholder for your local working folder.

## 1. Record asset provenance and clearance

```python
from animepipe.contract.provenance import (
    ProvenanceLedger,
    check_clearance_ready,
    record_asset_provenance,
    verify_provenance_ledger,
)

ledger = ProvenanceLedger(root="WS/release")
record_asset_provenance(ledger, "master/dailies_reel.mp4", "local render", "cleared")
record_asset_provenance(ledger, "social/teaser_thumb.png", "thumbnail picker", "pending")
ledger.save("WS/release/provenance.json")

print(verify_provenance_ledger(ledger, "WS/release"))
print(check_clearance_ready(ledger))
```

Each entry stores a portable path relative to the ledger root, the file's
SHA-256 and byte size, a free-text origin label, and a clearance status:
`cleared`, `pending`, `restricted`, or `rejected`. Set `ledger.root` so relative
paths are read against the release folder; absolute asset paths are accepted
only when `ledger.root` is set and the path lies inside it. Re-recording a path
replaces its entry.

`verify_provenance_ledger` recomputes every digest and reports issues with codes
`missing_root`, `path_escape`, `missing`, `not_a_file`, `hash_mismatch`, and
`size_mismatch`. `check_clearance_ready` is ready only when the ledger is not
empty and every asset is `cleared`.

## 2. Roll scenes up into an episode manifest

```python
from animepipe.contract.episode_manifest import (
    build_episode_manifest,
    compute_season_runtime,
    validate_episode_manifest,
)

manifest = build_episode_manifest(
    "episode_01",
    [
        {"scene_id": "scene_a", "sequence_path": "scenes/scene_a/sequence.json", "duration_s": 42.0},
        {"scene_id": "scene_b", "sequence_path": "scenes/scene_b/sequence.json", "duration_s": 37.5},
    ],
    season_id="season_01",
    episode_number=1,
)
result = validate_episode_manifest(manifest)
print(result.passed, result.total_duration_s, compute_season_runtime([manifest]))
```

Each scene points at its `SequenceContract` by a relative path. Every shot in
those sequences was produced from its `AssetPack`, and every `BlueprintRoute`
shot from its declared `ControlPass` and `HeroFrame` stills. Scenes are
ordered by an optional `order` value, otherwise by input position, and
renumbered 1 to N. Duplicate `scene_id` values and paths that escape their
folder are rejected. `safe_episode_id` turns an episode id into one
filesystem-safe path component.

## 3. Build the release package

```python
from animepipe.ops.release_packager import build_release_package, verify_release_package

package = build_release_package(
    "episode_01_release",
    {
        "master/dailies_reel.mp4": "WS/master/dailies_reel.mp4",
        "social/reel_vertical.mp4": "WS/social/reel_vertical.mp4",
        "provenance.json": "WS/release/provenance.json",
    },
    "WS/release",
    archive=True,
)
print(package.package_dir, package.sha256sums_path, package.archive_path)
print(verify_release_package("WS/release/episode_01_release"))
```

The package folder holds the copied artifacts, `release_manifest.json` (each
file with its package-relative path, SHA-256, and byte size), and a
coreutils-compatible `SHA256SUMS`. With `archive=True` a deterministic
`.tar.gz` is written beside the folder. Artifacts can also be a list of source
files or `(destination, source)` pairs. `verify_release_package` checks the
package against its manifest and `SHA256SUMS`.

## 4. Audit the release folder

```python
from animepipe.qa.delivery_audit import audit_delivery_package

report = audit_delivery_package(
    "WS/release/episode_01_release",
    {"width": 1920, "height": 1080, "fps": 24, "require_provenance": True},
)
for check in report.checks:
    print(check.name, check.status, check.path, check.detail)
print(report.passed)
```

The audit is read-only. It runs these checks in order:

| Check | What it confirms |
| --- | --- |
| `package_dir` | The folder exists and is a directory. |
| `stray_files` | No cache folders, `*.tmp`, `*.pyc`, `*.part`, `*~`, `.DS_Store`, or `Thumbs.db` entries. |
| `checksums` | `SHA256SUMS` parses, every listed file matches, and every deliverable file is listed. |
| `media_present` | At least one video or audio file exists. |
| `media_spec` | Each media file is readable by `ffprobe` and matches the optional expected spec. |
| `provenance` | The optional provenance ledger is valid, cleared, and consistent with the files on disk. |

Each check has status `pass`, `warn`, `fail`, or `skip`. Expected spec keys
include `width`, `height`, `fps`, `video_codec`, `pix_fmt`, `audio_codec`,
`sample_rate_hz`, `channels`, `min_duration_s`, `max_duration_s`,
`require_audio`, `require_video`, `require_checksums`, `require_provenance`,
`provenance_file`, `cleared_values`, and `checksum_ignore`. Unknown keys fail
the audit. Every path in the report is relative to the package folder.

## 5. Check safe zones

```python
from animepipe.qa.safe_zone import audit_frame_safe_zones

elements = [{"element_id": "title", "box": [200, 900, 600, 120]  # x, y, width, height in pixels}]
report = audit_frame_safe_zones(elements, "vertical_short", 1080, 1920)
print(report.passed, report.violations)
```

Presets are `broadcast_16_9`, `vertical_short`, `square_feed`, and
`portrait_4_5`. They are generic, conservative defaults, not any platform's
published guidelines; you can pass your own `SafeZoneSpec` instead. Boxes are in
pixels. Touching a zone edge without overlapping it is not a violation. Use this
together with the caption safe-area check in
[Take in a brief and produce social exports](intake-brief-and-social-exports.md).

## 6. Verify returned manual-handoff clips

```python
from animepipe.skinning.handoff_verify import HandoffExpectation, verify_returned_clip

expectation = HandoffExpectation(shot_id="shot_a", duration_s=6.0, min_width=1920, min_height=1080)
report = verify_returned_clip("WS/dropbox/shot_a_returned.mp4", expectation)
print(report)
```

Before a returned `Skinning` clip from `manual_handoff` is ingested, check its
file size, video stream, duration (within `duration_tolerance_s`), frame size,
frame rate, and audio presence. `require_audio=True` demands audio, `False`
forbids it, and `None` skips the audio check. `verify_dropbox_batch` checks a
whole drop-box batch against expectations keyed by `shot_id`. Both are
read-only. See
[Manual handoff to Grok Imagine](manual-handoff-grok-imagine.md) for the handoff
itself.

## 7. Run the final checks

Before release, also run the clip checks in
[QA and continuity checks](../reference/qa-and-continuity-checks.md) and confirm
that every delivered shot is a `Keeper` chosen by the user after its
`PostRecipe` output passed QA. Only the user
decides whether a candidate replaces a `Keeper`.

## Related

- [Take in a brief and produce social exports](intake-brief-and-social-exports.md)
- [Ecosystem integration seams](../reference/ecosystem-integration-seams.md)
- [Master delivery exports](master-delivery-exports.md)
- [Mark a Keeper and hand it off](mark-keeper-handoff.md)
