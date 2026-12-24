"""Unit & regression tests for Phase 3 Chunk 3 — Slice 2.

Covers:
  1. compose_reference_board (480p <=6 cap, 1080p <=8 cap, fail-closed >cap,
     black gutters, clean header-free PNG default, deterministic panel_map sidecar).
  2. trim_reference_board_head (head_trim_required true/false, +1s pad,
     fail-closed invalid trim >= clip duration, PostRecipe integration).
  3. fallback_ladder.py (grok_imagine routing + Prompt Triage vs Execution Fallback split).
  4. prompt_ab.py per-roll telemetry (build, JSONL append/load, summary).
  5. Docs & glossary smoke checks (all 8 Phase 3 canonical terms + key doc sections).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.post.processor import (
    PostRecipeError,
    apply_post_recipe,
    probe,
    trim_reference_board_head,
)
from animepipe.skinning.fallback_ladder import (
    FAILURE_CATEGORY_EXECUTION_FALLBACK,
    FAILURE_CATEGORY_PROMPT_TRIAGE,
    FallbackLadder,
    classify_failure,
    route_execution_provider,
    select_fallback_rung,
    triage_or_fallback,
)
from animepipe.skinning.prompt_ab import (
    PromptABError,
    append_roll_telemetry,
    build_roll_telemetry,
    load_roll_telemetry,
    summarize_roll_telemetry,
)
from animepipe.skinning.reference_board import (
    PANEL_MAP_SCHEMA,
    ReferenceBoardPanel,
    compose_reference_board,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_panel_images(tmp_path: Path, count: int) -> list[Path]:
    paths: list[Path] = []
    for i in range(count):
        p = tmp_path / f'panel_{i + 1}.png'
        color = ((40 + i * 25) % 255, (80 + i * 19) % 255, (140 + i * 17) % 255)
        Image.new('RGB', (160, 120), color).save(p, format='PNG')
        paths.append(p)
    return paths


def _make_test_video(path: Path, duration_s: float = 3.0, fps: int = 24) -> Path:
    cmd = [
        'ffmpeg', '-y', '-v', 'error',
        '-f', 'lavfi', '-i', f'color=c=0x336699:s=320x180:r={fps}:d={duration_s}',
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-an', str(path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return path


# --------------------------------------------------------------------------- #
# 1. compose_reference_board
# --------------------------------------------------------------------------- #
def test_compose_reference_board_480p_cap_and_sidecar(tmp_path: Path):
    imgs = _make_panel_images(tmp_path, 6)
    panels = [
        ReferenceBoardPanel(
            source_path=p,
            role=f'hero_angle_{i + 1}',
            entity='wanderer_a',
            kind='character' if i < 4 else 'prop',
        )
        for i, p in enumerate(imgs)
    ]
    out_png = tmp_path / 'board_480p.png'
    pmap = compose_reference_board(panels, out_png, tier='480p', gutter_px=8)

    assert out_png.is_file()
    sidecar = tmp_path / 'board_480p.panel_map.json'
    assert sidecar.is_file()
    loaded = json.loads(sidecar.read_text(encoding='utf-8'))
    assert loaded == pmap
    assert pmap['schema'] == PANEL_MAP_SCHEMA
    assert pmap['tier'] == '480p'
    assert pmap['max_panels'] == 6
    assert pmap['header_free'] is True
    assert pmap['head_trim_required'] is True
    assert pmap['gutter_px'] == 8
    assert len(pmap['panels']) == 6

    # Verify black gutters at outer border and between columns/rows.
    arr = np.asarray(Image.open(out_png).convert('RGB'))
    assert np.all(arr[:8, :, :] == 0)  # top gutter is pure black (header-free)
    assert np.all(arr[:, :8, :] == 0)  # left gutter is pure black
    first_bbox = pmap['panels'][0]['bbox']
    gutter_x = first_bbox['x'] + first_bbox['width']
    assert np.all(arr[:, gutter_x : gutter_x + 8, :] == 0)


def test_compose_reference_board_1080p_allows_8_and_fails_closed_over_cap(tmp_path: Path):
    imgs = _make_panel_images(tmp_path, 9)
    out_1080 = tmp_path / 'board_1080p.png'
    pmap = compose_reference_board(imgs[:8], out_1080, tier='1080p')
    assert pmap['max_panels'] == 8
    assert len(pmap['panels']) == 8
    assert pmap['header_free'] is True

    # Fail-closed > 6 on 480p
    with pytest.raises(ValueError, match='at most 6 panels'):
        compose_reference_board(imgs[:7], tmp_path / 'bad480.png', tier='480p')

    # Fail-closed > 8 on 1080p
    with pytest.raises(ValueError, match='at most 8 panels'):
        compose_reference_board(imgs[:9], tmp_path / 'bad1080.png', tier='1080p')

    # Fail-closed empty panels and narrow gutter
    with pytest.raises(ValueError, match='at least 1 panel'):
        compose_reference_board([], tmp_path / 'empty.png', tier='480p')
    with pytest.raises(ValueError, match='gutter_px'):
        compose_reference_board(imgs[:2], tmp_path / 'gutter.png', tier='480p', gutter_px=2)


# --------------------------------------------------------------------------- #
# 2. trim_reference_board_head + PostRecipe integration
# --------------------------------------------------------------------------- #
def test_trim_reference_board_head_true_false_and_fail_closed(tmp_path: Path):
    src = _make_test_video(tmp_path / 'clip.mp4', duration_s=3.0, fps=24)

    # Passthrough when head_trim_required=False
    pass_out = tmp_path / 'passthrough.mp4'
    pass_audit = trim_reference_board_head(src, pass_out, head_trim_required=False, pad_s=1.0)
    assert pass_audit['trimmed'] is False
    assert pass_audit['cut_frames'] == 0
    assert pass_out.is_file()
    assert abs(pass_audit['output_duration_s'] - 3.0) < 0.15

    # +1.0s head trim when head_trim_required=True
    trim_out = tmp_path / 'trimmed.mp4'
    trim_audit = trim_reference_board_head(src, trim_out, head_trim_required=True, pad_s=1.0)
    assert trim_audit['trimmed'] is True
    assert trim_audit['cut_frames'] == 24
    assert abs(trim_audit['output_duration_s'] - 2.0) < 0.15
    assert trim_audit['output_frames'] == 48

    # Fail-closed when trim >= clip duration or invalid pad
    with pytest.raises(PostRecipeError, match='>= clip duration'):
        trim_reference_board_head(src, tmp_path / 'fail1.mp4', head_trim_required=True, pad_s=3.0)
    with pytest.raises(PostRecipeError, match='>= clip duration'):
        trim_reference_board_head(src, tmp_path / 'fail2.mp4', head_trim_required=True, pad_s=5.0)
    with pytest.raises(PostRecipeError, match='positive finite number'):
        trim_reference_board_head(src, tmp_path / 'fail3.mp4', head_trim_required=True, pad_s=0.0)


def test_apply_post_recipe_triggers_reference_board_head_trim(tmp_path: Path):
    src = _make_test_video(tmp_path / 'padded_clip.mp4', duration_s=3.0, fps=24)
    contract = {
        'shot_id': 'rb_post_test',
        'blueprint': {
            'provider': 'kling',
            'reference_board': {'path': 'board.png', 'head_trim_required': True},
        },
        'post': {
            'strip_ai_audio': True,
            'dedup_frames': False,
            'hit_stop': None,
            'impact_flash': None,
            'camera_shake': None,
            'upscale': 'none',
            'grade': 'none',
            'loudnorm': False,
        },
    }
    receipt = apply_post_recipe(src, contract, tmp_path / 'out')
    assert receipt['passed'], receipt['errors']
    audit_doc = json.loads((tmp_path / 'out' / 'rb_post_test_post_audit.json').read_text(encoding='utf-8'))
    assert 'a0_trim_reference_board_head' in audit_doc['stages']
    assert audit_doc['audit']['reference_board_head_trim']['trimmed'] is True
    out_info = probe(Path(receipt['output_paths'][0]))
    out_dur = float(out_info['format']['duration'])
    assert abs(out_dur - 2.0) < 0.15


# --------------------------------------------------------------------------- #
# 3. fallback_ladder.py: grok_imagine routing + Prompt Triage vs Execution Fallback
# --------------------------------------------------------------------------- #
def test_fallback_ladder_preserves_provider_and_routes_grok_imagine():
    kling_contract = {
        'shot_id': 's_kling_1',
        'route': 'BlueprintRoute',
        'duration_s': 5.0,
        'blueprint': {'provider': 'kling', 'execution_mode': 'manual_handoff'},
    }
    # Initial rung selection preserves kling and assigns valid kling control_mode.
    updated, _ = select_fallback_rung(kling_contract)
    assert updated['blueprint']['provider'] == 'kling'
    assert updated['blueprint']['control_mode'] == 'start_end_frame'

    # Execution fallback routes kling -> grok_imagine cleanly.
    assert route_execution_provider('kling') == 'grok_imagine'
    assert route_execution_provider('grok_imagine') == 'seedance'
    rerouted, audit = triage_or_fallback(kling_contract, 'HTTP 503 provider outage')
    assert audit['category'] == FAILURE_CATEGORY_EXECUTION_FALLBACK
    assert audit['action_type'] == 'provider_fallback'
    assert audit['provider_swapped'] is True
    assert audit['from_provider'] == 'kling'
    assert audit['to_provider'] == 'grok_imagine'
    assert rerouted['blueprint']['provider'] == 'grok_imagine'
    assert rerouted['blueprint']['control_mode'] == 'pinned_keyframes'


def test_fallback_ladder_prompt_triage_never_swaps_provider():
    kling_contract = {
        'shot_id': 's_triage_1',
        'route': 'BlueprintRoute',
        'duration_s': 6.0,
        'blueprint': {
            'provider': 'kling',
            'control_mode': 'start_end_frame',
            'execution_mode': 'manual_handoff',
        },
    }
    assert classify_failure('PREROLL_07_ENTITY_CARDINALITY_LOCK failed') == FAILURE_CATEGORY_PROMPT_TRIAGE
    assert classify_failure('missing anchor in beat 3') == FAILURE_CATEGORY_PROMPT_TRIAGE
    assert classify_failure('HTTP 429 rate limit exceeded') == FAILURE_CATEGORY_EXECUTION_FALLBACK

    ladder = FallbackLadder()
    unchanged, audit = ladder.triage_or_fallback(
        kling_contract, 'PREROLL_07_ENTITY_CARDINALITY_LOCK lint failure'
    )
    assert unchanged == kling_contract
    assert audit['category'] == FAILURE_CATEGORY_PROMPT_TRIAGE
    assert audit['action_type'] == 'repair_prompt'
    assert audit['provider_swapped'] is False
    assert audit['escalated'] is False
    assert unchanged['blueprint']['provider'] == 'kling'


# --------------------------------------------------------------------------- #
# 4. prompt_ab.py per-roll telemetry
# --------------------------------------------------------------------------- #
def test_prompt_ab_roll_telemetry_jsonl_and_summary(tmp_path: Path):
    log_path = tmp_path / 'rolls.jsonl'
    r1 = build_roll_telemetry(
        shot_id='sh_01',
        variant_id='A',
        compiled_prompt='[Asset Roles] 2d anime courtyard',
        model_target='kling-4.0',
        lint_fail_count=0,
        lint_warn_count=1,
        duration_s=5.0,
        triage_vs_fallback='none',
        outcome='pass',
    )
    r2 = build_roll_telemetry(
        shot_id='sh_01',
        variant_id='B',
        compiled_prompt='[Asset Roles] 2d anime courtyard alt',
        model_target='kling-4.5-preview',
        lint_fail_count=2,
        lint_warn_count=0,
        duration_s=10.0,
        triage_vs_fallback='prompt_triage',
        outcome='fail',
    )
    append_roll_telemetry(log_path, r1)
    append_roll_telemetry(log_path, r2)
    loaded = load_roll_telemetry(log_path)
    assert len(loaded) == 2
    assert loaded[0].prompt_sha256 == r1.prompt_sha256
    assert len(loaded[0].prompt_sha256) == 64

    summary = summarize_roll_telemetry(loaded)
    assert summary['total_rolls'] == 2
    assert summary['pass_rate'] == 0.5
    assert summary['total_lint_fails'] == 2
    assert summary['total_lint_warns'] == 1
    assert summary['total_duration_s'] == 15.0
    assert summary['triage_vs_fallback']['prompt_triage'] == 1
    assert summary['by_variant']['A']['pass'] == 1
    assert summary['by_model']['kling-4.5-preview']['fail'] == 1

    with pytest.raises(PromptABError):
        build_roll_telemetry(
            shot_id='sh_01', variant_id='A', model_target='kling-4.0',
            duration_s=-1.0, outcome='pass', compiled_prompt='x',
        )


# --------------------------------------------------------------------------- #
# 5. Docs & Glossary smoke check
# --------------------------------------------------------------------------- #
def test_phase3_docs_and_glossary_terms_present():
    glossary_text = (ROOT / 'docs/reference/glossary-12-terms.md').read_text(encoding='utf-8')
    required_8 = (
        'Prompt Brief',
        'Model Routing Matrix',
        'Pre-Roll Lint Pack',
        'Reference Board Policy',
        'Periodic Anchor Re-Injection',
        'Prompt-vs-PostRecipe Split',
        'Diegetic Foley Default',
        'Entity Cardinality Lock',
    )
    for term in required_8:
        assert f'`{term}`' in glossary_text, f'missing Phase 3 glossary term: {term}'

    beats_text = (ROOT / 'docs/how-to/direct-performance-beats.md').read_text(encoding='utf-8')
    for token in (
        'CONSTRAINTS',
        'camera_continuity_mode',
        'continuous_single_take',
        'hard_cut_multi_shot',
        'screen_direction_lock',
        'kinetic_signature',
        'acoustic_signature',
        'Periodic Anchor Re-Injection',
    ):
        assert token in beats_text, f'missing token in direct-performance-beats.md: {token}'

    matrix_text = (ROOT / 'docs/reference/provider-matrix.md').read_text(encoding='utf-8')
    for token in (
        'Kling 4.0 Native Omni',
        'Kling 4.5 Preview',
        '480p',
        '1080p',
        'Prompt Triage',
        'Execution Fallback',
        'grok_imagine',
    ):
        assert token in matrix_text, f'missing token in provider-matrix.md: {token}'


# --------------------------------------------------------------------------- #
# Pass 1 review regressions (items 1-23)
# --------------------------------------------------------------------------- #
def _board_contract(rb: dict) -> dict:
    return {
        'shot_id': 'rb_reg',
        'blueprint': {'provider': 'kling', 'reference_board': rb},
        'post': {
            'strip_ai_audio': True, 'dedup_frames': False, 'hit_stop': None,
            'impact_flash': None, 'camera_shake': None, 'upscale': 'none',
            'grade': 'none', 'loudnorm': False,
        },
    }


def _stages(out_dir: Path, shot_id: str = 'rb_reg') -> list[str]:
    doc = json.loads((out_dir / f'{shot_id}_post_audit.json').read_text(encoding='utf-8'))
    return doc['stages']


def _rec(**over):
    base = dict(
        shot_id='sh_01', variant_id='A', compiled_prompt='courtyard', model_target='kling-4.0',
        duration_s=5.0, outcome='pass',
    )
    base.update(over)
    return build_roll_telemetry(**base)


def test_reg01_panel_map_paths_are_portable(tmp_path: Path):
    imgs = _make_panel_images(tmp_path, 2)
    out = tmp_path / 'boards' / 'board.png'
    pmap = compose_reference_board([p.resolve() for p in imgs], out.resolve(), tier='480p')
    blob = (out.parent / 'board.panel_map.json').read_text(encoding='utf-8')
    assert '/tmp' not in blob and '/workspace' not in blob and str(tmp_path) not in blob
    assert pmap['board_path'] == 'board.png'
    assert pmap['sidecar_path'] == 'board.panel_map.json'
    for panel in pmap['panels']:
        assert not Path(panel['source_path']).is_absolute()
        assert '..' not in Path(panel['source_path']).parts


def test_reg02_error_messages_never_leak_host_paths(tmp_path: Path):
    from animepipe.skinning.reference_board import ReferenceBoardError

    missing = tmp_path / 'secret_dir' / 'missing.png'
    with pytest.raises(ValueError) as e1:
        compose_reference_board([missing], tmp_path / 'b.png')
    assert str(tmp_path) not in str(e1.value) and 'missing.png' in str(e1.value)

    corrupt = tmp_path / 'secret_dir' / 'corrupt.png'
    corrupt.parent.mkdir()
    corrupt.write_bytes(b'not an image')
    with pytest.raises(ReferenceBoardError) as e2:
        compose_reference_board([corrupt], tmp_path / 'b.png')
    assert str(tmp_path) not in str(e2.value)

    side_dir = tmp_path / 'side_dir'
    side_dir.mkdir()
    good = _make_panel_images(tmp_path, 1)
    with pytest.raises(ReferenceBoardError) as e3:
        compose_reference_board(good, tmp_path / 'b2.png', sidecar_path=side_dir)
    assert str(tmp_path) not in str(e3.value)
    assert not (tmp_path / 'b2.png').exists()

    with pytest.raises(PostRecipeError) as e4:
        trim_reference_board_head(tmp_path / 'secret_dir' / 'nope.mp4', tmp_path / 'o.mp4')
    assert str(tmp_path) not in str(e4.value)

    bad_video = tmp_path / 'secret_dir' / 'bad.mp4'
    bad_video.write_bytes(b'garbage')
    with pytest.raises(PostRecipeError) as e5:
        trim_reference_board_head(bad_video, tmp_path / 'o.mp4')
    assert str(tmp_path) not in str(e5.value) and '/secret_dir' not in str(e5.value)


def test_reg03_overflow_wrapped_in_typed_errors(tmp_path: Path):
    from animepipe.skinning.reference_board import ReferenceBoardError

    imgs = _make_panel_images(tmp_path, 1)
    for kw in ({'gutter_px': 10**400}, {'panel_size': (10**400, 10)}, {'panel_size': (10, -(10**400))}):
        with pytest.raises(ReferenceBoardError):
            compose_reference_board(imgs, tmp_path / 'b.png', **kw)
    src = _make_test_video(tmp_path / 'clip.mp4')
    for pad in (10**400, -(10**400)):
        with pytest.raises(PostRecipeError):
            trim_reference_board_head(src, tmp_path / 'o.mp4', pad_s=pad)
    c = _board_contract({'path': 'board.png'})
    c['post']['head_trim_pad_s'] = 10**400
    with pytest.raises(PostRecipeError):
        apply_post_recipe(src, c, tmp_path / 'po')
    for dur in (10**400, -(10**400)):
        with pytest.raises(PromptABError):
            _rec(duration_s=dur)
    log = tmp_path / 'big.jsonl'
    payload = _rec().to_dict()
    payload['duration_s'] = 10**400
    log.write_text(json.dumps(payload) + '\n', encoding='utf-8')
    with pytest.raises(PromptABError):
        load_roll_telemetry(log)


def test_reg04_jsonl_survives_unicode_line_separators(tmp_path: Path):
    log = tmp_path / 'u.jsonl'
    append_roll_telemetry(log, _rec(notes='a\u2028b\u0085c\u2029d'))
    append_roll_telemetry(log, _rec(variant_id='B'))
    raw = log.read_bytes()
    assert b'\xe2\x80\xa8' not in raw
    loaded = load_roll_telemetry(log)
    assert len(loaded) == 2
    assert loaded[0].notes.startswith('a') and loaded[1].variant_id == 'B'


def test_reg05_load_roll_telemetry_wraps_raw_exceptions(tmp_path: Path):
    deep = tmp_path / 'deep.jsonl'
    deep.write_text('[' * 100000 + ']' * 100000 + '\n', encoding='utf-8')
    with pytest.raises(PromptABError):
        load_roll_telemetry(deep)
    bad = tmp_path / 'bad_utf8.jsonl'
    bad.write_bytes(b'\xff\xfe\n')
    with pytest.raises(PromptABError) as e:
        load_roll_telemetry(bad)
    assert str(tmp_path) not in str(e.value)
    d = tmp_path / 'adir'
    d.mkdir()
    with pytest.raises(PromptABError):
        load_roll_telemetry(d)


def test_reg06_head_trim_defaults_true_when_reference_board_present(tmp_path: Path):
    src = _make_test_video(tmp_path / 'clip.mp4', duration_s=3.0)
    out = tmp_path / 'o1'
    assert apply_post_recipe(src, _board_contract({'path': 'board.png'}), out)['passed']
    assert 'a0_trim_reference_board_head' in _stages(out)
    out2 = tmp_path / 'o2'
    apply_post_recipe(src, _board_contract({'path': 'board.png', 'head_trim_required': False}), out2)
    assert 'a0_trim_reference_board_head' not in _stages(out2)


def test_reg07_symlinks_and_traversal_rejected(tmp_path: Path):
    imgs = _make_panel_images(tmp_path, 1)
    real = tmp_path / 'real'
    real.mkdir()
    target = real / 'target.png'
    Image.new('RGB', (10, 10)).save(target)
    link = tmp_path / 'link.png'
    link.symlink_to(target)
    with pytest.raises(ValueError, match='symlink'):
        compose_reference_board([link], tmp_path / 'b.png')
    linkdir = tmp_path / 'linkdir'
    linkdir.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        compose_reference_board(imgs, linkdir / 'b.png')
    with pytest.raises(ValueError, match=r"'\.\.'"):
        compose_reference_board(imgs, tmp_path / 'real' / '..' / 'b.png')

    src = _make_test_video(tmp_path / 'clip.mp4')
    victim = tmp_path / 'victim.mp4'
    victim.write_bytes(b'keep')
    out_link = tmp_path / 'out_link.mp4'
    out_link.symlink_to(victim)
    for flag in (True, False):
        with pytest.raises(PostRecipeError, match='symlink'):
            trim_reference_board_head(src, out_link, head_trim_required=flag)
    assert victim.read_bytes() == b'keep'
    with pytest.raises(PostRecipeError, match=r"'\.\.'"):
        trim_reference_board_head(src, tmp_path / 'real' / '..' / 'o.mp4')
    src_link = tmp_path / 'src_link.mp4'
    src_link.symlink_to(src)
    with pytest.raises(PostRecipeError, match='symlink'):
        trim_reference_board_head(src_link, tmp_path / 'o2.mp4')

    log_target = tmp_path / 'log_target.jsonl'
    log_link = tmp_path / 'log_link.jsonl'
    log_link.symlink_to(log_target)
    with pytest.raises(PromptABError, match='symlink'):
        append_roll_telemetry(log_link, _rec())
    assert not log_target.exists()
    with pytest.raises(PromptABError, match='symlink'):
        append_roll_telemetry(linkdir / 'l.jsonl', _rec())
    with pytest.raises(PromptABError, match=r"'\.\.'"):
        append_roll_telemetry(tmp_path / 'real' / '..' / 'l.jsonl', _rec())


def test_reg08_no_orphan_board_when_sidecar_write_fails(tmp_path: Path, monkeypatch):
    from animepipe.skinning import reference_board as rb_mod

    imgs = _make_panel_images(tmp_path, 2)
    out = tmp_path / 'board.png'

    def boom(*a, **k):
        raise OSError('disk full')

    monkeypatch.setattr(Path, 'write_text', boom)
    with pytest.raises(ValueError):
        rb_mod.compose_reference_board(imgs, out)
    assert not out.exists()


def test_reg09_panel_size_strict_validation_and_oom_cap(tmp_path: Path):
    imgs = _make_panel_images(tmp_path, 1)
    bad_sizes = [(True, 10), (10.0, 10), (float('nan'), 10), (float('inf'), 10), ('10', 10),
                 (0, 10), (-5, 10), (10**9, 10**9), (5000, 10), (10,), 'xx']
    for size in bad_sizes:
        with pytest.raises(ValueError):
            compose_reference_board(imgs, tmp_path / 'b.png', panel_size=size)
    for g in (True, 10**9, 2):
        with pytest.raises(ValueError):
            compose_reference_board(imgs, tmp_path / 'b.png', gutter_px=g)
    pmap = compose_reference_board(imgs, tmp_path / 'ok.png', panel_size=(100, 80))
    assert pmap['panels'][0]['bbox']['width'] == 100


def test_reg10_dash_prefixed_filenames(tmp_path: Path, monkeypatch):
    _make_test_video(tmp_path / 'clip.mp4')
    monkeypatch.chdir(tmp_path)
    import shutil as _sh
    _sh.copy2('clip.mp4', '-in.mp4')
    audit = trim_reference_board_head('-in.mp4', '-outdash.mp4', head_trim_required=True, pad_s=1.0)
    assert audit['trimmed'] is True
    assert (tmp_path / '-outdash.mp4').is_file()
    audit2 = trim_reference_board_head('clip.mp4', '-pass.mp4', head_trim_required=False)
    assert audit2['trimmed'] is False


@pytest.mark.parametrize('flag', ['false', 'true', 1, 0, None])
def test_reg11_non_bool_head_trim_required_rejected(tmp_path: Path, flag):
    src = _make_test_video(tmp_path / 'clip.mp4')
    with pytest.raises(PostRecipeError, match='boolean'):
        trim_reference_board_head(src, tmp_path / 'o.mp4', head_trim_required=flag)
    with pytest.raises(PostRecipeError, match='boolean'):
        apply_post_recipe(src, _board_contract({'path': 'b.png', 'head_trim_required': flag}), tmp_path / 'po')


@pytest.mark.parametrize('pad', [True, False, 'abc', None, float('nan'), float('inf'), 0, 0.0, -1.0])
def test_reg12_strict_pad_validation(tmp_path: Path, pad):
    src = _make_test_video(tmp_path / 'clip.mp4')
    with pytest.raises(PostRecipeError):
        trim_reference_board_head(src, tmp_path / 'o.mp4', pad_s=pad)
    c = _board_contract({'path': 'b.png'})
    c['post']['head_trim_pad_s'] = pad
    with pytest.raises(PostRecipeError):
        apply_post_recipe(src, c, tmp_path / 'po')


def test_reg13_audit_output_path_is_portable(tmp_path: Path, monkeypatch):
    src = _make_test_video(tmp_path / 'clip.mp4')
    audit = trim_reference_board_head(src, tmp_path / 'abs_out.mp4')
    assert not Path(audit['output_path']).is_absolute()
    monkeypatch.chdir(tmp_path)
    rel = trim_reference_board_head('clip.mp4', 'rel_out.mp4')
    assert rel['output_path'] == 'rel_out.mp4'
    out = tmp_path / 'po'
    apply_post_recipe(src, _board_contract({'path': 'b.png'}), out)
    doc = json.loads((out / 'rb_reg_post_audit.json').read_text(encoding='utf-8'))
    assert doc['audit']['reference_board_head_trim']['output_path'] == 'head_trimmed.mp4'


@pytest.mark.parametrize('reason,expected', [
    ('anchor frame download timeout', 'execution_fallback'),
    ('connection reset while fetching reference_board image', 'execution_fallback'),
    ('503 lint service unavailable', 'execution_fallback'),
    ('HTTP 429 rate limit exceeded', 'execution_fallback'),
    ('invalid prompt', 'prompt_triage'),
    ('prompt rejected by safety filter', 'prompt_triage'),
    ('content policy violation', 'prompt_triage'),
    ('PREROLL_07_ENTITY_CARDINALITY_LOCK failed', 'prompt_triage'),
    ('', 'prompt_triage'),
    ('something odd happened', 'prompt_triage'),
])
def test_reg14_failure_classification(reason, expected):
    assert classify_failure(reason) == expected
    contract = {'shot_id': 's', 'route': 'BlueprintRoute', 'duration_s': 5.0,
                'blueprint': {'provider': 'kling', 'execution_mode': 'manual_handoff'}}
    updated, audit = triage_or_fallback(contract, reason)
    if expected == 'prompt_triage':
        assert audit['provider_swapped'] is False
        assert updated['blueprint']['provider'] == 'kling'
    else:
        assert updated['blueprint']['provider'] == 'grok_imagine'


def test_reg15_fallback_ladder_hostile_inputs():
    contract = {'shot_id': 's', 'route': 'BlueprintRoute', 'blueprint': {'provider': 'kling'}}
    with pytest.raises(ValueError, match='surrogate'):
        triage_or_fallback(contract, 'timeout', chr(0xD800))
    with pytest.raises(ValueError, match='surrogate'):
        select_fallback_rung(contract, 'failed', chr(0xD800))
    for bad in (None, 'contract', 5, ['x']):
        with pytest.raises(ValueError, match='mapping'):
            triage_or_fallback(bad, 'timeout')
        with pytest.raises(ValueError, match='mapping'):
            select_fallback_rung(bad)


def test_reg16_direct_record_validated_before_append(tmp_path: Path):
    from dataclasses import replace

    from animepipe.skinning.prompt_ab import RollTelemetryRecord

    good = _rec()
    for i, rec_fields in enumerate([
        {'duration_s': float('nan')}, {'lint_fail_count': -5}, {'lint_warn_count': True},
        {'outcome': 'weird'}, {'triage_vs_fallback': 'other'},
    ]):
        # Bypass construction-time validation to simulate a tampered/direct instance.
        tampered = replace(good)
        for k, v in rec_fields.items():
            object.__setattr__(tampered, k, v)
        log = tmp_path / f'bad_{i}.jsonl'
        with pytest.raises(PromptABError):
            append_roll_telemetry(log, tampered)
        assert not log.exists()
        with pytest.raises(PromptABError):
            summarize_roll_telemetry([tampered])
    for rec_fields in ({'duration_s': float('nan')}, {'lint_fail_count': -5}, {'outcome': 'weird'}):
        with pytest.raises(PromptABError):
            replace(good, **rec_fields)
    assert isinstance(good, RollTelemetryRecord)


def test_reg17_surrogates_rejected_before_creating_log(tmp_path: Path):
    for field in ('shot_id', 'variant_id', 'model_target', 'notes', 'provider'):
        with pytest.raises(PromptABError, match='surrogate'):
            _rec(**{field: 'x' + chr(0xD800)})
    with pytest.raises(PromptABError, match='surrogate'):
        _rec(compiled_prompt='a' + chr(0xD800))
    log = tmp_path / 'sur.jsonl'
    good = _rec()
    object.__setattr__(good, 'notes', chr(0xD800))
    with pytest.raises(PromptABError):
        append_roll_telemetry(log, good)
    assert not log.exists()


def test_reg18_sub_microsecond_duration_rejected_and_roundtrip(tmp_path: Path):
    with pytest.raises(PromptABError, match='microsecond'):
        _rec(duration_s=1e-9)
    log = tmp_path / 'r.jsonl'
    append_roll_telemetry(log, _rec(duration_s=0.0000015))
    assert load_roll_telemetry(log)[0].duration_s == 0.000002 or load_roll_telemetry(log)[0].duration_s > 0


def test_reg19_20_locked_block_headers_and_reinjection_cadence():
    text = (ROOT / 'docs/how-to/direct-performance-beats.md').read_text(encoding='utf-8')
    assert '[Asset Roles]' in text and '[Overall Settings]' in text
    assert '[Scene & Style]' not in text and '[Characters & Anchors]' not in text
    assert 'every 10–12s or at every hard cut' in text
    assert 'every 2–3 beats' not in text


def test_reg21_string_panels_rejected(tmp_path: Path):
    for bad in ('panel.png', b'panel.png'):
        with pytest.raises(ValueError, match='sequence'):
            compose_reference_board(bad, tmp_path / 'b.png')


def test_reg22_append_to_file_without_trailing_newline(tmp_path: Path):
    log = tmp_path / 'n.jsonl'
    append_roll_telemetry(log, _rec())
    log.write_text(log.read_text(encoding='utf-8').rstrip('\n'), encoding='utf-8')
    append_roll_telemetry(log, _rec(variant_id='B'))
    lines = log.read_text(encoding='utf-8').split('\n')
    assert len([ln for ln in lines if ln.strip()]) == 2
    assert len(load_roll_telemetry(log)) == 2


@pytest.mark.parametrize('value', ['false', 'true', 1, 0, None])
def test_reg23_allow_provider_swap_strict_bool(value):
    contract = {'shot_id': 's', 'route': 'BlueprintRoute', 'blueprint': {'provider': 'kling'}}
    with pytest.raises(ValueError, match='boolean'):
        triage_or_fallback(contract, 'HTTP 503 outage', allow_provider_swap=value)
    with pytest.raises(ValueError, match='boolean'):
        FallbackLadder().triage_or_fallback(contract, 'HTTP 503 outage', allow_provider_swap=value)


# --------------------------------------------------------------------------- #
# Pass 2 review regressions (final items + nit)
# --------------------------------------------------------------------------- #
def test_p2_doc_block_descriptions_match_locked_order():
    text = (ROOT / 'docs/how-to/direct-performance-beats.md').read_text(encoding='utf-8')
    start = text.index('1. `[Asset Roles]`')
    mid = text.index('2. `[Overall Settings]`')
    end = text.index('3. `[Sequence of Events]`')
    roles, settings = text[start:mid], text[mid:end]
    assert start < mid < end
    assert 'named subjects' in roles and 'reference bindings' in roles and 'Entity Cardinality Lock' in roles
    assert 'medium' not in roles and 'aspect/lighting' not in roles
    assert 'medium' in settings and 'aspect/lighting' in settings and 'landmarks' in settings
    assert 'named subjects' not in settings and 'Entity Cardinality Lock' not in settings


@pytest.mark.parametrize('bad_bp', ['x', ['x']])
def test_p2_non_dict_blueprint_execution_swap_raises_clean_value_error(bad_bp):
    contract = {'shot_id': 's', 'route': 'BlueprintRoute', 'blueprint': bad_bp}
    for fn in (triage_or_fallback, FallbackLadder().triage_or_fallback):
        with pytest.raises(ValueError, match='blueprint must be an object') as ei:
            fn(contract, 'HTTP 503 provider outage')
        assert 'dictionary update sequence' not in str(ei.value)


def test_p2_empty_reference_board_dict_respects_head_trim_default(tmp_path: Path):
    src = _make_test_video(tmp_path / 'clip.mp4', duration_s=3.0)
    out = tmp_path / 'o_empty'
    assert apply_post_recipe(src, _board_contract({}), out)['passed']
    assert 'a0_trim_reference_board_head' in _stages(out)
    # No reference_board at all: no head trim.
    contract = _board_contract({})
    del contract['blueprint']['reference_board']
    out2 = tmp_path / 'o_none'
    assert apply_post_recipe(src, contract, out2)['passed']
    assert 'a0_trim_reference_board_head' not in _stages(out2)
