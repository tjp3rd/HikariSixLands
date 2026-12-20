"""contract: ShotContract / BeatSheet / SequenceContract / AssetPack schemas, splitter, patches, and ValidationGate."""

from animepipe.contract.asset_audit import AssetAuditReport, AuditFinding, audit_asset_pack
from animepipe.contract.asset_pack import AssetPack, compile_sheet, select_reference_slots
from animepipe.contract.director_patch import (
    DirectorPatchError,
    DirectorPatchResult,
    DirectorRevision,
    NoteAmendment,
    PromptAmendment,
    apply_director_revision,
    apply_director_revisions,
    canonical_contract_json,
    contract_fingerprint,
    parse_director_revision,
)
from animepipe.contract.scaffold import (
    SUPPORTED_ROUTES,
    build_asset_pack_sheet,
    build_beat_sheet,
    build_shot_contract,
    scaffold_shot,
)
from animepipe.contract.scene_splitter import (
    HeroFrameCarry,
    SceneSplitError,
    SceneSplitResult,
    SplitShot,
    canonical_shot_json,
    end_hero_frame,
    split_scene_to_shots,
    write_scene_split,
)
from animepipe.contract.sequence import (
    SequenceContract,
    SequenceValidationResult,
    canonical_sequence_json,
    load_sequence_contract,
    validate_sequence_contract,
)
from animepipe.contract.validation_gate import ValidationGate, ValidationResult, load_schema

__all__ = [
    "SUPPORTED_ROUTES",
    "AssetAuditReport",
    "AssetPack",
    "AuditFinding",
    "DirectorPatchError",
    "DirectorPatchResult",
    "DirectorRevision",
    "HeroFrameCarry",
    "NoteAmendment",
    "PromptAmendment",
    "SceneSplitError",
    "SceneSplitResult",
    "SequenceContract",
    "SequenceValidationResult",
    "SplitShot",
    "ValidationGate",
    "ValidationResult",
    "apply_director_revision",
    "apply_director_revisions",
    "audit_asset_pack",
    "build_asset_pack_sheet",
    "build_beat_sheet",
    "build_shot_contract",
    "canonical_contract_json",
    "canonical_sequence_json",
    "canonical_shot_json",
    "compile_sheet",
    "contract_fingerprint",
    "end_hero_frame",
    "load_schema",
    "load_sequence_contract",
    "parse_director_revision",
    "scaffold_shot",
    "select_reference_slots",
    "split_scene_to_shots",
    "validate_sequence_contract",
    "write_scene_split",
]
