# How to take in a brief and produce social exports

This guide takes a plain JSON brief from an outside intake source, compiles it
into pipeline contracts, and then prepares the social delivery set from a
finished master: reframed aspect ratios, teaser cutdowns, a hero thumbnail,
burned-in captions, a pacing check, and a distribution handoff manifest.

Every module here is a Python API. The v1.3 modules are not wired into the
`animepipe` command line yet, so the examples below are Python snippets.
Everything runs locally and costs `$0`.

Use `WS/` below as a placeholder for your local working folder.

## 1. Check the brief

`animepipe.adapter.brief_intake` is the headless seam for briefs that arrive from
an external audience, fan, or campaign intake. Validate the brief before you
compile anything:

```python
import json

from animepipe.adapter.brief_intake import validate_brief_request

brief = json.loads(open("WS/briefs/teaser_01.json", encoding="utf-8").read())
result = validate_brief_request(brief)
print(result.accepted, result.errors, result.warnings)
```

A brief may carry `brief_id`, `route` (`PuppetRoute` or `BlueprintRoute`), `fps`,
`resolution`, `asset_pack`, and `prompt`, plus either a `shots` list or a single
`duration_s` for a one-shot brief. Each shot may set `shot_id`, `duration_s`,
`prompt`, `scene_id`, `cadence`, `screen_direction`, `transition`, and `seed`.

| Limit | Value |
| --- | --- |
| Shot duration | Greater than 0 and at most 15 s. |
| Shot count | At most 24 shots. |
| Total duration | At most 180 s. |
| Paid spend | Any request for paid spend is rejected; every compiled contract has `allow_paid: false`. |

Ids are sanitized into safe file-name components. Unknown keys, bad enums, and
unsafe paths are reported in `errors`.

## 2. Compile the brief into contracts

```python
from animepipe.adapter.brief_intake import compile_brief_to_sequence, compile_brief_to_shot_contract

one = compile_brief_to_shot_contract(brief)   # single-shot briefs only
bundle = compile_brief_to_sequence(brief)     # any accepted brief
```

`compile_brief_to_shot_contract` returns one `ShotContract` and raises
`ValueError` if the brief has more than one shot. `compile_brief_to_sequence`
returns a bundle with `sequence_contract`, `shot_contracts` (keyed by `shot_id`),
and `contract_paths`. Each sequence entry points at
`<shot_id>.shot_contract.json`, so write each compiled `ShotContract` to that
relative path before you run the sequence.

Every compiled `ShotContract` is checked by the `ValidationGate` before it is
returned. A rejected brief raises `ValueError`. Then continue with
[Author a ShotContract](author-shot-contract.md) and
[Run an episode sequence](run-episode-sequence.md).

## 3. Reframe the master for social aspect ratios

```python
from animepipe.post.social_reframe import ReframeConfig, reframe_clip

result = reframe_clip(
    "WS/master/dailies_reel.mp4",
    "WS/social/reel_vertical.mp4",
    ReframeConfig(preset="9:16", focus_x=0.5, focus_y=0.45),
)
print(result.out_width, result.out_height, result.crop)
```

| Preset | Output size |
| --- | --- |
| `16:9` | 1920x1080 |
| `9:16` | 1080x1920 |
| `1:1` | 1080x1080 |
| `4:5` | 1080x1350 |

The crop is the largest even-pixel rectangle of the target aspect that fits in
the source frame. `focus_x` and `focus_y` are normalized points (0.0 to 1.0) that
the crop tries to center on, then it shifts back inside the frame. Set
`allow_upscale=False` to keep the output no larger than the crop. Audio is
copied unchanged. `compute_crop_rect` returns the crop without encoding.

## 4. Build a teaser cutdown

```python
from animepipe.post.teaser_cutdown import CutdownSpec, build_teaser_cutdown, plan_cutdown_segments

shots = [
    {"shot_id": "shot_a", "path": "WS/runs/shot_a/post/shot_a_post.mp4", "duration_s": 6.0, "priority": 2},
    {"shot_id": "shot_b", "path": "WS/runs/shot_b/post/shot_b_post.mp4", "duration_s": 8.0},
    {"shot_id": "shot_c", "path": "WS/runs/shot_c/post/shot_c_post.mp4", "duration_s": 7.0, "priority": 1},
]
segments = plan_cutdown_segments(shots, 15)
result = build_teaser_cutdown(CutdownSpec(shots=tuple(shots), target_s=15), "WS/social/teaser_15s.mp4")
```

`target_s` must be 15, 30, or 60 seconds. Planning is deterministic and works
on a 24 fps frame grid by default. Shots are
spread across the timeline so the cutdown samples the start, middle, and end,
higher `priority` shots are preferred, and planning fails if all shots together
are shorter than the target. Set `fade_to_black=True` on `CutdownSpec` for a fade
at the end.

## 5. Pick a hero thumbnail

```python
from animepipe.post.thumbnail_picker import extract_thumbnail_candidates, pick_hero_thumbnail

report = pick_hero_thumbnail("WS/social/teaser_15s.mp4", "WS/social/teaser_thumb.png")
candidates = extract_thumbnail_candidates("WS/social/teaser_15s.mp4", "WS/social/thumbs", count=5)
```

Sample frames are scored on sharpness, contrast, and luminance balance, so
blurred, flat, black, or blown-out frames rank low. Ties go to the earliest
frame. `pick_hero_thumbnail` writes a `HeroFrame` still as PNG or JPEG plus a
`<stem>.thumbnail.json` report. `extract_thumbnail_candidates` writes the top
candidates as PNG files and `thumbnail_candidates.json` for a human to review.

## 6. Burn in captions

```python
from animepipe.post.caption_burnin import CaptionStyle, burn_in_captions, validate_caption_safe_area

style = CaptionStyle(font_size=56, platform="vertical", margin_v=420, margin_l=170, margin_r=170)
check = validate_caption_safe_area(style, 1080, 1920)
if check["ok"]:
    burn_in_captions(
        "WS/social/reel_vertical.mp4",
        "WS/social/reel.srt",
        "WS/social/reel_vertical_captioned.mp4",
        style,
    )
```

`CaptionStyle.platform` picks the safe-area insets: `generic`, `broadcast`,
`vertical`, or `square`. `validate_caption_safe_area` returns `ok`, `violations`,
`safe_box`, and `caption_box`. `burn_in_captions` uses the FFmpeg `ass` filter
when `libass` is available and falls back to a pure-Pillow overlay when it is
not. To write the `.srt` file itself, see
[Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md).

## 7. Check the opening hook and pacing

```python
from animepipe.qa.hook_pacing import analyze_shot_pacing, evaluate_hook_strength

metrics = analyze_shot_pacing([1.5, 2.0, 1.0, 3.0, 2.5], intro_silence_s=0.1)
report = evaluate_hook_strength(metrics, format_kind="teaser")
print(report.hook_score, report.hook_strength, report.passed, report.warning_codes)
```

`format_kind` is `short`, `teaser`, or `episode`. The report gives a 0 to 100
`hook_score`, a `hook_strength` of `strong`, `moderate`, or `weak`, and warning
codes such as `weak_opening_hook` when too few cuts land in the first 3 seconds.

## 8. Match exports to distribution slots

```python
from animepipe.adapter.campaign_bridge import build_distribution_manifest

slots = [{"slot_id": "vertical_short", "aspect_ratio": "9:16", "max_duration_s": 60,
          "require_thumbnail": True}]
artifacts = [
    {"path": "social/reel_vertical_captioned.mp4", "kind": "video",
     "aspect_ratio": "9:16", "duration_s": 15.0, "clearance": "cleared"},
    {"path": "social/teaser_thumb.png", "kind": "thumbnail",
     "aspect_ratio": "9:16", "clearance": "cleared"},
]
manifest = build_distribution_manifest(slots, artifacts)
open("WS/social/distribution_manifest.json", "w", encoding="utf-8").write(manifest.to_json())
print(manifest.ready, manifest.summary)
```

Each slot is `matched`, `partial`, or `unmatched`. Artifacts match on aspect
ratio and clearance, and videos also on container format and duration ceiling.
By default only `cleared` artifacts are accepted. Use generic channel labels;
the manifest never names a platform brand. Building the manifest does not post
or publish anything; publishing requires explicit user authorization.

## Related

- [Package and audit a release](package-and-audit-release.md)
- [Ecosystem integration seams](../reference/ecosystem-integration-seams.md)
- [Master delivery exports](master-delivery-exports.md)
- [QA and continuity checks](../reference/qa-and-continuity-checks.md)
