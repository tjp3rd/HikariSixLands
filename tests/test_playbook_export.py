"""Tests for animepipe.adapter.playbook_export (social playbook bundle exporter)."""

from __future__ import annotations

import ast
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.adapter import playbook_export as pe
from animepipe.adapter.campaign_bridge import build_distribution_manifest
from animepipe.adapter.playbook_export import (
    PlaybookBundle,
    PlaybookChannelSpec,
    PlaybookExportError,
    PlaybookExportItem,
    build_playbook_bundle,
    validate_playbook_bundle,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(pe.__file__)
TEST_PATH = Path(__file__)
ROOT = MODULE_PATH.resolve().parents[2]

HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/"
RETIRED = ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest", "I" + "GS")


def _channels() -> list[dict]:
    return [
        {"channel_id": "wide-main", "aspect_ratios": ["16:9"], "max_duration_s": 600,
         "formats": ["mp4"]},
        {"channel_id": "vertical-short", "aspect_ratios": ["9:16"], "max_duration_s": 60,
         "formats": [".MP4"], "require_thumbnail": True, "require_captions": True,
         "label": "short_vertical", "max_title_chars": 40, "max_hashtags": 3},
        {"channel_id": "square-feed", "aspect_ratios": ["1:1", "4:5"], "min_duration_s": 5},
    ]


def _items() -> list[dict]:
    return [
        {"path": "exports/master_16x9.mp4", "aspect_ratio": "16:9", "duration_s": 540,
         "clearance": "cleared", "title": "Episode master"},
        {"path": "exports/vertical_45s.mp4", "aspect_ratio": "9:16", "duration_s": 45,
         "clearance": "cleared", "thumbnail_path": "thumbs/vertical.png",
         "caption_path": "captions/vertical.srt", "hashtags": ["#Epic", "dark", "epic"]},
        {"path": "exports/vertical_30s.mp4", "aspect_ratio": "9:16", "duration_s": 30,
         "clearance": "cleared"},
        {"path": "exports/vertical_90s.mp4", "aspect_ratio": "9:16", "duration_s": 90,
         "clearance": "cleared"},
        {"path": "exports/square.webm", "aspect_ratio": "1:1", "duration_s": 80,
         "clearance": "pending"},
        {"path": "exports/portrait.mp4", "aspect_ratio": "4x5", "duration_s": 20,
         "clearance": "cleared"},
    ]


def _entry(bundle: PlaybookBundle, channel_id: str) -> dict:
    return next(e for e in bundle.entries if e["channel_id"] == channel_id)


def _post_ids(entry: dict) -> list[str]:
    return [p["item_id"] for p in entry["posts"]]


# --------------------------------------------------------------------------- #
# Exports and dataclasses
# --------------------------------------------------------------------------- #
def test_required_exports_in_all() -> None:
    required = {"PlaybookChannelSpec", "PlaybookExportItem", "PlaybookBundle",
                "build_playbook_bundle", "validate_playbook_bundle"}
    assert required <= set(pe.__all__)
    for name in pe.__all__:
        assert hasattr(pe, name)


def test_channel_spec_normalizes_and_defaults() -> None:
    spec = PlaybookChannelSpec.from_dict(
        {"channel_id": "Vert.1", "aspect_ratios": ["18:32", "9x16"], "formats": [".MP4", "mp4"]}
    )
    assert spec.aspect_ratios == ("9:16",)
    assert spec.formats == ("mp4",)
    assert spec.label == "vert.1"
    assert spec.accepted_clearance == ("cleared",)
    assert PlaybookChannelSpec.from_dict(spec) is spec


def test_item_normalizes_defaults_and_hashtags() -> None:
    item = PlaybookExportItem.from_dict(
        {"path": "./exports\\clip.MP4", "aspect_ratio": "9x16", "duration_s": 12,
         "hashtags": ["#One", "one", "Two"]}
    )
    assert item.path == "exports/clip.MP4"
    assert item.item_id == "exports/clip.MP4"
    assert item.aspect_ratio == "9:16"
    assert item.format == "mp4"
    assert item.hashtags == ("One", "Two")
    assert item.clearance == "unknown"
    assert item.duration_s == 12.0
    assert PlaybookExportItem.from_dict(item) is item


@pytest.mark.parametrize(
    "bad",
    [
        {"channel_id": "a"},
        {"aspect_ratios": ["16:9"]},
        {"channel_id": "bad id", "aspect_ratios": ["16:9"]},
        {"channel_id": "a", "aspect_ratios": []},
        {"channel_id": "a", "aspect_ratios": ["wide"]},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "max_duration_s": -1},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "max_duration_s": float("inf")},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "min_duration_s": 10, "max_duration_s": 5},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "require_thumbnail": "yes"},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "max_title_chars": 0},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "max_hashtags": True},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "label": "Not A Label!"},
        {"channel_id": "a", "aspect_ratios": ["16:9"], "extra": 1},
        {"channel_id": "a", "aspect_ratios": "16:9"},
        "not-an-object",
    ],
)
def test_rejects_malformed_channels(bad: object) -> None:
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle([bad], [])


@pytest.mark.parametrize(
    "bad",
    [
        {"path": "a.mp4", "duration_s": 1},
        {"path": "a.mp4", "aspect_ratio": "16:9"},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": -1},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": float("nan")},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": True},
        {"path": "noext", "aspect_ratio": "16:9", "duration_s": 1},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "extra": 1},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "title": 5},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "hashtags": ["#"]},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "hashtags": ["two words"]},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "item_id": "  "},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "target_channels": ["bad id"]},
        "not-an-object",
    ],
)
def test_rejects_malformed_items(bad: object) -> None:
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), [bad])


@pytest.mark.parametrize(
    "bad",
    [HOST + "animepipe-v0/exports/a.mp4", HOME + "box/a.mp4", "/abs/a.mp4", "C:\\a.mp4",
     "../outside/a.mp4", "exports/../../a.mp4", "file:///a.mp4", "", None],
)
@pytest.mark.parametrize("key", ["path", "thumbnail_path", "caption_path"])
def test_rejects_non_portable_paths(bad: object, key: str) -> None:
    item: dict = {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "clearance": "cleared"}
    item[key] = bad
    if key != "path" and bad is None:
        return
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), [item])


def test_rejects_duplicates_bad_containers_and_bad_bundle_id() -> None:
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels() + [_channels()[0]], _items())
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), _items() + [_items()[0]])
    dup_id = dict(_items()[1], item_id="exports/master_16x9.mp4")
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), [_items()[0], dup_id])
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle({"channel_id": "x"}, _items())
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), "nope")
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), {"matches": "nope"})
    with pytest.raises(PlaybookExportError):
        build_playbook_bundle(_channels(), _items(), bundle_id="bad id")


# --------------------------------------------------------------------------- #
# Placement
# --------------------------------------------------------------------------- #
def test_places_items_by_channel_criteria() -> None:
    bundle = build_playbook_bundle(_channels(), _items(), bundle_id="pb-01")
    assert bundle.bundle_id == "pb-01"
    assert [c["channel_id"] for c in bundle.channels] == ["square-feed", "vertical-short", "wide-main"]
    assert [e["channel_id"] for e in bundle.entries] == ["square-feed", "vertical-short", "wide-main"]

    wide = _entry(bundle, "wide-main")
    assert wide["status"] == "filled"
    assert _post_ids(wide) == ["exports/master_16x9.mp4"]
    assert wide["posts"][0]["title"] == "Episode master"

    vert = _entry(bundle, "vertical-short")
    assert vert["status"] == "filled"
    # Complete posts (sidecars present) sort ahead of posts missing required sidecars.
    assert _post_ids(vert) == ["exports/vertical_45s.mp4", "exports/vertical_30s.mp4"]
    assert vert["posts"][0]["missing_required"] == []
    assert vert["posts"][0]["hashtags"] == ["Epic", "dark"]
    assert vert["posts"][1]["missing_required"] == ["thumbnail", "captions"]
    assert vert["missing_required"] == ["captions", "thumbnail"]
    assert vert["rejected"] == {"aspect_ratio": 3, "duration_above_max": 1}

    square = _entry(bundle, "square-feed")
    assert square["status"] == "filled"
    assert _post_ids(square) == ["exports/portrait.mp4"]
    assert square["rejected"]["clearance"] == 1

    assert [u["path"] for u in bundle.unassigned_items] == [
        "exports/square.webm", "exports/vertical_90s.mp4",
    ]
    assert bundle.summary == {
        "channels": 3, "items": 6, "filled": 3, "partial": 0, "empty": 0,
        "posts": 4, "unassigned_items": 2,
    }
    assert bundle.ready is True


def test_partial_and_empty_statuses() -> None:
    channels = [
        {"channel_id": "needs-thumb", "aspect_ratios": ["9:16"], "require_thumbnail": True},
        {"channel_id": "nothing", "aspect_ratios": ["21:9"]},
    ]
    items = [{"path": "v.mp4", "aspect_ratio": "9:16", "duration_s": 10, "clearance": "cleared"}]
    bundle = build_playbook_bundle(channels, items)
    assert _entry(bundle, "needs-thumb")["status"] == "partial"
    assert _entry(bundle, "nothing")["status"] == "empty"
    assert bundle.summary["partial"] == 1 and bundle.summary["empty"] == 1
    assert bundle.ready is False
    assert build_playbook_bundle([], []).ready is False


def test_text_limits_and_targeting_reject() -> None:
    channels = [
        {"channel_id": "a", "aspect_ratios": ["16:9"], "max_title_chars": 5,
         "max_description_chars": 5, "max_hashtags": 1, "min_duration_s": 2,
         "formats": ["webm"]},
        {"channel_id": "b", "aspect_ratios": ["16:9"]},
    ]
    base = {"aspect_ratio": "16:9", "duration_s": 10, "clearance": "cleared", "format": "webm"}
    items = [
        dict(base, path="long-title.webm", title="way too long"),
        dict(base, path="long-desc.webm", description="way too long"),
        dict(base, path="tags.webm", hashtags=["a", "b"]),
        dict(base, path="short.webm", duration_s=1),
        dict(base, path="fmt.webm"),
        dict(base, path="targeted.webm", target_channels=["b"]),
    ]
    bundle = build_playbook_bundle(channels, items)
    rejected = _entry(bundle, "a")["rejected"]
    assert rejected == {
        "description_too_long": 1, "duration_below_min": 1,
        "not_targeted": 1, "title_too_long": 1, "too_many_hashtags": 1,
    }
    assert _post_ids(_entry(bundle, "a")) == ["fmt.webm"]
    assert _post_ids(_entry(bundle, "b")) == [
        "fmt.webm", "long-desc.webm", "long-title.webm", "short.webm", "tags.webm", "targeted.webm",
    ]


def test_accepts_dataclass_inputs() -> None:
    channels = [PlaybookChannelSpec.from_dict(c) for c in _channels()]
    items = [PlaybookExportItem.from_dict(i) for i in _items()]
    assert build_playbook_bundle(channels, items).to_json() == (
        build_playbook_bundle(_channels(), _items()).to_json()
    )


def test_accepts_distribution_manifest() -> None:
    slots = [
        {"slot_id": "vertical-short", "aspect_ratio": "9:16", "max_duration_s": 60},
        {"slot_id": "other-slot", "aspect_ratio": "16:9"},
        {"slot_id": "square-feed", "aspect_ratio": "1:1"},
    ]
    artifacts = [
        {"path": "exports/vertical_45s.mp4", "aspect_ratio": "9:16", "duration_s": 45,
         "clearance": "cleared"},
        {"path": "thumbs/vertical.png", "kind": "thumbnail", "aspect_ratio": "9:16",
         "clearance": "cleared"},
        {"path": "captions/vertical.srt", "kind": "caption", "clearance": "cleared"},
        {"path": "exports/master_16x9.mp4", "aspect_ratio": "16:9", "duration_s": 540,
         "clearance": "cleared"},
    ]
    manifest = build_distribution_manifest(slots, artifacts)
    for form in (manifest, manifest.to_dict()):
        bundle = build_playbook_bundle(_channels(), form)
        vert = _entry(bundle, "vertical-short")
        assert _post_ids(vert) == ["vertical-short"]
        assert vert["posts"][0]["thumbnail_path"] == "thumbs/vertical.png"
        assert vert["posts"][0]["caption_path"] == "captions/vertical.srt"
        assert vert["status"] == "filled"
        # "other-slot" names no channel, so it falls back to criteria-only placement.
        assert _post_ids(_entry(bundle, "wide-main")) == ["other-slot"]
        assert validate_playbook_bundle(bundle)["ok"] is True


def test_deterministic_portable_json_and_no_mutation() -> None:
    channels, items = _channels(), _items()
    c0, i0 = copy.deepcopy(channels), copy.deepcopy(items)
    first = build_playbook_bundle(channels, items).to_json()
    second = build_playbook_bundle(list(reversed(channels)), list(reversed(items))).to_json()
    assert first == second
    assert channels == c0 and items == i0
    data = json.loads(first)
    assert first.endswith("\n") and first == json.dumps(data, indent=2, sort_keys=True) + "\n"
    assert data["allow_paid"] is False
    assert data["budget"] == {"allow_paid": False, "max_cost_usd": 0}
    assert HOST not in first and HOME not in first
    items[0]["path"] = "./exports//master_16x9.mp4"
    items[1]["thumbnail_path"] = "thumbs\\vertical.png"
    text = build_playbook_bundle(channels, items).to_json()
    assert "exports/master_16x9.mp4" in text and "thumbs/vertical.png" in text


def test_json_is_stable_across_hash_seeds(tmp_path: Path) -> None:
    payload = tmp_path / "input.json"
    payload.write_text(json.dumps({"channels": _channels(), "items": _items()}), encoding="utf-8")
    code = (
        "import json,sys\n"
        "from animepipe.adapter.playbook_export import build_playbook_bundle\n"
        "d=json.load(open(sys.argv[1],encoding='utf-8'))\n"
        "sys.stdout.write(build_playbook_bundle(d['channels'],d['items']).to_json())\n"
    )
    outputs = set()
    for seed in ("0", "1", "4242"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code, str(payload)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60, check=False,
        )
        assert proc.returncode == 0, proc.stderr
        outputs.add(proc.stdout)
    assert outputs == {build_playbook_bundle(_channels(), _items()).to_json()}


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_validate_accepts_built_bundle_in_all_forms() -> None:
    bundle = build_playbook_bundle(_channels(), _items())
    for form in (bundle, bundle.to_dict(), bundle.to_json()):
        assert validate_playbook_bundle(form) == {"ok": True, "errors": [], "warnings": []}
    partial = build_playbook_bundle(
        [{"channel_id": "t", "aspect_ratios": ["9:16"], "require_thumbnail": True}],
        [{"path": "v.mp4", "aspect_ratio": "9:16", "duration_s": 3, "clearance": "cleared"}],
    )
    assert validate_playbook_bundle(partial)["ok"] is True


def _tampered(mutate) -> dict:
    data = build_playbook_bundle(_channels(), _items()).to_dict()
    mutate(data)
    return validate_playbook_bundle(data)


def _entry_in(data: dict, channel_id: str) -> dict:
    return next(e for e in data["entries"] if e["channel_id"] == channel_id)


def test_validate_detects_tampering() -> None:
    def host_path(d: dict) -> None:
        _entry_in(d, "wide-main")["posts"][0]["video_path"] = HOST + "x.mp4"

    rep = _tampered(host_path)
    assert not rep["ok"] and any("host or absolute path" in e for e in rep["errors"])

    def too_long(d: dict) -> None:
        _entry_in(d, "vertical-short")["posts"][0]["duration_s"] = 500

    assert not _tampered(too_long)["ok"]

    def clearance(d: dict) -> None:
        _entry_in(d, "wide-main")["posts"][0]["clearance"] = "blocked"

    assert not _tampered(clearance)["ok"]

    def ghost(d: dict) -> None:
        d["entries"][0]["channel_id"] = "ghost"

    assert not _tampered(ghost)["ok"]

    def ready(d: dict) -> None:
        d["ready"] = False

    assert not _tampered(ready)["ok"]

    def summary(d: dict) -> None:
        d["summary"]["posts"] = 99

    assert not _tampered(summary)["ok"]

    def status(d: dict) -> None:
        d["entries"][0]["status"] = "empty"

    assert not _tampered(status)["ok"]

    def missing(d: dict) -> None:
        _entry_in(d, "vertical-short")["posts"][1]["missing_required"] = []

    assert not _tampered(missing)["ok"]

    def drop_entry(d: dict) -> None:
        d["entries"].pop()

    assert not _tampered(drop_entry)["ok"]

    def placed_and_unassigned(d: dict) -> None:
        d["unassigned_items"].append(
            PlaybookExportItem.from_dict(_items()[0]).to_dict()
        )

    assert not _tampered(placed_and_unassigned)["ok"]

    def paid(d: dict) -> None:
        d["allow_paid"] = True

    assert not _tampered(paid)["ok"]

    def budget(d: dict) -> None:
        d["budget"]["max_cost_usd"] = 5

    assert not _tampered(budget)["ok"]

    def header(d: dict) -> None:
        d["schema"] = "other"
        d["version"] = "9"
        d["surprise"] = 1

    assert len(_tampered(header)["errors"]) >= 3

    def rejected(d: dict) -> None:
        d["entries"][0]["rejected"] = {"aspect_ratio": -1}

    assert not _tampered(rejected)["ok"]


def test_validate_rejects_bad_top_level() -> None:
    assert not validate_playbook_bundle("{not json")["ok"]
    assert not validate_playbook_bundle(42)["ok"]
    assert not validate_playbook_bundle([])["ok"]
    assert not validate_playbook_bundle({})["ok"]
    data = build_playbook_bundle(_channels(), _items()).to_dict()
    data["entries"] = "nope"
    data["channels"] = "nope"
    data["unassigned_items"] = "nope"
    data["summary"] = []
    assert not validate_playbook_bundle(data)["ok"]


def test_validate_warns_on_unsorted_channels() -> None:
    data = build_playbook_bundle(_channels(), _items()).to_dict()
    data["channels"].reverse()
    assert validate_playbook_bundle(data)["warnings"] == ["channels are not sorted by channel_id"]


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "asyncio"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"run", "Popen", "check_output"}:
                    kws = {k.arg: k.value for k in node.keywords}
                    assert "timeout" in kws and not (
                        isinstance(kws["timeout"], ast.Constant) and kws["timeout"].value is None
                    )
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
    module_text = MODULE_PATH.read_text(encoding="utf-8")
    assert HOST not in module_text and HOME not in module_text


def test_no_private_or_retired_terms() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        assert not contains_private_term(json.dumps(build_playbook_bundle(_channels(), _items()).to_dict()))
        for term in RETIRED:
            assert term.lower() not in text.lower()
