"""W2-D Send to Filmora, box side (BUILD-WAVES section 3.4 row W2-D; PLAN-v3 section 4.11 tests).

Synthetic media only. The song cut list input follows the W2-C format, treated as a
DRAFT contract, pending architecture lock at integration.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import subprocess
import wave
import zipfile
from pathlib import Path

import pytest

from animepipe.cache.dag_cache import validate_receipt
from animepipe.post.filmora_bundle import (
    SONG_MASTER_NORMALIZED,
    SONG_MASTER_ORIGINAL,
    build_filmora_bundle,
)
from animepipe.post.filmora_verify import (
    MAX_PART_BYTES,
    FilmoraBundleError,
    check_archive_entries,
    join_parts,
    name_problem,
    relative_path_problem,
    sha256_file,
    verify_delivery,
)
from animepipe.post.filmora_xml import parse_fcp7_xml
from animepipe.post.processor import assemble_dailies_reel
from animepipe.post.song_assembly import assemble_song

import test_mvm_song_assembly as w2c
import test_post_and_e2e as episode_fixture

ROOT = Path(__file__).resolve().parents[1]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args], check=True)


class SongOut:
    def __init__(self, d: Path) -> None:
        self.song = w2c.Song(d / "src")
        self.asm = d / "asm"
        receipt = assemble_song(self.song.cuts, self.song.master, self.song.sidecar, self.asm)
        assert receipt["passed"], receipt["errors"]
        self.cut_list = self.asm / "song_cut_list.json"


_SONG: dict[str, SongOut] = {}


@pytest.fixture(scope="module")
def song(tmp_path_factory: pytest.TempPathFactory) -> SongOut:
    if "s" not in _SONG:
        _SONG["s"] = SongOut(tmp_path_factory.mktemp("w2d_song"))
    return _SONG["s"]


@pytest.fixture(scope="module")
def episode(tmp_path_factory: pytest.TempPathFactory) -> Path:
    ws = tmp_path_factory.mktemp("w2d_episode")
    docs = episode_fixture.run_three(ws / "runs")
    shots = [Path(d["final_output"]) for d in docs]
    receipt = assemble_dailies_reel(shots, [{"shot_id": p.stem} for p in shots], ws / "assembled")
    assert receipt["passed"], receipt["errors"]
    return ws / "assembled"


def _build_song(song: SongOut, out: Path, **kw) -> tuple[dict, Path]:
    receipt = build_filmora_bundle(output_dir=out, project="placeholder_project", song_cut_list=song.cut_list, **kw)
    revision = receipt["shot_id"].rsplit("_", 1)[1]
    return receipt, out / "placeholder_project" / revision


def _request(out: Path, revision: str = "v001", project: str = "placeholder_project") -> dict:
    return json.loads((out / f"{project}_{revision}.transfer_request.json").read_text())


def _parts(out: Path, revision: str = "v001", project: str = "placeholder_project") -> list[Path]:
    return sorted((out / f"{project}_{revision}_parts").iterdir())


def _wav(path: Path) -> tuple[int, int, int]:
    with wave.open(str(path), "rb") as w:
        return w.getframerate(), w.getnchannels(), w.getnframes()


# --------------------------------------------------------------------------- #
# Bundle shape, receipt, both masters
# --------------------------------------------------------------------------- #
def test_song_bundle_layout_receipt_and_transfer_request(song: SongOut, tmp_path: Path) -> None:
    receipt, bundle = _build_song(song, tmp_path)
    validate_receipt(receipt)
    assert receipt["stage"] == "filmora_bundle" and receipt["passed"] is True
    assert receipt["cost_usd"] == 0.0
    for rel in ("cut_list.json", "timeline_relative.xml", "captions/captions.srt", "manifest.json",
                "README.txt", "reference/reference.mp4", SONG_MASTER_ORIGINAL, SONG_MASTER_NORMALIZED,
                ):
        assert (bundle / rel).is_file(), rel
    assert list((bundle / "clips").glob("*.mp4"))
    req = _request(tmp_path)
    assert req["status"] == "ready_to_send" and req["automatic_transfer"] is False
    assert req["destination"].endswith("FilmoraInbox\\placeholder_project\\v001\\")
    assert req["manifest_sha256"] == _sha(bundle / "manifest.json")
    assert req["zip"]["sha256"] == _sha(tmp_path / "placeholder_project_v001.zip")
    assert all(p["bytes"] <= MAX_PART_BYTES for p in req["parts"])
    on_disk = json.loads((tmp_path / "placeholder_project_v001.filmora_bundle_receipt.json").read_text())
    assert on_disk == receipt


def test_both_masters_present_and_hash_verified(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    cut = json.loads(song.cut_list.read_text())
    manifest = json.loads((bundle / "manifest.json").read_text())
    listed = {f["path"]: f for f in manifest["files"]}
    original = bundle / SONG_MASTER_ORIGINAL
    adjusted = bundle / SONG_MASTER_NORMALIZED
    assert original.is_file() and adjusted.is_file()
    assert _sha(original) == cut["master_audio"]["sha256"] == listed[SONG_MASTER_ORIGINAL]["sha256"]
    assert _sha(adjusted) == cut["normalized_master"]["sha256"] == listed[SONG_MASTER_NORMALIZED]["sha256"]
    assert _sha(original) != _sha(adjusted)
    assert {m["file"] for m in manifest["masters"]} == {SONG_MASTER_ORIGINAL, SONG_MASTER_NORMALIZED}
    bundle_cut = json.loads((bundle / "cut_list.json").read_text())
    assert {m["file"] for m in bundle_cut["masters"]} == {SONG_MASTER_ORIGINAL, SONG_MASTER_NORMALIZED}
    readme = (bundle / "README.txt").read_text()
    assert SONG_MASTER_ORIGINAL in readme and SONG_MASTER_NORMALIZED in readme
    xml = parse_fcp7_xml((bundle / "timeline_relative.xml").read_text())
    assert SONG_MASTER_ORIGINAL in xml["pathurls"] and SONG_MASTER_NORMALIZED in xml["pathurls"]
    enabled = {t["name"]: t["enabled"] for t in xml["audio_tracks"]}
    assert enabled["song_master_-14LUFS.wav"] == "TRUE"
    assert enabled["song_master_original.wav"] == "FALSE"
    assert _wav(original)[0] == 48000 and _wav(adjusted)[2] == cut["total_samples"]


def test_video_clips_are_delivered_without_audio(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    for clip in (bundle / "clips").glob("*.mp4"):
        streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(clip)],
                                            check=True, stdout=subprocess.PIPE).stdout)["streams"]
        assert not [s for s in streams if s["codec_type"] == "audio"], clip.name


def test_captions_from_caller_are_written_as_srt(song: SongOut, tmp_path: Path) -> None:
    cues = [{"start_sample": 0, "end_sample": 48000, "text": "la mo"},
            {"start_sample": 96000, "end_sample": 144000, "text": "bi oo"}]
    _, bundle = _build_song(song, tmp_path, captions=cues)
    srt = (bundle / "captions" / "captions.srt").read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,000" in srt and "00:00:02,000 --> 00:00:03,000" in srt
    with pytest.raises(FilmoraBundleError):
        _build_song(song, tmp_path / "late", captions=[{"start_sample": 0, "end_sample": 10**9, "text": "x"}])


# --------------------------------------------------------------------------- #
# Required tests (PLAN-v3 section 4.11)
# --------------------------------------------------------------------------- #
def test_xml_parses_and_timeline_matches_cut_list(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    xml = parse_fcp7_xml((bundle / "timeline_relative.xml").read_text())
    cut = json.loads(song.cut_list.read_text())
    assert xml["timebase"] == 24 and xml["ntsc"] == "FALSE"
    assert xml["video_track_count"] == 1
    assert xml["duration"] == cut["total_frames"]
    assert [(c["start"], c["end"]) for c in xml["video_clips"]] == [
        (c["record_start_frame"], c["record_end_frame"]) for c in cut["cuts"]]
    assert [c["in"] for c in xml["video_clips"]] == [c["source_in_frame"] for c in cut["cuts"]]


def test_paths_are_relative_with_forward_slashes(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    xml_text = (bundle / "timeline_relative.xml").read_text()
    xml = parse_fcp7_xml(xml_text)
    assert xml["pathurls"]
    for ref in xml["pathurls"]:
        assert relative_path_problem(ref) is None, ref
        assert (bundle / ref).is_file(), ref
    assert "/workspace" not in xml_text and "file://" not in xml_text and "\\" not in xml_text
    manifest = json.loads((bundle / "manifest.json").read_text())
    for f in manifest["files"]:
        assert relative_path_problem(f["path"]) is None
    bundle_cut = json.loads((bundle / "cut_list.json").read_text())
    assert all(relative_path_problem(c["file"]) is None for c in bundle_cut["cuts"])
    with zipfile.ZipFile(tmp_path / "placeholder_project_v001.zip") as zf:
        assert all(relative_path_problem(n) is None for n in zf.namelist())



def test_windows_invalid_names_are_rejected(song: SongOut, tmp_path: Path) -> None:
    for bad in ("a<b", "a>b", "a:b", 'a"b', "a|b", "a?b", "a*b", "CON", "nul.txt", "LPT1", "name.",
                "name ", "caf\u00e9"):
        assert name_problem(bad) is not None, bad
    for good in ("song_master_-14LUFS.wav", "song_master_original.wav", "v001", "clip_0001.mp4"):
        assert name_problem(good) is None, good
    for bad_project in ("bad:name", "CON", "trail."):
        with pytest.raises(FilmoraBundleError):
            build_filmora_bundle(output_dir=tmp_path, project=bad_project, song_cut_list=song.cut_list)
    assert not any(tmp_path.iterdir())


def test_relative_path_rules_reject_absolute_drive_and_parent(tmp_path: Path) -> None:
    for bad in ("/etc/passwd", "C:/x.mp4", "C:\\x.mp4", "../x.mp4", "clips/../../x.mp4", "a\\b.mp4",
                "file://localhost/x", "clips/a?.mp4"):
        assert relative_path_problem(bad) is not None, bad
    assert relative_path_problem("clips/clip_0001.mp4") is None


def test_path_traversal_in_archives_is_rejected(song: SongOut, tmp_path: Path) -> None:
    _build_song(song, tmp_path)
    for bad in ("../escape.txt", "placeholder_project_v001/../../escape.txt", "/abs.txt", "C:/abs.txt",
                "placeholder_project_v001/..\\escape.txt"):
        evil = tmp_path / "evil.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr(bad, b"x")
        with pytest.raises(FilmoraBundleError):
            check_archive_entries(evil)
    link = tmp_path / "link.zip"
    with zipfile.ZipFile(link, "w") as zf:
        info = zipfile.ZipInfo("placeholder_project_v001/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(FilmoraBundleError):
        check_archive_entries(link)
    req = _request(tmp_path)
    with pytest.raises(FilmoraBundleError):
        verify_delivery([tmp_path / "evil.zip"], tmp_path / "v", expected_zip_sha256=_sha(tmp_path / "evil.zip"),
                        expected_manifest_sha256=req["manifest_sha256"])
    assert not (tmp_path.parent / "escape.txt").exists()


def test_23976_fps_is_rejected(song: SongOut, tmp_path: Path) -> None:
    doc = json.loads(song.cut_list.read_text())
    bad_dir = tmp_path / "asm"
    shutil.copytree(song.asm, bad_dir)
    clip = tmp_path / "ntsc.mp4"
    _ff(["-f", "lavfi", "-i", "testsrc=size=320x180:rate=24000/1001", "-frames:v", "600", "-c:v", "libx264",
         "-threads", "1", "-pix_fmt", "yuv420p", str(clip)])
    target = (song.asm / doc["cuts"][0]["clip"]).resolve()
    for c in doc["cuts"]:
        src = (song.asm / c["clip"]).resolve()
        dst = bad_dir / Path(c["clip"]).name
        if not dst.exists():
            shutil.copyfile(clip if src == target else src, dst)
        c["clip"] = dst.name
        c["clip_sha256"] = _sha(dst)
    for key, name in (("master_audio", "master.wav"), ("normalized_master", "song_master_normalized.wav")):
        src = (song.asm / doc[key]["path"]).resolve()
        shutil.copyfile(src, bad_dir / name)
        doc[key]["path"] = name
    doc["sidecar"]["path"] = "song_sidecar.json"
    shutil.copyfile(song.song.sidecar, bad_dir / "song_sidecar.json")
    (bad_dir / "song_cut_list.json").write_text(json.dumps(doc))
    with pytest.raises(FilmoraBundleError, match="23.976"):
        build_filmora_bundle(output_dir=tmp_path / "out", project="placeholder_project",
                             song_cut_list=bad_dir / "song_cut_list.json")
    assert not (tmp_path / "out" / "placeholder_project").exists()


def test_44100_hz_audio_is_converted_and_recorded(episode: Path, tmp_path: Path) -> None:
    master = tmp_path / "master_44100.wav"
    frames = sum(1 for _ in [0])
    del frames
    seq = json.loads((episode / "sequence.json").read_text())
    total_frames = 0
    for e in seq["sequence"]:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                              "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", e["path"]],
                             check=True, stdout=subprocess.PIPE, text=True)
        total_frames += int(out.stdout.strip())
    seconds = total_frames / 24
    _ff(["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds:.6f}", "-c:a", "pcm_s16le",
         str(master)])
    assert _wav(master)[0] == 44100
    build_filmora_bundle(output_dir=tmp_path / "out", project="placeholder_episode", episode_sequence=episode / "sequence.json",
                         episode_master_audio=master)
    bundle = tmp_path / "out" / "placeholder_episode" / "v001"
    assert _wav(bundle / "audio" / "master.wav")[0] == 48000
    manifest = json.loads((bundle / "manifest.json").read_text())
    rec = [c for c in manifest["conversions"] if c.get("source_sample_rate_hz") == 44100]
    assert rec and rec[0]["delivery_sample_rate_hz"] == 48000 and rec[0]["source_sha256"] == _sha(master)


def test_split_and_rejoin_round_trip(song: SongOut, tmp_path: Path) -> None:
    _build_song(song, tmp_path, max_part_bytes=1024 * 1024)
    req = _request(tmp_path)
    parts = _parts(tmp_path)
    assert len(parts) == req["part_count"] >= 2
    assert all(p.stat().st_size <= 1024 * 1024 for p in parts)
    joined = tmp_path / "joined.zip"
    assert join_parts(parts, joined, req["parts"]) == _sha(tmp_path / "placeholder_project_v001.zip")
    assert joined.read_bytes() == (tmp_path / "placeholder_project_v001.zip").read_bytes()
    report = verify_delivery(parts, tmp_path / "verify", expected_zip_sha256=req["zip"]["sha256"],
                             expected_manifest_sha256=req["manifest_sha256"], expected_parts=req["parts"])
    assert report["passed"] is True
    with pytest.raises(FilmoraBundleError):
        build_filmora_bundle(output_dir=tmp_path / "big", project="placeholder_project", song_cut_list=song.cut_list,
                             max_part_bytes=MAX_PART_BYTES + 1)


def test_tampered_file_is_rejected(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    req = _request(tmp_path)
    parts = _parts(tmp_path)
    ok = verify_delivery(parts, tmp_path / "v0", expected_zip_sha256=req["zip"]["sha256"],
                         expected_manifest_sha256=req["manifest_sha256"])
    assert ok["passed"]
    # Tamper with an extracted bundle file.
    extracted = tmp_path / "v0" / "staging" / "placeholder_project_v001"
    victim = extracted / SONG_MASTER_ORIGINAL
    data = bytearray(victim.read_bytes())
    data[-1] ^= 0xFF
    victim.write_bytes(bytes(data))
    from animepipe.post.filmora_verify import verify_bundle_dir
    with pytest.raises(FilmoraBundleError, match="sha256 changed"):
        verify_bundle_dir(extracted, req["manifest_sha256"])
    # Tamper with an archive part.
    part = parts[0]
    raw = bytearray(part.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    part.write_bytes(bytes(raw))
    with pytest.raises(FilmoraBundleError):
        verify_delivery(parts, tmp_path / "v1", expected_zip_sha256=req["zip"]["sha256"],
                        expected_manifest_sha256=req["manifest_sha256"], expected_parts=req["parts"])
    # Tamper with the manifest.
    manifest = bundle / "manifest.json"
    manifest.write_text(manifest.read_text().replace("internal_test", "internal_tesT"))
    with pytest.raises(FilmoraBundleError, match="manifest.json sha256"):
        verify_bundle_dir(bundle, req["manifest_sha256"])


def test_existing_revision_is_never_overwritten(song: SongOut, tmp_path: Path) -> None:
    _, bundle = _build_song(song, tmp_path)
    before = {p.relative_to(tmp_path).as_posix(): sha256_file(p) for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(FilmoraBundleError, match="refusing to overwrite"):
        _build_song(song, tmp_path, revision="v001")
    # Without a revision, the next free revision is chosen; v001 stays untouched.
    receipt_next = build_filmora_bundle(output_dir=tmp_path, project="placeholder_project", song_cut_list=song.cut_list)
    assert receipt_next["shot_id"] == "placeholder_project_v002"
    assert (tmp_path / "placeholder_project" / "v002").is_dir()
    after = {k: v for k, v in {p.relative_to(tmp_path).as_posix(): sha256_file(p)
                              for p in tmp_path.rglob("*") if p.is_file()}.items() if k in before}
    assert before == after
    with pytest.raises(FilmoraBundleError, match="refusing to overwrite"):
        _build_song(song, tmp_path, revision="v002")
    assert bundle.is_dir()
    # Laptop step 5 mirror: placement refuses an existing revision folder.
    from animepipe.post.filmora_verify import place_revision
    inbox = tmp_path / "inbox"
    (inbox / "v001").mkdir(parents=True)
    (inbox / "v001" / "edited.txt").write_text("editor work")
    staging = tmp_path / "staging_copy"
    shutil.copytree(bundle, staging)
    with pytest.raises(FilmoraBundleError, match="already exists"):
        place_revision(staging, inbox, "v001")
    assert (inbox / "v001" / "edited.txt").read_text() == "editor work"
    assert place_revision(staging, inbox, "v003").is_dir()


def test_episode_assembly_regression(episode: Path, tmp_path: Path) -> None:
    seq_path = episode / "sequence.json"
    before = {p.relative_to(episode).as_posix(): sha256_file(p) for p in episode.rglob("*") if p.is_file()}
    receipt = build_filmora_bundle(output_dir=tmp_path, project="placeholder_episode", episode_sequence=seq_path,
                                   captions=[{"start_sample": 0, "end_sample": 24000, "text": "placeholder line"}])
    validate_receipt(receipt)
    after = {p.relative_to(episode).as_posix(): sha256_file(p) for p in episode.rglob("*") if p.is_file()}
    assert before == after
    bundle = tmp_path / "placeholder_episode" / "v001"
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["content_type"] == "episode"
    seq = json.loads(seq_path.read_text())
    cut = json.loads((bundle / "cut_list.json").read_text())
    assert len(cut["cuts"]) == len(seq["sequence"])
    xml = parse_fcp7_xml((bundle / "timeline_relative.xml").read_text())
    assert xml["duration"] == cut["total_frames"] == manifest["total_frames"]
    assert _wav(bundle / "audio" / "master.wav")[2] == cut["total_frames"] * 2000
    # No delivered file carries a Linux path or a parent-directory segment.
    for f in bundle.rglob("*"):
        if f.suffix in (".json", ".xml", ".txt", ".srt"):
            text = f.read_text(encoding="utf-8")
            assert "/workspace" not in text and '"../' not in text, f.name
    req = _request(tmp_path, project="placeholder_episode")
    assert verify_delivery(_parts(tmp_path, project="placeholder_episode"), tmp_path / "v",
                           expected_zip_sha256=req["zip"]["sha256"],
                           expected_manifest_sha256=req["manifest_sha256"])["passed"]


def test_blocked_clip_is_refused(song: SongOut, tmp_path: Path) -> None:
    cut = json.loads(song.cut_list.read_text())
    with pytest.raises(FilmoraBundleError, match="blocked"):
        _build_song(song, tmp_path, blocked_clip_ids=[cut["cuts"][0]["cut_id"]])


def test_changed_source_clip_is_refused(song: SongOut, tmp_path: Path) -> None:
    doc = json.loads(song.cut_list.read_text())
    doc["cuts"][0]["clip_sha256"] = "0" * 64
    bad = tmp_path / "song_cut_list.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(FilmoraBundleError):
        build_filmora_bundle(output_dir=tmp_path / "out", project="placeholder_project", song_cut_list=bad)
