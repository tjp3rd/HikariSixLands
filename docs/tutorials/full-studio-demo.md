# Tutorial: full studio demo (`$0` synthetic 2-scene episode)

This tutorial walks through the whole local studio from an empty folder to a
checked mini-episode, using the self-contained, `$0` synthetic 2-scene
`demo_episode` generator. The demo builds its own placeholders, so you need no
external assets, no network, and no paid service. Everything here is synthetic
and carries no story content.

The walkthrough follows the canonical pipeline order:

`BeatSheet` -> `ShotContract` -> `AssetPack` -> `PuppetRoute` / `BlueprintRoute` ->
`ControlPass` / `HeroFrame` -> `Skinning` (`SkinProvider`) -> `PostRecipe` ->
`ValidationGate` -> `Keeper`

The v1.5 studio modules are Python APIs, and the integration pass also wires
them into the `animepipe` command line (for example `project-init`,
`preflight`, and `demo-episode`; see the
[CLI reference](../reference/cli-reference.md)). The examples below are Python
snippets run from the repository root with `venv/bin/python`. Use `WS/` below
as a placeholder for your local working folder; do not put it under
`dist`, `build`, `out`, `coverage`, or `target`.

## 1. Check the environment

```bash
animepipe doctor
```

Expect `"passed": true`. Python 3.11 or newer and system `ffmpeg` / `ffprobe`
are required. If you have not done the quickstart setup yet, follow
[Tutorial: quickstart v0](quickstart-v0.md) first.

## 2. Bootstrap a studio workspace

```python
from animepipe.ops.project_init import init_project_workspace

result = init_project_workspace("WS/studio_demo")
print(result.to_dict())
```

The bootstrap creates `animepipe.project.json` (with `"allow_paid": false`), a
`README.md`, the folders `assets/`, `contracts/`, `docs/`, `exports/` and
`runs/`, and a starter `contracts/sample_shot/` holding a sample
`ShotContract`, `BeatSheet` and `AssetPack`. Then confirm the workspace is ready:

```python
from animepipe.ops.preflight import run_preflight

report = run_preflight("WS/studio_demo")
print(report.ready, report.summary)
```

Expect `ready` to be `True`. See
[How to bootstrap and preflight a project](../how-to/bootstrap-and-preflight-project.md)
for the details of each step.

## 3. Draw the pipeline for the two scenes

```python
from animepipe.ops.dag_graph import build_sequence_dag, render_mermaid_dag

graph = build_sequence_dag(
    [
        {"shot_id": "scene_a_shot", "route": "PuppetRoute"},
        {"shot_id": "scene_b_shot", "route": "BlueprintRoute"},
    ]
)
print(render_mermaid_dag(graph))
```

The diagram shows each shot moving from its `ShotContract` and `AssetPack`
through its route. The `PuppetRoute` shot continues through `ControlPass`, and
the `BlueprintRoute` shot continues through `HeroFrame`. Both then pass
`Skinning`, `PostRecipe` and `ValidationGate` before a `Keeper` can be chosen.

## 4. Generate the synthetic 2-scene demo episode

```python
from animepipe.adapter.demo_episode import generate_demo_episode

demo = generate_demo_episode("WS/studio_demo/demo")
print(demo)
```

`generate_demo_episode` builds a small mini-episode from nothing but code and
returns a `DemoEpisodeResult`. With the defaults it writes, under
`WS/studio_demo/demo/`:

| Path | Content |
| --- | --- |
| `asset_pack/` | Synthetic `AssetPack` plates and sprites (`hero_01`, `scene_01`, `scene_02`). |
| `beat_sheet.json` | The episode `BeatSheet`. |
| `shots/<shot_id>/shot_contract.json` | Four `PuppetRoute` `ShotContract`s, two per scene, at 320x180 and 12 fps. |
| `hero_frames/` | Synthetic `HeroFrame` start and end PNGs for each shot. |
| `render/<shot_id>/` | The local `PuppetRoute` render of each shot. |
| `post/<shot_id>/` | The `PostRecipe` output and audit of each shot. |
| `audio/stem_tone.wav` | A synthetic 48 kHz tone stem. |
| `subtitles/demo_ep01.srt` | Synthetic SRT subtitles. |
| `reports/validation_gate_report.json` | The `ValidationGate` summary, with `"allow_paid": false`. |
| `reports/post_recipe_summary.json` | Per-shot render and post results, with `"cost_usd": 0.0`. |
| `demo_manifest.json` | SHA-256 digest and size of every artifact. |

Expect `demo.scene_count` to be `2`, `demo.shot_count` to be `4`, and
`demo.validation_passed` to be `True`. `allow_paid=True` is rejected. Repeated
runs with the same `seed` produce byte-identical files, and no external assets,
network access or paid `SkinProvider` calls are used.

## 5. Add deterministic 2D motion and sprites

```python
from animepipe.performance.pose_tween import PoseKeyframe, sample_pose_track
from animepipe.puppet_2d.camera_shake import ShakeSpec, generate_shake_offsets

track = sample_pose_track(
    [
        PoseKeyframe(frame=0, joints={"arm": 0.0}),
        PoseKeyframe(frame=12, joints={"arm": 45.0}, curve="ease_in_out"),
    ],
    0,
    12,
)
offsets = generate_shake_offsets(ShakeSpec(seed=7, impact_frame=6, duration_frames=24))
print(len(track), offsets[6].intensity, offsets[-1].intensity)
```

`sample_pose_track` fills in eased in-between poses for a `PuppetRoute` rig.
`generate_shake_offsets` returns one seeded camera offset per frame: still
before the impact frame, peak intensity `1.0` at the impact frame, and `0.0` at
the last frame. The same seed always gives the same offsets.
`animepipe.puppet_2d.sprite_slicer` cuts sprite sheets into ordered regions,
either on a regular grid (`slice_sprite_grid`) or by connected
non-transparent pixels (`detect_sprite_bboxes`).

## 6. Check sound, subtitles and framing

- Sound effects: `animepipe.contract.sfx_cue_sheet` validates an `SfxCueSheet`
  with `validate_sfx_cue_sheet` and exports edit markers with
  `export_sfx_edl_markers`.
- Loudness: `animepipe.post.loudness_presets` checks measured loudness against
  a delivery preset with `check_loudness_compliance`.
- Subtitles: `animepipe.post.subtitle_sync` shifts, speed-scales and
  de-overlaps SRT or WebVTT cues, and `animepipe.qa.subtitle_qa` audits
  reading speed, line length, line count and overlaps with `audit_subtitles`.
- Framing: `animepipe.qa.aspect_audit` detects letterbox or pillarbox bars and
  audits a clip's aspect ratio.

The limits and preset values are listed in
[Reference: release v1 readiness checklist](../reference/release-v1-readiness-checklist.md).

## 7. Route Skinning and record continuity

```python
from animepipe.skinning.provider_router import RoutingRequest, select_skin_provider

decision = select_skin_provider(
    RoutingRequest(
        route_kind="blueprint",
        needs_control_pass=True,
        duration_s=2.0,
        width=1920,
        height=1080,
    )
)
print(decision.provider_id, decision.mode, decision.estimated_cost_usd)
```

The router picks a `$0`-safe `SkinProvider`: `BlueprintRoute` shots default to
`manual_handoff`, and a request with `allow_paid=True` is refused. Then record
what each episode established and index the assets:

```python
from animepipe.contract.series_continuity import (
    audit_series_continuity,
    new_series_ledger,
    record_episode_state,
)

ledger = new_series_ledger("demo_series")
ledger = record_episode_state(
    ledger,
    "ep_1",
    [{"entity_id": "prop_a", "attribute": "state", "value": "intact", "shot_id": "scene_a_shot"}],
)
print(audit_series_continuity(ledger).passed)
```

`animepipe.contract.asset_index` builds a content-addressed SHA-256 index of
the demo's assets with `index_asset_directory` and lists duplicates with
`find_duplicate_assets`.

## 8. Drive the studio headlessly and review the result

```python
from animepipe.adapter.rpc_studio import dispatch_studio_rpc

print(dispatch_studio_rpc({"jsonrpc": "2.0", "id": 1, "method": "studio.ping"}))
```

`dispatch_studio_rpc` answers JSON-RPC 2.0 requests in-process, with no
network, and rejects any request that tries to set `allow_paid` to true.
Finish by timing the local core:

```python
from animepipe.ops.benchmark import run_local_benchmark

bench = run_local_benchmark("WS/studio_demo/bench")
print(bench.passed, bench.render_markdown())
```

Watch the finished demo episode yourself. Only the user decides whether a
finished shot becomes a `Keeper`; see
[Mark a Keeper and hand it off](../how-to/mark-keeper-handoff.md).

## Next steps

- [How to bootstrap and preflight a project](../how-to/bootstrap-and-preflight-project.md)
- [Reference: release v1 readiness checklist](../reference/release-v1-readiness-checklist.md)
- [Tutorial: quickstart v0](quickstart-v0.md)

## Related

- [How to bootstrap and preflight a project](../how-to/bootstrap-and-preflight-project.md)
- [Reference: release v1 readiness checklist](../reference/release-v1-readiness-checklist.md)
- [Glossary](../reference/glossary-12-terms.md)
