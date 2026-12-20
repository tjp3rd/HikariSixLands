# How to run an episode sequence

This guide covers running a multi-shot sequence or a whole episode as one planned
unit: validating the `SequenceContract`, building the stage graph, checking cache
hits with a `$0` dry run, resuming from a checkpoint, and tracking retries with the
episode render queue. It also covers applying director revisions to a `ShotContract`
before the sequence is planned again.

Use `WS/` below as a placeholder for your local working folder.

## 1. Validate the `SequenceContract`

A `SequenceContract` lists `ShotContract` files in playback order. Write and
validate it as described in
[Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md).

```python
from animepipe.contract.sequence import load_sequence_contract

result = load_sequence_contract("WS/episode_01/sequence_contract.json").validate(check_files=True)
print(result.to_dict())
```

The `ValidationGate` runs again for every shot during planning, so a shot that fails
the gate is reported before any render is planned.

## 2. Build the stage graph and preview cache hits

`animepipe.adapter.sequence_runner` turns a `SequenceContract` into a stage graph.
Each shot gets three stages, in order:

| Stage | What it does |
| --- | --- |
| `validate` | Runs the `ValidationGate` on the shot's `ShotContract`. |
| `render` | Renders the shot: `puppet_2d` for `PuppetRoute`, `skinning` for `BlueprintRoute`. |
| `post` | Applies the shot's `PostRecipe`. |

One sequence-level `assemble` stage depends on every shot's `post` stage. A shot
whose incoming transition is not a plain `cut` also depends on the previous shot's
`post` stage, because the transition blends the two neighbouring shots.

```python
import json
from animepipe.adapter.sequence_runner import plan_sequence

plan = plan_sequence("WS/episode_01/sequence_contract.json", "WS/runs")
print(json.dumps(plan.to_dict(), indent=2, sort_keys=True))
```

Planning is read-only, offline, and `$0`. The plan lists:

- `nodes`: every stage with its `depends_on` list, its `route`, and its predicted
  cache state (`hit` or `miss`).
- `order`: a deterministic topological order. Ties go to the lower stage rank, then
  the lower shot index, then the node id.
- `cache_summary`: the number of predicted cache `hits` and `misses`.
- `valid`, `errors`, and `warnings`.

Cache prediction uses the same rules as the pipeline runner. A `post` hit requires
its `render` stage to hit, and an `assemble` hit requires every `post` stage to hit.

## 3. Run a `$0` dry run

```python
from animepipe.adapter.sequence_runner import run_sequence

result = run_sequence("WS/episode_01/sequence_contract.json", "WS/runs")
print(result.to_json())
```

`dry_run=True` is the default. A dry run never calls a stage executor: cached stages
are recorded as `cached` and every other stage as `planned`. `cost_usd` stays `0`.

A real run needs `dry_run=False` and an injected `executor`. Without an executor the
runner refuses to run, so the runner itself can never reach a paid `SkinProvider`.
Any paid execution requires explicit user authorization.

| Node status | Meaning |
| --- | --- |
| `cached` | The stage output was already in the cache. |
| `planned` | Dry run only: the stage would run. |
| `completed` | A real run finished the stage. |
| `resumed` | The stage was already done in an earlier checkpoint. |
| `failed` | The stage failed. |
| `blocked` | An earlier stage it depends on failed. |
| `pending` | Not processed yet, for example when `max_nodes` stopped the run early. |

## 4. Resume from a checkpoint

After every processed stage, the runner writes a resumable JSON checkpoint
atomically to `WS/runs/checkpoints/<sequence_id>.sequence_checkpoint.json`. With
`resume=True` (the default), the next call reuses the checkpoint, so stages that
already finished are recorded as `resumed`.

```python
from animepipe.adapter.sequence_runner import default_checkpoint_path, load_checkpoint

path = default_checkpoint_path("WS/runs", "episode_01")
checkpoint = load_checkpoint(path)   # None when no checkpoint exists
```

`load_checkpoint` raises `SequenceCheckpointError` when the file is corrupt or is
not a sequence checkpoint. `max_nodes` limits how many stages one call processes,
which is useful for stepping through a long episode.

Plans and checkpoints store portable relative POSIX paths only.

## 5. Track retries with the episode render queue

`animepipe.adapter.render_queue` keeps one job per idempotent SHA-256 job key built
from a shot id, a stage name, and an input fingerprint. Enqueueing the same job
twice does not create a duplicate.

```python
from animepipe.adapter.render_queue import RenderQueue, RetryPolicy

queue = RenderQueue(RetryPolicy(max_attempts=3))
queue.enqueue("shot_a", "render", input_fingerprint="a1b2c3")
queue.enqueue("shot_b", "render", input_fingerprint="d4e5f6")

def run_stage(job):
    ...  # run the stage; raise an exception to report a failure

summary = queue.run_all(run_stage)
queue.save("WS/runs/episode_01.queue.json")
```

Job states move through a bounded retry state machine:

| From | To | When |
| --- | --- | --- |
| `pending` | `running` | The job is claimed. |
| `running` | `succeeded` | The stage finished. |
| `running` | `retry_wait` | A retryable failure, with attempts left. |
| `retry_wait` | `running` | The backoff has passed and the job is claimed again. |
| `running` | `dead_letter` | Attempts are exhausted or the failure is non-retryable. |
| `running` | `pending` | Crash recovery when the queue is loaded; no attempt is counted. |
| `dead_letter` | `pending` | An operator requeues the job with `requeue_dead_letter`. |

Time is a logical tick owned by the queue. Backoff is counted in ticks and the clock
never sleeps, so every run is reproducible. `run_all` jumps the clock to the next
ready tick when only backoff waits remain.

Resume later with `RenderQueue.load("WS/runs/episode_01.queue.json")`. The saved
state is canonical JSON written atomically.

## 6. Apply director revisions before replanning

`animepipe.contract.director_patch` applies a typed `DirectorRevision` to a copy of a
`ShotContract`, re-checks the result with the `ValidationGate`, and returns the
schema-valid `ShotContract` vNext with a deterministic audit log.

```python
import json
from animepipe.contract.director_patch import apply_director_revision

contract = json.loads(open("WS/episode_01/shots/shot_a.json", encoding="utf-8").read())
revision = {
    "revision_id": "rev_001",
    "shot_id": "shot_a",
    "hold_extension_s": 0.5,
    "grade": "elden_dark_fantasy",
    "reason": "Hold the final frame longer.",
}
result = apply_director_revision(contract, revision)
```

A revision can carry `duration_delta_s`, `cadence` (`on_1s`, `on_2s`, `on_3s`),
`camera_speed_factor`, `grade` (`elden_dark_fantasy` or `none`), `hold_extension_s`,
`hit_stop_hold_frames_delta`, `blink_hold_delta_s`, a `prompt_amendment`, and
`note_amendments`. The input contract is never changed. Director notes are kept in
the audit log only, because the `ShotContract` schema does not allow extra keys.
A revision that would produce an invalid `ShotContract` raises `DirectorPatchError`
and returns no partial result. `apply_director_revisions` applies several revisions
in order.

After writing the vNext `ShotContract`, plan the sequence again (step 2). Changed
inputs miss the cache, so only the affected stages are planned to run again.

## Related

- [Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md)
- [Master delivery exports](master-delivery-exports.md)
- [QA and continuity checks](../reference/qa-and-continuity-checks.md)
- [CLI reference](../reference/cli-reference.md)
