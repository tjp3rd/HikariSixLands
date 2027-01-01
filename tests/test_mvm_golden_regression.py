"""Existing dialogue, assembly and timeline outputs must match the recorded baseline."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "_mvm_golden_capture", ROOT / "tests/mvm_golden/capture.py"
)
assert _spec is not None and _spec.loader is not None
capture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture)

GROUPS = (
    "inputs",
    "dialogue_wav_envelope",
    "dialogue_seeded_prng",
    "other_shots",
    "renderer_direct",
    "episode_assembly",
    "dailies_reel",
    "timeline_exports",
    "sequence_plan",
)


@pytest.fixture(scope="module")
def golden():
    return json.loads(capture.GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("mvm_golden").resolve()


def _check_tools(golden: dict) -> None:
    try:
        capture.assert_tool_versions(golden.get("baseline_tools"))
    except AssertionError as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest.fixture(scope="module")
def current(workspace: Path, golden: dict):
    _check_tools(golden)
    return capture.capture(workspace)


@pytest.fixture(scope="module", autouse=True)
def recorded_toolchain(golden: dict):
    _check_tools(golden)


def _details(expected: Any, actual: Any, path: str = "") -> list[str]:
    if isinstance(expected, dict) and isinstance(actual, dict):
        details = []
        for key in sorted(set(expected) | set(actual)):
            child = f"{path}.{key}" if path else str(key)
            if key not in expected:
                details.append(f"{child}: unexpected {actual[key]!r}")
            elif key not in actual:
                details.append(f"{child}: missing (expected {expected[key]!r})")
            else:
                details.extend(_details(expected[key], actual[key], child))
        return details
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        details = []
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            details.extend(_details(left, right, f"{path}[{index}]"))
        return details
    if expected != actual:
        return [f"{path}: expected {expected!r}, got {actual!r}"]
    return []


def _diff(expected: dict, actual: dict) -> list[str]:
    problems = []
    for name in sorted(set(expected) | set(actual)):
        if name not in actual:
            problems.append(f"missing: {name}")
        elif name not in expected:
            problems.append(f"unexpected: {name}")
        elif expected[name] != actual[name]:
            left, right = expected[name], actual[name]
            if isinstance(left, dict) and isinstance(right, dict):
                details = "; ".join(_details(left, right))
                problems.append(f"changed: {name}: {details}")
            else:
                problems.append(f"changed: {name}: expected {left}, got {right}")
    return problems


@pytest.mark.parametrize("group", GROUPS)
def test_baseline_output_group_is_unchanged(group, golden, current) -> None:
    assert golden["outputs"]["groups"][group]
    problems = _diff(golden["outputs"]["groups"][group], current["groups"].get(group, {}))
    assert not problems, "\n".join(problems)


def test_all_groups_and_run_results_match(golden, current, workspace: Path) -> None:
    assert set(golden["outputs"]["groups"]) == set(current["groups"]) == set(GROUPS)
    assert current["runs"] == golden["outputs"]["runs"]
    assert current["mouth_drivers"] == {
        "wav_envelope": "wav_envelope",
        "seeded_prng": "seeded_prng",
    }
    for label in ("wav_envelope", "seeded_prng"):
        doc = capture.read_json(workspace / f"direct/{label}.json")
        assert len(doc["frame_sha256"]) == len(doc["drawn_mouths"]) == 48
        assert len(set(doc["drawn_mouths"])) > 1
    for run in current["runs"].values():
        assert run["passed"] is True
        assert run["cost_usd"] == 0.0


def test_golden_file_documents_every_normalization(golden) -> None:
    modes = set()
    for artifacts in golden["outputs"]["groups"].values():
        for rel, entry in artifacts.items():
            assert entry["mode"] == capture.mode_for(rel)
            assert len(entry["sha256"]) == 64
            int(entry["sha256"], 16)
            modes.add(entry["mode"])
    assert modes == set(golden["normalization"])
    assert golden["baseline_commit"] == "9bd7c54571aa2c69401f6a848b35947ba4e93310"


def _ffmpeg(*args: str) -> None:
    subprocess.run(
        pin_ffmpeg_args(["ffmpeg", "-nostdin", "-v", "error", "-y", *args]),
        check=True, capture_output=True, timeout=120,
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def media_sample(tmp_path: Path) -> dict[str, Path]:
    from PIL import Image

    root = tmp_path / "samples"
    root.mkdir()
    video = root / "video.mp4"
    changed_video = root / "changed_video.mp4"
    for dest, color in ((video, "red"), (changed_video, "blue")):
        _ffmpeg(
            "-f", "lavfi", "-i", f"color=c={color}:s=32x24:r=4:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(dest),
        )
    audio = root / "audio.wav"
    image = root / "image.png"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1", str(audio))
    Image.new("RGB", (8, 6), (10, 20, 30)).save(image, compress_level=0)
    return {"video": video, "changed_video": changed_video, "audio": audio, "image": image}


def test_normalization_preserves_content_and_detects_changes(
    tmp_path: Path, media_sample: dict[str, Path]
) -> None:
    """Only documented volatile fields are ignored; content changes still change hashes."""
    results = []
    for name, stamp, start in (
        ("first", "2026-01-01T00:00:00Z", 0),
        ("second", "2026-01-02T00:00:00Z", 0),
        ("third", "2026-01-02T00:00:00Z", 1),
    ):
        ws = (tmp_path / name).resolve()
        seq = ws / "assembled/sequence.json"
        reel = ws / "assembled/dailies_reel.mp4"
        source = ws / "runs/source.mp4"
        reel.parent.mkdir(parents=True)
        source.parent.mkdir(parents=True)
        shutil.copyfile(media_sample["video"], reel)
        shutil.copyfile(media_sample["video"], source)
        if name == "second":
            _ffmpeg("-i", str(media_sample["video"]), "-map", "0", "-c", "copy",
                    "-metadata", "title=different container metadata", str(tmp_path / "remux.mp4"))
            shutil.copyfile(tmp_path / "remux.mp4", reel)
            shutil.copyfile(tmp_path / "remux.mp4", source)
            assert _sha(reel) != _sha(media_sample["video"])
        capture.write_json(seq, {
            "path": str(reel), "start_s": start,
            "sequence": [{"path": str(source), "sha256": _sha(source)}],
        })
        capture.write_json(ws / "assembled/dailies.receipt.json", {
            "timestamp_utc": stamp,
            "input_hash": hashlib.sha256(_sha(source).encode("ascii")).hexdigest(),
            "output_paths": [str(reel), str(seq)],
            "output_hashes": [_sha(reel), _sha(seq)],
        })
        results.append({
            rel: capture.artifact(ws, rel)
            for rel in (
                "assembled/sequence.json",
                "assembled/dailies_reel.mp4",
                "assembled/dailies.receipt.json",
            )
        })
    assert results[0] == results[1]
    assert results[0]["assembled/sequence.json"] != results[2]["assembled/sequence.json"]
    assert results[0]["assembled/dailies.receipt.json"] != results[2]["assembled/dailies.receipt.json"]

    ws = (tmp_path / "third").resolve()
    shutil.copyfile(media_sample["changed_video"], ws / "assembled/dailies_reel.mp4")
    assert capture.artifact(ws, "assembled/dailies_reel.mp4") != results[2]["assembled/dailies_reel.mp4"]
    with pytest.raises(AssertionError, match="output hash does not match"):
        capture.artifact(ws, "assembled/dailies.receipt.json")
    assert _diff({"a": 1, "b": 2}, {"a": 3, "c": 4}) == [
        "changed: a: expected 1, got 3",
        "missing: b",
        "unexpected: c",
    ]
    assert _diff(
        {"clip.mp4": {"streams": [{"width": 32, "sha256": "a"}]}},
        {"clip.mp4": {"streams": [{"width": 64, "sha256": "a"}]}},
    ) == ["changed: clip.mp4: streams[0].width: expected 32, got 64"]


def test_decoded_media_records_properties_and_detects_pixel_and_audio_changes(
    tmp_path: Path, media_sample: dict[str, Path]
) -> None:
    from PIL import Image

    ws = tmp_path.resolve()
    for name in ("video.mp4", "audio.wav", "image.png"):
        shutil.copyfile(ws / "samples" / name, ws / name)
    video = capture.artifact(ws, "video.mp4")
    v, a = video["streams"]
    assert (v["type"], v["width"], v["height"], v["frame_count"], v["frame_rate"]) == (
        "video", 32, 24, 4, "4/1",
    )
    assert (a["type"], a["sample_rate"], a["channels"]) == ("audio", 48000, 1)
    # AAC encoders may retain up to one final 1024-sample block of padding.
    assert 48000 <= a["sample_count"] < 48000 + 1024

    audio = capture.artifact(ws, "audio.wav")
    assert len(audio["streams"]) == 1
    wav = audio["streams"][0]
    assert (wav["type"], wav["sample_rate"], wav["channels"], wav["sample_count"]) == (
        "audio", 48000, 1, 48000,
    )
    assert video["duration_s"] == 1.0

    image = capture.artifact(ws, "image.png")
    Image.new("RGB", (8, 6), (10, 20, 30)).save(ws / "compressed.png", compress_level=9)
    raw_compressed = _sha(ws / "compressed.png")
    assert raw_compressed != _sha(ws / "image.png")
    assert capture.artifact(ws, "compressed.png") == image
    assert image["streams"][0]["width"] == 8 and image["streams"][0]["height"] == 6

    receipt = ws / "episode/runs/receipts/shot/mastering.receipt.json"
    (ws / "episode").mkdir(exist_ok=True)
    shutil.copyfile(ws / "image.png", ws / "episode/out.png")
    capture.write_json(receipt, {
        "input_hash": _sha(ws / "audio.wav"),
        "output_paths": [str(ws / "episode/out.png")],
        "output_hashes": [_sha(ws / "episode/out.png")],
        "compressed_copy": raw_compressed,
        "unrelated": "f" * 64,
    })
    rel = receipt.relative_to(ws).as_posix()
    before = capture.artifact(ws, rel)

    # Re-encoding the same pixels and samples must not change dependent JSON.
    shutil.copyfile(ws / "compressed.png", ws / "episode/out.png")
    doc = capture.read_json(receipt)
    doc["output_hashes"] = [raw_compressed]
    capture.write_json(receipt, doc)
    assert capture.artifact(ws, rel) == before

    changed = Image.new("RGB", (8, 6), (10, 20, 30))
    changed.putpixel((0, 0), (11, 20, 30))
    changed.save(ws / "image.png")
    assert capture.artifact(ws, "image.png") != image

    audio_before = capture.artifact(ws, "audio.wav")
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1",
            str(ws / "audio.wav"))
    assert capture.artifact(ws, "audio.wav") != audio_before

    (ws / "broken.mp4").write_bytes(b"not a video")
    with pytest.raises(AssertionError, match="ffprobe failed"):
        capture.artifact(ws, "broken.mp4")


def test_stage_receipts_verify_and_normalize_composite_inputs(
    tmp_path: Path, media_sample: dict[str, Path]
) -> None:
    ws = (tmp_path / "stage").resolve()
    src = ws / "synthetic_3shot"
    shot = capture.SHOT_IDS[0]
    source = ws / "runs" / shot / "puppet_2d" / f"{shot}_puppet.mp4"
    output = ws / "runs" / shot / "post" / f"{shot}_post.mp4"
    source.parent.mkdir(parents=True)
    output.parent.mkdir(parents=True)
    shutil.copyfile(media_sample["video"], source)
    shutil.copyfile(media_sample["video"], output)
    capture.write_json(src / capture.SHOT_FILES[0], {
        "shot_id": shot, "route": "PuppetRoute", "post": {}, "fps": 24,
    })
    from animepipe.contract.paths import stage_input_hash

    def receipt_input() -> str:
        return stage_input_hash(
            "post", {"shot_id": shot, "post": {}, "audio": None, "fps": 24},
            [source], [("contract", src), ("runs", ws / "runs")],
        )

    render = ws / "runs/receipts" / shot / "puppet_2d.receipt.json"
    capture.write_json(render, {"output_paths": [source.relative_to(ws / "runs").as_posix()]})
    rel = f"runs/receipts/{shot}/post.receipt.json"

    def write_receipt() -> None:
        capture.write_json(ws / rel, {
            "stage": "post", "timestamp_utc": "2026-01-01T00:00:00Z",
            "input_hash": receipt_input(),
            "output_paths": [output.relative_to(ws / "runs").as_posix()],
            "output_hashes": [_sha(output)],
        })

    write_receipt()
    first = capture.artifact(ws, rel)
    remux = tmp_path / "remuxed.mp4"
    _ffmpeg("-i", str(source), "-map", "0", "-c", "copy", "-metadata", "title=remuxed", str(remux))
    assert _sha(remux) != _sha(source)
    shutil.copyfile(remux, source)
    write_receipt()
    assert capture.artifact(ws, rel) == first

    shutil.copyfile(media_sample["changed_video"], source)
    write_receipt()
    assert capture.artifact(ws, rel) != first

    doc = capture.read_json(ws / rel)
    doc["input_hash"] = "0" * 64
    capture.write_json(ws / rel, doc)
    with pytest.raises(AssertionError, match="input hash does not match"):
        capture.artifact(ws, rel)


@pytest.mark.parametrize("tool,label", [
    ("ffmpeg", "FFmpeg"),
    ("ffprobe", "FFprobe"),
    ("zlib", "zlib"),
    ("pillow", "Pillow"),
])
def test_tool_version_mismatch_fails_with_clear_message(tool, label, golden, monkeypatch) -> None:
    actual = capture.tool_versions()
    expected = dict(golden["baseline_tools"])
    assert set(expected) == {"ffmpeg", "ffprobe", "zlib", "pillow"}
    actual[tool] = "0.0-different"
    monkeypatch.setattr(capture, "tool_versions", lambda: actual)
    with pytest.raises(AssertionError) as exc:
        capture.assert_tool_versions(expected)
    assert (
        f"golden baseline captured with {label} {expected[tool]}, "
        f"this machine has 0.0-different;"
    ) in str(exc.value)
    if tool == "ffmpeg":
        assert str(exc.value).endswith("regenerate goldens or use the pinned FFmpeg")


def test_missing_recorded_versions_fail(golden) -> None:
    with pytest.raises(AssertionError, match="no recorded FFmpeg version"):
        capture.assert_tool_versions({})
    with pytest.raises(AssertionError, match="unknown tools"):
        capture.assert_tool_versions({**golden["baseline_tools"], "unknown": "1"})


def test_version_guard_stops_regression_before_capture(
    tmp_path: Path, workspace: Path, golden: dict, monkeypatch
) -> None:
    fake = tmp_path / "bin"
    fake.mkdir()
    wrapper = fake / "ffmpeg"
    wrapper.write_text("#!/bin/sh\necho 'ffmpeg version 99.0.0 simulated'\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake) + os.pathsep + os.environ["PATH"])

    def forbidden(*args, **kwargs):
        raise AssertionError("capture must not run when tool versions differ")

    monkeypatch.setattr(capture, "capture", forbidden)
    fixture = getattr(current, "__wrapped__", None)
    assert fixture is not None
    with pytest.raises(pytest.fail.Exception, match=r"this machine has 99\.0\.0"):
        fixture(workspace, golden)


def test_version_mismatch_fails_before_session_media_setup(tmp_path: Path) -> None:
    import sys

    fake = tmp_path / "bin"
    fake.mkdir()
    sentinel = tmp_path / "called-for-rendering"
    for tool in ("ffmpeg", "ffprobe"):
        wrapper = fake / tool
        wrapper.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-version" ]; then\n'
            f"    echo '{tool} version 99.0.0 simulated'\n"
            "    exit 0\n"
            "fi\n"
            f'touch "{sentinel}"\n'
            "exit 1\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(fake) + os.pathsep + os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("PYTEST_ADDOPTS", None)
    base = tmp_path / "child-temp"
    proc = subprocess.run(
        [
            sys.executable, "-B", "-m", "pytest", "-q", "-W", "error",
            "-p", "no:cacheprovider", "--basetemp", str(base),
            str(Path(__file__).resolve()) + "::test_baseline_output_group_is_unchanged[inputs]",
        ],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 1, output
    assert "this machine has 99.0.0; regenerate goldens or use the pinned FFmpeg" in output, output
    assert "1 error" in output and "skipped" not in output, output
    assert not sentinel.exists()
    assert not list(base.glob("smoke_session*"))
    assert not list(base.glob("mvm_golden*"))


def _ci_install_step() -> tuple[dict[str, str], str]:
    text = (ROOT / ".github/workflows/animepipe.yml").read_text(encoding="utf-8")
    block = text.split("      - name: Install ffmpeg\n", 1)[1].split("\n      - name:", 1)[0]
    env = dict(re.findall(r"^          (FFMPEG_[A-Z0-9_]+): (.+)$", block, re.MULTILINE))
    script = block.split("        run: |\n", 1)[1]
    import textwrap

    return env, textwrap.dedent(script)


def test_ci_ffmpeg_pin_matches_baseline_and_rejects_bad_checksum(tmp_path: Path, golden: dict) -> None:
    env, script = _ci_install_step()
    assert env["FFMPEG_VERSION"] == golden["baseline_tools"]["ffmpeg"]
    assert env["FFMPEG_VERSION"] == golden["baseline_tools"]["ffprobe"]
    assert re.fullmatch(
        r"https://github\.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-[0-9-]+/ffmpeg-[^/]+\.tar\.xz",
        env["FFMPEG_URL"],
    )
    assert re.fullmatch(r"[0-9a-f]{64}", env["FFMPEG_SHA256"])
    assert "latest" not in env["FFMPEG_URL"]

    # Run the actual CI installation script against local archives; no network.
    import io
    import sys
    import tarfile

    archive = tmp_path / "bundle.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        for tool in ("ffmpeg", "ffprobe"):
            data = f"#!/bin/sh\necho '{tool} version {env['FFMPEG_VERSION']}'\n".encode()
            info = tarfile.TarInfo(f"bundle/bin/{tool}")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    fake = tmp_path / "fake"
    fake.mkdir()
    curl = fake / "curl"
    curl.write_text(
        f"#!{sys.executable}\n"
        "import shutil, sys\n"
        f"shutil.copyfile({str(archive)!r}, sys.argv[sys.argv.index('--output') + 1])\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)

    for case, checksum, succeeds in (
        ("bad", "0" * 64, False),
        ("good", _sha(archive), True),
    ):
        runner = tmp_path / case
        runner.mkdir()
        github_path = runner / "github_path"
        github_path.write_text("", encoding="utf-8")
        run_env = {
            **os.environ, **env,
            "PATH": os.pathsep.join([
                str(fake), str(Path(sys.executable).parent), os.environ["PATH"],
            ]),
            "RUNNER_TEMP": str(runner),
            "GITHUB_PATH": str(github_path),
            "FFMPEG_SHA256": checksum,
        }
        proc = subprocess.run(
            ["bash", "-c", script], env=run_env, capture_output=True, text=True, timeout=60,
        )
        extracted = runner / "animepipe-ffmpeg/bin/ffmpeg"
        if succeeds:
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert extracted.is_file()
            assert github_path.read_text(encoding="utf-8").strip() == str(extracted.parent)
        else:
            assert proc.returncode != 0
            assert not extracted.exists()
            assert github_path.read_text(encoding="utf-8") == ""


def test_post_encode_pins_single_threaded_x264() -> None:
    """PostRecipe H.264 encode flags must pin single-threaded deterministic x264."""
    from animepipe.post import processor

    assert "-threads" in processor.ENCODE
    idx = processor.ENCODE.index("-threads")
    assert processor.ENCODE[idx + 1] == "1"
    assert "-x264-params" in processor.ENCODE
    x264_idx = processor.ENCODE.index("-x264-params")
    x264_params = processor.ENCODE[x264_idx + 1].split(":")
    assert "threads=1" in x264_params
    assert "sliced-threads=0" in x264_params
    assert "cpu-independent=1" in x264_params


def test_golden_encoders_are_cpu_count_invariant(tmp_path: Path) -> None:
    """Lossy H.264 encoders used by golden runs must not depend on host CPU count."""
    import sys

    if not hasattr(os, "sched_getaffinity"):
        return
    avail = sorted(os.sched_getaffinity(0))
    if len(avail) < 2:
        return
    cpu_sets = [[avail[0]], avail[: min(4, len(avail))]]
    if len(avail) > 4:
        cpu_sets.append(avail)

    # Prepare one deterministic 36-frame blend fixture in tmp_path.
    src_root = tmp_path / "src"
    pack = src_root / "asset_pack"
    pack.mkdir(parents=True)
    gen = capture.load_module("_mvm_cpu_inv_gen", ROOT / "tests/fixtures/make_synthetic_3shot.py")
    try:
        gen.ROOT = src_root
        gen.PACK = pack
        gen.background()
        gen.mannequin(pack / "hero_tmp_start.png", "side", blade=True, arm_angle="down")
        gen.mannequin(pack / "hero_tmp_end.png", "side", blade=True, arm_angle="up")
        gen.hero(pack / "hero_slash_start.png", end=False)
        gen.hero(pack / "hero_slash_end.png", end=True)
    finally:
        sys.modules.pop("_mvm_cpu_inv_gen", None)

    import numpy as np
    from PIL import Image

    seq_dir = tmp_path / "seq"
    seq_dir.mkdir()
    a = np.asarray(Image.open(pack / "hero_slash_start.png").convert("RGB"), dtype=np.float32)
    b = np.asarray(Image.open(pack / "hero_slash_end.png").convert("RGB"), dtype=np.float32)
    for i in range(36):
        t = i / 35
        Image.fromarray((a * (1 - t) + b * t).astype(np.uint8)).save(seq_dir / f"f_{i:06d}.png")

    worker = (
        "import importlib.util, os, sys; "
        "from pathlib import Path; "
        "cpus = [int(c) for c in sys.argv[1].split(',')]; "
        "os.sched_setaffinity(0, set(cpus)); "
        "root, src, seq, out_dir = (Path(p) for p in sys.argv[2:6]); "
        "spec = importlib.util.spec_from_file_location('gen', root / 'tests/fixtures/make_synthetic_3shot.py'); "
        "gen = importlib.util.module_from_spec(spec); spec.loader.exec_module(gen); "
        "gen.ROOT = out_dir; gen.PACK = src / 'asset_pack'; "
        "(out_dir / 'manual_handoff').mkdir(parents=True, exist_ok=True); "
        "gen.bridge_clip(out_dir / 'bridge.mp4'); "
        "from animepipe.post import processor; "
        "processor._encode(seq, 24.0, None, None, None, None, out_dir / 'post.mp4', 1.5)"
    )

    bridge_digests: list[tuple[str, dict[str, Any]]] = []
    post_digests: list[tuple[str, dict[str, Any]]] = []
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    for idx_run, cpus in enumerate(cpu_sets):
        run_dir = tmp_path / f"run_{idx_run}_{len(cpus)}cpu"
        run_dir.mkdir()
        proc = subprocess.run(
            [
                sys.executable, "-B", "-c", worker,
                ",".join(str(c) for c in cpus),
                str(ROOT), str(src_root), str(seq_dir), str(run_dir),
            ],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        bridge_digests.append((_sha(run_dir / "bridge.mp4"), capture.artifact(run_dir, "bridge.mp4")))
        post_digests.append((_sha(run_dir / "post.mp4"), capture.artifact(run_dir, "post.mp4")))

    for idx_run in range(1, len(cpu_sets)):
        assert bridge_digests[idx_run] == bridge_digests[0], (
            f"bridge_clip diverged between {len(cpu_sets[0])} CPU and {len(cpu_sets[idx_run])} CPUs"
        )
        assert post_digests[idx_run] == post_digests[0], (
            f"processor._encode diverged between {len(cpu_sets[0])} CPU and {len(cpu_sets[idx_run])} CPUs"
        )
