"""Tests for the draft-and-package-only collectible NFT layer (collectible_nft.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from fan_agent_mvp.collectible_nft import (
    DEVNET_NETWORK,
    EXAMPLE_STUDIO_LABEL,
    FORBIDDEN_COMMERCIAL_KEYS,
    CollectibleApprovals,
    CollectibleNftDraft,
    CollectibleNftError,
    DevnetCollectibleProof,
    build_example_studio_collectible_draft,
    evaluate_collectible_gates,
    load_devnet_proofs,
    package_collectible_draft,
    validate_devnet_proof,
)

VALID_MINT = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"
VALID_SIG = "4" * 88
VALID_URL = f"https://explorer.solana.com/tx/{VALID_SIG}?cluster=devnet"


def _all_approved() -> CollectibleApprovals:
    return CollectibleApprovals(
        elowen_approved=True,
        tashika_approved=True,
        mamori_approved=True,
        platform_conduct_approved=True,
        ai_disclosure_included=True,
        leo_approved=True,
    )


def test_example_studio_draft_defaults_are_fail_closed_and_lore_free() -> None:
    draft = build_example_studio_collectible_draft()
    assert draft.studio_label == EXAMPLE_STUDIO_LABEL
    assert draft.network == DEVNET_NETWORK
    assert draft.auto_post is False
    assert draft.allow_paid is False
    assert draft.auto_mint is False
    assert draft.approvals.all_passed() is False

    report = evaluate_collectible_gates(draft)
    assert report["ready_to_package"] is False
    assert report["status"] == "blocked_pending_gates"
    assert len(report["missing_gates"]) == 4

    meta = draft.to_metadata_dict()
    assert meta["policy"]["draft_and_package_only"] is True
    assert meta["policy"]["auto_mint"] is False
    assert "30tics" not in json.dumps(meta).lower()
    assert "hikari" not in json.dumps(meta).lower()


@pytest.mark.parametrize(
    "missing_field",
    [
        "elowen_approved",
        "tashika_approved",
        "mamori_approved",
        "platform_conduct_approved",
        "ai_disclosure_included",
        "leo_approved",
    ],
)
def test_packaging_blocks_when_any_of_the_four_gates_is_missing(
    tmp_path: Path, missing_field: str
) -> None:
    kwargs = {
        "elowen_approved": True,
        "tashika_approved": True,
        "mamori_approved": True,
        "platform_conduct_approved": True,
        "ai_disclosure_included": True,
        "leo_approved": True,
    }
    kwargs[missing_field] = False
    draft = build_example_studio_collectible_draft(approvals=CollectibleApprovals(**kwargs))
    report = evaluate_collectible_gates(draft)
    assert report["ready_to_package"] is False
    with pytest.raises(CollectibleNftError, match="missing required gates"):
        package_collectible_draft(draft, tmp_path / "pkg")


@pytest.mark.parametrize("bad_bool", [1, 0, "true", None, []])
def test_approvals_reject_non_bool_values(bad_bool: Any) -> None:
    with pytest.raises(CollectibleNftError, match="boolean"):
        CollectibleApprovals(leo_approved=cast(bool, bad_bool))


@pytest.mark.parametrize("flag", ["auto_post", "allow_paid", "auto_mint"])
def test_draft_refuses_unsafe_execution_flags(flag: str) -> None:
    kwargs: dict[str, Any] = {
        "draft_id": "example-001",
        "name": "Example Collectible",
        "symbol": "EXST",
        "description": "Draft only.",
        flag: True,
    }
    with pytest.raises(CollectibleNftError, match="must be False"):
        CollectibleNftDraft(**kwargs)


@pytest.mark.parametrize("bad_key", sorted(FORBIDDEN_COMMERCIAL_KEYS))
def test_tier1_isolation_rejects_commercial_fields_in_metadata_extra(bad_key: str) -> None:
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        CollectibleNftDraft(
            draft_id="example-001",
            name="Example Collectible",
            symbol="EXST",
            description="Draft only.",
            metadata_extra={bad_key: 500},
        )


def test_tier1_isolation_rejects_nested_commercial_fields_and_attributes() -> None:
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        CollectibleNftDraft(
            draft_id="example-001",
            name="Example Collectible",
            symbol="EXST",
            description="Draft only.",
            metadata_extra={"nested": [{"seller_fee_basis_points": 500}]},
        )
    with pytest.raises(CollectibleNftError, match="forbidden commercial attribute"):
        CollectibleNftDraft(
            draft_id="example-001",
            name="Example Collectible",
            symbol="EXST",
            description="Draft only.",
            attributes=(("royalty_bps", "500"),),
        )


def test_package_collectible_draft_writes_deterministic_json_when_all_gates_pass(
    tmp_path: Path,
) -> None:
    draft = build_example_studio_collectible_draft(approvals=_all_approved())
    out_dir = tmp_path / "collectible-out"
    result = package_collectible_draft(draft, out_dir)
    assert result["gates_passed"] is True
    assert result["auto_mint"] is False
    assert result["auto_post"] is False
    assert result["allow_paid"] is False

    out_path = Path(result["output_path"])
    assert out_path.is_file()
    parsed = json.loads(out_path.read_text(encoding="utf-8"))
    assert parsed["draft_id"] == draft.draft_id
    assert parsed["approvals"]["all_gates_approved"] is True


def test_package_collectible_draft_refuses_symlinks_and_disposable_dirs(tmp_path: Path) -> None:
    draft = build_example_studio_collectible_draft(approvals=_all_approved())
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(CollectibleNftError, match="symlink"):
        package_collectible_draft(draft, link_dir)

    with pytest.raises(CollectibleNftError, match="invalid output_dir"):
        package_collectible_draft(draft, tmp_path / "dist" / "out")

    target_dir = tmp_path / "safe"
    target_dir.mkdir()
    escape_file = tmp_path / "escape.json"
    (target_dir / f"{draft.draft_id}.collectible-draft.json").symlink_to(escape_file)
    with pytest.raises(CollectibleNftError, match="symlink"):
        package_collectible_draft(draft, target_dir)


def test_validate_devnet_proof_accepts_valid_devnet_proof() -> None:
    proof = validate_devnet_proof(
        {
            "name": "Example Studio Devnet Proof #1",
            "mint_or_asset_address": VALID_MINT,
            "signature": VALID_SIG,
            "explorer_url": VALID_URL,
            "network": DEVNET_NETWORK,
            "err": None,
        }
    )
    assert isinstance(proof, DevnetCollectibleProof)
    assert proof.network == DEVNET_NETWORK
    assert proof.err is None
    assert proof.to_dict()["explorer_url"] == VALID_URL


@pytest.mark.parametrize(
    "overrides",
    [
        {"explorer_url": f"https://explorer.solana.com/tx/{VALID_SIG}"},
        {"explorer_url": f"https://explorer.solana.com/tx/{VALID_SIG}?cluster=mainnet-beta"},
        {"explorer_url": f"http://explorer.solana.com/tx/{VALID_SIG}?cluster=devnet"},
        {"explorer_url": "javascript:alert(1)"},
        {"explorer_url": f"https://explorer.solana.com/tx/../{VALID_SIG}?cluster=devnet"},
        {"explorer_url": f"https://evil.example/tx/{VALID_SIG}?cluster=devnet"},
        {"network": "solana-mainnet"},
        {"err": {"InstructionError": [0, "Custom"]}},
        {"err": "failed"},
        {"mint_or_asset_address": "0x1234567890abcdef"},
        {"mint_or_asset_address": "short"},
        {"signature": "not-a-valid-signature"},
        {"signature": "0" * 88},
        {"name": ""},
        {"name": "bad\nname"},
    ],
)
def test_validate_devnet_proof_rejects_hostile_or_non_devnet_inputs(
    overrides: dict[str, Any],
) -> None:
    base = {
        "name": "Example Studio Devnet Proof #1",
        "mint_or_asset_address": VALID_MINT,
        "signature": VALID_SIG,
        "explorer_url": VALID_URL,
        "network": DEVNET_NETWORK,
        "err": None,
    }
    base.update(overrides)
    with pytest.raises(CollectibleNftError):
        validate_devnet_proof(base)


def test_load_devnet_proofs_from_json_list_and_object_and_rejects_symlink_and_nan(
    tmp_path: Path,
) -> None:
    valid_item = {
        "name": "Example Studio Devnet Proof #1",
        "mint_or_asset_address": VALID_MINT,
        "signature": VALID_SIG,
        "explorer_url": VALID_URL,
        "network": DEVNET_NETWORK,
        "err": None,
    }
    list_file = tmp_path / "proofs_list.json"
    list_file.write_text(json.dumps([valid_item]), encoding="utf-8")
    loaded = load_devnet_proofs(list_file)
    assert len(loaded) == 1
    assert loaded[0].signature == VALID_SIG

    obj_file = tmp_path / "proofs_obj.json"
    obj_file.write_text(json.dumps({"proofs": [valid_item]}), encoding="utf-8")
    assert len(load_devnet_proofs(obj_file)) == 1

    link_file = tmp_path / "proofs_link.json"
    link_file.symlink_to(list_file)
    with pytest.raises(CollectibleNftError, match="symlink"):
        load_devnet_proofs(link_file)

    nan_file = tmp_path / "proofs_nan.json"
    nan_file.write_text('{"proofs": [], "bad": NaN}', encoding="utf-8")
    with pytest.raises(CollectibleNftError, match="non-standard JSON constant"):
        load_devnet_proofs(nan_file)


def test_default_example_studio_devnet_proofs_returns_three_validated_proofs() -> None:
    from fan_agent_mvp.collectible_nft import default_example_studio_devnet_proofs

    proofs = default_example_studio_devnet_proofs()
    assert isinstance(proofs, tuple)
    assert len(proofs) == 3
    assert [p.name for p in proofs] == [
        "Example Studio Collectible #1",
        "Example Studio Collectible #2",
        "Example Studio Collectible #3",
    ]
    assert [p.mint_or_asset_address for p in proofs] == [
        "6q8DbkGK9xMSiK8DWYwZaVtWmfJXfBsrcD2VoNqnLWtf",
        "GLcQVf5viPygYe1QrpGEHQ3mmBfG2UZgcFxGkPR1SkCN",
        "F36K6MqCd3tT3ExS5y3gFzumXTGTXyVBHELsmFSCSKBH",
    ]
    for proof in proofs:
        assert isinstance(proof, DevnetCollectibleProof)
        assert validate_devnet_proof(proof) == proof
        assert proof.network == DEVNET_NETWORK
        assert proof.err is None
        assert len(proof.signature) == 88
        assert proof.explorer_url == (
            f"https://explorer.solana.com/tx/{proof.signature}?cluster=devnet"
        )
    assert len({p.signature for p in proofs}) == 3
    assert default_example_studio_devnet_proofs() == proofs


def test_default_proof_source_never_stores_bare_signature_literals() -> None:
    import re
    from pathlib import Path

    import fan_agent_mvp.collectible_nft as module

    source = Path(module.__file__ or "").read_text(encoding="utf-8")
    bare = re.compile(
        r"(?<![1-9A-HJ-NP-Za-km-z/])[1-9A-HJ-NP-Za-km-z]{87,88}(?![1-9A-HJ-NP-Za-km-z])"
    )
    for line in source.splitlines():
        for match in bare.finditer(line):
            start = match.start()
            assert "explorer.solana.com/tx/" in line[:start], line
