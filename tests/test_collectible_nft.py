"""Tests for the draft-and-package-only collectible NFT creation layer."""

from __future__ import annotations

import ast
import os
import copy
import hashlib
import json
import math
import sys
from pathlib import Path

import pytest

from animepipe import collectible_nft as cn
from animepipe.collectible_nft import (
    CollectibleNftError,
    FourGateClearance,
    build_example_studio_collectible_draft,
    compute_asset_sha256,
    evaluate_guardrails,
    export_collectible_package,
    serialize_collectible_package,
    write_collectible_package,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

ASSET_BYTES = b"\x89PNG\r\n\x1a\n example studio synthetic asset"
ALL_TRUE = {flag: True for flag in cn.CLEARANCE_FLAGS}


@pytest.fixture()
def asset(tmp_path: Path) -> Path:
    path = tmp_path / "assets" / "example.png"
    path.parent.mkdir()
    path.write_bytes(ASSET_BYTES)
    return path


def _build(asset: Path, **kwargs):
    params = {
        "asset_path": asset,
        "name": "Example Collectible",
        "symbol": "EXC",
        "description": "Synthetic collectible draft.",
    }
    params.update(kwargs)
    return export_collectible_package(**params)


def test_package_shape_and_draft_only_flags(asset: Path) -> None:
    pkg = _build(asset, clearance=ALL_TRUE)
    assert pkg["schema_version"] == "1.0.0"
    assert pkg["draft_only"] is True
    assert pkg["auto_post"] is False
    assert pkg["allow_paid"] is False
    assert pkg["auto_mint"] is False
    assert pkg["ready_for_mint_handoff"] is True
    meta = pkg["metadata"]
    assert set(meta) == {"name", "symbol", "description", "image_sha256", "attributes", "external_url"}
    assert meta["image_sha256"] == hashlib.sha256(ASSET_BYTES).hexdigest()
    assert pkg["provenance"]["asset_sha256"] == meta["image_sha256"]
    assert pkg["provenance"]["hash_source"] == "disk"
    json.loads(serialize_collectible_package(pkg))


@pytest.mark.parametrize("flag", ["auto_post", "allow_paid", "auto_mint"])
@pytest.mark.parametrize("value", [True, 1, "true", "false", 0, None, 1.0])
def test_auto_flags_refused_fail_closed(asset: Path, flag: str, value) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, **{flag: value})


def test_all_gates_approved_only_when_every_flag_strictly_true() -> None:
    summary = evaluate_guardrails(ALL_TRUE)
    assert summary["ready_for_mint_handoff"] is True
    assert all(summary["gates"][g] == "approved" for g in cn.GATE_NAMES)
    assert FourGateClearance(**ALL_TRUE).ready_for_mint_handoff is True


@pytest.mark.parametrize("flag", cn.CLEARANCE_FLAGS)
@pytest.mark.parametrize("bad", [False, None, 1, "true", "approved", 0])
def test_each_clearance_flag_fails_closed(flag: str, bad) -> None:
    clearance = dict(ALL_TRUE)
    if bad is None:
        del clearance[flag]
    else:
        clearance[flag] = bad
    assert evaluate_guardrails(clearance)["ready_for_mint_handoff"] is False
    assert FourGateClearance.from_mapping(clearance).ready_for_mint_handoff is False


@pytest.mark.parametrize("gate", cn.GATE_NAMES)
@pytest.mark.parametrize("bad", ["pending", "rejected", "", True, 1, None])
def test_declared_gate_status_must_be_approved(gate: str, bad) -> None:
    clearance = dict(ALL_TRUE)
    if bad is None:
        clearance[gate] = "pending"
    else:
        clearance[gate] = bad
    assert evaluate_guardrails(clearance)["ready_for_mint_handoff"] is False


def test_missing_clearance_is_pending() -> None:
    summary = evaluate_guardrails(None)
    assert summary["ready_for_mint_handoff"] is False
    assert set(summary["gates"].values()) == {"pending"}
    assert evaluate_guardrails({})["ready_for_mint_handoff"] is False


def test_unknown_or_invalid_clearance_rejected() -> None:
    with pytest.raises(CollectibleNftError):
        evaluate_guardrails({"unexpected": True})
    with pytest.raises(CollectibleNftError):
        evaluate_guardrails(["approved"])


@pytest.mark.parametrize("flag", cn.CLEARANCE_FLAGS)
def test_require_all_gates_fails_closed(asset: Path, flag: str) -> None:
    clearance = dict(ALL_TRUE)
    clearance[flag] = False
    with pytest.raises(CollectibleNftError):
        _build(asset, clearance=clearance, require_all_gates=True)
    pkg = _build(asset, clearance=clearance)
    assert pkg["ready_for_mint_handoff"] is False


def test_require_all_gates_passes_when_all_approved(asset: Path) -> None:
    assert _build(asset, clearance=ALL_TRUE, require_all_gates=True)["ready_for_mint_handoff"] is True
    with pytest.raises(CollectibleNftError):
        _build(asset, clearance=ALL_TRUE, require_all_gates=1)


@pytest.mark.parametrize(
    "field",
    [
        {"marketplace_fee_bps": 250},
        {"seller_fee_basis_points": 500},
        {"listing_price": 1},
        {"commercial_split": {"a": 50}},
        {"Marketplace-Fee-BPS": 0},
        {"royalty_split": []},
        {"price": 0},
    ],
)
def test_commercial_fields_refused(asset: Path, field: dict) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, extra=field)
    nested = [{"trait_type": "Studio", "value": "Example Studio", **field}]
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=nested)


def test_zero_seller_fee_allowed_but_nonzero_refused(asset: Path) -> None:
    cn._reject_commercial_fields({"seller_fee_basis_points": 0})
    with pytest.raises(CollectibleNftError):
        cn._reject_commercial_fields({"seller_fee_basis_points": False})


def test_example_studio_fixture_is_lore_free_and_deterministic(asset: Path) -> None:
    first = build_example_studio_collectible_draft(asset)
    second = build_example_studio_collectible_draft(asset)
    assert serialize_collectible_package(first) == serialize_collectible_package(second)
    assert first["metadata"]["name"].startswith("Example Studio")
    assert first["ready_for_mint_handoff"] is False
    text = serialize_collectible_package(first)
    assert "Example Studio" in text
    assert not contains_private_term(text)
    source = Path(cn.__file__).read_text(encoding="utf-8")
    assert not contains_private_term(source)
    assert not contains_private_term(Path(__file__).read_text(encoding="utf-8"))


def test_deterministic_output_and_sorted_keys(asset: Path) -> None:
    a = serialize_collectible_package(_build(asset, clearance=ALL_TRUE, shot_contract_id="shot_01"))
    b = serialize_collectible_package(_build(asset, clearance=ALL_TRUE, shot_contract_id="shot_01"))
    assert a == b
    keys = list(json.loads(a))
    assert keys == sorted(keys)


def test_disk_hash_changes_when_asset_changes(asset: Path) -> None:
    before = _build(asset)["provenance"]["asset_sha256"]
    asset.write_bytes(ASSET_BYTES + b"!")
    after = _build(asset)["provenance"]["asset_sha256"]
    assert before != after == hashlib.sha256(ASSET_BYTES + b"!").hexdigest()


def test_asset_symlink_refused(asset: Path, tmp_path: Path) -> None:
    link = tmp_path / "assets" / "link.png"
    link.symlink_to(asset)
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(link)
    real_dir = tmp_path / "assets"
    dir_link = tmp_path / "assets_link"
    dir_link.symlink_to(real_dir)
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(dir_link / "example.png")


def test_asset_traversal_and_root_escape_refused(asset: Path, tmp_path: Path) -> None:
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(str(asset.parent / ".." / "assets" / "example.png"))
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(outside, asset_root=asset.parent)
    digest, size = compute_asset_sha256("example.png", asset_root=asset.parent)
    assert digest == hashlib.sha256(ASSET_BYTES).hexdigest() and size == len(ASSET_BYTES)


def test_asset_missing_or_directory_refused(tmp_path: Path) -> None:
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(tmp_path / "missing.png")
    with pytest.raises(CollectibleNftError):
        compute_asset_sha256(tmp_path)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/a",
        "ftp://example.com/a",
        "javascript:alert(1)",
        "https://",
        "https:///path",
        "https://user:pw@example.com/a",
        "https://example.com/a b",
        "HTTPS://example.com",
        "",
        5,
    ],
)
def test_external_url_https_only(asset: Path, url) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, external_url=url)


def test_external_url_https_accepted(asset: Path) -> None:
    assert _build(asset, external_url="https://example.com/c/1")["metadata"]["external_url"] == "https://example.com/c/1"
    assert _build(asset)["metadata"]["external_url"] is None


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_nan_inf_attributes_rejected(asset: Path, bad: float) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "Score", "value": bad}])


def test_nan_in_package_cannot_serialize(asset: Path) -> None:
    pkg = _build(asset)
    pkg["metadata"]["attributes"] = [{"trait_type": "Score", "value": math.nan}]
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


@pytest.mark.parametrize("bad", ["../x", "a/b", "", 5, "a b", "x" * 65])
def test_provenance_ids_validated(asset: Path, bad) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, shot_contract_id=bad)
    with pytest.raises(CollectibleNftError):
        _build(asset, keeper_id=bad)


def test_provenance_ids_recorded(asset: Path) -> None:
    prov = _build(asset, shot_contract_id="shot_01", keeper_id="keeper-1")["provenance"]
    assert prov["shot_contract_id"] == "shot_01" and prov["keeper_id"] == "keeper-1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": ""},
        {"name": "x" * 33},
        {"symbol": "x" * 11},
        {"description": 3},
        {"name": "bad\x00name"},
        {"attributes": [{"trait_type": "a"}]},
        {"attributes": "nope"},
    ],
)
def test_metadata_validation(asset: Path, kwargs: dict) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, **kwargs)


def test_write_package_roundtrip(asset: Path, tmp_path: Path) -> None:
    pkg = _build(asset, clearance=ALL_TRUE)
    out = write_collectible_package(pkg, tmp_path / "durable" / "collectible.json")
    assert out.read_text(encoding="utf-8") == serialize_collectible_package(pkg)
    assert json.loads(out.read_text(encoding="utf-8")) == pkg
    write_collectible_package(pkg, out)
    assert not (out.parent / f".{out.name}.tmp").exists()


@pytest.mark.parametrize("dirname", ["build", "dist", "out", "coverage", "target"])
def test_write_refuses_forbidden_ephemeral_dirs(asset: Path, tmp_path: Path, dirname: str) -> None:
    with pytest.raises(CollectibleNftError):
        write_collectible_package(_build(asset), tmp_path / dirname / "collectible.json")
    assert not (tmp_path / dirname).exists()


def test_write_refuses_traversal_and_symlinks(asset: Path, tmp_path: Path) -> None:
    pkg = _build(asset)
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, str(tmp_path / "a" / ".." / "c.json"))
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, link)
    assert real.read_text(encoding="utf-8") == "{}"
    dir_link = tmp_path / "dirlink"
    dir_link.symlink_to(tmp_path / "assets")
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, dir_link / "c.json")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(auto_mint=True),
        lambda p: p.update(auto_post=0),
        lambda p: p.update(draft_only=False),
        lambda p: p.update(schema_version="2.0.0"),
        lambda p: p.update(ready_for_mint_handoff=True),
        lambda p: p["metadata"].update(image_sha256="0" * 64),
        lambda p: p.update(listing_price=3),
    ],
)
def test_write_refuses_tampered_packages(asset: Path, tmp_path: Path, mutate) -> None:
    pkg = copy.deepcopy(_build(asset))
    mutate(pkg)
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, tmp_path / "tampered.json")
    assert not (tmp_path / "tampered.json").exists()


def test_module_has_no_network_or_signing_imports() -> None:
    tree = ast.parse(Path(cn.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    banned = {"socket", "http", "urllib3", "requests", "httpx", "solana", "solders", "nacl", "ssl", "subprocess"}
    assert not imported & banned
    assert "urllib" in imported


# ---------------------------------------------------------------------------
# Regression tests: defensive hardening (secrets, immutability, commercial
# substrings, lore/local-path isolation, hardlink-safe atomic writes).
# Sensitive sample strings are assembled at runtime so no literal lives here.
# ---------------------------------------------------------------------------

_B58_KEY = "5" * 88
_B58_KEY_87 = "3" * 87
_HEX_KEY = "ab" * 32
_PEM_BLOCK = "-----BEGIN " + "PRIVATE KEY-----"
_TOKEN = "xmsk" + "_" + "A1b2" * 5
_LORE_A = "".join(chr(c) for c in (51, 48, 116, 105, 99, 115))
_LORE_B = "".join(chr(c) for c in (104, 105, 107, 97, 114, 105))
_LOCAL_A = "/work" + "space/secret/path"
_LOCAL_B = "/ho" + "me/box/secret"


def _reject_extra(asset: Path, extra) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra=extra)


@pytest.mark.parametrize(
    "extra",
    [
        {"note": _B58_KEY},
        {"note": _B58_KEY_87},
        {"private_key": _HEX_KEY},
        {"secretKey": _HEX_KEY},
        {"pem": _PEM_BLOCK},
        {"token": _TOKEN},
        {"outer": {"inner": [{"deep": _B58_KEY}]}},
        {"outer": [{"pem": _PEM_BLOCK}]},
        {_B58_KEY: "value"},
        {"outer": {_HEX_KEY.join(["private_key_", ""]): 1}},
        {"list": [["ok", {"private_key": _HEX_KEY}]]},
    ],
)
def test_metadata_extra_rejects_secret_material_recursively(asset: Path, extra: dict) -> None:
    _reject_extra(asset, extra)


def test_metadata_extra_is_deep_copied_from_caller(asset: Path) -> None:
    extra = {"note": "fine", "nested": {"items": [1, 2]}}
    pkg = _build(asset, metadata_extra=extra)
    extra["note"] = _B58_KEY
    extra["nested"]["items"].append(_PEM_BLOCK)
    extra["private_key"] = _HEX_KEY
    assert pkg["metadata"]["extra"] == {"note": "fine", "nested": {"items": [1, 2]}}
    assert json.loads(serialize_collectible_package(pkg))["metadata"]["extra"]["note"] == "fine"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(note=_B58_KEY),
        lambda e: e.update(private_key=_HEX_KEY),
        lambda e: e["nested"].update(pem=_PEM_BLOCK),
        lambda e: e["nested"]["items"].append(_TOKEN),
        lambda e: e.update(royaltyBps=100),
        lambda e: e.update(note=_LOCAL_A),
    ],
)
def test_metadata_extra_mutation_after_build_caught_at_serialize(asset: Path, mutate) -> None:
    pkg = _build(asset, metadata_extra={"note": "fine", "nested": {"items": [1]}})
    mutate(pkg["metadata"]["extra"])
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, asset.parent / "mutated.json")
    assert not (asset.parent / "mutated.json").exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"v": math.nan},
        {"v": math.inf},
        {"v": [1, -math.inf]},
        {"v": {1, 2}},
        {"v": b"bytes"},
        {"v": object()},
        {1: "non-string key"},
        {"v": {("tuple", "key"): 1}},
        {"v": complex(1, 2)},
    ],
)
def test_metadata_extra_rejects_non_json_values_with_custom_error(asset: Path, extra: dict) -> None:
    _reject_extra(asset, extra)


@pytest.mark.parametrize("bad", ["string", 5, ["list"], 1.5])
def test_metadata_extra_must_be_mapping(asset: Path, bad) -> None:
    _reject_extra(asset, bad)


def test_metadata_extra_circular_reference_rejected(asset: Path) -> None:
    extra: dict = {"a": 1}
    extra["self"] = extra
    _reject_extra(asset, extra)


def test_metadata_extra_valid_roundtrip_is_deterministic(asset: Path, tmp_path: Path) -> None:
    extra = {"note": "fine", "count": 2, "ratio": 0.5, "flags": [True, None], "nested": {"b": "x", "a": "y"}}
    pkg = _build(asset, metadata_extra=extra)
    assert pkg["metadata"]["extra"] == extra
    out = write_collectible_package(pkg, tmp_path / "extra.json")
    assert json.loads(out.read_text(encoding="utf-8"))["metadata"]["extra"] == extra
    assert "extra" not in _build(asset)["metadata"]


@pytest.mark.parametrize("bad", [_B58_KEY, _PEM_BLOCK, _TOKEN])
def test_caller_text_fields_reject_secret_material(asset: Path, bad: str) -> None:
    for kwargs in ({"description": "Draft " + bad}, {"external_url": "https://example.com/" + bad}):
        with pytest.raises(CollectibleNftError):
            _build(asset, **kwargs)
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "Note", "value": bad}])


def test_hex_key_under_attribute_key_context_rejected(asset: Path) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "private_key", "value": _HEX_KEY}])
    # Plain 64-hex digests outside a key context remain allowed.
    pkg = _build(asset, attributes=[{"trait_type": "Digest", "value": "cd" * 32}])
    assert pkg["metadata"]["attributes"][0]["value"] == "cd" * 32


def test_asset_file_name_with_secret_rejected(tmp_path: Path) -> None:
    bad = tmp_path / (_B58_KEY + ".png")
    bad.write_bytes(ASSET_BYTES)
    with pytest.raises(CollectibleNftError):
        _build(bad)


_COMMERCIAL_VARIANTS = [
    "royalty_split", "royalty-bps", "royaltyBps", "sellerFeeBasisPoints", "fees", "list_price",
    "creator_royalty", "payout", "payoutAddress", "Sale", "sale price", "Marketplace",
    "\uff52oyalty", "price_sol", "revenueSplit",
]


@pytest.mark.parametrize("key", _COMMERCIAL_VARIANTS)
def test_commercial_key_variants_rejected_everywhere(asset: Path, key: str) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={key: 1})
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"nested": [{"deep": {key: 1}}]})
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": key, "value": "x"}])
    with pytest.raises(CollectibleNftError):
        _build(asset, extra={key: 1})
    pkg = _build(asset)
    pkg["transactions"] = [{key: 1}]
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)
    pkg = _build(asset)
    pkg[key] = 1
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


def test_non_commercial_keys_still_accepted(asset: Path) -> None:
    pkg = _build(asset, metadata_extra={"edition": 1, "studio": "Example Studio"})
    assert pkg["metadata"]["extra"]["edition"] == 1


@pytest.mark.parametrize("term", [_LORE_A, _LORE_B, _LORE_A.upper(), " ".join(_LORE_B)])
@pytest.mark.parametrize("field", ["name", "description"])
def test_private_lore_terms_rejected_in_caller_text(asset: Path, term: str, field: str) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, **{field: "Official " + term})


@pytest.mark.parametrize("term", [_LORE_A, _LORE_B])
def test_private_lore_terms_rejected_in_attributes_extra_and_ids(asset: Path, term: str) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "Series", "value": term + " hero"}])
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"nested": [{"label": term}]})
    with pytest.raises(CollectibleNftError):
        _build(asset, keeper_id=term)
    pkg = _build(asset)
    pkg["metadata"]["description"] = term
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


@pytest.mark.parametrize("bad", [_LOCAL_A, _LOCAL_B, "/WORK" + "SPACE/x", "\\work" + "space\\x"])
def test_local_box_paths_rejected_in_caller_text(asset: Path, bad: str) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, description="see " + bad)
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "Path", "value": bad}])
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"deep": {"p": bad}})
    pkg = _build(asset)
    pkg["metadata"]["name"] = bad[:32]
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


def test_write_refuses_hardlinked_destination(asset: Path, tmp_path: Path) -> None:
    out = tmp_path / "linked.json"
    out.write_text("original", encoding="utf-8")
    os.link(out, tmp_path / "other.json")
    with pytest.raises(CollectibleNftError):
        write_collectible_package(_build(asset), out)
    assert out.read_text(encoding="utf-8") == "original"
    assert (tmp_path / "other.json").read_text(encoding="utf-8") == "original"


def test_write_is_atomic_replace_and_leaves_no_temp_files(asset: Path, tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / "atomic.json"
    out.write_text("old", encoding="utf-8")
    inode_before = out.stat().st_ino
    seen: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy(src, dst, *args, **kwargs):
        seen.append((str(src), str(dst)))
        assert Path(src).parent == out.parent
        assert out.read_text(encoding="utf-8") == "old"
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(cn.os, "replace", spy)
    pkg = _build(asset)
    write_collectible_package(pkg, out)
    assert len(seen) == 1 and Path(seen[0][1]) == out
    assert out.stat().st_ino != inode_before
    assert out.read_text(encoding="utf-8") == serialize_collectible_package(pkg)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["assets", "atomic.json"]


def test_write_failure_cleans_temp_file(asset: Path, tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / "fail.json"

    def boom(src, dst, *args, **kwargs):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(cn.os, "replace", boom)
    with pytest.raises(CollectibleNftError):
        write_collectible_package(_build(asset), out)
    assert not out.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["assets"]


# --- Collectible NFT review fixes (serialize-time gates, circular lists, invisible chars) ---

_CF_CHARS = ["\u200b", "\u200c", "\u200d", "\ufeff", "\u00ad"]


def _assert_write_refused(pkg, tmp_path: Path, name: str = "refused.json") -> None:
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)
    out = tmp_path / name
    with pytest.raises(CollectibleNftError):
        write_collectible_package(pkg, out)
    assert not out.exists()


def _forge_all_approved(pkg) -> None:
    pkg["ready_for_mint_handoff"] = True
    pkg["guardrails"]["ready_for_mint_handoff"] = True
    for gate in cn.GATE_NAMES:
        pkg["guardrails"]["gates"][gate] = "approved"


def test_forged_approval_on_uncleared_draft_refused(asset: Path, tmp_path: Path) -> None:
    pkg = copy.deepcopy(_build(asset))
    assert all(v is None for v in pkg["guardrails"]["flags"].values())
    _forge_all_approved(pkg)
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("flag", cn.CLEARANCE_FLAGS)
def test_forged_single_gate_approval_refused(asset: Path, tmp_path: Path, flag: str) -> None:
    clearance = dict(ALL_TRUE)
    clearance[flag] = None
    pkg = copy.deepcopy(_build(asset, clearance=clearance))
    _forge_all_approved(pkg)
    _assert_write_refused(pkg, tmp_path)


def test_missing_guardrail_flags_refused(asset: Path, tmp_path: Path) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    del pkg["guardrails"]["flags"]
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("bad_flags", [None, [], "flags", 1])
def test_non_dict_guardrail_flags_refused(asset: Path, tmp_path: Path, bad_flags) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["flags"] = bad_flags
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("flag", cn.CLEARANCE_FLAGS)
def test_missing_single_guardrail_flag_refused(asset: Path, tmp_path: Path, flag: str) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    del pkg["guardrails"]["flags"][flag]
    _assert_write_refused(pkg, tmp_path)


def test_extra_guardrail_flag_key_refused(asset: Path, tmp_path: Path) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["flags"]["unexpected_flag"] = True
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("bad", [1, 0, "true", "false", "approved", 1.0])
def test_non_bool_guardrail_flag_value_refused(asset: Path, tmp_path: Path, bad) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["flags"]["owner_approved"] = bad
    _assert_write_refused(pkg, tmp_path)
    pkg = copy.deepcopy(_build(asset))
    pkg["guardrails"]["flags"]["owner_approved"] = bad
    _assert_write_refused(pkg, tmp_path)


def test_extra_gate_key_refused(asset: Path, tmp_path: Path) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["gates"]["gate5_extra"] = "approved"
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("gate", cn.GATE_NAMES)
def test_missing_gate_key_refused(asset: Path, tmp_path: Path, gate: str) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    del pkg["guardrails"]["gates"][gate]
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("bad", [True, 1, None, "APPROVED", ""])
def test_invalid_gate_status_refused(asset: Path, tmp_path: Path, bad) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["gates"]["gate4_owner"] = bad
    _assert_write_refused(pkg, tmp_path)


def test_extra_guardrails_key_refused(asset: Path, tmp_path: Path) -> None:
    pkg = copy.deepcopy(_build(asset, clearance=ALL_TRUE))
    pkg["guardrails"]["override"] = True
    _assert_write_refused(pkg, tmp_path)


def test_rejected_flags_cannot_be_upgraded_to_pending(asset: Path, tmp_path: Path) -> None:
    clearance = dict(ALL_TRUE)
    clearance["owner_approved"] = False
    pkg = copy.deepcopy(_build(asset, clearance=clearance))
    pkg["guardrails"]["gates"]["gate4_owner"] = "pending"
    _assert_write_refused(pkg, tmp_path)


@pytest.mark.parametrize("declared", ["pending", "rejected"])
def test_declared_gate_downgrade_still_serializes(asset: Path, declared: str) -> None:
    clearance = dict(ALL_TRUE)
    clearance["gate4_owner"] = declared
    pkg = _build(asset, clearance=clearance)
    assert pkg["guardrails"]["gates"]["gate4_owner"] == declared
    assert pkg["ready_for_mint_handoff"] is False
    json.loads(serialize_collectible_package(pkg))


@pytest.mark.parametrize(
    "clearance",
    [None, ALL_TRUE, {**ALL_TRUE, "owner_approved": False}, {**ALL_TRUE, "rights_approved": None}],
)
def test_untampered_guardrails_serialize(asset: Path, tmp_path: Path, clearance) -> None:
    pkg = _build(asset, clearance=clearance)
    assert write_collectible_package(pkg, tmp_path / "ok.json").exists()


def _circular_list() -> list:
    items: list = [1]
    items.append(items)
    return items


def test_circular_list_in_metadata_extra_rejected(asset: Path) -> None:
    _reject_extra(asset, {"a": _circular_list()})


def test_circular_list_nested_in_dict_in_metadata_extra_rejected(asset: Path) -> None:
    _reject_extra(asset, {"outer": {"inner": [_circular_list()]}})


def test_circular_tuple_in_metadata_extra_rejected(asset: Path) -> None:
    items: list = []
    items.append(tuple(items) if items else items)
    _reject_extra(asset, {"a": items})


def test_circular_list_in_attributes_rejected(asset: Path) -> None:
    attrs: list = []
    attrs.append(attrs)
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=attrs)
    attrs2: list = [{"trait_type": "A", "value": "b"}]
    attrs2.append(attrs2)
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=attrs2)


def test_list_made_circular_after_build_rejected_at_serialize(asset: Path, tmp_path: Path) -> None:
    pkg = _build(asset, metadata_extra={"a": [1], "nested": {"b": [2]}})
    items = pkg["metadata"]["extra"]["a"]
    items.append(items)
    _assert_write_refused(pkg, tmp_path, "circ1.json")
    pkg = _build(asset, metadata_extra={"a": [1], "nested": {"b": [2]}})
    nested = pkg["metadata"]["extra"]["nested"]["b"]
    nested.append(nested)
    _assert_write_refused(pkg, tmp_path, "circ2.json")
    pkg = _build(asset, metadata_extra={"a": [1]})
    pkg["metadata"]["attributes"] = pkg["metadata"]["attributes"] + [pkg]
    _assert_write_refused(pkg, tmp_path, "circ3.json")


def test_overly_deep_lists_rejected(asset: Path) -> None:
    deep: list = []
    cur = deep
    for _ in range(cn.MAX_JSON_DEPTH * 3):
        nxt: list = []
        cur.append(nxt)
        cur = nxt
    _reject_extra(asset, {"a": deep})


def test_shared_non_circular_references_still_accepted(asset: Path) -> None:
    shared = [1, 2]
    pkg = _build(asset, metadata_extra={"a": shared, "b": {"c": shared}})
    assert pkg["metadata"]["extra"] == {"a": [1, 2], "b": {"c": [1, 2]}}


@pytest.mark.parametrize("cf", _CF_CHARS)
@pytest.mark.parametrize("base", [_LOCAL_A, _LOCAL_B])
@pytest.mark.parametrize("pos", [1, 3, 5])
def test_invisible_format_chars_cannot_hide_local_paths(asset: Path, cf: str, base: str, pos: int) -> None:
    bad = base[:pos] + cf + base[pos:]
    with pytest.raises(CollectibleNftError):
        _build(asset, description="see " + bad)
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"deep": {"p": bad}})
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"deep": [{bad: 1}]})
    pkg = _build(asset, metadata_extra={"p": "fine"})
    pkg["metadata"]["extra"]["p"] = bad
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


@pytest.mark.parametrize("cf", ["\u202e", "\u200b", "\u200c", "\u200d", "\u200e", "\u200f", "\u2066", "\ufeff", "\u00ad"])
@pytest.mark.parametrize("where", ["end", "middle", "start"])
def test_external_url_rejects_invisible_and_bidi_chars(asset: Path, cf: str, where: str) -> None:
    base = "https://example.com/c/1"
    url = {"end": base + cf, "middle": "https://exam" + cf + "ple.com/c/1", "start": cf + base}[where]
    with pytest.raises(CollectibleNftError):
        _build(asset, external_url=url)
    pkg = _build(asset, external_url=base)
    pkg["metadata"]["external_url"] = url
    with pytest.raises(CollectibleNftError):
        serialize_collectible_package(pkg)


@pytest.mark.parametrize(
    "bad",
    [
        "C:" + "\\" + "Users" + "\\" + "x",
        "D:/secret/x",
        "c:" + "\\" + "users",
        "see E:" + "\\" + "a",
        "C:" + "\u200b" + "\\" + "Users",
        "d:" + "\ufeff" + "/secret",
    ],
)
def test_windows_drive_paths_rejected(asset: Path, bad: str) -> None:
    with pytest.raises(CollectibleNftError):
        _build(asset, description=bad)
    with pytest.raises(CollectibleNftError):
        _build(asset, metadata_extra={"deep": {"p": bad}})
    with pytest.raises(CollectibleNftError):
        _build(asset, attributes=[{"trait_type": "Path", "value": bad}])


def test_non_drive_colon_text_still_accepted(asset: Path) -> None:
    assert _build(asset, description="ratio 1:2 at https://example.com/a")["metadata"]["description"]
