"""Unit tests for fan_agent_mvp.config (Slice 1)."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path

import pytest

from fan_agent_mvp.config import (
    DISPOSABLE_DIR_NAMES,
    ConfigError,
    FanAgentConfig,
    load_config,
    save_config,
    validate_durable_path,
    validate_localhost_bind,
    validate_windows_drop_folder,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "fan-agent-data"
    base.mkdir()
    return base


# --- constants & error type -------------------------------------------------


def test_disposable_dir_names_constant() -> None:
    assert frozenset({"build", "dist", "out", "coverage", "target"}) == DISPOSABLE_DIR_NAMES
    assert isinstance(DISPOSABLE_DIR_NAMES, frozenset)


def test_config_error_is_value_error() -> None:
    assert issubclass(ConfigError, ValueError)


# --- validate_durable_path --------------------------------------------------


def test_durable_path_returns_resolved(root: Path) -> None:
    target = root / "story-watch" / "inbox"
    result = validate_durable_path(target)
    assert result == target
    assert result.is_absolute()


def test_durable_path_accepts_str(root: Path) -> None:
    assert validate_durable_path(str(root)) == root


@pytest.mark.parametrize("bad", ["", 123, None])
def test_durable_path_rejects_bad_types(bad: object) -> None:
    with pytest.raises(ConfigError):
        validate_durable_path(bad)


def test_durable_path_rejects_dotdot_before_resolving(root: Path) -> None:
    # root/../fan-agent-data would resolve to a safe place, yet must be refused.
    sneaky = Path(str(root / ".." / "fan-agent-data"))
    with pytest.raises(ConfigError, match=r"\.\."):
        validate_durable_path(sneaky)


def test_durable_path_rejects_relative_dotdot() -> None:
    with pytest.raises(ConfigError, match=r"\.\."):
        validate_durable_path(Path("a/../../etc"))


@pytest.mark.parametrize("name", sorted(DISPOSABLE_DIR_NAMES))
def test_durable_path_rejects_disposable_dirs(root: Path, name: str) -> None:
    with pytest.raises(ConfigError, match="disposable"):
        validate_durable_path(root / name / "x")
    with pytest.raises(ConfigError, match="disposable"):
        validate_durable_path(root / name)


@pytest.mark.parametrize("name", [".cache", ".next", ".pytest_cache", "__pycache__", ".hidden"])
def test_durable_path_rejects_hidden_cache_dirs(root: Path, name: str) -> None:
    with pytest.raises(ConfigError, match="hidden cache"):
        validate_durable_path(root / name / "x")


def test_durable_path_allows_dot_component(root: Path) -> None:
    assert validate_durable_path(root / "." / "drafts") == root / "drafts"


def test_durable_path_rejects_symlink_target(root: Path) -> None:
    real = root / "real"
    real.mkdir()
    link = root / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ConfigError, match="symlink"):
        validate_durable_path(link)


def test_durable_path_rejects_symlink_ancestor(root: Path) -> None:
    real = root / "real"
    (real / "child").mkdir(parents=True)
    link = root / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ConfigError, match="symlink"):
        validate_durable_path(link / "child" / "not-yet-created")


def test_durable_path_rejects_broken_symlink(root: Path) -> None:
    link = root / "broken"
    link.symlink_to(root / "missing-target")
    with pytest.raises(ConfigError, match="symlink"):
        validate_durable_path(link)


def test_durable_path_rejects_symlink_file(root: Path) -> None:
    real = root / "config.json"
    real.write_text("{}", encoding="utf-8")
    link = root / "config-link.json"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="symlink"):
        validate_durable_path(link)


def test_durable_path_relative_ok(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(root)
    assert validate_durable_path(Path("drafts")) == root / "drafts"


def test_durable_path_relative_rejects_symlink(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "real").mkdir()
    (root / "link").symlink_to(root / "real", target_is_directory=True)
    monkeypatch.chdir(root)
    with pytest.raises(ConfigError, match="symlink"):
        validate_durable_path(Path("link/sub"))


# --- validate_localhost_bind ------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_bind_allows_loopback(host: str) -> None:
    assert validate_localhost_bind(host, 3847) == (host, 3847)


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "192.168.1.10", "10.0.0.5", "example.com", "", "LOCALHOST", "127.0.0.2"],
)
def test_bind_refuses_non_loopback(host: str) -> None:
    with pytest.raises(ConfigError, match="refused"):
        validate_localhost_bind(host, 3847)


@pytest.mark.parametrize("port", [1024, 3847, 65535])
def test_bind_allows_port_range(port: int) -> None:
    assert validate_localhost_bind("127.0.0.1", port) == ("127.0.0.1", port)


@pytest.mark.parametrize("port", [0, 80, 1023, 65536, -1])
def test_bind_refuses_port_out_of_range(port: int) -> None:
    with pytest.raises(ConfigError, match="out of range"):
        validate_localhost_bind("127.0.0.1", port)


@pytest.mark.parametrize("port", ["3847", 3847.0, True, None])
def test_bind_refuses_non_int_port(port: object) -> None:
    with pytest.raises(ConfigError, match="integer"):
        validate_localhost_bind("127.0.0.1", port)


def test_bind_refuses_non_str_host() -> None:
    with pytest.raises(ConfigError, match="string"):
        validate_localhost_bind(None, 3847)


# --- windows drop folder ----------------------------------------------------


def test_windows_folder_none_ok() -> None:
    assert validate_windows_drop_folder(None) is None


def test_windows_folder_valid_kept_verbatim(root: Path) -> None:
    value = r"C:\Users\example\Fan Drops (inbox)"
    assert validate_windows_drop_folder(value) == value
    # Never touched on disk: a nonexistent Windows path is accepted as-is.
    cfg = FanAgentConfig(workspace_root=root, windows_drop_folder=value)
    assert cfg.windows_drop_folder == value
    assert not (root / "Users").exists()


@pytest.mark.parametrize("ch", list(";&|\x60<>$"))
def test_windows_folder_rejects_shell_metacharacters(ch: str) -> None:
    with pytest.raises(ConfigError, match="metacharacter"):
        validate_windows_drop_folder("C:\\drops" + ch + "whoami")


@pytest.mark.parametrize("ch", ["\n", "\r", "\t", "\x00", "\x1b", "\x7f"])
def test_windows_folder_rejects_control_chars(ch: str) -> None:
    with pytest.raises(ConfigError, match="control"):
        validate_windows_drop_folder("C:\\drops" + ch)


@pytest.mark.parametrize("value", ["", "   "])
def test_windows_folder_rejects_empty(value: str) -> None:
    with pytest.raises(ConfigError, match="empty"):
        validate_windows_drop_folder(value)


def test_windows_folder_rejects_non_str() -> None:
    with pytest.raises(ConfigError, match="string"):
        validate_windows_drop_folder(Path("C:/drops"))


# --- FanAgentConfig ---------------------------------------------------------


def test_config_defaults(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root)
    assert cfg.workspace_root == root
    assert cfg.inbox_dir == root / "story-watch" / "inbox"
    assert cfg.processed_dir == root / "story-watch" / "processed"
    assert cfg.drafts_dir == root / "drafts"
    assert cfg.clearance_dir == root / "clearance"
    assert cfg.logs_dir == root / "logs"
    assert cfg.kiosk_dir == root / "kiosk"
    assert cfg.windows_drop_folder is None
    assert cfg.kiosk_host == "127.0.0.1"
    assert cfg.kiosk_port == 3847
    assert cfg.allow_paid is False
    assert cfg.auto_post is False
    assert cfg.beta_tipping_visible is False


def test_config_does_not_create_dirs(root: Path) -> None:
    FanAgentConfig(workspace_root=root)
    assert list(root.iterdir()) == []


def test_config_is_frozen(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root)
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.kiosk_port = 4000


def test_config_relative_subdir_anchored_at_root(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root, drafts_dir=Path("custom-drafts"))
    assert cfg.drafts_dir == root / "custom-drafts"


def test_config_accepts_str_root(root: Path) -> None:
    assert FanAgentConfig(workspace_root=str(root)).workspace_root == root


def test_config_rejects_root_dotdot(root: Path) -> None:
    with pytest.raises(ConfigError, match=r"\.\."):
        FanAgentConfig(workspace_root=root / ".." / root.name)


def test_config_rejects_root_symlink(root: Path) -> None:
    link = root.parent / "root-link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ConfigError, match="symlink"):
        FanAgentConfig(workspace_root=link)


@pytest.mark.parametrize("name", ["build", "dist", "out", "coverage", "target", ".cache"])
def test_config_rejects_disposable_subdir(root: Path, name: str) -> None:
    with pytest.raises(ConfigError):
        FanAgentConfig(workspace_root=root, kiosk_dir=root / name)


def test_config_rejects_subdir_symlink(root: Path) -> None:
    (root / "real").mkdir()
    (root / "drafts").symlink_to(root / "real", target_is_directory=True)
    with pytest.raises(ConfigError, match="symlink"):
        FanAgentConfig(workspace_root=root)


def test_config_rejects_all_interfaces_bind(root: Path) -> None:
    with pytest.raises(ConfigError, match="refused"):
        FanAgentConfig(workspace_root=root, kiosk_host="0.0.0.0")


def test_config_allows_ipv6_loopback_and_custom_port(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root, kiosk_host="::1", kiosk_port=4000)
    assert (cfg.kiosk_host, cfg.kiosk_port) == ("::1", 4000)


def test_config_rejects_allow_paid(root: Path) -> None:
    with pytest.raises(ConfigError, match=r"Paid spend is disabled in Lean MVP \(\$0 rule\)"):
        FanAgentConfig(workspace_root=root, allow_paid=True)


def test_config_rejects_auto_post(root: Path) -> None:
    with pytest.raises(
        ConfigError, match="Auto-posting is permanently disabled; draft-only mode required"
    ):
        FanAgentConfig(workspace_root=root, auto_post=True)


@pytest.mark.parametrize("field", ["allow_paid", "auto_post", "beta_tipping_visible"])
def test_config_rejects_non_bool_flags(root: Path, field: str) -> None:
    with pytest.raises(ConfigError, match="boolean"):
        FanAgentConfig(workspace_root=root, **{field: "yes"})


def test_config_beta_tipping_flag_is_only_a_request(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root, beta_tipping_visible=True)
    assert cfg.beta_tipping_visible is True


def test_config_rejects_bad_windows_folder(root: Path) -> None:
    with pytest.raises(ConfigError, match="metacharacter"):
        FanAgentConfig(workspace_root=root, windows_drop_folder="C:\\drops;rm")


# --- serialization ----------------------------------------------------------


def test_to_dict_uses_strings(root: Path) -> None:
    data = FanAgentConfig(workspace_root=root).to_dict()
    assert data["workspace_root"] == str(root)
    assert data["inbox_dir"] == str(root / "story-watch" / "inbox")
    assert data["windows_drop_folder"] is None
    json.dumps(data)


def test_dict_round_trip(root: Path) -> None:
    cfg = FanAgentConfig(
        workspace_root=root,
        drafts_dir=root / "d2",
        windows_drop_folder=r"D:\FanDrops",
        kiosk_host="localhost",
        kiosk_port=4001,
        beta_tipping_visible=True,
    )
    assert FanAgentConfig.from_dict(cfg.to_dict()) == cfg


def test_from_dict_minimal(root: Path) -> None:
    assert FanAgentConfig.from_dict({"workspace_root": str(root)}) == FanAgentConfig(
        workspace_root=root
    )


def test_from_dict_null_subdir_uses_default(root: Path) -> None:
    cfg = FanAgentConfig.from_dict({"workspace_root": str(root), "logs_dir": None})
    assert cfg.logs_dir == root / "logs"


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"workspace_root": None},
        {"kiosk_port": 3847},
        {"workspace_root": "X", "unexpected": 1},
    ],
)
def test_from_dict_rejects_bad_shapes(data: object, root: Path) -> None:
    if isinstance(data, dict) and data.get("workspace_root") == "X":
        data = {**data, "workspace_root": str(root)}
    with pytest.raises(ConfigError):
        FanAgentConfig.from_dict(data)


def test_from_dict_cannot_unlock_paid(root: Path) -> None:
    with pytest.raises(ConfigError, match="Paid spend"):
        FanAgentConfig.from_dict({"workspace_root": str(root), "allow_paid": True})


def test_from_dict_cannot_unlock_auto_post(root: Path) -> None:
    with pytest.raises(ConfigError, match="Auto-posting"):
        FanAgentConfig.from_dict({"workspace_root": str(root), "auto_post": True})


def test_save_and_load_round_trip(root: Path) -> None:
    cfg = FanAgentConfig(workspace_root=root, windows_drop_folder=r"C:\Users\example\drops")
    path = root / "state" / "config.json"
    written = save_config(cfg, path)
    assert written == path
    assert json.loads(path.read_text(encoding="utf-8")) == cfg.to_dict()
    assert load_config(path) == cfg
    assert sorted(p.name for p in path.parent.iterdir()) == ["config.json"]


def test_save_overwrites_atomically_without_temp_leftovers(root: Path) -> None:
    path = root / "config.json"
    save_config(FanAgentConfig(workspace_root=root), path)
    save_config(FanAgentConfig(workspace_root=root, kiosk_port=5000), path)
    assert load_config(path).kiosk_port == 5000
    assert not any(".tmp-" in p.name for p in root.iterdir())


def test_save_rejects_non_config(root: Path) -> None:
    with pytest.raises(ConfigError, match="FanAgentConfig"):
        save_config({"workspace_root": str(root)}, root / "c.json")


def test_save_rejects_symlink_target(root: Path) -> None:
    real = root / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = root / "link.json"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="symlink"):
        save_config(FanAgentConfig(workspace_root=root), link)
    assert real.read_text(encoding="utf-8") == "{}"


def test_save_rejects_disposable_target(root: Path) -> None:
    with pytest.raises(ConfigError, match="disposable"):
        save_config(FanAgentConfig(workspace_root=root), root / "dist" / "c.json")


def test_load_missing_file(root: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(root / "nope.json")


def test_load_invalid_json(root: Path) -> None:
    path = root / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_config(path)


def test_load_rejects_dotdot(root: Path) -> None:
    with pytest.raises(ConfigError, match=r"\.\."):
        load_config(root / ".." / "x.json")


def test_module_has_no_forbidden_terms() -> None:
    import fan_agent_mvp.config as mod

    text = Path(mod.__file__).read_text(encoding="utf-8").lower()
    for term in ["n8n", "kling", "fairground", "solana foundation", "private key", "seed phrase"]:
        assert term not in text


def test_no_network_or_secret_imports() -> None:
    import fan_agent_mvp.config as mod

    text = Path(mod.__file__).read_text(encoding="utf-8")
    for term in ["import socket", "subprocess", "urllib", "requests"]:
        assert term not in text
    assert os.sep == "/"
