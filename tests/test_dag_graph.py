"""Offline tests for ops/dag_graph.py (Wave 7 Slice 4).

All fixtures are synthetic; 100% offline and deterministic.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.dag_graph as dg
from animepipe.ops.dag_graph import (
    DagEdge,
    DagGraphError,
    DagNode,
    PipelineGraph,
    build_sequence_dag,
    render_dot_dag,
    render_mermaid_dag,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"

PUPPET_CHAIN = [
    "ShotContract",
    "AssetPack",
    "PuppetRoute",
    "ControlPass",
    "Skinning",
    "PostRecipe",
    "ValidationGate",
    "Keeper",
]
BLUEPRINT_CHAIN = [
    "ShotContract",
    "AssetPack",
    "BlueprintRoute",
    "HeroFrame",
    "Skinning",
    "PostRecipe",
    "ValidationGate",
    "Keeper",
]


def _n(node_id: str, **kw: Any) -> DagNode:
    return DagNode(node_id=node_id, label=kw.pop("label", node_id), stage=kw.pop("stage", ""), **kw)


def _stages(graph: PipelineGraph) -> list[str]:
    return [n.stage for n in graph.nodes]


def _pairs(graph: PipelineGraph) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in graph.edges}


def _shot_stages(graph: PipelineGraph, shot_id: str) -> list[str]:
    return [n.stage for n in graph.nodes if n.metadata.get("shot_id") == shot_id]


# --------------------------------------------------------------------------- #
# Exports and records
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in (
        "DagNode",
        "DagEdge",
        "PipelineGraph",
        "build_sequence_dag",
        "render_mermaid_dag",
        "render_dot_dag",
    ):
        assert name in dg.__all__
        assert hasattr(dg, name)
    assert dg.__all__ == sorted(dg.__all__)


def test_records_are_frozen() -> None:
    node = _n("a")
    edge = DagEdge("a", "b")
    graph = PipelineGraph("g", (node, _n("b")), (edge,))
    for obj, attr in ((node, "label"), (edge, "label"), (graph, "graph_id")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(obj, attr, "x")


def test_node_metadata_is_read_only_and_sorted() -> None:
    node = _n("a", metadata={"z": 1, "a": "x"})
    assert list(node.metadata) == ["a", "z"]
    with pytest.raises(TypeError):
        node.metadata["b"] = 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"node_id": ""},
        {"node_id": "  "},
        {"node_id": "a b"},
        {"node_id": 3},
        {"label": ""},
        {"status": "done"},
        {"metadata": ["x"]},
        {"metadata": {"": 1}},
        {"metadata": {"k": [1]}},
        {"metadata": {"k": float("nan")}},
        {"label": "bad\x00"},
    ],
)
def test_node_validation(kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {"node_id": "a", "label": "A", "stage": "S"}
    base.update(kwargs)
    with pytest.raises(DagGraphError):
        DagNode(**base)


def test_edge_validation() -> None:
    with pytest.raises(DagGraphError):
        DagEdge("", "b")
    with pytest.raises(DagGraphError):
        DagEdge("a", "b", label=None)


# --------------------------------------------------------------------------- #
# Graph validation: cycles, dangling edges, duplicates
# --------------------------------------------------------------------------- #
def test_graph_rejects_dangling_source_and_target() -> None:
    with pytest.raises(DagGraphError, match="dangling edge: source"):
        PipelineGraph("g", (_n("a"),), (DagEdge("missing", "a"),))
    with pytest.raises(DagGraphError, match="dangling edge: target"):
        PipelineGraph("g", (_n("a"),), (DagEdge("a", "missing"),))


def test_graph_rejects_self_loop_and_cycles() -> None:
    with pytest.raises(DagGraphError, match="self-loop"):
        PipelineGraph("g", (_n("a"),), (DagEdge("a", "a"),))
    nodes = (_n("a"), _n("b"), _n("c"))
    with pytest.raises(DagGraphError, match="cycle detected"):
        PipelineGraph("g", nodes, (DagEdge("a", "b"), DagEdge("b", "c"), DagEdge("c", "a")))
    with pytest.raises(DagGraphError, match="cycle detected"):
        PipelineGraph("g", nodes, (DagEdge("a", "b"), DagEdge("b", "a")))


def test_graph_rejects_duplicate_nodes_and_edges() -> None:
    with pytest.raises(DagGraphError, match="duplicate node_id"):
        PipelineGraph("g", (_n("a"), _n("a")))
    with pytest.raises(DagGraphError, match="duplicate edge"):
        PipelineGraph("g", (_n("a"), _n("b")), (DagEdge("a", "b"), DagEdge("a", "b", "x")))


def test_graph_accepts_mapping_records_and_lists() -> None:
    graph = PipelineGraph(
        "g",
        [{"node_id": "a", "stage": "S"}, {"node_id": "b"}],
        [{"source": "a", "target": "b", "label": "go"}],
    )
    assert graph.nodes[0] == DagNode("a", "a", "S")
    assert graph.edges == (DagEdge("a", "b", "go"),)
    with pytest.raises(DagGraphError):
        PipelineGraph("g", [{"label": "no id"}])
    with pytest.raises(DagGraphError):
        PipelineGraph("g", (_n("a"),), [{"source": "a"}])
    with pytest.raises(DagGraphError):
        PipelineGraph("", (_n("a"),))
    with pytest.raises(DagGraphError):
        PipelineGraph("g", "abc")


def test_topological_order_is_deterministic_and_respects_edges() -> None:
    nodes = (_n("c"), _n("a"), _n("b"), _n("d"))
    edges = (DagEdge("a", "b"), DagEdge("c", "b"), DagEdge("b", "d"))
    g1 = PipelineGraph("g", nodes, edges)
    g2 = PipelineGraph("g", nodes, tuple(reversed(edges)))
    assert g1.topological_order() == ("c", "a", "b", "d")
    assert g1.topological_order() == g2.topological_order()
    pos = {n: i for i, n in enumerate(g1.topological_order())}
    for e in edges:
        assert pos[e.source] < pos[e.target]


def test_empty_graph_and_lookup() -> None:
    g = PipelineGraph("empty", ())
    assert g.topological_order() == ()
    assert render_mermaid_dag(g) == "flowchart LR\n"
    assert g.node_ids() == ()
    with pytest.raises(DagGraphError):
        g.node("nope")


def test_with_status_and_serialization() -> None:
    g = PipelineGraph("g", (_n("a"), _n("b")), (DagEdge("a", "b"),))
    g2 = g.with_status({"b": "passed"})
    assert g.node("b").status == "pending"
    assert g2.node("b").status == "passed"
    with pytest.raises(DagGraphError):
        g.with_status({"zz": "passed"})
    with pytest.raises(DagGraphError):
        g.with_status({"a": "bogus"})
    doc = json.loads(g2.to_json())
    assert doc["topological_order"] == ["a", "b"]
    assert doc["nodes"][1]["status"] == "passed"
    assert g2.to_json() == g2.to_json()
    assert g2.to_json().endswith("\n")


# --------------------------------------------------------------------------- #
# build_sequence_dag
# --------------------------------------------------------------------------- #
def test_single_shot_puppet_chain() -> None:
    g = build_sequence_dag({"shot_id": "shot_a", "route": "PuppetRoute"})
    assert _stages(g) == PUPPET_CHAIN
    assert g.graph_id == "animepipe_sequence"
    ids = g.node_ids()
    assert _pairs(g) == set(zip(ids, ids[1:], strict=False))
    assert all(n.metadata["shot_id"] == "shot_a" for n in g.nodes)
    assert g.topological_order() == ids


def test_single_shot_blueprint_chain_from_string() -> None:
    g = build_sequence_dag("shot_b", default_route="BlueprintRoute")
    assert _stages(g) == BLUEPRINT_CHAIN


def test_shot_without_route_draws_both_branches() -> None:
    g = build_sequence_dag("shot_c")
    stages = _stages(g)
    assert stages.count("PuppetRoute") == 1 and stages.count("BlueprintRoute") == 1
    assert "ControlPass" in stages and "HeroFrame" in stages
    by_stage = {n.stage: n.node_id for n in g.nodes}
    pairs = _pairs(g)
    assert (by_stage["AssetPack"], by_stage["PuppetRoute"]) in pairs
    assert (by_stage["AssetPack"], by_stage["BlueprintRoute"]) in pairs
    assert (by_stage["ControlPass"], by_stage["Skinning"]) in pairs
    assert (by_stage["HeroFrame"], by_stage["Skinning"]) in pairs


def test_multi_shot_sequence_contract_order_and_links() -> None:
    spec = {
        "sequence_id": "seq_01",
        "fps": 24,
        "shots": [
            {"shot_id": "s2", "contract_path": "s2.json"},
            {"shot_id": "s1", "contract_path": "s1.json"},
            {"shot_id": "s3", "contract_path": "s3.json"},
        ],
    }
    g = build_sequence_dag(spec)
    assert g.graph_id == "seq_01"
    shot_order = []
    for n in g.nodes:
        sid = n.metadata.get("shot_id")
        if sid not in shot_order:
            shot_order.append(sid)
    assert shot_order == ["s2", "s1", "s3"]
    contracts = [n.node_id for n in g.nodes if n.stage == "ShotContract"]
    next_edges = [(e.source, e.target) for e in g.edges if e.label == "next"]
    assert next_edges == list(zip(contracts, contracts[1:], strict=False))
    unlinked = build_sequence_dag(spec, link_shots=False)
    assert not [e for e in unlinked.edges if e.label == "next"]
    assert unlinked.nodes == g.nodes


def test_multi_shot_mixed_routes() -> None:
    g = build_sequence_dag(
        [
            {"shot_id": "p", "route": "PuppetRoute"},
            {"shot_id": "b", "route": "BlueprintRoute"},
        ]
    )
    assert _shot_stages(g, "p") == PUPPET_CHAIN
    assert _shot_stages(g, "b") == BLUEPRINT_CHAIN


def test_beat_sheet_input_includes_shared_beat_sheet() -> None:
    bs = {
        "beat_sheet_id": "beats_main",
        "beats": [
            {"beat_id": "b1", "shot_id": "x"},
            {"beat_id": "b2", "shot_id": "y"},
            {"beat_id": "b3", "shot_id": "x"},
        ],
    }
    g = build_sequence_dag(bs)
    assert g.graph_id == "beats_main"
    assert g.nodes[0].stage == "BeatSheet"
    contracts = [n for n in g.nodes if n.stage == "ShotContract"]
    assert [n.metadata["shot_id"] for n in contracts] == ["x", "y"]
    for c in contracts:
        assert ("beat_sheet", c.node_id) in _pairs(g)
    without = build_sequence_dag(bs, include_beat_sheet=False)
    assert "BeatSheet" not in _stages(without)


def test_combined_beat_sheet_and_contracts() -> None:
    spec = {
        "beat_sheet": {"beat_sheet_id": "bs", "beats": [{"beat_id": "b", "shot_id": "q"}]},
        "contracts": [{"shot_id": "q", "route": "BlueprintRoute"}],
    }
    g = build_sequence_dag(spec)
    assert g.nodes[0].stage == "BeatSheet"
    assert _shot_stages(g, "q") == BLUEPRINT_CHAIN


def test_shot_status_and_statuses_mapping() -> None:
    g = build_sequence_dag([{"shot_id": "a", "route": "PuppetRoute", "status": "running"}])
    assert all(n.status == "running" for n in g.nodes)
    target = g.nodes[-1].node_id
    g2 = build_sequence_dag(["a"], statuses={target: "passed"})
    assert g2.node(target).status == "passed"
    with pytest.raises(DagGraphError):
        build_sequence_dag(["a"], statuses={"nope": "passed"})


def test_generated_ids_are_unique_for_similar_shot_ids() -> None:
    g = build_sequence_dag(["a-b", "a.b", "a b"])
    ids = g.node_ids()
    assert len(ids) == len(set(ids))
    assert all(" " not in i for i in ids)


@pytest.mark.parametrize(
    "spec",
    [
        [],
        {},
        {"shots": []},
        {"sequence_id": "s", "shots": []},
        ["a", "a"],
        [{"shot_id": "a"}, {"shot_id": "a"}],
        [{"no_shot": 1}],
        [{"shot_id": "a", "route": "OtherRoute"}],
        [{"shot_id": "a", "status": "weird"}],
        [{"shot_id": ""}],
        [42],
        {"beats": []},
        {"beats": [{"beat_id": "b"}]},
        {"beat_sheet": "nope", "contracts": ["a"]},
        12,
        None,
    ],
)
def test_build_rejects_invalid_inputs(spec: Any) -> None:
    with pytest.raises(DagGraphError):
        build_sequence_dag(spec)


def test_build_rejects_invalid_options() -> None:
    with pytest.raises(DagGraphError):
        build_sequence_dag(["a"], default_route="weird")
    with pytest.raises(DagGraphError):
        build_sequence_dag(["a"], link_shots="yes")
    with pytest.raises(DagGraphError):
        build_sequence_dag(["a"], graph_id="")


def test_build_is_deterministic() -> None:
    spec = {"sequence_id": "seq", "shots": [{"shot_id": "a"}, {"shot_id": "b", "route": "PuppetRoute"}]}
    a = build_sequence_dag(spec)
    b = build_sequence_dag(json.loads(json.dumps(spec)))
    assert a == b
    assert a.to_json() == b.to_json()
    assert render_mermaid_dag(a) == render_mermaid_dag(b)
    assert render_dot_dag(a) == render_dot_dag(b)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def test_mermaid_single_shot_output() -> None:
    g = build_sequence_dag({"shot_id": "s1", "route": "PuppetRoute"})
    text = render_mermaid_dag(g)
    lines = text.splitlines()
    assert lines[0] == "flowchart LR"
    assert lines[1] == '    s1_s1_shot_contract["ShotContract: s1"]'
    assert "    s1_s1_shot_contract --> s1_s1_asset_pack" in lines
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert render_mermaid_dag(g, direction="TB").splitlines()[0] == "flowchart TB"


def test_mermaid_multi_shot_has_next_labels() -> None:
    g = build_sequence_dag(["a", "b"])
    text = render_mermaid_dag(g)
    assert text.count('-->|"next"|') == 1


def test_dot_single_shot_output() -> None:
    g = build_sequence_dag({"shot_id": "s1", "route": "BlueprintRoute"}, graph_id="demo")
    text = render_dot_dag(g)
    lines = text.splitlines()
    assert lines[0] == 'digraph "demo" {'
    assert lines[1] == "    rankdir=LR;"
    assert lines[-1] == "}"
    assert '    "s1_s1_hero_frame" [label="HeroFrame: s1"];' in lines
    assert '    "s1_s1_blueprint_route" -> "s1_s1_hero_frame";' in lines
    assert render_dot_dag(g, rankdir="TB").splitlines()[1] == "    rankdir=TB;"


def test_render_rejects_bad_direction_and_type() -> None:
    g = build_sequence_dag("a")
    with pytest.raises(DagGraphError):
        render_mermaid_dag(g, direction="diagonal")
    with pytest.raises(DagGraphError):
        render_dot_dag(g, rankdir="TD")
    with pytest.raises(DagGraphError):
        render_mermaid_dag("g")
    with pytest.raises(DagGraphError):
        render_dot_dag({"nodes": []})


def test_mermaid_label_escaping() -> None:
    nasty = 'A "q" #1 <b> [x] (y) {z} |p| ' + chr(96) + "c" + chr(96) + " & d\nline2"
    g = PipelineGraph(
        "g",
        (_n("a", label=nasty), _n("b")),
        (DagEdge("a", "b", 'go "now" |fast|'),),
    )
    text = render_mermaid_dag(g)
    body = text.splitlines()[1]
    inner = body[len('    a["') : -2]
    stripped = inner.replace("<br/>", "")
    for ch in ('"', "<", ">", "[", "]", "(", ")", "{", "}", "|", chr(96), "\n"):
        assert ch not in stripped
    assert "#quot;" in inner and "#35;1" in inner and "#lt;b#gt;" in inner
    assert "<br/>" in inner and "#38;" in inner
    edge_line = text.splitlines()[3]
    assert edge_line == '    a -->|"go #quot;now#quot; #124;fast#124;"| b'


def test_dot_label_escaping() -> None:
    g = PipelineGraph(
        "g",
        (_n("a", label='say "hi" \\ back\nnext'), _n("b")),
        (DagEdge("a", "b", 'x "y"'),),
    )
    text = render_dot_dag(g)
    lines = text.splitlines()
    assert lines[3] == '    "a" [label="say \\"hi\\" \\\\ back\\nnext"];'
    assert lines[5] == '    "a" -> "b" [label="x \\"y\\""];'


def test_render_sanitizes_unsafe_and_reserved_ids() -> None:
    g = PipelineGraph(
        "my graph",
        (_n("a-b"), _n("a.b"), _n("1x"), _n("node"), _n("end")),
        (DagEdge("a-b", "end"),),
    )
    mer = render_mermaid_dag(g)
    dot = render_dot_dag(g)
    assert '    n0_a_b["a-b"]' in mer
    assert '    n1_a_b["a.b"]' in mer
    assert '    n2_1x["1x"]' in mer
    assert "    n0_a_b --> end" in mer
    assert 'digraph "animepipe_dag" {' in dot
    assert '    "n3_node" [label="node"];' in dot
    declared = [ln.split('"')[1] for ln in dot.splitlines() if ln.startswith('    "') and "[" in ln]
    assert len(declared) == len(set(declared)) == 5


def test_render_id_collision_between_safe_and_generated() -> None:
    g = PipelineGraph("g", (_n("n0_a_b"), _n("a-b")))
    mer = render_mermaid_dag(g)
    ids = [ln.strip().split("[")[0] for ln in mer.splitlines()[1:]]
    assert len(set(ids)) == 2


def test_status_rendering() -> None:
    g = PipelineGraph("g", (_n("a", status="passed"), _n("b", status="failed")))
    mer = render_mermaid_dag(g)
    assert '    a["a #91;passed#93;"]' in mer
    assert "    classDef failed" in mer and "    classDef passed" in mer
    assert "    class a passed" in mer and "    class b failed" in mer
    dot = render_dot_dag(g)
    assert 'fillcolor="#e6f4ea"' in dot and 'fillcolor="#fce8e6"' in dot


def test_edge_render_order_is_independent_of_edge_input_order() -> None:
    nodes = (_n("a"), _n("b"), _n("c"))
    edges = (DagEdge("a", "b"), DagEdge("a", "c"), DagEdge("b", "c"))
    g1 = PipelineGraph("g", nodes, edges)
    g2 = PipelineGraph("g", nodes, tuple(reversed(edges)))
    assert render_mermaid_dag(g1) == render_mermaid_dag(g2)
    assert render_dot_dag(g1) == render_dot_dag(g2)


# --------------------------------------------------------------------------- #
# Offline import and guardrails
# --------------------------------------------------------------------------- #
def test_module_import_subprocess() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.ops.dag_graph as m; print(len(m.__all__))"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(dg.__all__))


def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/dag_graph.py", "tests/test_dag_graph.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    mod = (root / "animepipe/ops/dag_graph.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl", "subprocess"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "allow_paid=True" not in mod
