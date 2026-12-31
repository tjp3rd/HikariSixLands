"""Fail-closed registry of external lip sync and mouth-rendering components.

Loading the registry only reads a local JSON file. It never installs, runs or
downloads a component. A cleared component must name a written rights-ledger
record. rights_record_id is syntax-checked only here; it must be checked against
the private rights ledger before any Wave 1 execution path enables a component.

Pinned versions are exact numeric releases or release tags with at least three
and at most four numeric components, with an optional leading "v" and an
optional fixed prerelease or build suffix (for example 1.2.3, v1.2.3,
1.2.3-rc.1 or 1.2.3+build.4), or a full 40-character lowercase Git commit hash.
Partial versions, branches, arbitrary tags and floating suffixes are not pins;
use null until the exact version is known.
"""

from __future__ import annotations

import importlib.resources
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from animepipe.lipsync import _json_io as j

COMPONENT_KINDS = ("aligner", "viseme", "separator", "renderer", "plugin")
LICENSE_STATUSES = ("unreviewed", "cleared", "blocked")
DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "mvm_components.json"

_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ENV = re.compile(r"[a-z][a-z0-9_-]{0,63}")
# Existing rights-ledger identifiers include C1, M1a, G2-P and G2-in.
_RECORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_VERSION = re.compile(
    r"(?:v?[0-9]+(?:\.[0-9]+){2,3}(?:[-+][A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"
    r"|[0-9a-f]{40})"
)
_FLOATING_SUFFIXES = frozenset({"latest", "x", "main", "master", "head", "dev", "nightly", "snapshot"})
_EMPTY_RECORDS = frozenset(
    {
        "none",
        "null",
        "nil",
        "unknown",
        "unverified",
        "pending",
        "tbd",
        "todo",
        "n-a",
        "n.a",
        "na",
        "false",
        "0",
    }
)
# Compared after lowercasing and converting separators to single hyphens.
_RESTRICTED_LICENSES = frozenset(
    {
        "unknown",
        "unverified",
        "non-commercial",
        "research-only",
        "tbd",
        "noassertion",
        "no-assertion",
        "none",
    }
)

P = ParamSpec("P")
R = TypeVar("R")


class ComponentRegistryError(j.LipsyncDataError):
    """The component registry document is invalid."""


class ComponentUnavailableError(ComponentRegistryError):
    """A component cannot be used; reason is a stable machine-readable code."""

    def __init__(self, component_id: Any, reason: str, detail: str) -> None:
        self.component_id = component_id
        self.reason = reason
        super().__init__(f"Component {component_id!r} cannot be used: {detail}")


def _registry_errors(fn: Callable[P, R]) -> Callable[P, R]:
    @wraps(fn)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except ComponentRegistryError:
            raise
        except j.LipsyncDataError as exc:
            raise ComponentRegistryError(f"Component registry: {exc}") from exc

    return wrapped


@dataclass(frozen=True)
class Component:
    id: str
    kind: str
    version: str | None
    license: str
    install_env: str
    license_status: str = "unreviewed"
    rights_record_id: str | None = None
    enabled: bool = False
    notes: str = ""
    weights_license: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "version": self.version,
            "license": self.license,
            "weights_license": self.weights_license,
            "license_status": self.license_status,
            "rights_record_id": self.rights_record_id,
            "install_env": self.install_env,
            "enabled": self.enabled,
            "notes": self.notes,
        }


def _noncommercial(license_name: str) -> bool:
    low = unicodedata.normalize("NFKC", license_name).casefold()
    tokens = [token for token in re.split(r"[^\w]+|_", low) if token]
    normalized = "-".join(tokens)
    compact = "".join(tokens)
    return (
        normalized in _RESTRICTED_LICENSES
        or any(token in ("unknown", "unverified", "noassertion", "tbd") for token in tokens)
        or any(re.fullmatch(r"n[cd](?:[0-9]+)?", token) for token in tokens)
        or any(
            phrase in compact
            for phrase in (
                "noncommercial",
                "researchonly",
                "noderivatives",
                "noderivs",
            )
        )
    )


def _component(value: Any, where: str) -> Component:
    data = j.obj(
        value,
        where,
        ("id", "kind", "version", "license", "install_env"),
        ("weights_license", "license_status", "rights_record_id", "enabled", "notes"),
    )
    cid = j.identifier(data["id"], f"{where}.id", _ID)
    where = f"{where} ({cid})"
    kind = j.choice(data["kind"], f"{where}.kind", COMPONENT_KINDS)
    version = data["version"]
    if version is not None:
        version = j.string(version, f"{where}.version")
        suffix = re.split(r"[-+]", version, maxsplit=1)[1:]
        floating = any(
            part.lower() in _FLOATING_SUFFIXES
            for tail in suffix
            for part in re.split(r"[.-]", tail)
        )
        if not _VERSION.fullmatch(version) or floating:
            raise ComponentRegistryError(
                f"{where}.version: expected a pinned version with at least "
                "major.minor.patch, an exact release tag, a 40-character commit, or null; "
                f"got {version!r}"
            )
    license_name = j.string(data["license"], f"{where}.license")
    weights = j.string(
        data.get("weights_license", "unknown"), f"{where}.weights_license"
    )
    env = j.identifier(data["install_env"], f"{where}.install_env", _ENV)
    status = j.choice(
        data.get("license_status", "unreviewed"),
        f"{where}.license_status",
        LICENSE_STATUSES,
    )
    record = data.get("rights_record_id")
    if record is not None:
        record = j.identifier(record, f"{where}.rights_record_id", _RECORD)
        if record.lower() in _EMPTY_RECORDS:
            raise ComponentRegistryError(
                f"{where}.rights_record_id: {record!r} is not a rights-ledger record id"
            )
    if status == "cleared":
        if record is None:
            raise ComponentRegistryError(
                f"{where}: license_status 'cleared' requires a non-empty rights_record_id"
            )
        if version is None:
            raise ComponentRegistryError(
                f"{where}: license_status 'cleared' requires a pinned version"
            )
        for field_name, name in (
            ("license", license_name),
            ("weights_license", weights),
        ):
            if _noncommercial(name):
                raise ComponentRegistryError(
                    f"{where}: license_status 'cleared' conflicts with {field_name} {name!r}"
                )
    enabled = data.get("enabled", False)
    if type(enabled) is not bool:
        raise ComponentRegistryError(
            f"{where}.enabled: expected true or false, got {enabled!r}"
        )
    if enabled and status != "cleared":
        raise ComponentRegistryError(
            f"{where}: enabled component must have license_status 'cleared', got {status!r}"
        )
    notes = j.string(data.get("notes", ""), f"{where}.notes", empty=True)
    return Component(
        id=cid,
        kind=kind,
        version=version,
        license=license_name,
        install_env=env,
        license_status=status,
        rights_record_id=record,
        enabled=enabled,
        notes=notes,
        weights_license=weights,
    )


@dataclass(frozen=True, init=False)
class ComponentRegistry:
    """Immutable registry. Construct through the parsing and loading functions."""

    components: tuple[Component, ...]

    def __init__(
        self, components: tuple[Component, ...] | list[Component] = ()
    ) -> None:
        if not isinstance(components, (tuple, list)):
            raise ComponentRegistryError(
                "Component registry: components must be a list or tuple"
            )
        validated: list[Component] = []
        ids: set[str] = set()
        envs: dict[str, str] = {}
        for idx, item in enumerate(components):
            where = f"components[{idx}]"
            if not isinstance(item, Component):
                raise ComponentRegistryError(f"{where}: expected a Component")
            comp = _checked_component(item.to_dict(), where)
            if comp.id in ids:
                raise ComponentRegistryError(
                    f"{where}: duplicate component id {comp.id!r}"
                )
            ids.add(comp.id)
            if comp.install_env in envs:
                raise ComponentRegistryError(
                    f"{where}: install_env {comp.install_env!r} is shared by "
                    f"{envs[comp.install_env]!r} and {comp.id!r}; each component needs its own environment"
                )
            envs[comp.install_env] = comp.id
            validated.append(comp)
        object.__setattr__(self, "components", tuple(validated))

    def _get(self, component_id: str) -> Component:
        if isinstance(component_id, str):
            for comp in self.components:
                if comp.id == component_id:
                    return comp
        raise ComponentUnavailableError(
            component_id, "missing", "not present in the component registry"
        )

    def require(self, component_id: str) -> Component:
        """Return the component only if it is cleared, recorded, pinned and enabled."""
        comp = _checked_component(
            self._get(component_id).to_dict(), f"component {component_id!r}"
        )
        problem = _problem(comp)
        if problem is not None:
            raise ComponentUnavailableError(component_id, problem[0], problem[1])
        return comp

    def list_components(self, kind: str | None = None) -> tuple[dict[str, Any], ...]:
        """Return detached, JSON-serializable rows in configuration order for doctor checks."""
        if kind is not None:
            try:
                j.choice(kind, "kind", COMPONENT_KINDS)
            except j.LipsyncDataError as exc:
                raise ComponentRegistryError(str(exc)) from exc
        rows = []
        for comp in self.components:
            if kind is not None and comp.kind != kind:
                continue
            problem = _problem(comp)
            row = comp.to_dict()
            row["usable"] = problem is None
            row["unavailable_reason"] = None if problem is None else problem[0]
            rows.append(row)
        return tuple(rows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "components": [c.to_dict() for c in self.components],
        }


def _problem(comp: Component) -> tuple[str, str] | None:
    if comp.license_status == "blocked":
        return ("blocked", "its license status is blocked")
    if comp.license_status != "cleared":
        return ("unreviewed", "its license status is unreviewed")
    if not comp.rights_record_id:
        return ("unreviewed", "no rights-ledger record id is present")
    if comp.version is None:
        return ("unpinned", "no version is pinned")
    if not comp.enabled:
        return ("disabled", "it is disabled")
    return None


_checked_component = _registry_errors(_component)


@_registry_errors
def parse_component_registry(data: Any) -> ComponentRegistry:
    doc = j.document(data, "registry", ("components",))
    entries = j.array(doc["components"], "registry.components")
    return ComponentRegistry(
        tuple(
            _component(entry, f"registry.components[{idx}]")
            for idx, entry in enumerate(entries)
        )
    )


@_registry_errors
def parse_component_registry_json(text: str) -> ComponentRegistry:
    return parse_component_registry(j.parse_json(text))


@_registry_errors
def load_component_registry(
    path: str | Path | None = None, *, max_bytes: int = j.DEFAULT_MAX_BYTES
) -> ComponentRegistry:
    """Load the packaged registry or an explicitly supplied regular JSON file.

    With no path, only animepipe/lipsync/data/mvm_components.json is read.
    There is no fallback to the current directory or any other location.
    """
    location = (
        "animepipe/lipsync/data/mvm_components.json" if path is None else repr(str(path))
    )
    try:
        j.check_max_bytes(max_bytes)
        if path is not None:
            data = j.read_json(path, max_bytes=max_bytes)
        else:
            resource = importlib.resources.files("animepipe.lipsync").joinpath(
                "data", "mvm_components.json"
            )
            location = repr(str(resource))
            if isinstance(resource, Path):
                data = j.read_json(resource, max_bytes=max_bytes)
            else:
                # A package stored in a zip archive has no filesystem path.
                if not resource.is_file():
                    raise j.LipsyncDataError(
                        "mvm_components.json: cannot read file: packaged file is missing"
                    )
                with resource.open("rb") as stream:
                    data = j.read_stream_json(stream, resource.name, max_bytes)
        return parse_component_registry(data)
    except (j.LipsyncDataError, OSError, ImportError) as exc:
        raise ComponentRegistryError(
            f"Component registry {location}: {exc}. "
            "Fix this file or pass load_component_registry(path=<another file>) "
            "to load an explicit registry."
        ) from exc
