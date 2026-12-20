"""Tests for animepipe.ops.project_config (Wave 7 Slice 2)."""

from __future__ import annotations

import json
import os
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

import animepipe.ops.project_config as pc
from animepipe.ops.project_config import (
    ProjectConfig,
    ProjectConfigError,
    load_project_config,
    resolve_effective_config,
    serialize_project_config,
    validate_project_config,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"
MODULE_PATH = Path(pc.__file__)


def _write(path: Path, doc: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# Exports / defaults
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in (
        "ProjectConfig",
        "load_project_config",
        "validate_project_config",
        "resolve_effective_config",
    ):
        assert name in pc.__all__
        assert hasattr(pc, name)
    assert pc.__all__ == sorted(pc.__all__)


def test_default_config_is_valid_and_frozen() -> None:
    cfg = ProjectConfig()
    assert validate_project_config(cfg) == ()
    assert cfg.allow_paid is False
    assert cfg.budget_usd_cap == 0.0
    assert cfg.fps == 24
    with pytest.raises(FrozenInstanceError):
        cfg.fps = 30


def test_validate_rejects_non_config() -> None:
    assert validate_project_config({"fps": 24}) == ("config must be a ProjectConfig",)


# --------------------------------------------------------------------------- #
# validate_project_config
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("field", "value", "needle"),
    [
        ("project_name", "", "project_name"),
        ("project_name", "bad/name", "project_name"),
        ("project_name", 5, "project_name"),
        ("fps", 0, "fps"),
        ("fps", 121, "fps"),
        ("fps", 24.0, "fps"),
        ("fps", True, "fps"),
        ("width", 3, "width"),
        ("width", 0, "width"),
        ("width", 20000, "width"),
        ("height", 7, "height"),
        ("height", -2, "height"),
        ("height", "1080", "height"),
        ("default_route", "OtherRoute", "default_route"),
        ("skin_provider", "Bad Name", "skin_provider"),
        ("skin_provider", "", "skin_provider"),
        ("allow_paid", True, "allow_paid"),
        ("allow_paid", 0, "allow_paid"),
        ("max_workers", 0, "max_workers"),
        ("max_workers", 1000, "max_workers"),
        ("max_workers", 1.5, "max_workers"),
        ("budget_usd_cap", 0.01, "budget_usd_cap"),
        ("budget_usd_cap", -1.0, "budget_usd_cap"),
        ("budget_usd_cap", float("nan"), "budget_usd_cap"),
        ("budget_usd_cap", False, "budget_usd_cap"),
        ("extra", [("b", 1), ("a", 2)], "tuple"),
        ("extra", (("b", 1), ("a", 2)), "sorted"),
        ("extra", (("a", 1), ("a", 2)), "sorted"),
        ("extra", {"a": 1}, "extra"),
        ("extra", (("fps", 1),), "shadow"),
    ],
)
def test_validate_flags_invalid_fields(field: str, value: object, needle: str) -> None:
    cfg = ProjectConfig(**{field: value})
    issues = validate_project_config(cfg)
    assert issues
    assert any(needle in i for i in issues)
    assert list(issues) == sorted(issues)


def test_validate_accepts_boundary_values() -> None:
    cfg = ProjectConfig(
        project_name="My Project_1.0",
        fps=120,
        width=2,
        height=16384,
        default_route="BlueprintRoute",
        max_workers=256,
        extra=(("a", [1, 2]), ("b", {"c": None})),
    )
    assert validate_project_config(cfg) == ()


# --------------------------------------------------------------------------- #
# load_project_config
# --------------------------------------------------------------------------- #
def test_load_full_config(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "project.json",
        {
            "format": pc.CONFIG_FORMAT,
            "version": 1,
            "project_name": "demo",
            "fps": 30,
            "width": 1280,
            "height": 720,
            "default_route": "BlueprintRoute",
            "skin_provider": "kling",
            "allow_paid": False,
            "max_workers": 4,
            "budget_usd_cap": 0.0,
            "extra": {"note": "caf\u00e9"},
            "custom_flag": True,
        },
    )
    cfg = load_project_config(path)
    assert cfg.project_name == "demo"
    assert cfg.fps == 30
    assert (cfg.width, cfg.height) == (1280, 720)
    assert cfg.default_route == "BlueprintRoute"
    assert cfg.skin_provider == "kling"
    assert cfg.max_workers == 4
    assert cfg.extra_dict() == {"custom_flag": True, "note": "caf\u00e9"}


def test_load_partial_uses_defaults(tmp_path: Path) -> None:
    cfg = load_project_config(_write(tmp_path / "p.json", {"fps": 12}))
    assert cfg.fps == 12
    assert cfg.width == 1920
    assert load_project_config(str(tmp_path / "p.json")) == cfg


def test_load_empty_object_is_defaults(tmp_path: Path) -> None:
    assert load_project_config(_write(tmp_path / "p.json", {})) == ProjectConfig()


def test_load_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ProjectConfigError, match="missing"):
        load_project_config(tmp_path / "nope.json")


def test_load_directory_refused(tmp_path: Path) -> None:
    with pytest.raises(ProjectConfigError, match="not a regular file"):
        load_project_config(tmp_path)


def test_load_refuses_symlink_file(tmp_path: Path) -> None:
    real = _write(tmp_path / "real.json", {"fps": 30})
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(ProjectConfigError, match="symlink"):
        load_project_config(link)


def test_load_refuses_dangling_symlink(tmp_path: Path) -> None:
    link = tmp_path / "dangling.json"
    link.symlink_to(tmp_path / "absent.json")
    with pytest.raises(ProjectConfigError, match="symlink"):
        load_project_config(link)


def test_load_refuses_symlink_ancestor(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_dir"
    _write(real_dir / "p.json", {"fps": 30})
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ProjectConfigError, match="symlink"):
        load_project_config(link_dir / "p.json")


def test_load_refuses_symlink_before_resolve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = _write(tmp_path / "real.json", {})
    link = tmp_path / "link.json"
    link.symlink_to(real)

    def boom(self: Path, *args: object, **kwargs: object) -> Path:
        raise AssertionError("resolve() called")

    monkeypatch.setattr(Path, "resolve", boom)
    with pytest.raises(ProjectConfigError, match="symlink"):
        load_project_config(link)


@pytest.mark.parametrize("text", ["{not json", "", "[1, 2", '{"fps": 24,}'])
def test_load_malformed_json(tmp_path: Path, text: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ProjectConfigError, match="not valid JSON"):
        load_project_config(path)


@pytest.mark.parametrize("doc", [[], [1], "str", 3, None, True])
def test_load_non_object(tmp_path: Path, doc: object) -> None:
    with pytest.raises(ProjectConfigError, match="JSON object"):
        load_project_config(_write(tmp_path / "p.json", doc))


def test_load_non_utf8(tmp_path: Path) -> None:
    path = tmp_path / "p.json"
    path.write_bytes(b'{"project_name": "\xff\xfe"}')
    with pytest.raises(ProjectConfigError, match="UTF-8"):
        load_project_config(path)


def test_load_duplicate_keys(tmp_path: Path) -> None:
    path = tmp_path / "p.json"
    path.write_text('{"fps": 24, "fps": 30}', encoding="utf-8")
    with pytest.raises(ProjectConfigError, match="duplicate"):
        load_project_config(path)


@pytest.mark.parametrize("const", ["NaN", "Infinity", "-Infinity"])
def test_load_non_finite(tmp_path: Path, const: str) -> None:
    path = tmp_path / "p.json"
    path.write_text('{"budget_usd_cap": ' + const + "}", encoding="utf-8")
    with pytest.raises(ProjectConfigError, match="non-finite"):
        load_project_config(path)


@pytest.mark.parametrize(
    "doc",
    [
        {"fps": 0},
        {"fps": 240},
        {"fps": "24"},
        {"width": 101},
        {"height": 1},
        {"default_route": "Nope"},
        {"max_workers": 0},
        {"project_name": ""},
        {"skin_provider": 7},
        {"format": "other"},
        {"version": 2},
        {"extra": [1]},
        {"extra": {"fps": 1}},
    ],
)
def test_load_invalid_values(tmp_path: Path, doc: dict) -> None:
    with pytest.raises(ProjectConfigError):
        load_project_config(_write(tmp_path / "p.json", doc))


@pytest.mark.parametrize(
    "doc",
    [{"allow_paid": True}, {"allow_paid": "false"}, {"budget_usd_cap": 5}, {"budget_usd_cap": 0.5}],
)
def test_load_enforces_ceiling(tmp_path: Path, doc: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        load_project_config(_write(tmp_path / "p.json", doc))


def test_error_is_value_error() -> None:
    assert issubclass(ProjectConfigError, ValueError)


def test_load_bad_path_type() -> None:
    with pytest.raises(ProjectConfigError, match="path"):
        load_project_config(42)


# --------------------------------------------------------------------------- #
# resolve_effective_config precedence
# --------------------------------------------------------------------------- #
def test_resolve_no_layers_is_default() -> None:
    assert resolve_effective_config(None) == ProjectConfig()
    assert resolve_effective_config({}) == ProjectConfig()


def test_resolve_precedence_all_layers(tmp_path: Path) -> None:
    path = _write(tmp_path / "p.json", {"fps": 25, "width": 1280, "max_workers": 2})
    cfg = resolve_effective_config(
        {"fps": 12, "width": 640, "height": 480, "max_workers": 1, "project_name": "base"},
        project_file=path,
        env_overrides={"fps": "30", "width": "800"},
        cli_overrides={"fps": 60},
    )
    assert cfg.fps == 60
    assert cfg.width == 800
    assert cfg.height == 480
    assert cfg.max_workers == 2
    assert cfg.project_name == "base"


def test_resolve_each_layer_wins_over_lower(tmp_path: Path) -> None:
    path = _write(tmp_path / "p.json", {"fps": 25})
    assert resolve_effective_config({"fps": 12}).fps == 12
    assert resolve_effective_config({"fps": 12}, project_file=path).fps == 25
    assert resolve_effective_config({"fps": 12}, path, {"fps": "30"}).fps == 30
    assert resolve_effective_config({"fps": 12}, path, {"fps": "30"}, {"fps": 48}).fps == 48


def test_resolve_project_file_as_mapping_and_config() -> None:
    assert resolve_effective_config({}, {"fps": 26}).fps == 26
    assert resolve_effective_config({}, ProjectConfig(fps=27)).fps == 27


def test_resolve_defaults_as_config() -> None:
    assert resolve_effective_config(ProjectConfig(height=720)).height == 720


def test_resolve_env_prefix_and_types() -> None:
    cfg = resolve_effective_config(
        {},
        env_overrides={
            "ANIMEPIPE_FPS": "48",
            "ANIMEPIPE_MAX_WORKERS": "3",
            "ANIMEPIPE_ALLOW_PAID": "false",
            "ANIMEPIPE_BUDGET_USD_CAP": "0",
            "ANIMEPIPE_DEFAULT_ROUTE": "BlueprintRoute",
        },
    )
    assert cfg.fps == 48
    assert cfg.max_workers == 3
    assert cfg.default_route == "BlueprintRoute"
    assert cfg.budget_usd_cap == 0.0


def test_resolve_env_duplicate_key_rejected() -> None:
    with pytest.raises(ProjectConfigError, match="more than once"):
        resolve_effective_config({}, env_overrides={"fps": "24", "ANIMEPIPE_FPS": "30"})


def test_resolve_env_bad_number_rejected() -> None:
    with pytest.raises(ProjectConfigError, match="fps"):
        resolve_effective_config({}, env_overrides={"fps": "fast"})


def test_resolve_extra_merges_across_layers() -> None:
    cfg = resolve_effective_config(
        {"extra": {"a": 1, "b": 1}},
        {"b": 2, "c": 2},
        {"d": 3},
        {"extra": {"a": 4}},
    )
    assert cfg.extra_dict() == {"a": 4, "b": 2, "c": 2, "d": 3}
    assert [k for k, _ in cfg.extra] == ["a", "b", "c", "d"]


def test_resolve_does_not_read_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANIMEPIPE_FPS", "99")
    assert resolve_effective_config({}).fps == 24
    assert os.environ["ANIMEPIPE_FPS"] == "99"


def test_resolve_invalid_result_rejected() -> None:
    with pytest.raises(ProjectConfigError, match="width"):
        resolve_effective_config({}, cli_overrides={"width": 333})


def test_resolve_non_mapping_layer_rejected() -> None:
    with pytest.raises(ProjectConfigError):
        resolve_effective_config(["fps"])
    with pytest.raises(ProjectConfigError):
        resolve_effective_config({}, cli_overrides=["fps"])


# --------------------------------------------------------------------------- #
# Ceiling enforcement across every layer
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "bad",
    [
        {"allow_paid": True},
        {"allow_paid": "true"},
        {"budget_usd_cap": 1.0},
        {"budget_usd_cap": -2},
    ],
)
def test_ceiling_defaults_layer(bad: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config(bad)


@pytest.mark.parametrize("bad", [{"allow_paid": True}, {"budget_usd_cap": 3.5}])
def test_ceiling_project_file_mapping(bad: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config({}, bad)


@pytest.mark.parametrize("bad", [{"allow_paid": True}, {"budget_usd_cap": 3.5}])
def test_ceiling_project_file_path(tmp_path: Path, bad: dict) -> None:
    path = _write(tmp_path / "p.json", bad)
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config({}, path)


@pytest.mark.parametrize("bad", [{"allow_paid": True}, {"budget_usd_cap": 3.5}])
def test_ceiling_project_file_config_object(bad: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config({}, ProjectConfig(**bad))


@pytest.mark.parametrize(
    "bad",
    [
        {"allow_paid": True},
        {"allow_paid": "true"},
        {"ANIMEPIPE_ALLOW_PAID": "yes"},
        {"budget_usd_cap": "2.5"},
        {"ANIMEPIPE_BUDGET_USD_CAP": "10"},
    ],
)
def test_ceiling_env_layer(bad: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config({}, env_overrides=bad)


@pytest.mark.parametrize("bad", [{"allow_paid": True}, {"budget_usd_cap": 0.01}])
def test_ceiling_cli_layer(bad: dict) -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config({}, cli_overrides=bad)


def test_ceiling_lower_layer_not_hidden_by_later_false() -> None:
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config(
            {"allow_paid": True}, cli_overrides={"allow_paid": False}
        )
    with pytest.raises(ValueError, match="paid"):
        resolve_effective_config(
            {}, {"budget_usd_cap": 9}, env_overrides={"budget_usd_cap": "0"}
        )


def test_ceiling_explicit_false_and_zero_allowed() -> None:
    cfg = resolve_effective_config(
        {"allow_paid": False, "budget_usd_cap": 0},
        {"allow_paid": False},
        {"allow_paid": "0", "budget_usd_cap": "0.0"},
        {"allow_paid": False, "budget_usd_cap": 0.0},
    )
    assert cfg.allow_paid is False
    assert float(cfg.budget_usd_cap) == 0.0


# --------------------------------------------------------------------------- #
# Deterministic serialization
# --------------------------------------------------------------------------- #
def test_serialize_deterministic_round_trip(tmp_path: Path) -> None:
    cfg = resolve_effective_config({"fps": 30, "zeta": 1, "alpha": [1, {"k": "v"}]})
    text = serialize_project_config(cfg)
    assert text == serialize_project_config(cfg)
    assert text.endswith("\n")
    doc = json.loads(text)
    assert list(doc) == sorted(doc)
    assert doc["format"] == pc.CONFIG_FORMAT
    path = tmp_path / "out.json"
    path.write_text(text, encoding="utf-8")
    assert load_project_config(path) == cfg
    assert serialize_project_config(load_project_config(path)) == text


def test_serialize_key_order_independent_of_input_order(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.json", {"fps": 30, "extra": {"x": 1, "y": 2}})
    b = tmp_path / "b.json"
    b.write_text('{"extra": {"y": 2, "x": 1}, "fps": 30}', encoding="utf-8")
    assert serialize_project_config(load_project_config(a)) == serialize_project_config(
        load_project_config(b)
    )


def test_serialize_invalid_rejected() -> None:
    with pytest.raises(ProjectConfigError, match="invalid"):
        serialize_project_config(ProjectConfig(allow_paid=True))


def test_extra_dict_is_a_copy() -> None:
    cfg = ProjectConfig(extra=(("a", 1),))
    d = cfg.extra_dict()
    d["a"] = 99
    assert cfg.extra_dict() == {"a": 1}


def test_to_dict_budget_is_float() -> None:
    assert ProjectConfig(budget_usd_cap=0).to_dict()["budget_usd_cap"] == 0.0


# --------------------------------------------------------------------------- #
# Hygiene
# --------------------------------------------------------------------------- #
def test_module_and_tests_hygiene() -> None:
    for path in (MODULE_PATH, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert WORKSPACE_TOKEN not in text
        assert HOME_TOKEN not in text
        assert private_term_hit_count(text) == 0
        for banned in ("# no" "qa", "# type" ": ignore", "# prag" "ma"):
            if path == Path(__file__) and banned == "# type" ": ignore":
                continue
            assert banned not in text
    src = MODULE_PATH.read_text(encoding="utf-8")
    for banned in ("import " "requests", "urllib", "http.client", "socket"):
        assert banned not in src
