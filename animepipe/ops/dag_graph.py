"""Pure-text Mermaid and DOT pipeline DAG visualizer.

PipelineGraph holds DagNode and DagEdge records and validates, on
construction, that node ids are unique, that every edge endpoint names an
existing node (no dangling edges), that no edge is duplicated, and that the
graph is acyclic. topological_order() returns a deterministic topological
ordering (ties broken by node position).

build_sequence_dag(sequence_spec_or_shots, ...) deterministically builds the
canonical animepipe per-shot pipeline DAG:

    BeatSheet -> ShotContract -> AssetPack -> PuppetRoute/BlueprintRoute
      -> ControlPass/HeroFrame -> Skinning -> PostRecipe -> ValidationGate
      -> Keeper

PuppetRoute shots continue through ControlPass; BlueprintRoute shots continue
through HeroFrame. When a shot declares no route, both branches are drawn.
An optional shared BeatSheet node feeds every shot, and consecutive
ShotContract nodes are linked in playback order when link_shots is true.

render_mermaid_dag(graph, direction="LR") renders a Mermaid flowchart and
render_dot_dag(graph, rankdir="LR") renders a Graphviz digraph. Both escape
labels and give colliding or unsafe ids stable generated identifiers.

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

__all__ = [
    "CANONICAL_STAGES",
    "DEFAULT_ROUTE",
    "DagEdge",
    "DagGraphError",
    "DagNode",
    "NODE_STATUSES",
    "PipelineGraph",
    "ROUTE_STAGES",
    "build_sequence_dag",
    "render_dot_dag",
    "render_mermaid_dag",
]

CANONICAL_STAGES: tuple[str, ...] = (
    "BeatSheet",
    "ShotContract",
    "AssetPack",
    "PuppetRoute",
    "BlueprintRoute",
    "ControlPass",
    "HeroFrame",
    "Skinning",
    "PostRecipe",
    "ValidationGate",
    "Keeper",
)
ROUTE_STAGES: tuple[str, ...] = ("PuppetRoute", "BlueprintRoute")
DEFAULT_ROUTE = "auto"
NODE_STATUSES: tuple[str, ...] = ("pending", "ready", "running", "passed", "failed", "skipped")

_DIRECTIONS: tuple[str, ...] = ("LR", "RL", "TB", "BT", "TD")
_DOT_RANKDIRS: tuple[str, ...] = ("LR", "RL", "TB", "BT")
_SAFE_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOT_RESERVED = frozenset({"node", "edge", "graph", "digraph", "subgraph", "strict"})
_STAGE_SLUGS: dict[str, str] = {
    "BeatSheet": "beat_sheet",
    "ShotContract": "shot_contract",
    "AssetPack": "asset_pack",
    "PuppetRoute": "puppet_route",
    "BlueprintRoute": "blueprint_route",
    "ControlPass": "control_pass",
    "HeroFrame": "hero_frame",
    "Skinning": "skinning",
    "PostRecipe": "post_recipe",
    "ValidationGate": "validation_gate",
    "Keeper": "keeper",
}
_ROUTE_BRANCH: dict[str, str] = {"PuppetRoute": "ControlPass", "BlueprintRoute": "HeroFrame"}
_MERMAID_STATUS_STYLES: dict[str, str] = {
    "ready": "fill:#e8f0fe,stroke:#1a73e8",
    "running": "fill:#fff4ce,stroke:#b8860b",
    "passed": "fill:#e6f4ea,stroke:#188038",
    "failed": "fill:#fce8e6,stroke:#c5221f",
    "skipped": "fill:#f1f3f4,stroke:#80868b,stroke-dasharray: 4 2",
}
_DOT_STATUS_COLORS: dict[str, str] = {
    "ready": "#e8f0fe",
    "running": "#fff4ce",
    "passed": "#e6f4ea",
    "failed": "#fce8e6",
    "skipped": "#f1f3f4",
}


class DagGraphError(ValueError):
    """Raised when a DAG node, edge, graph, or sequence input is invalid."""


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _text(value: Any, what: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise DagGraphError(f"{what} must be a string")
    if not allow_empty and not value.strip():
        raise DagGraphError(f"{what} must be a non-empty string")
    if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in value) or "\x7f" in value:
        raise DagGraphError(f"{what} must not contain control characters")
    return value


def _freeze_metadata(value: Any, what: str) -> Mapping[str, Any]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise DagGraphError(f"{what} must be a mapping")
    out: dict[str, Any] = {}
    for key in sorted(value, key=str):
        if not isinstance(key, str) or not key:
            raise DagGraphError(f"{what} keys must be non-empty strings")
        item = value[key]
        if item is not None and not isinstance(item, (str, int, float, bool)):
            raise DagGraphError(f"{what}[{key!r}] must be a string, number, boolean, or null")
        if isinstance(item, float) and (item != item or item in (float("inf"), float("-inf"))):
            raise DagGraphError(f"{what}[{key!r}] must be a finite number")
        out[key] = item
    return MappingProxyType(out)


def _coerce_node(value: Any, what: str) -> DagNode:
    if isinstance(value, DagNode):
        return value
    if isinstance(value, Mapping):
        try:
            return DagNode(
                node_id=value["node_id"],
                label=value.get("label", value["node_id"]),
                stage=value.get("stage", ""),
                status=value.get("status", "pending"),
                metadata=value.get("metadata", {}),
            )
        except KeyError as exc:
            raise DagGraphError(f"{what} is missing 'node_id'") from exc
    raise DagGraphError(f"{what} must be a DagNode or mapping")


def _coerce_edge(value: Any, what: str) -> DagEdge:
    if isinstance(value, DagEdge):
        return value
    if isinstance(value, Mapping):
        try:
            return DagEdge(
                source=value["source"],
                target=value["target"],
                label=value.get("label", ""),
            )
        except KeyError as exc:
            raise DagGraphError(f"{what} is missing 'source' or 'target'") from exc
    raise DagGraphError(f"{what} must be a DagEdge or mapping")


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DagNode:
    """One pipeline step. metadata is stored as a read-only, key-sorted mapping."""

    node_id: str
    label: str
    stage: str
    status: str = "pending"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text(self.node_id, "node_id")
        if any(ch.isspace() for ch in self.node_id):
            raise DagGraphError(f"node_id must not contain whitespace: {self.node_id!r}")
        _text(self.label, "label")
        _text(self.stage, "stage", allow_empty=True)
        if self.status not in NODE_STATUSES:
            raise DagGraphError(f"status must be one of {', '.join(NODE_STATUSES)}: {self.status!r}")
        object.__setattr__(self, "metadata", _freeze_metadata(self.metadata, "metadata"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "metadata": dict(self.metadata),
            "node_id": self.node_id,
            "stage": self.stage,
            "status": self.status,
        }


@dataclass(frozen=True)
class DagEdge:
    """A directed dependency from source to target, with an optional label."""

    source: str
    target: str
    label: str = ""

    def __post_init__(self) -> None:
        _text(self.source, "edge source")
        _text(self.target, "edge target")
        _text(self.label, "edge label", allow_empty=True)

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "source": self.source, "target": self.target}


@dataclass(frozen=True)
class PipelineGraph:
    """A validated directed acyclic pipeline graph."""

    graph_id: str
    nodes: tuple[DagNode, ...]
    edges: tuple[DagEdge, ...] = ()

    def __post_init__(self) -> None:
        _text(self.graph_id, "graph_id")
        if isinstance(self.nodes, (str, bytes)) or not isinstance(self.nodes, Iterable):
            raise DagGraphError("nodes must be an iterable of DagNode")
        if isinstance(self.edges, (str, bytes)) or not isinstance(self.edges, Iterable):
            raise DagGraphError("edges must be an iterable of DagEdge")
        nodes = tuple(_coerce_node(n, f"nodes[{i}]") for i, n in enumerate(self.nodes))
        edges = tuple(_coerce_edge(e, f"edges[{i}]") for i, e in enumerate(self.edges))
        object.__setattr__(self, "nodes", nodes)
        object.__setattr__(self, "edges", edges)
        seen: set[str] = set()
        for node in nodes:
            if node.node_id in seen:
                raise DagGraphError(f"duplicate node_id: {node.node_id!r}")
            seen.add(node.node_id)
        pairs: set[tuple[str, str]] = set()
        for edge in edges:
            if edge.source not in seen:
                raise DagGraphError(f"dangling edge: source {edge.source!r} is not a node")
            if edge.target not in seen:
                raise DagGraphError(f"dangling edge: target {edge.target!r} is not a node")
            if edge.source == edge.target:
                raise DagGraphError(f"cycle detected: self-loop on {edge.source!r}")
            key = (edge.source, edge.target)
            if key in pairs:
                raise DagGraphError(f"duplicate edge: {edge.source!r} -> {edge.target!r}")
            pairs.add(key)
        self._topological_order()

    def _topological_order(self) -> tuple[str, ...]:
        position = {n.node_id: i for i, n in enumerate(self.nodes)}
        indegree = {n.node_id: 0 for n in self.nodes}
        succ: dict[str, list[str]] = {n.node_id: [] for n in self.nodes}
        for e in self.edges:
            succ[e.source].append(e.target)
            indegree[e.target] += 1
        ready = sorted((n for n in indegree if indegree[n] == 0), key=lambda n: position[n])
        order: list[str] = []
        while ready:
            current = ready.pop(0)
            order.append(current)
            for nxt in succ[current]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    ready.append(nxt)
            ready.sort(key=lambda n: position[n])
        if len(order) != len(self.nodes):
            done = set(order)
            stuck = sorted((n for n in indegree if n not in done), key=lambda n: position[n])
            raise DagGraphError("cycle detected involving: " + ", ".join(repr(s) for s in stuck))
        return tuple(order)

    def topological_order(self) -> tuple[str, ...]:
        """Return node ids in a deterministic topological order."""
        return self._topological_order()

    def node_ids(self) -> tuple[str, ...]:
        return tuple(n.node_id for n in self.nodes)

    def node(self, node_id: str) -> DagNode:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        raise DagGraphError(f"unknown node_id: {node_id!r}")

    def with_status(self, statuses: Mapping[str, str]) -> PipelineGraph:
        """Return a copy with node statuses replaced by node_id (mapping keys)."""
        if not isinstance(statuses, Mapping):
            raise DagGraphError("statuses must be a mapping of node_id to status")
        known = set(self.node_ids())
        for key in statuses:
            if key not in known:
                raise DagGraphError(f"statuses key {key!r} is not a node")
        nodes = tuple(
            DagNode(
                node_id=n.node_id,
                label=n.label,
                stage=n.stage,
                status=statuses.get(n.node_id, n.status),
                metadata=n.metadata,
            )
            for n in self.nodes
        )
        return PipelineGraph(graph_id=self.graph_id, nodes=nodes, edges=self.edges)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edges": [e.to_dict() for e in self.edges],
            "graph_id": self.graph_id,
            "nodes": [n.to_dict() for n in self.nodes],
            "topological_order": list(self.topological_order()),
        }

    def to_json(self) -> str:
        """Deterministic JSON (sorted keys, 2-space indent, trailing newline)."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Sequence DAG builder
# --------------------------------------------------------------------------- #
def _shot_from_item(item: Any, index: int) -> tuple[str, str | None, str | None]:
    what = f"shots[{index}]"
    if isinstance(item, str):
        return _text(item, f"{what} shot_id"), None, None
    if isinstance(item, Mapping):
        sid = item.get("shot_id")
        if not isinstance(sid, str) or not sid.strip():
            raise DagGraphError(f"{what} must have a non-empty 'shot_id'")
        _text(sid, f"{what}.shot_id")
        if any(ch in "\n\r\t" for ch in sid):
            raise DagGraphError(f"{what}.shot_id must be a single line")
        route = item.get("route")
        if route is not None and route not in ROUTE_STAGES:
            raise DagGraphError(f"{what}.route must be PuppetRoute or BlueprintRoute: {route!r}")
        status = item.get("status")
        if status is not None and status not in NODE_STATUSES:
            raise DagGraphError(f"{what}.status must be one of {', '.join(NODE_STATUSES)}")
        return sid, route, status
    raise DagGraphError(f"{what} must be a shot_id string or a mapping")


def _shots_from_beats(beat_sheet: Any) -> list[str]:
    if not isinstance(beat_sheet, Mapping):
        raise DagGraphError("beat_sheet must be a mapping")
    beats = beat_sheet.get("beats")
    if isinstance(beats, (str, bytes)) or not isinstance(beats, Sequence) or not beats:
        raise DagGraphError("BeatSheet must have a non-empty 'beats' list")
    out: list[str] = []
    seen: set[str] = set()
    for i, beat in enumerate(beats):
        if not isinstance(beat, Mapping):
            raise DagGraphError(f"beats[{i}] must be a mapping")
        sid = beat.get("shot_id")
        if not isinstance(sid, str) or not sid.strip():
            raise DagGraphError(f"beats[{i}] must have a non-empty 'shot_id'")
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


def _extract_shots(
    spec: Any,
) -> tuple[str | None, list[tuple[str, str | None, str | None]], bool]:
    """Return (graph id hint, shot tuples, beat sheet present)."""
    hint: str | None = None
    beat_present = False
    raw: Any
    if isinstance(spec, str):
        raw = [spec]
    elif isinstance(spec, Mapping):
        if "beat_sheet" in spec or "contracts" in spec:
            beat_present = "beat_sheet" in spec
            if beat_present:
                bs = spec["beat_sheet"]
                if not isinstance(bs, Mapping):
                    raise DagGraphError("beat_sheet must be a mapping")
                if isinstance(bs.get("beat_sheet_id"), str):
                    hint = bs["beat_sheet_id"]
            if "contracts" in spec:
                raw = spec["contracts"]
            elif "shots" in spec:
                raw = spec["shots"]
            elif beat_present:
                raw = _shots_from_beats(spec["beat_sheet"])
            else:
                raise DagGraphError("combined spec needs 'contracts', 'shots', or 'beat_sheet'")
        elif "beats" in spec and "shots" not in spec:
            beat_present = True
            if isinstance(spec.get("beat_sheet_id"), str):
                hint = spec["beat_sheet_id"]
            raw = _shots_from_beats(spec)
        elif "shots" in spec:
            raw = spec["shots"]
            if isinstance(spec.get("sequence_id"), str):
                hint = spec["sequence_id"]
        elif "shot_id" in spec:
            raw = [spec]
        else:
            raise DagGraphError(
                "sequence spec must be a SequenceContract, BeatSheet, ShotContract, or shot list"
            )
    elif isinstance(spec, Sequence):
        raw = list(spec)
    else:
        raise DagGraphError("sequence spec must be a mapping, a sequence of shots, or a shot_id")
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise DagGraphError("shots must be a list of shots")
    if not raw:
        raise DagGraphError("at least one shot is required")
    shots = [_shot_from_item(item, i) for i, item in enumerate(raw)]
    seen: set[str] = set()
    for sid, _, _ in shots:
        if sid in seen:
            raise DagGraphError(f"duplicate shot_id: {sid!r}")
        seen.add(sid)
    return hint, shots, beat_present


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")
    return slug or "shot"


def build_sequence_dag(
    sequence_spec_or_shots: Any,
    *,
    graph_id: str | None = None,
    default_route: str = DEFAULT_ROUTE,
    include_beat_sheet: bool | None = None,
    link_shots: bool = True,
    statuses: Mapping[str, str] | None = None,
) -> PipelineGraph:
    """Build the canonical animepipe pipeline DAG for a shot or sequence.

    sequence_spec_or_shots may be a shot_id string, a ShotContract mapping, a
    SequenceContract mapping ({"sequence_id", "shots": [...]}), a BeatSheet
    mapping ({"beat_sheet_id", "beats": [...]}), a combined mapping
    ({"beat_sheet": ..., "contracts": [...]}), or a list of shot_id strings or
    shot mappings ({"shot_id", optional "route", optional "status"}). Shot
    order is preserved as given (BeatSheet beats keep first-appearance order).

    default_route is "auto" (use each shot's route, or draw both branches when
    a shot has none), "PuppetRoute", or "BlueprintRoute". include_beat_sheet
    defaults to true when the input carries a BeatSheet, otherwise false.
    statuses optionally maps node ids to statuses.
    """
    if default_route not in (DEFAULT_ROUTE, *ROUTE_STAGES):
        raise DagGraphError(
            f"default_route must be 'auto', PuppetRoute, or BlueprintRoute: {default_route!r}"
        )
    hint, shots, beat_present = _extract_shots(sequence_spec_or_shots)
    if include_beat_sheet is None:
        include_beat_sheet = beat_present
    if not isinstance(include_beat_sheet, bool) or not isinstance(link_shots, bool):
        raise DagGraphError("include_beat_sheet and link_shots must be booleans")
    gid = graph_id if graph_id is not None else (hint or "animepipe_sequence")
    _text(gid, "graph_id")

    nodes: list[DagNode] = []
    edges: list[DagEdge] = []
    used_ids: set[str] = set()

    def fresh(base: str) -> str:
        candidate = base
        k = 2
        while candidate in used_ids:
            candidate = f"{base}_{k}"
            k += 1
        used_ids.add(candidate)
        return candidate

    beat_id: str | None = None
    if include_beat_sheet:
        beat_id = fresh("beat_sheet")
        nodes.append(DagNode(node_id=beat_id, label="BeatSheet", stage="BeatSheet"))

    previous_contract: str | None = None
    for shot_index, (sid, route, status) in enumerate(shots):
        prefix = f"s{shot_index + 1}_{_slug(sid)}"
        if route is None:
            routes = list(ROUTE_STAGES) if default_route == DEFAULT_ROUTE else [default_route]
        else:
            routes = [route]
        shot_status = status or "pending"
        shot_nodes: dict[str, str] = {}

        def add(stage: str) -> str:
            nid = fresh(f"{prefix}_{_STAGE_SLUGS[stage]}")
            nodes.append(
                DagNode(
                    node_id=nid,
                    label=f"{stage}: {sid}",
                    stage=stage,
                    status=shot_status,
                    metadata={"shot_id": sid},
                )
            )
            shot_nodes[stage] = nid
            return nid

        contract = add("ShotContract")
        assets = add("AssetPack")
        edges.append(DagEdge(contract, assets))
        if beat_id is not None:
            edges.append(DagEdge(beat_id, contract))
        if link_shots and previous_contract is not None:
            edges.append(DagEdge(previous_contract, contract, "next"))
        previous_contract = contract
        for r in routes:
            add(r)
            add(_ROUTE_BRANCH[r])
        skinning = add("Skinning")
        for r in routes:
            route_node = shot_nodes[r]
            branch = shot_nodes[_ROUTE_BRANCH[r]]
            edges.append(DagEdge(assets, route_node))
            edges.append(DagEdge(route_node, branch))
            edges.append(DagEdge(branch, skinning))
        post = add("PostRecipe")
        gate = add("ValidationGate")
        keeper = add("Keeper")
        edges.append(DagEdge(skinning, post))
        edges.append(DagEdge(post, gate))
        edges.append(DagEdge(gate, keeper))

    graph = PipelineGraph(graph_id=gid, nodes=tuple(nodes), edges=tuple(edges))
    if statuses is not None:
        graph = graph.with_status(statuses)
    return graph


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _render_ids(graph: PipelineGraph, *, dot: bool) -> dict[str, str]:
    out: dict[str, str] = {}
    used: set[str] = set()
    for i, node in enumerate(graph.nodes):
        nid = node.node_id
        ok = bool(_SAFE_ID_RE.match(nid)) and not (dot and nid.lower() in _DOT_RESERVED)
        base = nid if ok else f"n{i}_{_slug(nid)}"
        if not _SAFE_ID_RE.match(base) or (dot and base.lower() in _DOT_RESERVED):
            base = f"n{i}_{base}"
        candidate = base
        k = 2
        while candidate in used:
            candidate = f"{base}_{k}"
            k += 1
        used.add(candidate)
        out[nid] = candidate
    return out


def _clean_label(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")


def _escape_mermaid(text: str) -> str:
    out = _clean_label(text)
    replacements = (
        ("#", "#35;"),
        ('"', "#quot;"),
        ("<", "#lt;"),
        (">", "#gt;"),
        ("|", "#124;"),
        ("&", "#38;"),
        (chr(96), "#96;"),
        ("[", "#91;"),
        ("]", "#93;"),
        ("{", "#123;"),
        ("}", "#125;"),
        ("(", "#40;"),
        (")", "#41;"),
        ("\n", "<br/>"),
    )
    for old, new in replacements:
        out = out.replace(old, new)
    return out


def _escape_dot(text: str) -> str:
    out = _clean_label(text)
    out = out.replace("\\", "\\\\").replace('"', '\\"')
    return out.replace("\n", "\\n")


def _node_label(node: DagNode) -> str:
    if node.status != "pending":
        return f"{node.label} [{node.status}]"
    return node.label


def _ordered_edges(graph: PipelineGraph) -> list[DagEdge]:
    position = {n.node_id: i for i, n in enumerate(graph.nodes)}
    return sorted(graph.edges, key=lambda e: (position[e.source], position[e.target], e.label))


def render_mermaid_dag(graph: PipelineGraph, direction: str = "LR") -> str:
    """Render graph as Mermaid flowchart text (trailing newline)."""
    if not isinstance(graph, PipelineGraph):
        raise DagGraphError("graph must be a PipelineGraph")
    if direction not in _DIRECTIONS:
        raise DagGraphError(f"direction must be one of {', '.join(_DIRECTIONS)}: {direction!r}")
    ids = _render_ids(graph, dot=False)
    lines = [f"flowchart {direction}"]
    for node in graph.nodes:
        lines.append(f'    {ids[node.node_id]}["{_escape_mermaid(_node_label(node))}"]')
    for edge in _ordered_edges(graph):
        src, dst = ids[edge.source], ids[edge.target]
        if edge.label:
            lines.append(f'    {src} -->|"{_escape_mermaid(edge.label)}"| {dst}')
        else:
            lines.append(f"    {src} --> {dst}")
    styled = sorted({n.status for n in graph.nodes if n.status in _MERMAID_STATUS_STYLES})
    for status in styled:
        lines.append(f"    classDef {status} {_MERMAID_STATUS_STYLES[status]}")
    for node in graph.nodes:
        if node.status in _MERMAID_STATUS_STYLES:
            lines.append(f"    class {ids[node.node_id]} {node.status}")
    return "\n".join(lines) + "\n"


def render_dot_dag(graph: PipelineGraph, rankdir: str = "LR") -> str:
    """Render graph as Graphviz digraph DOT text (trailing newline)."""
    if not isinstance(graph, PipelineGraph):
        raise DagGraphError("graph must be a PipelineGraph")
    if rankdir not in _DOT_RANKDIRS:
        raise DagGraphError(f"rankdir must be one of {', '.join(_DOT_RANKDIRS)}: {rankdir!r}")
    ids = _render_ids(graph, dot=True)
    name = graph.graph_id if _SAFE_ID_RE.match(graph.graph_id) else "animepipe_dag"
    if name.lower() in _DOT_RESERVED:
        name = f"{name}_graph"
    lines = [
        f'digraph "{_escape_dot(name)}" {{',
        f"    rankdir={rankdir};",
        "    node [shape=box];",
    ]
    for node in graph.nodes:
        attrs = [f'label="{_escape_dot(_node_label(node))}"']
        if node.status in _DOT_STATUS_COLORS:
            attrs.append('style="filled"')
            attrs.append(f'fillcolor="{_DOT_STATUS_COLORS[node.status]}"')
        lines.append(f'    "{ids[node.node_id]}" [{", ".join(attrs)}];')
    for edge in _ordered_edges(graph):
        suffix = f' [label="{_escape_dot(edge.label)}"]' if edge.label else ""
        lines.append(f'    "{ids[edge.source]}" -> "{ids[edge.target]}"{suffix};')
    lines.append("}")
    return "\n".join(lines) + "\n"
