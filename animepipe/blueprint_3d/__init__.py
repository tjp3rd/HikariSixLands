"""blueprint_3d: ControlPass planning, preprocessors, Blender bridge, and contact sheets."""

from animepipe.blueprint_3d.blender_bridge import (
    BRIDGE_PASSES,
    BlenderPassSpec,
    generate_blender_script,
    validate_blender_script,
)
from animepipe.blueprint_3d.blender_bridge import (
    build_blender_command as build_blender_bridge_command,
)
from animepipe.blueprint_3d.contact_sheet import (
    ContactSheetError,
    ContactSheetResult,
    ContactSheetTile,
    build_contact_sheet,
    contact_sheet_size,
)
from animepipe.blueprint_3d.control_pass import (
    STAGE,
    VALID_PASS_TYPES,
    ControlPassSpec,
    build_blender_command,
    check_blender_available,
    receipt_for_control_pass,
)
from animepipe.blueprint_3d.preprocessors import (
    PREPROCESSOR_PASSES,
    ControlPassPreprocessResult,
    PreprocessorError,
    extract_control_pass_map,
    extract_edge_map,
    extract_lineart_map,
    extract_luma_depth_proxy,
    generate_control_passes,
    load_hero_frame_luma,
    save_control_pass_png,
)

__all__ = [
    "BRIDGE_PASSES",
    "PREPROCESSOR_PASSES",
    "STAGE",
    "VALID_PASS_TYPES",
    "BlenderPassSpec",
    "ContactSheetError",
    "ContactSheetResult",
    "ContactSheetTile",
    "ControlPassPreprocessResult",
    "ControlPassSpec",
    "PreprocessorError",
    "build_blender_bridge_command",
    "build_blender_command",
    "build_contact_sheet",
    "check_blender_available",
    "contact_sheet_size",
    "extract_control_pass_map",
    "extract_edge_map",
    "extract_lineart_map",
    "extract_luma_depth_proxy",
    "generate_blender_script",
    "generate_control_passes",
    "load_hero_frame_luma",
    "receipt_for_control_pass",
    "save_control_pass_png",
    "validate_blender_script",
]
