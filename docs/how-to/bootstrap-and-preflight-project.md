# How to bootstrap and preflight a project

This guide shows how to set up a new local `animepipe` workspace in one call,
load layered project settings that stay under the `$0` ceiling, check that the
machine and workspace are ready before rendering, draw the pipeline as a
diagram, and time the local core with a micro-benchmark.

These v1.5 modules are Python APIs, and the same features are available as the `$0` CLI subcommands `project-init`, `project-config`, `preflight`, `dag-graph`, and `benchmark` (see the [CLI reference](../reference/cli-reference.md)). Run the snippets from the repository root
with `venv/bin/python`. Everything runs locally and costs `$0`. Use `WS/` below
as a placeholder for your local working folder.

## 1. Bootstrap a new workspace

```python
from animepipe.ops.project_init import ProjectInitSpec, init_project_workspace

spec = ProjectInitSpec(
    target_dir="WS/my_project",
    project_name="my_project",
    fps=24,
    width=1920,
    height=1080,
    route="PuppetRoute",
)
result = init_project_workspace(spec)
print(result.to_dict())
```

`init_project_workspace` also accepts a mapping of spec fields or a target
path plus keyword arguments. It creates this layout:

| Path | Content |
| --- | --- |
| `animepipe.project.json` | Project settings written by the bootstrap; `allow_paid` is always `false`. |
| `README.md` | Short workspace guide. |
| `contracts/sample_shot/` | Starter `ShotContract` (`shot_contract.json`), `BeatSheet` (`beat_sheet.json`) and `AssetPack` (`asset_pack.json`), unless `include_sample_pack=False`. |
| `assets/`, `contracts/`, `docs/`, `exports/`, `runs/` | Empty workspace folders. |

The result lists `created_directories`, `created_files`, `overwritten_files`
and `skipped_files` as workspace-relative paths, plus a `fingerprint_sha256`
of the managed files. Running it again with `overwrite=False` leaves existing
files alone and reports them as skipped, so the bootstrap is safe to repeat.
`allow_paid=True` is refused, symlinked targets or ancestors are refused, and
two bootstraps with the same spec produce byte-identical trees.

## 2. Configure layered `$0` settings

```python
from animepipe.ops.project_config import (
    ProjectConfig,
    resolve_effective_config,
    serialize_project_config,
    validate_project_config,
)

with open("WS/my_project/project_config.json", "w", encoding="utf-8") as fh:
    fh.write(serialize_project_config(ProjectConfig(project_name="my_project")))

from animepipe.ops.project_config import load_project_config

base = load_project_config("WS/my_project/project_config.json")
effective = resolve_effective_config(
    None,
    base,
    {"fps": 30},
    {"max_workers": 2},
)
print(effective, validate_project_config(effective))
```

`ProjectConfig` fields and defaults:

| Field | Default | Meaning |
| --- | --- | --- |
| `project_name` | `animepipe_project` | Project label. |
| `fps` | `24` | Frames per second. |
| `width` / `height` | `1920` / `1080` | Frame size in pixels. |
| `default_route` | `PuppetRoute` | `PuppetRoute` or `BlueprintRoute`. |
| `skin_provider` | `grok_imagine` | Default `SkinProvider` for `Skinning`. |
| `allow_paid` | `False` | Must stay `False`. |
| `max_workers` | `1` | Parallel workers. |
| `budget_usd_cap` | `0.0` | Must stay `0.0`. |

`resolve_effective_config` merges layers with the precedence
defaults < project file < environment overrides < CLI overrides. Environment
override keys use the `ANIMEPIPE_` prefix, for example `ANIMEPIPE_FPS`.
Unknown keys are kept in `extra`. Every layer is checked before merging, so a
layer that sets `allow_paid` to anything but `False`, or `budget_usd_cap` to a
non-zero value, raises `ProjectConfigError` even if a later layer would
override it.

A config file that declares a `format` must declare
`animepipe-project-config` (the legacy bootstrap format `animepipe-project` is
also accepted). The bootstrap file `animepipe.project.json` declares
`animepipe-project-config` and carries both the config fields (`width`,
`height`, `default_route`) and the bootstrap aliases (`resolution`, `route`),
so `load_project_config("WS/my_project/animepipe.project.json")` loads it
directly, and `resolve_effective_config` accepts it as a path or as its parsed
mapping. The aliases are folded into the config fields; an alias that
contradicts its config field is refused. The `directories` map is kept in
`extra`.

## 3. Run the preflight check

```python
from animepipe.ops.preflight import run_preflight, serialize_preflight_report

report = run_preflight(
    "WS/my_project",
    required_paths=["contracts/sample_shot/shot_contract.json"],
)
print(serialize_preflight_report(report))
```

`run_preflight` runs a fixed list of checks, each with status `pass`, `warn`
or `fail`:

| Check | What it verifies |
| --- | --- |
| `workspace` | The workspace exists, is a directory, and is not reached through a symlink. |
| `writable` | The output directory exists and accepts a short-lived probe file. |
| `python` | The interpreter is at least Python 3.11. |
| `tool:ffmpeg`, `tool:ffprobe` | Each required tool is on `PATH` (version probing is opt-in and time-bounded). |
| `disk_space` | At least 100 MB is free by default (`min_free_mb`). |
| `allow_paid` | Paid execution stays disabled, including in a passed project `config`. |
| `required_path:<rel>` | Each extra required relative path exists inside the workspace. |

`report.ready` is `True` when no blocking check failed. Failed checks carry a
`remediation` hint. Messages use workspace-relative paths, never host paths.

## 4. Visualize the pipeline

```python
from animepipe.ops.dag_graph import build_sequence_dag, render_dot_dag, render_mermaid_dag

import json

with open("WS/my_project/contracts/sample_shot/beat_sheet.json", encoding="utf-8") as fh:
    beat_sheet = json.load(fh)
graph = build_sequence_dag(beat_sheet)
print(render_mermaid_dag(graph))
print(render_dot_dag(graph))
```

`build_sequence_dag` accepts a shot id, a `ShotContract` mapping, a
`SequenceContract`, a `BeatSheet`, a combined `beat_sheet` plus `contracts`
mapping, or a list of shots. It draws the canonical order `BeatSheet` ->
`ShotContract` -> `AssetPack` -> `PuppetRoute` / `BlueprintRoute` ->
`ControlPass` / `HeroFrame` -> `Skinning` -> `PostRecipe` -> `ValidationGate`
-> `Keeper`. Use `default_route="PuppetRoute"` or
`default_route="BlueprintRoute"` to force one branch; otherwise shots without
a route show both. `graph.with_status({...})` marks nodes as `pending`,
`ready`, `running`, `passed`, `failed` or `skipped`. Cyclic or dangling graphs
are refused.

## 5. Benchmark locally

```python
from animepipe.ops.benchmark import run_local_benchmark

bench = run_local_benchmark("WS/my_project/bench", iterations=3, include_ffmpeg=False)
print(bench.render_markdown())
```

| Sample | Workload |
| --- | --- |
| `json_contract_roundtrip` | Canonical JSON round trip and SHA-256 of a synthetic contract. |
| `frame_hash` | Build a synthetic frame with NumPy and hash it. |
| `frame_encode_png` | Encode that frame as PNG with Pillow and hash the bytes. |
| `python_subprocess` | A bounded child Python interpreter (`-B`) that hashes a fixed payload. |
| `ffmpeg_null_encode` | Only with `include_ffmpeg=True`: a bounded FFmpeg encode of a short test pattern. |

Each sample reports `min_ms`, `median_ms`, `p95_ms`, `max_ms`, `mean_ms` and a
status (`ok`, `failed`, `timeout`, `error` or `skipped`). Timings vary between
runs, but every workload must reproduce its expected digest, otherwise the
sample is `failed` and `bench.passed` is `False`. Child processes run with an
explicit `timeout_s` (15 seconds by default) and a watchdog.

## Related

- [Tutorial: full studio demo](../tutorials/full-studio-demo.md)
- [Reference: release v1 readiness checklist](../reference/release-v1-readiness-checklist.md)
- [Author a ShotContract](author-shot-contract.md)
- [Prepare an AssetPack](prepare-asset-pack.md)
