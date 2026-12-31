"""Offline tests for the HubertFA and MFA adapters using fake tools and invented syllables."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import sys
import wave
import zipfile
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest

from animepipe.lipsync.adapters import hubertfa, mfa
from animepipe.lipsync.adapters.base import TimingAdapter, TimingRequest
from animepipe.lipsync.component_registry import (
    ComponentUnavailableError,
    load_component_registry,
)
from animepipe.lipsync.pronunciation import ARPABET

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="fake executables use POSIX scripts"
)

ADAPTERS = {"hubertfa": hubertfa.HubertFAAdapter, "mfa": mfa.MFAAdapter}
TEST_MFA_VERSION = "3.3.8"


def _grid(intervals, *, short=False, tier="phones"):
    nl = chr(10)
    out = ['File type = "ooTextFile"', 'Object class = "TextGrid"', ""]
    if short:
        out += [
            "0",
            "1",
            "<exists>",
            "2",
            '"IntervalTier"',
            '"words"',
            "0",
            "1",
            "1",
            "0",
            "1",
            '"zavolu"',
            '"IntervalTier"',
            json.dumps(tier),
            "0",
            "1",
            str(len(intervals)),
        ]
        for begin, end, label in intervals:
            out += [str(begin), str(end), json.dumps(label, ensure_ascii=False)]
        return nl.join(out) + nl
    out += [
        "xmin = 0",
        "xmax = 1",
        "tiers? <exists>",
        "size = 2",
        "item []:",
        "    item [1]:",
        '        class = "IntervalTier"',
        '        name = "words"',
        "        xmin = 0",
        "        xmax = 1",
        "        intervals: size = 1",
        "        intervals [1]:",
        "            xmin = 0",
        "            xmax = 1",
        '            text = "zavolu"',
        "    item [2]:",
        '        class = "IntervalTier"',
        f"        name = {json.dumps(tier)}",
        "        xmin = 0",
        "        xmax = 1",
        f"        intervals: size = {len(intervals)}",
    ]
    for idx, (begin, end, label) in enumerate(intervals, start=1):
        out += [
            f"        intervals [{idx}]:",
            f"            xmin = {begin}",
            f"            xmax = {end}",
            f"            text = {json.dumps(label, ensure_ascii=False)}",
        ]
    return nl.join(out) + nl


FAKE_TOOL = r"""
import csv, json, os, sys, time, wave
from pathlib import Path

env_root = Path(__file__).parent.parent
tool = Path(__file__).name
args = sys.argv[1:]
config_path = env_root / "fake.json"
config = json.loads(config_path.read_text()) if config_path.exists() else {}

def record(data):
    with (env_root / "calls.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(data) + chr(10))

if args == ["--version"] or args == ["version"]:
    record({"probe": args})
    print(config.get("version", "0.0.7" if tool == "hubertfa" else "3.3.8"))
    sys.exit(0)

def arg(name):
    return args[args.index(name) + 1]

if tool == "hubertfa":
    corpus, output = Path(arg("-wf")), Path(arg("-o"))
    dictionary = Path(arg("--dictionary")) if "--dictionary" in args else None
else:
    corpus, dictionary, output = Path(args[1]), Path(args[2]), Path(args[4])

parts = []
for wav in sorted(corpus.glob("*.wav")):
    with wave.open(str(wav), "rb") as w:
        frames = w.readframes(w.getnframes())
    parts.append({
        "name": wav.stem,
        "lab": wav.with_suffix(".lab").read_text(encoding="utf-8"),
        "frames": len(frames) // 2,
        "first": int.from_bytes(frames[:2], "little", signed=True),
    })
record({
    "args": args,
    "cwd": os.getcwd(),
    "parts": parts,
    "dictionary": dictionary.read_text(encoding="utf-8") if dictionary else None,
    "pythonpath": os.environ.get("PYTHONPATH"),
    "path0": os.environ.get("PATH", "").split(os.pathsep)[0],
})
behavior = config.get("behavior", "ok")
if behavior == "fail":
    print("synthetic alignment failure", file=sys.stderr)
    sys.exit(7)
if behavior == "timeout":
    time.sleep(30)
    sys.exit(0)
if behavior == "missing":
    sys.exit(0)

for part in parts:
    duration = part["frames"] / 48000
    if tool == "hubertfa":
        phones = [(0, 0.05, "SP"), (0.05, 0.10, "z"), (0.10, 0.20, "aa"),
                  (0.20, duration, "m")]
        if behavior == "unknown":
            phones[-1] = (0.20, duration, "???")
        folder = output / "TextGrid"
        folder.mkdir(exist_ok=True)
        lines = ['File type = "ooTextFile"', 'Object class = "TextGrid"', "",
                 "0", str(duration), "<exists>", "1", '"IntervalTier"', '"phones"',
                 "0", str(duration), str(len(phones))]
        for begin, end, label in phones:
            lines += [str(begin), str(end), json.dumps(label)]
        (folder / (part["name"] + ".TextGrid")).write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    else:
        speaker = "placeholder_singer_a"
        fmt = arg("--output_format")
        phones = [(0, 0.05, ""), (0.05, 0.10, "z"), (0.10, 0.20, "ɑ"),
                  (0.20, duration, "m")]
        if fmt == "csv":
            with (output / (part["name"] + ".csv")).open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["Begin", "End", "Label", "Type", "Speaker"])
                writer.writerow([0, duration, "zavolu", "words", speaker])
                for begin, end, label in phones:
                    writer.writerow([begin, end, label, "phones", speaker])
        else:
            lines = ['File type = "ooTextFile"', 'Object class = "TextGrid"', "",
                     "0", str(duration), "<exists>", "1", '"IntervalTier"', '"phones"',
                     "0", str(duration), str(len(phones))]
            for begin, end, label in phones:
                lines += [str(begin), str(end), json.dumps(label, ensure_ascii=False)]
            (output / (part["name"] + ".TextGrid")).write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
"""


def _wav(path: Path, samples: int, rate: int = 48000) -> str:
    # Each sample encodes part of its position so cuts can be checked.
    data = b"".join(
        int((i // 1000) % 30000).to_bytes(2, "little", signed=True)
        for i in range(samples)
    )
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _model_zip(path: Path, language: str = "English", phones: str = "MFA") -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "meta.json", json.dumps({"language": language, "phone_set_type": phones})
        )


class Setup:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch):
        self.tmp = tmp
        self.monkeypatch = monkeypatch
        self.home = tmp / "home"
        self.home.mkdir()
        self.work = tmp / "work with spaces"
        self.work.mkdir()
        self.envs = tmp / "envs"
        self.envs.mkdir()
        self.registry_path = tmp / "registry.json"
        self.registry = load_component_registry().to_dict()
        for comp in self.registry["components"]:
            if comp["id"] in ADAPTERS:
                comp.update(
                    license_status="cleared",
                    rights_record_id="test-rights-001",
                    enabled=True,
                )
                if comp["id"] == "mfa":
                    comp["version"] = TEST_MFA_VERSION
        self.env_names = {tool: self.comp(tool)["install_env"] for tool in ADAPTERS}
        self.save()
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("PATH", "")
        for key in ("CONDA_PREFIX", "VIRTUAL_ENV", "MFA_ROOT_DIR"):
            monkeypatch.delenv(key, raising=False)
        self.audio = tmp / "audio ; synthetic.wav"
        self.sha = _wav(self.audio, 48000)
        self.request = TimingRequest(
            audio_path=self.audio,
            audio_sha256=self.sha,
            speaker_id="placeholder_singer_a",
            mode="sing",
            text="zavolu",
            work_dir=self.work,
        )

    def comp(self, tool: str) -> dict:
        return next(c for c in self.registry["components"] if c["id"] == tool)

    def save(self) -> None:
        self.registry_path.write_text(json.dumps(self.registry), encoding="utf-8")

    def root(self, tool: str) -> Path:
        return self.envs / self.env_names[tool]

    def install(self, tool: str) -> Path:
        root = self.root(tool)
        (root / "bin").mkdir(parents=True, exist_ok=True)
        (root / "models").mkdir(exist_ok=True)
        (root / "dictionaries").mkdir(exist_ok=True)
        exe = root / "bin" / tool
        exe.write_text(f"#!{sys.executable}" + chr(10) + FAKE_TOOL, encoding="utf-8")
        exe.chmod(0o755)
        dictionary = chr(9).join(["zavolu", "z aa m"]) + chr(10)
        dictionary += chr(9).join(["mibeka", "m ih b"]) + chr(10)
        if tool == "hubertfa":
            (root / "models" / "model.onnx").write_bytes(b"synthetic model")
            (root / "models" / "english.txt").write_text(dictionary, encoding="utf-8")
            (root / "models" / "vocab.json").write_text(
                json.dumps({"dictionaries": {"en": "english.txt"}}), encoding="utf-8"
            )
        else:
            _model_zip(root / "models" / "english_mfa.zip")
            (root / "dictionaries" / "en.txt").write_text(dictionary, encoding="utf-8")
        current = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        self.monkeypatch.setenv("PATH", os.pathsep.join([*current, str(root / "bin")]))
        return root

    def configure(self, tool: str, **config) -> None:
        (self.root(tool) / "fake.json").write_text(json.dumps(config), encoding="utf-8")

    def calls(self, tool: str, *, probes: bool = False) -> list[dict]:
        path = self.root(tool) / "calls.jsonl"
        if not path.exists():
            return []
        calls = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        return calls if probes else [c for c in calls if "probe" not in c]

    def adapter(self, tool: str, **kwargs):
        return ADAPTERS[tool](registry_path=self.registry_path, **kwargs)

    def json(self, name: str, data: dict) -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def segmented(self, same_word: bool = False) -> TimingRequest:
        second = "zavolu" if same_word else "mibeka"
        segments = {
            "schema_version": 1,
            "language": "en",
            "sample_rate_hz": 48000,
            "total_samples": 48000,
            "segments": [
                {
                    "segment_id": "s1",
                    "speaker_id": "placeholder_singer_a",
                    "start_sample": 4800,
                    "end_sample": 19200,
                    "text": "zavolu",
                },
                {
                    "segment_id": "s2",
                    "speaker_id": "placeholder_singer_b",
                    "start_sample": 12000,
                    "end_sample": 24000,
                    "text": "unknownword",
                },
                {
                    "segment_id": "s3",
                    "speaker_id": "placeholder_singer_a",
                    "start_sample": 28800,
                    "end_sample": 43200,
                    "text": second,
                },
            ],
        }
        return replace(
            self.request,
            text="zavolu " + second,
            segments_path=self.json("segments.json", segments),
        )

    def overrides(self, entries: list[dict], mode: str = "dictionary") -> Path:
        return self.json(
            "overrides.json",
            {
                "schema_version": 1,
                "language": "en",
                "phoneme_set": "arpabet",
                "mode": mode,
                "overrides": entries,
            },
        )


@pytest.fixture
def setup(tmp_path, monkeypatch):
    return Setup(tmp_path, monkeypatch)


def _validate_events(events):
    schema = json.loads(
        (
            Path(hubertfa.__file__).parents[2]
            / "contract"
            / "schemas"
            / "lipsync_track.schema.json"
        ).read_text(encoding="utf-8")
    )
    for event in events:
        jsonschema.validate(event, schema["$defs"]["event"])
    for left, right in zip(events, events[1:]):
        assert left["end_sample"] == right["start_sample"]
    for event in events:
        assert type(event["start_sample"]) is int
        assert event["end_sample"] > event["start_sample"]


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_default_no_install_is_unavailable(setup, tool):
    adapter = ADAPTERS[tool]()
    status = adapter.status()
    assert status.available is False
    assert status.reason

    adapter = setup.adapter(tool)
    status = adapter.status()
    assert status.available is False
    assert "executable not found" in status.reason
    assert setup.comp(tool)["install_env"] in status.reason
    with pytest.raises(ComponentUnavailableError, match="executable not found"):
        adapter.align(setup.request)


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
@pytest.mark.parametrize("state", ["unreviewed", "blocked", "disabled", "missing"])
def test_uncleared_or_disabled_component_never_runs(setup, tool, state):
    setup.install(tool)
    comp = setup.comp(tool)
    if state == "missing":
        setup.registry["components"].remove(comp)
    elif state == "disabled":
        comp["enabled"] = False
    else:
        comp.update(license_status=state, enabled=False)
    setup.save()
    adapter = setup.adapter(tool)
    status = adapter.status()
    assert not status.available
    assert status.reason
    with pytest.raises(ComponentUnavailableError):
        adapter.align(setup.request)
    assert setup.calls(tool, probes=True) == []


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_version_mismatch_and_invalid_registry(setup, tool):
    setup.install(tool)
    setup.configure(tool, version="9.9.9")
    adapter = setup.adapter(tool)
    status = adapter.status()
    assert not status.available
    assert "version mismatch" in status.reason and "9.9.9" in status.reason
    with pytest.raises(ComponentUnavailableError, match="version mismatch"):
        adapter.align(setup.request)
    assert setup.calls(tool) == []

    setup.configure(tool, version="unrecognized")
    assert "could not determine" in setup.adapter(tool).status().reason

    setup.registry_path.write_text("{", encoding="utf-8")
    status = setup.adapter(tool).status()
    assert not status.available and "registry" in status.reason.lower()


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_tools_outside_dedicated_environment_are_ignored(setup, tool):
    root = setup.install(tool)
    other = setup.tmp / "other"
    other.mkdir()
    (root / "bin" / tool).rename(other / tool)
    setup.monkeypatch.setenv("PATH", str(other))
    status = setup.adapter(tool).status()
    assert not status.available
    assert "outside that environment" in status.reason
    assert setup.calls(tool, probes=True) == []


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_full_alignment_with_explicit_environment_root(setup, tool):
    root = setup.install(tool)
    setup.monkeypatch.setenv("PATH", "")
    adapter = setup.adapter(tool, envs_root=setup.envs)
    assert isinstance(adapter, TimingAdapter)
    assert adapter.aligner_id == tool
    assert adapter.registry_component_id == tool
    assert adapter.status().available
    result = adapter.align(setup.request)
    assert [
        (e["start_sample"], e["end_sample"], e["rhubarb_shape"]) for e in result.events
    ] == [
        (0, 2400, "X"),
        (2400, 4800, "B"),
        (4800, 9600, "D"),
        (9600, 48000, "A"),
    ]
    _validate_events(result.events)
    assert result.receipt["language"] == "en"
    assert result.receipt["install_env"] == root.name
    assert result.receipt["audio_sha256"] == setup.sha
    assert list(setup.work.iterdir()) == []


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_segments_map_to_absolute_samples_and_are_deterministic(
    setup, tool, monkeypatch
):
    root = setup.install(tool)
    monkeypatch.setenv("PYTHONPATH", str(setup.tmp / "core-environment"))
    request = setup.segmented()
    adapter = setup.adapter(tool)
    first = adapter.align(request)
    second = adapter.align(request)
    assert first == second
    _validate_events(first.events)
    assert first.events[0] == {
        "start_sample": 0,
        "end_sample": 4800,
        "rhubarb_shape": "X",
        "rest": True,
    }
    assert first.events[-1]["end_sample"] == 48000

    voiced = [e for e in first.events if not e.get("rest")]
    assert [(e["start_sample"], e["end_sample"]) for e in voiced] == [
        (7200, 9600),
        (9600, 14400),
        (14400, 19200),
        (31200, 33600),
        (33600, 38400),
        (38400, 43200),
    ]
    calls = setup.calls(tool)
    assert len(calls) == 2
    call = calls[0]
    assert Path(call["cwd"]) == setup.work.resolve()
    assert call["pythonpath"] is None
    assert call["path0"] == str(root / "bin")
    assert [p["frames"] for p in call["parts"]] == [14400, 14400]
    assert [p["first"] for p in call["parts"]] == [4, 28]
    assert [p["lab"] for p in call["parts"]] == ["zavolu" + chr(10), "mibeka" + chr(10)]
    args = call["args"]
    if tool == "hubertfa":
        assert args[args.index("-l") + 1] == "en"
        assert args.count("-l") == 1
        assert args[args.index("--g2p") + 1] == "dictionary"
        assert call["dictionary"] == (
            "mibeka"
            + chr(9)
            + "m ih b"
            + chr(10)
            + "zavolu"
            + chr(9)
            + "z aa m"
            + chr(10)
        )
    else:
        assert args[0] == "align"
        assert args[3] == str(root / "models" / "english_mfa.zip")
        assert "zavolu" + chr(9) + "z ɑ m" in call["dictionary"]
        assert "--g2p_model_path" not in args
    assert "--language" not in args


@pytest.mark.parametrize("short", [False, True])
def test_parse_textgrid(tmp_path, short):
    path = tmp_path / "synthetic.TextGrid"
    path.write_text(
        _grid(
            [
                (0, "0.1", "SP"),
                ("0.1", "0.2", "AP"),
                ("0.2", "0.35", "en/iy"),
                ("0.35", "0.5", "F"),
                ("0.5", "0.75", "l"),
                ("0.75", "1", "AH1"),
            ],
            short=short,
            tier="placeholder_singer_a - phones",
        ),
        encoding="utf-8",
    )
    events = hubertfa.parse_alignment(path, start_sample=96000, end_sample=144000)
    assert [
        (e["start_sample"], e["end_sample"], e["rhubarb_shape"]) for e in events
    ] == [
        (96000, 100800, "X"),
        (100800, 105600, "C"),
        (105600, 112800, "B"),
        (112800, 120000, "G"),
        (120000, 132000, "H"),
        (132000, 144000, "C"),
    ]
    assert events[0]["rest"] is True
    assert events[1]["breath"] is True
    assert events[2]["phoneme"] == "iy"
    _validate_events(events)


@pytest.mark.parametrize("simple", [False, True])
def test_parse_csv(tmp_path, simple):
    path = tmp_path / "synthetic.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        if simple:
            writer.writerow(["start", "end", "phoneme"])
        else:
            writer.writerow(["Begin", "End", "Label", "Type", "Speaker"])
            writer.writerow(["0", "0.5", "zavolu", "words", "placeholder_singer_a"])
        for row in [("0.1", "0.2", "ʃ"), ("0.2", "0.5", "ʊ")]:
            writer.writerow(row if simple else [*row, "phones", "placeholder_singer_a"])
    events = mfa.parse_alignment(path, start_sample=1000, end_sample=29800)
    assert events == (
        {"start_sample": 1000, "end_sample": 5800, "rhubarb_shape": "X", "rest": True},
        {
            "start_sample": 5800,
            "end_sample": 10600,
            "rhubarb_shape": "B",
            "phoneme": "ʃ",
        },
        {
            "start_sample": 10600,
            "end_sample": 25000,
            "rhubarb_shape": "F",
            "phoneme": "ʊ",
        },
        {
            "start_sample": 25000,
            "end_sample": 29800,
            "rhubarb_shape": "X",
            "rest": True,
        },
    )
    _validate_events(events)


def test_rounding_ties_to_even_and_small_end_overrun(tmp_path):
    path = tmp_path / "rounding.csv"
    # 2.5 samples -> 2; 3.5 samples -> 4 (nearest even).
    path.write_text(
        chr(10).join(
            [
                "start,end,phone",
                "0,0.000052083333333333333333,m",
                "0.000052083333333333333333,0.000072916666666666666667,l",
                "0.000072916666666666666667,0.5004,aa",
                "",
            ]
        ),
        encoding="utf-8",
    )
    events = hubertfa.parse_alignment(path, end_sample=24000)
    assert [e["end_sample"] for e in events] == [2, 4, 24000]


@pytest.mark.parametrize(
    "intervals,match",
    [
        ([(0, "0.5", "aa"), ("0.4", "0.6", "m")], "overlaps"),
        ([("0.5", "0.4", "aa")], "before start"),
        ([(0, "nan", "aa")], "invalid time"),
        ([("-0.1", "0.4", "aa")], "negative"),
        ([(0, "1.01", "aa")], "beyond"),
        ([(0, "1", "zh/aa")], "non-English"),
        ([(0, "1", "spn")], "unknown phone"),
        ([], "no phone intervals"),
    ],
)
def test_invalid_intervals_are_rejected(tmp_path, intervals, match):
    path = tmp_path / "invalid.TextGrid"
    path.write_text(_grid(intervals), encoding="utf-8")
    with pytest.raises(hubertfa.AlignerError, match=match):
        hubertfa.parse_alignment(path, end_sample=48000)


def test_malformed_or_special_output_is_rejected(tmp_path):
    path = tmp_path / "broken.TextGrid"
    path.write_text(_grid([(0, 1, "aa")])[:-20], encoding="utf-8")
    with pytest.raises(hubertfa.AlignerError):
        hubertfa.parse_alignment(path)
    path.write_text(_grid([(0, 1, "aa")], tier="other"), encoding="utf-8")
    with pytest.raises(hubertfa.AlignerError, match="phones tier"):
        hubertfa.parse_alignment(path)
    link = tmp_path / "link.TextGrid"
    link.symlink_to(path)
    with pytest.raises(hubertfa.AlignerError, match="regular file"):
        hubertfa.parse_alignment(link)
    fifo = tmp_path / "fifo.csv"
    os.mkfifo(fifo)
    with pytest.raises(hubertfa.AlignerError, match="regular file"):
        mfa.parse_alignment(fifo)
    path_csv = tmp_path / "speakers.csv"
    path_csv.write_text(
        "Begin,End,Label,Type,Speaker"
        + chr(10)
        + "0,0.1,m,phones,placeholder_singer_a"
        + chr(10)
        + "0.1,0.2,m,phones,placeholder_singer_b"
        + chr(10),
        encoding="utf-8",
    )
    with pytest.raises(hubertfa.AlignerError, match="one speaker"):
        mfa.parse_alignment(path_csv)


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_occurrence_overrides_with_conflicting_pronunciations(setup, tool):
    setup.install(tool)
    request = setup.segmented(same_word=True)
    override = [
        {"word": "zavolu", "phonemes": ["f", "uw"], "segment_id": "s3", "word_index": 0}
    ]
    result = setup.adapter(tool).align(
        replace(request, overrides_path=setup.overrides(override))
    )
    calls = setup.calls(tool)
    assert len(calls) == 2
    dictionaries = [c["dictionary"] for c in calls]
    assert dictionaries[0] != dictionaries[1]
    assert len(result.receipt["segments"]) == 2


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_explicit_phoneme_mode(setup, tool):
    setup.install(tool)
    overrides = setup.overrides(
        [
            {"word": "zavolu", "phonemes": ["f", "uw"]},
            {
                "word": "zavolu",
                "phonemes": ["l", "iy"],
                "segment_id": "segment-0",
                "word_index": 1,
            },
        ],
        mode="phoneme",
    )
    request = replace(setup.request, text="Zavolu, zavolu!", overrides_path=overrides)
    result = setup.adapter(tool).align(request)
    call = setup.calls(tool)[0]
    assert result.receipt["g2p_mode"] == "phoneme"
    if tool == "hubertfa":
        args = call["args"]
        assert args[args.index("--g2p") + 1] == "phoneme"
        assert args[args.index("-l") + 1] == "en"
        assert "--dictionary" not in args
        assert call["parts"][0]["lab"] == "f uw l iy" + chr(10)
    else:
        assert call["parts"][0]["lab"].split() == ["zavolu", "animepipevariant1"]


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_default_mode_and_mfa_textgrid_output(setup, tool):
    setup.install(tool)
    adapter = setup.adapter(
        tool, **({"output_format": "short_textgrid"} if tool == "mfa" else {})
    )
    result = adapter.align(replace(setup.request, mode="dialogue"))
    assert result.receipt["g2p_mode"] == "dictionary"
    assert result.receipt["mode"] == "dialogue"


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
@pytest.mark.parametrize(
    "change,match",
    [
        ({"language": "zh"}, "language must be"),
        ({"audio_sha256": "0" * 64}, "does not match"),
        ({"text": "unknownword"}, "missing pronunciation"),
        ({"speaker_id": "../x"}, "speaker_id"),
        ({"mode": "other"}, "invalid mode"),
    ],
)
def test_invalid_requests_do_not_run_alignment(setup, tool, change, match):
    setup.install(tool)
    with pytest.raises(ValueError, match=match):
        setup.adapter(tool).align(replace(setup.request, **change))
    assert setup.calls(tool) == []
    assert list(setup.work.iterdir()) == []


def test_audio_and_segment_mismatches(setup):
    setup.install("hubertfa")
    adapter = setup.adapter("hubertfa")
    other = setup.tmp / "other-rate.wav"
    digest = _wav(other, 4410, rate=44100)
    with pytest.raises(hubertfa.AlignerError, match="sample rate"):
        adapter.align(replace(setup.request, audio_path=other, audio_sha256=digest))
    with pytest.raises(
        hubertfa.AlignerError, match="does not match the lyric segments"
    ):
        adapter.align(replace(setup.segmented(), text="mibeka"))
    assert setup.calls("hubertfa") == []


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
@pytest.mark.parametrize(
    "behavior,match",
    [
        ("fail", "synthetic alignment failure"),
        ("timeout", "timed out"),
        ("missing", "no alignment output"),
    ],
)
def test_subprocess_failures(setup, tool, behavior, match):
    setup.install(tool)
    setup.configure(tool, behavior=behavior)
    adapter = setup.adapter(tool, timeout_s=1.5 if behavior == "timeout" else 30)
    with pytest.raises(hubertfa.AlignerError, match=match):
        adapter.align(setup.request)
    assert list(setup.work.iterdir()) == []


def test_unknown_tool_output_fails(setup):
    setup.install("hubertfa")
    setup.configure("hubertfa", behavior="unknown")
    with pytest.raises(hubertfa.AlignerError, match="unknown phone"):
        setup.adapter("hubertfa").align(setup.request)


def test_subprocess_uses_argument_list_without_shell(setup, monkeypatch):
    setup.install("hubertfa")
    original = subprocess.Popen
    seen = []

    def spy(args, *positional, **kwargs):
        seen.append((args, kwargs.get("shell"), kwargs.get("cwd")))
        return original(args, *positional, **kwargs)

    monkeypatch.setattr("animepipe._mvm_subprocess.subprocess.Popen", spy)
    setup.adapter("hubertfa").align(setup.request)
    assert len(seen) == 2
    assert all(
        isinstance(args, list) and shell is False and cwd == str(setup.work.resolve())
        for args, shell, cwd in seen
    )


@pytest.mark.parametrize("language,phones", [("French", "MFA"), ("English", "ARPA")])
def test_mfa_rejects_incompatible_model(setup, language, phones):
    root = setup.install("mfa")
    _model_zip(root / "models" / "english_mfa.zip", language, phones)
    status = setup.adapter("mfa").status()
    assert not status.available
    assert "MFA model" in status.reason


@pytest.mark.parametrize("tool", ["hubertfa", "mfa"])
def test_missing_model_is_unavailable(setup, tool):
    root = setup.install(tool)
    for path in (root / "models").glob("*.onnx" if tool == "hubertfa" else "*.zip"):
        path.unlink()
    status = setup.adapter(tool).status()
    assert not status.available and "model not found" in status.reason


def test_hubertfa_checkout_uses_its_own_python(setup):
    root = setup.install("hubertfa")
    (root / "bin" / "hubertfa").unlink()
    source = root / "HubertFA"
    source.mkdir()
    # Run the fake tool body through the environment's interpreter.
    body = FAKE_TOOL.replace("tool = Path(__file__).name", 'tool = "hubertfa"')
    (source / "onnx_infer.py").write_text(body, encoding="utf-8")
    (root / "bin" / "python").symlink_to(sys.executable)

    adapter = setup.adapter("hubertfa", envs_root=setup.envs)
    assert "could not determine" in adapter.status().reason
    (root / "hubertfa.version").write_text("v0.0.7" + chr(10), encoding="utf-8")
    assert adapter.status().available
    adapter.align(setup.request)
    assert (
        setup.calls("hubertfa")[0]["args"][
            setup.calls("hubertfa")[0]["args"].index("-l") + 1
        ]
        == "en"
    )

    (root / "hubertfa.version").write_text("0.0.6" + chr(10), encoding="utf-8")
    assert "version mismatch" in adapter.status().reason


def test_every_input_phoneme_has_a_mapping():
    for phone in ARPABET:
        assert hubertfa._phone_event(phone, 0, 1)["phoneme"] == phone
        mapped = hubertfa._ARPABET_TO_MFA[phone]
        assert (
            hubertfa._phone_event(mapped, 0, 1, mfa=True)["rhubarb_shape"]
            == hubertfa._phone_event(phone, 0, 1)["rhubarb_shape"]
        )


@pytest.mark.parametrize("separator", [chr(11), chr(12), chr(0x2028), chr(0x1C)])
def test_control_separators_in_request_text_are_rejected(setup, separator):
    setup.install("hubertfa")
    request = replace(setup.request, text="zavolu" + separator + "mibeka")
    with pytest.raises(ValueError, match="control characters"):
        setup.adapter("hubertfa").align(request)
    assert setup.calls("hubertfa") == []
    result = setup.adapter("hubertfa").align(
        replace(setup.request, text="zavolu" + chr(13) + chr(10) + "mibeka")
    )
    assert result.events


def test_uncleared_component_is_rejected_before_work_directory(setup):
    setup.install("hubertfa")
    setup.comp("hubertfa")["enabled"] = False
    setup.save()
    request = replace(setup.request, work_dir=setup.tmp / "absent")
    with pytest.raises(ComponentUnavailableError, match="disabled"):
        setup.adapter("hubertfa").align(request)
