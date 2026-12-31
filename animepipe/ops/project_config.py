"""Layered project config loader with a hard $0 paid-spend ceiling.

ProjectConfig is a frozen dataclass of typed project settings. Unknown
top-level keys in a config document are kept in the sorted `extra` tuple of
(key, value) pairs, so project-specific metadata survives round trips while
every known setting stays strictly typed.

load_project_config(path) reads a UTF-8 JSON config file. The path itself and
every ancestor directory are checked with is_symlink() BEFORE any resolve(),
so a symlinked config file or directory is refused rather than followed. The
document must be a JSON object with no duplicate keys, and every known field
is type-checked.

validate_project_config(config) returns a sorted tuple of human-readable
issue strings (empty when valid). It enforces allow_paid is exactly False and
budget_usd_cap is exactly 0.0, plus range and type rules for every field.

resolve_effective_config(defaults, project_file=None, env_overrides=None,
cli_overrides=None) merges layers in the deterministic precedence
defaults < project_file < env_overrides < cli_overrides. project_file may be
a path, a mapping, or a ProjectConfig. Every layer is inspected BEFORE
merging, and ValueError is raised if any layer tries to set allow_paid to
anything other than False or budget_usd_cap to a positive value, even when a
later layer would override it.

serialize_project_config(config) renders deterministic JSON (sorted keys,
2-space indent, trailing newline).

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from animepipe.provider_defaults import KLING_PROVIDER

CONFIG_FORMAT = "animepipe-project-config"
LEGACY_BOOTSTRAP_FORMAT = "animepipe-project"
CONFIG_VERSION = 1
SUPPORTED_ROUTES: tuple[str, ...] = ("BlueprintRoute", "PuppetRoute")
ENV_PREFIX = "ANIMEPIPE_"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,127}$")
_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_DIMENSION = 16384
_MAX_WORKERS = 256

__all__ = [
    "CONFIG_FORMAT",
    "CONFIG_VERSION",
    "ENV_PREFIX",
    "LEGACY_BOOTSTRAP_FORMAT",
    "ProjectConfig",
    "ProjectConfigError",
    "SUPPORTED_ROUTES",
    "load_project_config",
    "resolve_effective_config",
    "serialize_project_config",
    "validate_project_config",
]


class ProjectConfigError(ValueError):
    """Raised when a project config file, layer, or setting is invalid."""


@dataclass(frozen=True)
class ProjectConfig:
    """Typed project settings. allow_paid is always False and budget_usd_cap is 0.0."""

    project_name: str = "animepipe_project"
    fps: int = 24
    width: int = 1920
    height: int = 1080
    default_route: str = "PuppetRoute"
    skin_provider: str = KLING_PROVIDER
    allow_paid: bool = False
    max_workers: int = 1
    budget_usd_cap: float = 0.0
    extra: tuple[tuple[str, Any], ...] = ()

    def extra_dict(self) -> dict[str, Any]:
        """Return the extra metadata as a plain dict (deep copy via JSON)."""
        return {k: json.loads(json.dumps(v, ensure_ascii=False)) for k, v in self.extra}

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow_paid": self.allow_paid,
            "budget_usd_cap": float(self.budget_usd_cap)
            if isinstance(self.budget_usd_cap, (int, float))
            and not isinstance(self.budget_usd_cap, bool)
            else self.budget_usd_cap,
            "default_route": self.default_route,
            "extra": self.extra_dict(),
            "format": CONFIG_FORMAT,
            "fps": self.fps,
            "height": self.height,
            "max_workers": self.max_workers,
            "project_name": self.project_name,
            "skin_provider": self.skin_provider,
            "version": CONFIG_VERSION,
            "width": self.width,
        }


_FIELDS: tuple[str, ...] = (
    "project_name",
    "fps",
    "width",
    "height",
    "default_route",
    "skin_provider",
    "allow_paid",
    "max_workers",
    "budget_usd_cap",
    "extra",
)
_META_KEYS = frozenset({"format", "version"})
_INT_FIELDS = frozenset({"fps", "width", "height", "max_workers"})
_ENV_NAMES = {ENV_PREFIX + f.upper(): f for f in _FIELDS}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _json_safe(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool)) or _is_int(value):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_json_safe(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _json_safe(v) for k, v in value.items())
    return False


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, tuple):
        if all(isinstance(p, tuple) and len(p) == 2 and isinstance(p[0], str) for p in value):
            return {k: _thaw(v) for k, v in value}
        return [_thaw(v) for v in value]
    return value


def _extra_pairs(value: Any, what: str) -> tuple[tuple[str, Any], ...]:
    if isinstance(value, Mapping):
        items = list(value.items())
    elif isinstance(value, tuple) and all(
        isinstance(p, tuple) and len(p) == 2 for p in value
    ):
        items = [(p[0], _thaw(p[1])) for p in value]
    else:
        raise ProjectConfigError(f"{what} must be a JSON object")
    out: dict[str, Any] = {}
    for k, v in items:
        if not isinstance(k, str) or not k:
            raise ProjectConfigError(f"{what} keys must be non-empty strings")
        if k in _FIELDS or k in _META_KEYS:
            raise ProjectConfigError(f"{what} key {k!r} collides with a reserved config key")
        if not _json_safe(v):
            raise ProjectConfigError(f"{what}.{k} must be a JSON-serializable value")
        out[k] = v
    return tuple(sorted(out.items()))


def _coerce_env_value(field: str, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if field in _INT_FIELDS:
        try:
            return int(text)
        except ValueError:
            return value
    if field == "budget_usd_cap":
        try:
            return float(text)
        except ValueError:
            return value
    if field == "allow_paid":
        low = text.lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
        return value
    if field == "extra":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value
    return value


def _normalize_bootstrap_aliases(doc: Mapping[str, Any], what: str) -> Mapping[str, Any]:
    """Map bootstrap aliases (route, nested resolution) onto config fields.

    The project bootstrap writes the config schema plus the aliases "route"
    and "resolution" {"width", "height"}. Older bootstrap files declare the
    legacy format "animepipe-project" and carry only the aliases. Aliases are
    folded into default_route / width / height and dropped, so they never leak
    into extra. An alias that contradicts the canonical field is refused.
    """
    if "route" not in doc and "resolution" not in doc:
        return doc
    out = dict(doc)
    if "route" in out:
        route = out.pop("route")
        if "default_route" in out and out["default_route"] != route:
            raise ProjectConfigError(
                f"{what} route {route!r} contradicts default_route {out['default_route']!r}"
            )
        out["default_route"] = route
    if "resolution" in out:
        res = out.pop("resolution")
        if not isinstance(res, Mapping) or set(res) != {"width", "height"}:
            raise ProjectConfigError(
                f"{what} resolution must be an object with exactly width and height"
            )
        for field in ("width", "height"):
            if field in out and out[field] != res[field]:
                raise ProjectConfigError(
                    f"{what} resolution.{field} {res[field]!r} contradicts {field} {out[field]!r}"
                )
            out[field] = res[field]
    return out


def _normalize_layer(layer: Any, what: str, *, env: bool = False) -> dict[str, Any]:
    """Turn a mapping into known-field overrides; unknown keys are folded into extra."""
    if not isinstance(layer, Mapping):
        raise ProjectConfigError(f"{what} must be a JSON object / mapping")
    known: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for raw_key, value in layer.items():
        if not isinstance(raw_key, str):
            raise ProjectConfigError(f"{what} keys must be strings")
        key = _ENV_NAMES.get(raw_key, raw_key) if env else raw_key
        if key in _META_KEYS:
            continue
        if env:
            value = _coerce_env_value(key, value)
        if key == "extra":
            for ek, ev in _extra_pairs(value, f"{what}.extra"):
                extra[ek] = ev
        elif key in _FIELDS:
            if key in known:
                raise ProjectConfigError(f"{what} sets {key!r} more than once")
            known[key] = value
        else:
            if not key:
                raise ProjectConfigError(f"{what} keys must be non-empty strings")
            if not _json_safe(value):
                raise ProjectConfigError(f"{what}.{key} must be a JSON-serializable value")
            extra[key] = value
    if extra:
        known["__extra_merge__"] = dict(extra)
    return known


def _check_ceiling(layer: Mapping[str, Any], what: str) -> None:
    if "allow_paid" in layer and layer["allow_paid"] is not False:
        raise ProjectConfigError(
            f"{what} attempts to enable paid spend (allow_paid must be false)"
        )
    if "budget_usd_cap" in layer:
        cap = layer["budget_usd_cap"]
        if not _is_number(cap) or not math.isfinite(float(cap)) or float(cap) != 0.0:
            raise ProjectConfigError(
                f"{what} attempts to set a non-zero paid budget (budget_usd_cap must be 0.0)"
            )


def _config_layer(config: ProjectConfig) -> dict[str, Any]:
    layer = {f: getattr(config, f) for f in _FIELDS if f != "extra"}
    if config.extra:
        layer["__extra_merge__"] = dict(config.extra)
    return layer


def _refuse_symlinks(path: Path, what: str) -> None:
    """Refuse the path or any ancestor that is a symlink, checked before resolve()."""
    if path.is_symlink():
        raise ProjectConfigError(f"refusing symlink {what}: {path.name!r}")
    for parent in path.parents:
        if parent.is_symlink():
            raise ProjectConfigError(f"refusing {what} under symlink directory: {parent.name!r}")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ProjectConfigError(f"duplicate key in project config: {k!r}")
        out[k] = v
    return out


def _reject_constant(name: str) -> Any:
    raise ProjectConfigError(f"project config contains non-finite number: {name}")


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def validate_project_config(config: Any) -> tuple[str, ...]:
    """Return sorted validation issues for a ProjectConfig (empty tuple when valid)."""
    if not isinstance(config, ProjectConfig):
        return ("config must be a ProjectConfig",)
    issues: list[str] = []
    name = config.project_name
    if not isinstance(name, str) or not _NAME_RE.match(name):
        issues.append(
            "project_name must be 1-128 chars of letters, digits, space, '_', '.' or '-'"
        )
    if not _is_int(config.fps) or not 1 <= config.fps <= 120:
        issues.append("fps must be an integer between 1 and 120")
    for field in ("width", "height"):
        value = getattr(config, field)
        if not _is_int(value) or not 2 <= value <= _MAX_DIMENSION or value % 2:
            issues.append(f"{field} must be an even integer between 2 and {_MAX_DIMENSION}")
    if config.default_route not in SUPPORTED_ROUTES:
        issues.append(f"default_route must be one of {', '.join(SUPPORTED_ROUTES)}")
    if not isinstance(config.skin_provider, str) or not _PROVIDER_RE.match(config.skin_provider):
        issues.append("skin_provider must be a lowercase identifier")
    if config.allow_paid is not False:
        issues.append("allow_paid must be false ($0 local only)")
    if not _is_int(config.max_workers) or not 1 <= config.max_workers <= _MAX_WORKERS:
        issues.append(f"max_workers must be an integer between 1 and {_MAX_WORKERS}")
    cap = config.budget_usd_cap
    if not _is_number(cap) or not math.isfinite(float(cap)) or float(cap) != 0.0:
        issues.append("budget_usd_cap must be 0.0 ($0 local only)")
    extra = config.extra
    if not isinstance(extra, tuple):
        issues.append("extra must be a tuple of (key, value) pairs")
    else:
        keys: list[str] = []
        for pair in extra:
            if not (isinstance(pair, tuple) and len(pair) == 2 and isinstance(pair[0], str)):
                issues.append("extra entries must be (str, value) pairs")
                break
            keys.append(pair[0])
        else:
            if keys != sorted(keys) or len(set(keys)) != len(keys):
                issues.append("extra keys must be unique and sorted")
            if any(k in _FIELDS or k in _META_KEYS or not k for k in keys):
                issues.append("extra keys must be non-empty and must not shadow config keys")
    return tuple(sorted(issues))


def _build(fields: Mapping[str, Any], what: str) -> ProjectConfig:
    data = dict(fields)
    extra = data.pop("__extra_merge__", None)
    try:
        config = ProjectConfig(**data)
    except TypeError as exc:
        raise ProjectConfigError(f"{what}: {exc}") from exc
    if extra:
        config = replace(config, extra=tuple(sorted(extra.items())))
    issues = validate_project_config(config)
    if issues:
        raise ProjectConfigError(f"{what} is invalid: " + "; ".join(issues))
    return config


# --------------------------------------------------------------------------- #
# Load
# --------------------------------------------------------------------------- #
def _read_project_config_layer(path: str | Path) -> dict[str, Any]:
    """Read a config file and return only the keys it sets explicitly."""
    if not isinstance(path, (str, Path)):
        raise ProjectConfigError("config path must be a string or Path")
    p = Path(path)
    _refuse_symlinks(p, "project config path")
    if not p.is_file():
        raise ProjectConfigError(f"project config file is missing or not a regular file: {p.name!r}")
    try:
        text = p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        raise ProjectConfigError(f"project config is not readable UTF-8: {p.name!r}") from exc
    try:
        doc = json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant
        )
    except json.JSONDecodeError as exc:
        raise ProjectConfigError(f"project config is not valid JSON: {p.name!r}") from exc
    if not isinstance(doc, dict):
        raise ProjectConfigError(f"project config must contain a JSON object: {p.name!r}")
    if "format" in doc and doc["format"] not in (CONFIG_FORMAT, LEGACY_BOOTSTRAP_FORMAT):
        raise ProjectConfigError(f"project config format must be {CONFIG_FORMAT!r}")
    if "version" in doc and (not _is_int(doc["version"]) or doc["version"] != CONFIG_VERSION):
        raise ProjectConfigError(f"project config version must be {CONFIG_VERSION}")
    doc = _normalize_bootstrap_aliases(doc, "project config")
    layer = _normalize_layer(doc, "project config")
    _check_ceiling(layer, "project config")
    return layer


def load_project_config(path: str | Path) -> ProjectConfig:
    """Load, strictly validate, and return a ProjectConfig from a UTF-8 JSON file.

    Keys absent from the file take the built-in ProjectConfig defaults.
    """
    return _build(_read_project_config_layer(path), "project config")


def serialize_project_config(config: ProjectConfig) -> str:
    """Render a valid ProjectConfig as deterministic JSON text."""
    issues = validate_project_config(config)
    if issues:
        raise ProjectConfigError("cannot serialize invalid config: " + "; ".join(issues))
    return json.dumps(config.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Layered resolution
# --------------------------------------------------------------------------- #
def _layer_from(value: Any, what: str, *, env: bool = False) -> dict[str, Any]:
    if isinstance(value, ProjectConfig):
        issues = validate_project_config(value)
        layer = _config_layer(value)
        _check_ceiling(layer, what)
        if issues:
            raise ProjectConfigError(f"{what} is invalid: " + "; ".join(issues))
        return layer
    if not env and isinstance(value, Mapping) and value.get("format") in (
        CONFIG_FORMAT,
        LEGACY_BOOTSTRAP_FORMAT,
    ):
        value = _normalize_bootstrap_aliases(value, what)
    layer = _normalize_layer(value, what, env=env)
    _check_ceiling(layer, what)
    return layer


def _file_layer(project_file: Any) -> dict[str, Any]:
    if isinstance(project_file, (str, Path)):
        # Only keys explicitly present in the file override lower layers.
        return _read_project_config_layer(project_file)
    return _layer_from(project_file, "project_file")


def resolve_effective_config(
    defaults: ProjectConfig | Mapping[str, Any] | None = None,
    project_file: str | Path | ProjectConfig | Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, Any] | None = None,
    cli_overrides: Mapping[str, Any] | ProjectConfig | None = None,
) -> ProjectConfig:
    """Merge config layers with precedence defaults < project_file < env < cli.

    Each layer may be partial. Unknown keys land in extra, and extra is merged
    key-by-key across layers. The $0 ceiling is enforced on every layer.
    """
    merged: dict[str, Any] = {}
    extra: dict[str, Any] = {}

    def apply(layer: Mapping[str, Any]) -> None:
        for k, v in layer.items():
            if k == "__extra_merge__":
                extra.update(v)
            else:
                merged[k] = v

    if defaults is not None:
        apply(_layer_from(defaults, "defaults"))
    if project_file is not None:
        apply(_file_layer(project_file))
    if env_overrides is not None:
        apply(_layer_from(env_overrides, "env_overrides", env=True))
    if cli_overrides is not None:
        apply(_layer_from(cli_overrides, "cli_overrides"))
    if extra:
        merged["__extra_merge__"] = extra
    return _build(merged, "effective config")
