# How to triage fan prompts and build playbooks

This guide covers the audience side of the studio loop: checking prompts that
arrive from the community with a local safety and rate-limit gate, turning each
decision into a response pack for human review, packing finished exports into a
platform-agnostic social playbook, and scheduling the local jobs that produce
those exports.

Every module here is available as a Python API (shown in the snippets below),
with `$0` CLI subcommands wired for `fan-triage` and `playbook-export` (see the
[CLI reference](../reference/cli-reference.md)). Everything runs locally and
costs `$0`. Nothing here posts, publishes or replies anywhere; that always
requires explicit user authorization.

Use `WS/` below as a placeholder for your local working folder.

## 1. Triage a community prompt

`animepipe.adapter.fan_loop` checks one audience prompt with two local gates. The
safety gate looks at length, control characters, contact details, links,
blocked terms and requests for paid spend. The rate-limit gate applies
per-author and global sliding windows and detects duplicates over a history
that you supply. No clock is read: time comes from the prompt's own
`submitted_at_s` and the history.

```python
from animepipe.adapter.fan_loop import build_fan_response_pack, triage_fan_prompt

prompt = {
    "prompt_id": "p_0001",
    "author_id": "viewer_42",
    "text": "show a sunrise over the valley",
    "submitted_at_s": 1700000000.0,
}
decision = triage_fan_prompt(prompt, history=[], policy={"max_per_author": 3})
pack = build_fan_response_pack(decision)
print(decision.decision, decision.reasons, pack.status)
```

A prompt needs `prompt_id`, `author_id` (a pseudonymous handle), `text` and
`submitted_at_s`. `channel` (default `community`) and `locale` (default `en`) are
optional. History entries carry `prompt_id`, `author_id`, `submitted_at_s` and
optionally `text`.

| Policy key | Default |
| --- | --- |
| `min_text_chars` | 3 |
| `max_text_chars` | 500 |
| `window_s` | 3600 |
| `max_per_author` | 3 |
| `max_global` | 200 |

`blocked_terms` and `review_terms` are optional lists you supply. The function
never raises for bad input: malformed prompts, history or policy give a
`reject` decision with reason codes.

| Decision | Pack status | Meaning |
| --- | --- | --- |
| `accept` | `queued_for_production` | The prompt passed both gates. |
| `review` | `held_for_review` | A human should look at it first. |
| `reject` | `declined` | The prompt failed a gate. |

## 2. Build the response pack

`build_fan_response_pack` turns a `FanTriageDecision` into a deterministic
`FanResponsePack` with a `pack_id`, the decision, the status, a default reply
text and the reasons. Pass `reply_text` to replace the default reply. Rejected
prompts never carry the request text forward into the pack. Every pack has the
budget `allow_paid: false` with zero cost. A human reviewer decides what happens
next; an accepted prompt can become a brief, as described in
[Take in a brief and produce social exports](intake-brief-and-social-exports.md),
and then a `ShotContract` for the `PuppetRoute` or the `BlueprintRoute`.

## 3. Build a social playbook bundle

`animepipe.adapter.playbook_export` places finished exports on generic channels.
A channel is a label you choose, such as `vertical_short` or `wide_feed`, never a
brand or service name.

```python
from animepipe.adapter.playbook_export import build_playbook_bundle, validate_playbook_bundle

channels = [
    {"channel_id": "vertical_short", "aspect_ratios": ["9:16"], "max_duration_s": 60, "require_captions": True},
    {"channel_id": "wide_feed", "aspect_ratios": ["16:9"], "require_thumbnail": True},
]
items = [
    {"path": "social/reel_vertical.mp4", "aspect_ratio": "9:16", "duration_s": 15.0,
     "caption_path": "social/reel.srt", "clearance": "cleared"},
    {"path": "master/dailies_reel.mp4", "aspect_ratio": "16:9", "duration_s": 90.0,
     "thumbnail_path": "social/teaser_thumb.png", "clearance": "cleared"},
]
bundle = build_playbook_bundle(channels, items, bundle_id="episode_01")
print(bundle.ready, bundle.summary)
print(validate_playbook_bundle(bundle))
```

An item needs `path`, `aspect_ratio` and `duration_s`. It may also set
`thumbnail_path`, `caption_path`, `title`, `description`, `hashtags`, `clearance`
(default `unknown`) and `target_channels`. Instead of a list, `items` may be a
distribution manifest from `animepipe.adapter.campaign_bridge`. By default a
channel only accepts `cleared` items. Every path must be a relative POSIX path;
absolute paths, URLs and `..` escapes are rejected.

Each channel entry gets a status of `filled`, `partial` or `empty`, and the bundle
is `ready` only when it has entries and every channel is `filled`. Items that fit
no channel are listed in `unassigned_items`. `validate_playbook_bundle` returns
`ok`, `errors` and `warnings`.

## 4. Schedule the local jobs

`animepipe.adapter.job_scheduler` is a deterministic priority queue with retry
backoff. It never runs a job itself: you dequeue the next ready job, run it,
and record the outcome. Time is a logical integer tick that only moves through
the `now` argument.

```python
from animepipe.adapter.job_scheduler import (
    SchedulerState,
    dequeue_next_job,
    enqueue_job,
    record_job_outcome,
)

state = SchedulerState()
state = enqueue_job(state, "render_shot_a", priority=5, now=0)
state = enqueue_job(state, "export_vertical", priority=1, now=0)
state, job = dequeue_next_job(state, now=0)
state = record_job_outcome(state, job.job_id, succeeded=False, error="render failed", now=1)
```

Higher `priority` goes first; ties go to the earliest enqueue order, then the
smaller job id. A retryable failure with attempts left (3 by default) re-queues
the job after `min(max_backoff, base_backoff * backoff_multiplier ** (n - 1))`
ticks, where `n` is the failed attempt number and `max_backoff` of 0 means no
cap. When attempts run out, or the failure is marked `retryable=False`, the job
moves to `dead_letter`. Re-using a job id is an error. The state serializes to
canonical JSON, so a saved snapshot is byte-identical for equal states.

## 5. Run the final checks

Before an export goes into a playbook, run the checks in
[Studio QA and finishing](../reference/studio-qa-and-finishing.md) and confirm
that every delivered shot is a `Keeper` that passed the `ValidationGate`.

## Related

- [Take in a brief and produce social exports](intake-brief-and-social-exports.md)
- [Localize and export stems](localize-and-export-stems.md)
- [Studio QA and finishing](../reference/studio-qa-and-finishing.md)
- [Ecosystem integration seams](../reference/ecosystem-integration-seams.md)
