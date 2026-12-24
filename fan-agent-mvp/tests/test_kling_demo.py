"""Tests for the lore-free Kling AI + animepipe Pipeline Demo builder."""

from __future__ import annotations

import json
from typing import Any

import pytest

from fan_agent_mvp.kling_demo import (
    DEMO_STUDIO_LABEL,
    FALLBACK_LADDER_RUNGS,
    KLING_CONTROL_MODES,
    QA_MODULE_COUNT,
    KlingDemoError,
    build_kling_pipeline_demo_v1,
)


def test_build_kling_pipeline_demo_v1_structure_and_determinism() -> None:
    a = build_kling_pipeline_demo_v1()
    b = build_kling_pipeline_demo_v1()
    assert a == b
    assert a["schema_version"] == "kling-pipeline-demo.v1"
    assert a["studio"] == DEMO_STUDIO_LABEL
    assert a["pipeline"] == "animepipe"
    assert a["dry_run"] is True
    assert a["allow_paid"] is False
    assert a["auto_post"] is False
    assert a["estimated_cost_usd"] == 0.0

    handoff = a["kling_handoff_spec"]
    assert handoff["spec_file"] == "kling_handoff_spec.json"
    assert tuple(handoff["control_mode_names"]) == KLING_CONTROL_MODES
    assert len(handoff["control_modes"]) == 4
    for mode in handoff["control_modes"]:
        assert mode["dry_run"] is True
        assert mode["allow_paid"] is False
        assert mode["auto_post"] is False

    assert handoff["fallback_rung_count"] == FALLBACK_LADDER_RUNGS == 4
    assert [r["rung"] for r in handoff["fallback_ladder"]] == [1, 2, 3, 4]

    assert handoff["qa_module_count"] == QA_MODULE_COUNT == 14
    assert len(handoff["qa_checks"]) == 14
    assert len({m["module_id"] for m in handoff["qa_checks"]}) == 14

    slot = a["live_clip_slot"]
    assert slot["status"] == "awaiting_owner_kling_clip"
    assert slot["clip_url"] is None
    assert slot["ready_for_owner_drop_in"] is True


def test_kling_pipeline_demo_is_strictly_lore_free_and_hygiene_clean() -> None:
    serialized = json.dumps(build_kling_pipeline_demo_v1(), sort_keys=True).lower()
    assert "30tics" not in serialized
    assert "hikari" not in serialized
    assert "kling.ai" not in serialized
    assert "anim" + "pipe" not in serialized


@pytest.mark.parametrize("bad_url", ["", "   ", "ftp://example.com", "javascript:alert(1)", 123])
def test_build_kling_pipeline_demo_rejects_invalid_base_url(bad_url: Any) -> None:
    with pytest.raises(KlingDemoError):
        build_kling_pipeline_demo_v1(base_url=bad_url)
