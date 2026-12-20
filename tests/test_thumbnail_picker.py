"""Tests for deterministic hero thumbnail selection (animepipe.post.thumbnail_picker).

All fixtures are synthetic clips generated with ffmpeg lavfi sources in tmp_path.
Everything is offline: network access is blocked for every test.
"""

from __future__ import annotations

import ast
import hashlib
import json
import socket
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter

from animepipe.post import thumbnail_picker as tp
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "animepipe" / "post" / "thumbnail_picker.py"
SIZE = 64
FPS = 10


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *args],
        check=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def _pattern(seed: int, block: int = 4) -> Image.Image:
    rng = np.random.default_rng(seed)
    cells = rng.integers(40, 216, size=(SIZE // block, SIZE // block, 3), dtype=np.int64)
    arr = np.repeat(np.repeat(cells, block, axis=0), block, axis=1).astype(np.uint8)
    return Image.fromarray(arr, "RGB")


def _encode(frames: list[Image.Image], dst: Path) -> Path:
    seq = dst.parent / (dst.stem + "_seq")
    seq.mkdir()
    for i, img in enumerate(frames):
        img.save(seq / f"f_{i:04d}.png")
    _ffmpeg(
        ["-framerate", str(FPS), "-i", str(seq / "f_%04d.png"), "-c:v", "ffv1", str(dst)]
    )
    return dst


@pytest.fixture
def mixed_clip(tmp_path: Path) -> Path:
    """10 black, 10 detailed mid-tone pattern, 10 white frames (lossless)."""
    black = Image.new("RGB", (SIZE, SIZE), (0, 0, 0))
    white = Image.new("RGB", (SIZE, SIZE), (255, 255, 255))
    frames = [black] * 10 + [_pattern(i) for i in range(10)] + [white] * 10
    return _encode(frames, tmp_path / "mixed.mkv")


@pytest.fixture
def flat_clip(tmp_path: Path) -> Path:
    """Identical mid-grey frames: every candidate ties on score."""
    grey = Image.new("RGB", (SIZE, SIZE), (128, 128, 128))
    return _encode([grey] * 12, tmp_path / "flat.mkv")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- scoring


def test_score_is_bounded_and_deterministic() -> None:
    img = _pattern(3)
    a = tp.score_frame_pil(img)
    b = tp.score_frame_pil(img.copy())
    assert a == b
    assert 0.0 <= a <= 1.0


def test_sharp_frame_scores_above_blurred_copy() -> None:
    img = _pattern(5, block=2)
    blurred = img.filter(ImageFilter.GaussianBlur(radius=3))
    assert tp.score_frame_pil(img) > tp.score_frame_pil(blurred)


@pytest.mark.parametrize("colour", [(0, 0, 0), (255, 255, 255), (8, 8, 8), (250, 250, 250)])
def test_black_and_overexposed_frames_are_penalised(colour: tuple[int, int, int]) -> None:
    bad = Image.new("RGB", (SIZE, SIZE), colour)
    assert tp.score_frame_pil(bad) == 0.0
    assert tp.score_frame_pil(_pattern(7)) > 0.5


def test_flat_mid_grey_beats_flat_black_but_loses_to_detail() -> None:
    grey = tp.score_frame_pil(Image.new("RGB", (SIZE, SIZE), (128, 128, 128)))
    assert grey > tp.score_frame_pil(Image.new("RGB", (SIZE, SIZE), (0, 0, 0)))
    assert tp.score_frame_pil(_pattern(9)) > grey


def test_low_contrast_scores_below_high_contrast() -> None:
    base = np.asarray(_pattern(11), dtype=np.float64)
    low = Image.fromarray((128 + (base - 128) * 0.1).astype(np.uint8), "RGB")
    assert tp.score_frame_pil(Image.fromarray(base.astype(np.uint8), "RGB")) > tp.score_frame_pil(low)


def test_score_accepts_non_rgb_modes_and_tiny_images() -> None:
    assert tp.score_frame_pil(Image.new("L", (SIZE, SIZE), 128)) >= 0.0
    assert tp.score_frame_pil(Image.new("RGB", (2, 2), (100, 100, 100))) >= 0.0


def test_score_rejects_non_image() -> None:
    with pytest.raises(tp.ThumbnailPickerError):
        tp.score_frame_pil("not an image")


# ---------------------------------------------------------------- candidates


def test_extract_candidates_writes_pngs_and_json(mixed_clip: Path, tmp_path: Path) -> None:
    out = tmp_path / "cands"
    report = tp.extract_thumbnail_candidates(mixed_clip, out, count=4)
    assert isinstance(report, tp.ThumbnailReport)
    assert len(report.candidates) == 4
    assert report.frame_count == 30
    assert report.fps == pytest.approx(FPS)
    assert (report.width, report.height) == (SIZE, SIZE)
    for cand in report.candidates:
        assert isinstance(cand, tp.ThumbnailCandidate)
        assert cand.image_file is not None
        with Image.open(out / cand.image_file) as im:
            assert im.format == "PNG"
            assert im.size == (SIZE, SIZE)
    data = json.loads((out / "thumbnail_candidates.json").read_text(encoding="utf-8"))
    assert data["hero"]["frame_index"] == report.hero.frame_index
    assert data["source"] == "mixed.mkv"
    assert len(data["candidates"]) == 4


def test_candidates_are_ranked_and_skip_black_and_white(
    mixed_clip: Path, tmp_path: Path
) -> None:
    report = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "c", count=5)
    scores = [c.score for c in report.candidates]
    assert scores == sorted(scores, reverse=True)
    assert report.hero == report.candidates[0]
    for cand in report.candidates:
        assert 10 <= cand.frame_index < 20
        assert cand.timestamp_s == pytest.approx(cand.frame_index / FPS)


def test_default_count_is_five(mixed_clip: Path, tmp_path: Path) -> None:
    report = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "d")
    assert len(report.candidates) == 5


def test_count_larger_than_frame_count_returns_all_frames(
    flat_clip: Path, tmp_path: Path
) -> None:
    report = tp.extract_thumbnail_candidates(flat_clip, tmp_path / "e", count=100)
    assert len(report.candidates) == 12
    assert sorted(c.frame_index for c in report.candidates) == list(range(12))


def test_ties_break_by_lowest_frame_index(flat_clip: Path, tmp_path: Path) -> None:
    report = tp.extract_thumbnail_candidates(flat_clip, tmp_path / "f", count=12)
    assert len({c.score for c in report.candidates}) == 1
    assert [c.frame_index for c in report.candidates] == list(range(12))
    hero = tp.pick_hero_thumbnail(flat_clip, tmp_path / "flat_hero.png")
    assert hero.hero.frame_index == 0


@pytest.mark.parametrize("bad", [0, -1, 1001, 2.5, True, "3", None])
def test_invalid_count_rejected(mixed_clip: Path, tmp_path: Path, bad: object) -> None:
    with pytest.raises(tp.ThumbnailPickerError):
        tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "g", count=bad)


def test_out_dir_that_is_a_file_rejected(mixed_clip: Path, tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(tp.ThumbnailPickerError):
        tp.extract_thumbnail_candidates(mixed_clip, target)


# ---------------------------------------------------------------- hero


def test_pick_hero_writes_png_and_json(mixed_clip: Path, tmp_path: Path) -> None:
    out = tmp_path / "nested" / "hero.png"
    report = tp.pick_hero_thumbnail(mixed_clip, out)
    assert out.is_file()
    with Image.open(out) as im:
        assert im.format == "PNG"
    assert 10 <= report.hero.frame_index < 20
    assert report.image_path == str(out)
    report_path = tmp_path / "nested" / "hero.thumbnail.json"
    assert report.report_path == str(report_path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["image_file"] == "hero.png"
    assert data["hero"]["frame_index"] == report.hero.frame_index
    assert report.candidates[0] == report.hero


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".PNG"])
def test_pick_hero_supports_jpeg_and_case(
    mixed_clip: Path, tmp_path: Path, suffix: str
) -> None:
    out = tmp_path / f"hero{suffix}"
    tp.pick_hero_thumbnail(mixed_clip, out)
    with Image.open(out) as im:
        assert im.format == ("PNG" if suffix.lower() == ".png" else "JPEG")


def test_hero_matches_top_candidate(mixed_clip: Path, tmp_path: Path) -> None:
    hero = tp.pick_hero_thumbnail(mixed_clip, tmp_path / "h.png")
    cands = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "hc", count=1)
    assert hero.hero.frame_index == cands.hero.frame_index


def test_outputs_are_byte_identical_across_runs(mixed_clip: Path, tmp_path: Path) -> None:
    a = tp.pick_hero_thumbnail(mixed_clip, tmp_path / "a" / "hero.jpg")
    b = tp.pick_hero_thumbnail(mixed_clip, tmp_path / "b" / "hero.jpg")
    assert _sha(Path(a.image_path or "")) == _sha(Path(b.image_path or ""))
    assert _sha(Path(a.report_path)) == _sha(Path(b.report_path))
    ca = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "ca")
    cb = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "cb")
    assert _sha(Path(ca.report_path)) == _sha(Path(cb.report_path))
    for x, y in zip(ca.candidates, cb.candidates, strict=True):
        assert x.image_file == y.image_file
        assert _sha(tmp_path / "ca" / (x.image_file or "")) == _sha(
            tmp_path / "cb" / (y.image_file or "")
        )
    assert ca.to_dict() == cb.to_dict()


def test_reports_contain_no_absolute_paths(mixed_clip: Path, tmp_path: Path) -> None:
    report = tp.pick_hero_thumbnail(mixed_clip, tmp_path / "hero.png")
    text = Path(report.report_path).read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    cands = tp.extract_thumbnail_candidates(mixed_clip, tmp_path / "c")
    assert str(tmp_path) not in Path(cands.report_path).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["hero.bmp", "hero", "hero.gif"])
def test_unsupported_output_suffix_rejected(
    mixed_clip: Path, tmp_path: Path, name: str
) -> None:
    with pytest.raises(tp.ThumbnailPickerError):
        tp.pick_hero_thumbnail(mixed_clip, tmp_path / name)


def test_missing_and_invalid_video_rejected(tmp_path: Path) -> None:
    with pytest.raises(tp.ThumbnailPickerError):
        tp.pick_hero_thumbnail(tmp_path / "missing.mp4", tmp_path / "o.png")
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    with pytest.raises(tp.ThumbnailPickerError):
        tp.extract_thumbnail_candidates(junk, tmp_path / "j")
    with pytest.raises(tp.ThumbnailPickerError):
        tp.pick_hero_thumbnail("", tmp_path / "o.png")


def test_audio_only_input_rejected(tmp_path: Path) -> None:
    wav = tmp_path / "tone.wav"
    _ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=0.5", str(wav)])
    with pytest.raises(tp.ThumbnailPickerError):
        tp.pick_hero_thumbnail(wav, tmp_path / "o.png")


def test_single_frame_video(tmp_path: Path) -> None:
    clip = _encode([_pattern(2)], tmp_path / "one.mkv")
    report = tp.pick_hero_thumbnail(clip, tmp_path / "one.png")
    assert report.frame_count == 1
    assert report.hero.frame_index == 0


# ---------------------------------------------------------------- guardrails


def test_public_exports() -> None:
    for name in (
        "ThumbnailCandidate",
        "ThumbnailReport",
        "score_frame_pil",
        "extract_thumbnail_candidates",
        "pick_hero_thumbnail",
    ):
        assert name in tp.__all__
        assert hasattr(tp, name)
    assert len(tp.__all__) == len(set(tp.__all__))


def test_every_subprocess_call_has_non_none_timeout() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"run", "check_output", "check_call", "Popen", "wait", "communicate"}
    ]
    assert calls
    for call in calls:
        kw = {k.arg: k.value for k in call.keywords}
        assert "timeout" in kw
        value = kw["timeout"]
        assert not (isinstance(value, ast.Constant) and value.value is None)


def test_timeout_expiry_becomes_picker_error(
    mixed_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _expire(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1)

    monkeypatch.setattr(tp.subprocess, "run", _expire)
    with pytest.raises(tp.ThumbnailPickerError, match="timed out"):
        tp.pick_hero_thumbnail(mixed_clip, tmp_path / "t.png")


def test_module_and_tests_have_no_private_or_retired_terms() -> None:
    for path in (MODULE, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        lowered = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in lowered
        assert ("I" + "GS") not in text
        assert ("/work" + "space/") not in text
        assert ("/home" + "/box/") not in text
