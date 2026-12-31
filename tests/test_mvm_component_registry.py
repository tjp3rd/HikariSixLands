import ast
import copy
import fnmatch
import json
import os
import signal
import socket
import tomllib
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from animepipe.lipsync import (
    Component,
    ComponentRegistry,
    ComponentRegistryError,
    ComponentUnavailableError,
    LipsyncDataError,
    load_component_registry,
    load_lyric_segments,
    load_pronunciation_overrides,
    parse_component_registry,
    parse_lyric_segments,
    parse_pronunciation_overrides,
    render_aligner_label,
)
from animepipe.lipsync import _json_io as json_io
from animepipe.lipsync import component_registry as registry_module
from animepipe.lipsync.pronunciation import (
    ARPABET,
    normalize_lyrics,
    parse_dictionary,
    parse_lyric_segments_json,
    parse_pronunciation_overrides_json,
    render_global_dictionary,
)

ROOT = Path(__file__).resolve().parents[1]


def component(**changes):
    data = {
        "id": "tool_a",
        "kind": "aligner",
        "version": "1.2.3",
        "license": "MIT",
        "weights_license": "MIT",
        "license_status": "cleared",
        "rights_record_id": "TEST-R1",
        "install_env": "mvm-tool-a",
        "enabled": True,
        "notes": "Synthetic component.",
    }
    data.update(changes)
    return data


def registry(*entries):
    return {"schema_version": 1, "components": list(entries)}


def write(tmp_path, data, name="data.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_shipped_registry_is_unreviewed_and_disabled():
    reg = load_component_registry()
    raw = json.loads(
        (ROOT / "animepipe/lipsync/data/mvm_components.json").read_text(encoding="utf-8")
    )
    assert reg.to_dict() == raw
    ids = {c.id for c in reg.components}
    assert len(reg.components) == 21
    assert ids == {
        "rhubarb",
        "mfa",
        "hubertfa",
        "sofa",
        "blender",
        "cc_blender_tools",
        "cc4_rlpy",
        "demucs",
        "stem_fission",
        "suno_stems",
        "lipsync_2d",
        "kim_melband_roformer",
        "audio_separator",
        "musetalk",
        "latentsync",
        "hallo",
        "liveportrait",
        "wav2lip",
        "sonic",
        "v_express",
        "tifa",
    }
    for c in reg.components:
        assert c.license_status == "unreviewed"
        assert c.enabled is False
        assert c.rights_record_id is None
        with pytest.raises(ComponentUnavailableError) as err:
            reg.require(c.id)
        assert err.value.reason == "unreviewed"
    assert len({c.install_env for c in reg.components}) == len(reg.components)
    versions = {c.id: c.version for c in reg.components}
    assert versions["hubertfa"] == "0.0.7"
    for unpinned in ("blender", "cc4_rlpy", "musetalk"):
        assert versions[unpinned] is None
    assert versions["cc_blender_tools"] == "2.4.4"


def test_cleared_enabled_component_is_returned(tmp_path):
    data = registry(component())
    before = copy.deepcopy(data)
    loaded = load_component_registry(write(tmp_path, data))
    assert loaded.require("tool_a").rights_record_id == "TEST-R1"
    assert parse_component_registry(data).to_dict() == data
    assert data == before


@pytest.mark.parametrize("record", ["C1", "M1a", "G2-P", "G2-in"])
def test_existing_ledger_record_id_shapes_are_accepted(record):
    reg = parse_component_registry(registry(component(rights_record_id=record)))
    assert reg.require("tool_a").rights_record_id == record


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"license_status": "unreviewed", "enabled": False}, "unreviewed"),
        ({"license_status": "blocked", "enabled": False}, "blocked"),
        ({"enabled": False}, "disabled"),
    ],
)
def test_require_rejects_unavailable_components(changes, reason):
    reg = parse_component_registry(registry(component(**changes)))
    with pytest.raises(ComponentUnavailableError, match="tool_a") as err:
        reg.require("tool_a")
    assert err.value.reason == reason


@pytest.mark.parametrize("cid", ["absent", "", None, ["tool_a"]])
def test_require_rejects_missing_component(cid):
    reg = parse_component_registry(registry(component()))
    with pytest.raises(ComponentUnavailableError, match="not present") as err:
        reg.require(cid)
    assert err.value.reason == "missing"


@pytest.mark.parametrize(
    "record", ["missing", None, "", " ", "unknown", "none", 12, True, []]
)
def test_cleared_requires_a_real_record_id(record):
    entry = component(enabled=False)
    if record == "missing":
        del entry["rights_record_id"]
    else:
        entry["rights_record_id"] = record
    with pytest.raises(ComponentRegistryError, match="rights_record_id"):
        parse_component_registry(registry(entry))


def test_omitted_status_and_enabled_default_to_unusable():
    entry = {
        "id": "tool_a",
        "kind": "separator",
        "version": None,
        "license": "unknown",
        "install_env": "mvm-tool-a",
    }
    reg = parse_component_registry(registry(entry))
    comp = reg.components[0]
    assert comp.license_status == "unreviewed"
    assert comp.enabled is False
    with pytest.raises(ComponentUnavailableError):
        reg.require("tool_a")


@pytest.mark.parametrize("status", ["unreviewed", "blocked"])
def test_uncleared_component_cannot_be_enabled(status):
    with pytest.raises(ComponentRegistryError, match="enabled component"):
        parse_component_registry(
            registry(component(license_status=status, enabled=True))
        )


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"id": "Bad Id"}, ".id"),
        ({"kind": "other"}, ".kind"),
        ({"license_status": "CLEARED"}, ".license_status"),
        ({"license_status": []}, ".license_status"),
        ({"enabled": "false"}, ".enabled"),
        ({"enabled": 1}, ".enabled"),
        ({"version": "latest"}, ".version"),
        ({"version": ">=1.0"}, ".version"),
        ({"version": 1}, ".version"),
        ({"version": None}, "pinned version"),
        ({"license": ""}, ".license"),
        ({"license": "unknown"}, "conflicts"),
        ({"weights_license": "CC-BY-NC-SA-4.0"}, "conflicts"),
        ({"weights_license": "unknown"}, "conflicts"),
        ({"install_env": "../env"}, ".install_env"),
        ({"notes": "two\nlines"}, ".notes"),
        ({"extra": 1}, "unknown field"),
    ],
)
def test_invalid_component_fields(changes, match):
    with pytest.raises(ComponentRegistryError) as err:
        parse_component_registry(registry(component(**changes)))
    assert match in str(err.value)


@pytest.mark.parametrize(
    "data,match",
    [
        ([], "expected an object"),
        ({"components": []}, "missing required"),
        ({"schema_version": 2, "components": []}, "schema_version"),
        ({"schema_version": True, "components": []}, "schema_version"),
        ({"schema_version": 1, "components": {}}, "expected an array"),
        ({"schema_version": 1, "components": [{"id": "a"}]}, "missing required"),
    ],
)
def test_invalid_registry_documents(data, match):
    with pytest.raises(ComponentRegistryError, match=match):
        parse_component_registry(data)


def test_duplicate_ids_and_shared_environments_are_rejected():
    with pytest.raises(ComponentRegistryError, match="duplicate component id"):
        parse_component_registry(
            registry(component(), component(install_env="mvm-other"))
        )
    with pytest.raises(ComponentRegistryError, match="own environment"):
        parse_component_registry(registry(component(), component(id="tool_b")))


def test_direct_construction_cannot_bypass_validation():
    comp = Component(
        id="tool_a",
        kind="aligner",
        version="1.0.0",
        license="MIT",
        install_env="mvm-tool-a",
        license_status="cleared",
        enabled=True,
        rights_record_id="TEST-R1",
        weights_license="MIT",
    )
    assert ComponentRegistry([comp]).require("tool_a") == comp
    with pytest.raises(ComponentRegistryError, match="rights_record_id"):
        ComponentRegistry([replace(comp, rights_record_id=None)])


@pytest.mark.parametrize(
    "content,match",
    [
        (b"{", "invalid JSON"),
        (b"\xff", "UTF-8"),
        (
            b'{"schema_version":1,"schema_version":1,"components":[]}',
            "duplicate JSON key",
        ),
        (b'{"schema_version":NaN,"components":[]}', "non-finite"),
        (b'{"schema_version":1e999,"components":[]}', "non-finite"),
    ],
)
def test_unreadable_or_ambiguous_registry_files(tmp_path, content, match):
    path = tmp_path / "registry.json"
    path.write_bytes(content)
    with pytest.raises(ComponentRegistryError, match=match):
        load_component_registry(path)


def test_missing_explicit_registry_does_not_fall_back(tmp_path):
    with pytest.raises(ComponentRegistryError, match="cannot read file"):
        load_component_registry(tmp_path / "absent.json")


def test_listing_for_doctor_reports_status_without_mutating():
    reg = parse_component_registry(
        registry(
            component(),
            component(
                id="tool_b",
                kind="renderer",
                install_env="mvm-tool-b",
                license_status="blocked",
                enabled=False,
            ),
            component(id="tool_c", install_env="mvm-tool-c", enabled=False),
        )
    )
    rows = reg.list_components()
    assert [(r["id"], r["usable"], r["unavailable_reason"]) for r in rows] == [
        ("tool_a", True, None),
        ("tool_b", False, "blocked"),
        ("tool_c", False, "disabled"),
    ]
    json.dumps(rows)
    rows[0]["enabled"] = False
    assert reg.require("tool_a").enabled is True
    assert [r["id"] for r in reg.list_components(kind="renderer")] == ["tool_b"]
    with pytest.raises(ComponentRegistryError, match="kind"):
        reg.list_components(kind="unknown")


def segment(**changes):
    data = {
        "segment_id": "seg_001",
        "speaker_id": "placeholder_singer_a",
        "start_sample": 4800,
        "end_sample": 52800,
        "text": "Zavolu, mibeka!",
    }
    data.update(changes)
    return data


def segments(*entries):
    return {
        "schema_version": 1,
        "language": "en",
        "sample_rate_hz": 48000,
        "total_samples": 144000,
        "segments": list(entries) if entries else [segment()],
    }


def overrides(**changes):
    data = {
        "schema_version": 1,
        "language": "en",
        "phoneme_set": "arpabet",
        "mode": "dictionary",
        "overrides": [
            {"word": "Zavolu", "phonemes": ["z", "ah", "v", "ow", "l", "uw"]},
            {"word": "mibeka", "phonemes": ["m", "ih", "b", "eh", "k", "ah"]},
        ],
    }
    data.update(changes)
    return data


def test_override_and_segment_files_round_trip(tmp_path):
    od = overrides()
    sd = segments(segment(section_id="section_a"))
    o_before, s_before = copy.deepcopy(od), copy.deepcopy(sd)
    parsed_o = load_pronunciation_overrides(write(tmp_path, od, "overrides.json"))
    parsed_s = load_lyric_segments(write(tmp_path, sd, "segments.json"))
    assert parsed_o.overrides[0].word == "zavolu"
    assert parsed_s.segments[0].text == "Zavolu, mibeka!"
    assert parsed_s.segments[0].words == ("zavolu", "mibeka")
    assert parse_pronunciation_overrides_json(parsed_o.to_json()) == parsed_o
    assert parse_lyric_segments_json(parsed_s.to_json()) == parsed_s
    assert od == o_before and sd == s_before


def test_dictionary_mode_renders_words_and_dictionary():
    o = parse_pronunciation_overrides(overrides())
    s = parse_lyric_segments(segments())
    base = {"zavolu": ["z", "aa"], "pefaku": ["p", "eh", "f", "aa", "k", "uw"]}
    label = render_aligner_label(s, "seg_001", o, base)
    assert label.mode == "dictionary"
    assert label.language == "en"
    assert label.lab == "zavolu mibeka\n"
    assert label.dictionary == ("mibeka\tm ih b eh k ah\nzavolu\tz ah v ow l uw\n")
    assert parse_dictionary(label.dictionary)["zavolu"] == (
        "z",
        "ah",
        "v",
        "ow",
        "l",
        "uw",
    )
    merged = parse_dictionary(render_global_dictionary(o, base))
    assert set(merged) == {"zavolu", "mibeka", "pefaku"}
    assert merged["zavolu"] == label.phonemes[0]
    assert base["zavolu"] == ["z", "aa"]


def test_phoneme_mode_and_occurrence_override_precedence():
    od = overrides(mode="phoneme")
    od["overrides"].append(
        {
            "word": "zavolu",
            "phonemes": ["z", "uw"],
            "segment_id": "seg_001",
            "word_index": 2,
        }
    )
    o = parse_pronunciation_overrides(od)
    s = parse_lyric_segments(
        segments(
            segment(text="zavolu mibeka zavolu"),
            segment(
                segment_id="seg_002",
                start_sample=52800,
                end_sample=60000,
                text="zavolu",
            ),
        )
    )
    first = render_aligner_label(s, "seg_001", o)
    assert first.lab == "z ah v ow l uw m ih b eh k ah z uw\n"
    assert first.dictionary is None
    assert render_aligner_label(s, "seg_002", o).lab == "z ah v ow l uw\n"

    dictionary_mode = replace(o, mode="dictionary")
    with pytest.raises(LipsyncDataError, match="different pronunciations"):
        render_aligner_label(s, "seg_001", dictionary_mode)
    with pytest.raises(LipsyncDataError, match="occurrence-specific"):
        render_global_dictionary(o)


def test_missing_words_stop_and_are_all_reported():
    o = parse_pronunciation_overrides(overrides(overrides=[]))
    s = parse_lyric_segments(segments(segment(text="pefaku zavolu pefaku mibeka")))
    with pytest.raises(LipsyncDataError, match="pefaku, zavolu, mibeka"):
        render_aligner_label(s, "seg_001", o)
    base = {"pefaku": ("p", "eh"), "zavolu": ("z", "ah"), "mibeka": ("m", "ih")}
    assert (
        render_aligner_label(s, "seg_001", o, base).lab
        == "pefaku zavolu pefaku mibeka\n"
    )
    with pytest.raises(LipsyncDataError, match="Unknown segment"):
        render_aligner_label(s, "absent", o, base)


@pytest.mark.parametrize(
    "target",
    [
        {"segment_id": "seg_999", "word_index": 0, "word": "zavolu"},
        {"segment_id": "seg_001", "word_index": 9, "word": "zavolu"},
        {"segment_id": "seg_001", "word_index": 1, "word": "zavolu"},
    ],
)
def test_stale_occurrence_overrides_are_rejected(target):
    entry = {**target, "phonemes": ["z", "uw"]}
    o = parse_pronunciation_overrides(overrides(overrides=[entry]))
    s = parse_lyric_segments(segments())
    with pytest.raises(LipsyncDataError, match="override"):
        render_aligner_label(s, "seg_001", o)


def test_lyric_normalization_preserves_apostrophes_and_hyphens():
    assert normalize_lyrics("  \u201cZA\u2019VO\u201d, 'mibe-ka! — pefaku'\u201d ") == (
        "za'vo",
        "'mibe-ka",
        "pefaku'",
    )


@pytest.mark.parametrize(
    "text",
    ["", "   ", "...", "zavolu 1.5", "zavolu/mibeka", "zav\u00e9", "za\nvo", None],
)
def test_unsupported_lyrics_are_rejected(text):
    with pytest.raises(LipsyncDataError):
        normalize_lyrics(text)


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"schema_version": 2}, "schema_version"),
        ({"language": "zh"}, "language"),
        ({"phoneme_set": "ipa"}, "phoneme_set"),
        ({"mode": "auto"}, "mode"),
        ({"overrides": {}}, "expected an array"),
        ({"unknown": []}, "unknown field"),
        ({"overrides": [{"word": "zavolu"}]}, "missing required"),
        ({"overrides": [{"word": "zavolu", "phonemes": []}]}, "at least one phoneme"),
        ({"overrides": [{"word": "zavolu", "phonemes": "z ah"}]}, "expected an array"),
        ({"overrides": [{"word": "zavolu", "phonemes": ["AH0"]}]}, "unknown phoneme"),
        ({"overrides": [{"word": "zavolu", "phonemes": ["en/ah"]}]}, "unknown phoneme"),
        ({"overrides": [{"word": "zavolu", "phonemes": ["SP"]}]}, "unknown phoneme"),
        ({"overrides": [{"word": "zavolu", "phonemes": [[]]}]}, "unknown phoneme"),
        (
            {"overrides": [{"word": "zavolu mibeka", "phonemes": ["ah"]}]},
            "invalid word",
        ),
        (
            {"overrides": [{"word": "zavolu\tmibeka", "phonemes": ["ah"]}]},
            "control characters",
        ),
        ({"overrides": [{"word": "", "phonemes": ["ah"]}]}, "non-empty"),
        (
            {
                "overrides": [
                    {"word": "zavolu", "phonemes": ["ah"]},
                    {"word": "ZAVOLU", "phonemes": ["uw"]},
                ]
            },
            "duplicate override",
        ),
        (
            {
                "overrides": [
                    {"word": "zavolu", "phonemes": ["ah"], "segment_id": "seg_001"}
                ]
            },
            "supplied together",
        ),
        (
            {
                "overrides": [
                    {
                        "word": "zavolu",
                        "phonemes": ["ah"],
                        "segment_id": "seg_001",
                        "word_index": -1,
                    }
                ]
            },
            "word_index",
        ),
    ],
)
def test_invalid_override_documents(changes, match):
    with pytest.raises(LipsyncDataError, match=match):
        parse_pronunciation_overrides(overrides(**changes))


def test_duplicate_json_keys_in_pronunciation_file():
    with pytest.raises(LipsyncDataError, match="duplicate JSON key"):
        parse_pronunciation_overrides_json('{"schema_version": 1, "schema_version": 1}')


@pytest.mark.parametrize(
    "text,match",
    [
        ("zavolu z ah", "separated by one tab"),
        ("zavolu\t", "non-empty list"),
        ("zavolu\tz ah\nzavolu\tz uw", "duplicate word"),
        ("zavolu\tSP z", "cannot start or end"),
    ],
)
def test_invalid_dictionary_text(text, match):
    with pytest.raises(LipsyncDataError, match=match):
        parse_dictionary(text)


def test_segment_times_map_to_absolute_master_samples():
    s = parse_lyric_segments(
        segments(
            segment(),
            segment(
                segment_id="seg_002",
                speaker_id="placeholder_singer_b",
                start_sample=9600,
                end_sample=60000,
            ),
            segment(segment_id="seg_003", start_sample=52800, end_sample=144000),
        )
    )
    assert s.absolute_sample("seg_001", 0) == 4800
    assert s.absolute_sample("seg_001", 48000) == 52800
    assert s.seconds_to_absolute_sample("seg_001", 0.5) == 28800
    assert s.seconds_to_absolute_sample("seg_003", 0) == 52800
    assert s.seconds_to_absolute_sample("seg_001", 1) == 52800


def test_fractional_sample_rounding():
    s = parse_lyric_segments(segments(segment(start_sample=0, end_sample=48000)))
    assert s.seconds_to_absolute_sample("seg_001", 0.00003125) == 2  # 1.5 -> 2
    assert s.seconds_to_absolute_sample("seg_001", 0.00009375) == 4  # 4.5 -> 4
    assert s.seconds_to_absolute_sample("seg_001", 0.00001) == 0


@pytest.mark.parametrize("offset", [-1, 48001, 0.5, True, "1"])
def test_invalid_segment_sample_offsets(offset):
    s = parse_lyric_segments(segments())
    with pytest.raises(LipsyncDataError):
        s.absolute_sample("seg_001", offset)


@pytest.mark.parametrize(
    "seconds", [-0.1, 1.000001, float("nan"), float("inf"), True, "0.1"]
)
def test_invalid_segment_second_offsets(seconds):
    s = parse_lyric_segments(segments())
    with pytest.raises(LipsyncDataError):
        s.seconds_to_absolute_sample("seg_001", seconds)


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"segment_id": "../seg"}, "segment_id"),
        ({"segment_id": "con"}, "reserved"),
        ({"speaker_id": ""}, "speaker_id"),
        ({"start_sample": -1}, "start_sample"),
        ({"start_sample": 1.0}, "start_sample"),
        ({"start_sample": False}, "start_sample"),
        ({"end_sample": 4800}, "greater than"),
        ({"end_sample": 144001}, "exceeds total_samples"),
        ({"text": ""}, "text"),
        ({"section_id": None}, "section_id"),
        ({"start_s": 1}, "unknown field"),
    ],
)
def test_invalid_segment_fields(changes, match):
    with pytest.raises(LipsyncDataError, match=match):
        parse_lyric_segments(segments(segment(**changes)))


@pytest.mark.parametrize(
    "second,match",
    [
        (segment(start_sample=52800, end_sample=60000), "duplicate segment_id"),
        (
            segment(segment_id="seg_002", start_sample=52799, end_sample=60000),
            "overlaps",
        ),
        (
            segment(
                segment_id="seg_002",
                speaker_id="placeholder_singer_b",
                start_sample=0,
                end_sample=100,
            ),
            "ordered",
        ),
    ],
)
def test_invalid_segment_sequences(second, match):
    with pytest.raises(LipsyncDataError, match=match):
        parse_lyric_segments(segments(segment(), second))


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"sample_rate_hz": 44100}, "sample_rate_hz"),
        ({"language": "fr"}, "language"),
        ({"total_samples": 0}, "total_samples"),
        ({"schema_version": "1"}, "schema_version"),
    ],
)
def test_invalid_segment_document(changes, match):
    data = segments()
    data.update(changes)
    with pytest.raises(LipsyncDataError, match=match):
        parse_lyric_segments(data)


def test_new_modules_use_only_offline_standard_library_features():
    # Offline stdlib allowlist shared by animepipe/lipsync/, animepipe/lipsync/adapters/,
    # and animepipe/mouthset/ (no network libraries, no bare subprocess outside _mvm_subprocess).
    stdlib_allowed = {
        "__future__",
        "collections",
        "contextlib",
        "copy",
        "csv",
        "dataclasses",
        "fractions",
        "functools",
        "hashlib",
        "io",
        "json",
        "math",
        "os",  # local filesystem ops (fsync, replace, stat, O_NOFOLLOW, env) — never os.system/popen
        "pathlib",
        "re",
        "shutil",  # local executable lookup (which) / file copy only
        "stat",
        "struct",
        "tempfile",
        "types",
        "typing",
        "unicodedata",
        "wave",
        "zipfile",
        "zlib",
    }
    # importlib is restricted strictly to importlib.resources (packaged data) and
    # importlib in standalone CC4 script (for optional RLPy host import).
    allowed_importlib = {
        "importlib.resources",
    }
    # Internal animepipe packages allowed for lipsync + mouthset modules.
    allowed_animepipe_prefixes = (
        "animepipe._mvm_subprocess",  # shared scrubbed-env bounded subprocess helper
        "animepipe.cache.dag_cache",  # deterministic content hashing
        "animepipe.contract.validation_gate",  # offline JSON Schema Draft 2020-12 validator
        "animepipe.lipsync",
        "animepipe.mouthset",
        "animepipe.puppet_2d.lip_sync",  # shared Rhubarb shape constants/parsers
    )
    # Mouthset may also use offline imaging/array/schema libraries.
    mouthset_extra = {"numpy", "PIL", "jsonschema"}
    forbidden_os_calls = {"system", "popen", "spawnl", "spawnv", "execl", "execv", "fork"}

    pkg_root = Path(registry_module.__file__).resolve().parent.parent
    scan_roots = [
        ("lipsync", pkg_root / "lipsync"),
        ("mouthset", pkg_root / "mouthset"),
    ]
    scanned = 0
    for domain, root_dir in scan_roots:
        for path in sorted(root_dir.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            scanned += 1
            rel = path.relative_to(pkg_root).as_posix()
            is_blender_script = "blender_scripts/" in rel
            is_cc4_script = "cc4_scripts/" in rel
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "os":
                        assert node.func.attr not in forbidden_os_calls, (
                            f"{rel}:{node.lineno} calls forbidden os.{node.func.attr}"
                        )
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if top in stdlib_allowed:
                        continue
                    if top == "importlib":
                        if name in allowed_importlib or (is_cc4_script and name == "importlib"):
                            continue
                        raise AssertionError(f"{rel} imports disallowed importlib target {name!r}")
                    if top == "animepipe":
                        assert any(
                            name == p or name.startswith(p + ".") for p in allowed_animepipe_prefixes
                        ), f"{rel} imports disallowed internal module {name!r}"
                        continue
                    if domain == "mouthset" and top in mouthset_extra:
                        continue
                    if is_blender_script and top in {"bpy", "sys"}:
                        continue
                    raise AssertionError(f"{rel} imports disallowed module {name!r}")
    assert scanned >= 20
    assert len(ARPABET) == len(set(ARPABET)) == 42


EXPECTED_OVERRIDE_HINT = "load_component_registry(path="


def test_default_registry_comes_from_package_not_working_directory(tmp_path, monkeypatch):
    stale = tmp_path / "configs"
    stale.mkdir()
    (stale / "mvm_components.json").write_text(json.dumps(registry()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert len(load_component_registry().components) == 21
    assert not (ROOT / "configs/mvm_components.json").exists()

    packaged = tmp_path / "packaged"
    (packaged / "data").mkdir(parents=True)
    target = packaged / "data" / "mvm_components.json"
    target.write_text(json.dumps(registry(component())), encoding="utf-8")
    calls = []

    def files(package):
        calls.append(package)
        return packaged

    monkeypatch.setattr(registry_module.importlib.resources, "files", files)
    assert load_component_registry().require("tool_a").id == "tool_a"
    assert calls == ["animepipe.lipsync"]

    explicit = write(tmp_path, registry(), "explicit.json")
    target.unlink()
    with pytest.raises(ComponentRegistryError) as err:
        load_component_registry()
    assert str(target) in str(err.value)
    assert EXPECTED_OVERRIDE_HINT in str(err.value)
    assert load_component_registry(path=explicit).components == ()


@pytest.mark.parametrize(
    "content",
    [None, b"{", b'{"schema_version": 1, "components": [{"id": "bad"}]}'],
)
def test_registry_file_errors_name_path_and_override(tmp_path, monkeypatch, content):
    default = tmp_path / "default"
    (default / "data").mkdir(parents=True)
    target = default / "data" / "mvm_components.json"
    explicit = tmp_path / "explicit.json"
    if content is not None:
        target.write_bytes(content)
        explicit.write_bytes(content)
    monkeypatch.setattr(registry_module.importlib.resources, "files", lambda _: default)
    for args, expected in (((), target), ((explicit,), explicit)):
        with pytest.raises(ComponentRegistryError) as err:
            load_component_registry(*args)
        assert str(expected) in str(err.value)
        assert EXPECTED_OVERRIDE_HINT in str(err.value)


def test_registry_loads_from_zipped_package(tmp_path, monkeypatch):
    archive = tmp_path / "package.zip"
    name = "animepipe/lipsync/data/mvm_components.json"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(name, json.dumps(registry(component())))
    with zipfile.ZipFile(archive) as zf:
        root = zipfile.Path(zf, "animepipe/lipsync/")
        monkeypatch.setattr(registry_module.importlib.resources, "files", lambda _: root)
        assert load_component_registry().require("tool_a").id == "tool_a"
        with pytest.raises(ComponentRegistryError, match="limit"):
            load_component_registry(max_bytes=10)

    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("animepipe/lipsync/other.txt", "")
    with zipfile.ZipFile(empty) as zf:
        root = zipfile.Path(zf, "animepipe/lipsync/")
        monkeypatch.setattr(registry_module.importlib.resources, "files", lambda _: root)
        with pytest.raises(ComponentRegistryError) as err:
            load_component_registry()
        assert "mvm_components.json" in str(err.value)
        assert EXPECTED_OVERRIDE_HINT in str(err.value)


def test_packaging_includes_component_registry():
    """Check that setuptools packaging configuration includes the registry."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = config["tool"]["setuptools"]["package-data"]
    patterns = package_data["animepipe.lipsync"]
    relative = "data/mvm_components.json"
    assert any(
        fnmatch.fnmatchcase(relative, pattern)
        and relative in {
            p.relative_to(ROOT / "animepipe/lipsync").as_posix()
            for p in (ROOT / "animepipe/lipsync").glob(pattern)
        }
        for pattern in patterns
    )
    assert any(
        fnmatch.fnmatchcase("animepipe.lipsync", pattern)
        for pattern in config["tool"]["setuptools"]["packages"]["find"]["include"]
    )

LOADERS = [load_component_registry, load_lyric_segments, load_pronunciation_overrides]


@pytest.fixture
def cannot_block():
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def expired(signum, frame):
        raise AssertionError("reading the input blocked")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(5)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("loader", LOADERS)
def test_fifo_is_rejected_without_blocking(tmp_path, loader, cannot_block):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are not supported on this platform")
    fifo = tmp_path / "input.fifo"
    os.mkfifo(fifo)
    with pytest.raises(LipsyncDataError, match="expected a regular file"):
        loader(fifo)


@pytest.mark.parametrize("loader", LOADERS)
def test_directory_is_rejected(tmp_path, loader):
    with pytest.raises(LipsyncDataError, match="expected a regular file"):
        loader(tmp_path)


@pytest.mark.parametrize("loader", LOADERS)
def test_device_is_rejected_before_opening(loader, monkeypatch):
    device = Path(os.devnull)
    if not device.exists():
        pytest.skip("null device is unavailable")

    def forbidden(*args, **kwargs):
        raise AssertionError("a device must not be opened")

    monkeypatch.setattr(json_io.os, "open", forbidden)
    with pytest.raises(LipsyncDataError, match="expected a regular file"):
        loader(device)


@pytest.mark.parametrize("loader", LOADERS)
def test_socket_is_rejected(tmp_path, loader):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets are unavailable")
    path = tmp_path / "s.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind(str(path))
        with pytest.raises(LipsyncDataError, match="expected a regular file"):
            loader(path)


@pytest.mark.parametrize("loader", LOADERS)
@pytest.mark.parametrize("dangling", [False, True])
def test_symlinks_are_rejected(tmp_path, loader, dangling):
    target = tmp_path / "target.json"
    if not dangling:
        target.write_text(json.dumps(registry()), encoding="utf-8")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")
    with pytest.raises(LipsyncDataError, match="symbolic links are not allowed"):
        loader(link)


@pytest.mark.parametrize("loader", LOADERS)
@pytest.mark.parametrize("as_path", [False, True])
def test_nul_in_path_is_a_data_error(tmp_path, loader, as_path):
    value = str(tmp_path / "bad.json") + chr(0) + ".json"
    with pytest.raises(LipsyncDataError, match="NUL"):
        loader(Path(value) if as_path else value)


def test_size_limit_boundaries_and_override(tmp_path):
    path = write(tmp_path, registry(component()))
    size = path.stat().st_size
    assert json_io.DEFAULT_MAX_BYTES == 4 * 1024 * 1024
    assert json_io.read_json(path, max_bytes=size) == registry(component())
    assert load_component_registry(path, max_bytes=size).require("tool_a")
    with pytest.raises(LipsyncDataError, match="limit"):
        json_io.read_json(path, max_bytes=size - 1)
    with pytest.raises(ComponentRegistryError, match="limit"):
        load_component_registry(path, max_bytes=size - 1)
    with pytest.raises(ComponentRegistryError, match="limit"):
        load_component_registry(max_bytes=1)


@pytest.mark.parametrize("loader", LOADERS)
def test_default_size_limit_rejects_before_opening(tmp_path, loader, monkeypatch):
    path = tmp_path / "large.json"
    with path.open("wb") as stream:
        stream.truncate(json_io.DEFAULT_MAX_BYTES + 1)

    def forbidden(*args, **kwargs):
        raise AssertionError("an oversized file must not be opened")

    monkeypatch.setattr(json_io.os, "open", forbidden)
    with pytest.raises(LipsyncDataError, match="limit"):
        loader(path)


def test_exact_default_size_limit_is_accepted(tmp_path):
    path = tmp_path / "exact.json"
    data = b"{}" + b" " * (json_io.DEFAULT_MAX_BYTES - 2)
    path.write_bytes(data)
    assert json_io.read_json(path) == {}


def test_file_growing_during_read_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "growing.json"
    path.write_bytes(b"{}")
    original = json_io.os.open

    def growing(source, flags, *args):
        with open(path, "ab") as stream:
            stream.write(b" " * 20)
        return original(source, flags, *args)

    monkeypatch.setattr(json_io.os, "open", growing)
    with pytest.raises(LipsyncDataError, match="limit"):
        json_io.read_json(path, max_bytes=10)


@pytest.mark.parametrize("replacement", ["fifo", "symlink"])
def test_file_replaced_between_check_and_open_is_rejected(
    tmp_path, monkeypatch, replacement, cannot_block
):
    if not hasattr(os, "mkfifo") or not hasattr(os, "O_NOFOLLOW"):
        pytest.skip("POSIX file flags are unavailable")
    path = tmp_path / "changed.json"
    path.write_bytes(b"{}")
    target = tmp_path / "target.json"
    target.write_bytes(b"{}")
    original = json_io.os.open

    def swap(source, flags, *args):
        path.unlink()
        if replacement == "fifo":
            os.mkfifo(path)
        else:
            path.symlink_to(target)
        return original(source, flags, *args)

    monkeypatch.setattr(json_io.os, "open", swap)
    with pytest.raises(LipsyncDataError):
        json_io.read_json(path)


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, "10", None])
def test_invalid_size_limits_are_rejected(tmp_path, limit):
    path = write(tmp_path, registry())
    with pytest.raises(LipsyncDataError, match="max_bytes"):
        json_io.read_json(path, max_bytes=limit)


RESTRICTED = [
    "NOASSERTION",
    "noassertion",
    "NONE",
    "research_only",
    "research-only",
    "Research Only",
    "non_commercial",
] + [
    f"CC{sep}{sep.join(parts)}{sep}{version}"
    for parts in (
        ("BY", "NC"),
        ("BY", "NC", "SA"),
        ("BY", "NC", "ND"),
        ("BY", "ND"),
        ("NC", "Sampling"),
    )
    for version in ("1.0", "2.0", "2.5", "3.0", "4.0")
    for sep in ("-", "_", " ")
] + [
    "MIT AND (CC_BY_NC_4.0)",
    "https://creativecommons.org/licenses/by-nc-nd/4.0/",
    "Creative Commons No Derivatives",
]


@pytest.mark.parametrize("license_name", RESTRICTED)
@pytest.mark.parametrize("field", ["license", "weights_license"])
def test_restricted_licenses_cannot_be_cleared(license_name, field):
    with pytest.raises(ComponentRegistryError, match="conflicts"):
        parse_component_registry(registry(component(**{field: license_name})))
    unreviewed = component(
        **{field: license_name}, license_status="unreviewed", enabled=False
    )
    assert parse_component_registry(registry(unreviewed)).components[0]


@pytest.mark.parametrize(
    "license_name",
    [
        "MIT",
        "Apache-2.0",
        "GPL-3.0",
        "CC0-1.0",
        "CC-BY-4.0",
        "CC-BY-SA-4.0",
        "CC_BY_4.0",
        "CC_BY_SA_4.0",
        "not_applicable",
    ],
)
def test_unrestricted_licenses_can_be_cleared(license_name):
    reg = parse_component_registry(registry(component(license=license_name)))
    assert reg.require("tool_a").license == license_name


@pytest.mark.parametrize(
    "version",
    ["4", "v4", "5.2", "5.2 LTS", "v1.2", "1.2.x", "1.2.*", "1.2.3-latest",
     "latest", "main", "release", "4-rc1", "1.2.3.4.5", "abcdef0"],
)
def test_inexact_versions_are_not_pins(version):
    with pytest.raises(ComponentRegistryError, match="pinned version"):
        parse_component_registry(registry(component(version=version)))
    with pytest.raises(ComponentRegistryError, match="pinned version"):
        parse_component_registry(
            registry(
                component(version=version, license_status="unreviewed", enabled=False)
            )
        )


@pytest.mark.parametrize(
    "version",
    ["1.2.3", "v1.2.3", "1.2.3.4", "1.2.3-rc.1", "v1.2.3+build.4", "a" * 40],
)
def test_exact_versions_are_pins(version):
    reg = parse_component_registry(registry(component(version=version)))
    assert reg.require("tool_a").version == version


@pytest.mark.parametrize(
    "speaker",
    ["placeholder_singer_a", "Singer.A", "0", "singer-1", "a" * 100],
)
def test_speaker_ids_follow_lipsync_track_schema(speaker):
    schema = json.loads(
        (ROOT / "animepipe/contract/schemas/lipsync_track.schema.json").read_text(
            encoding="utf-8"
        )
    )
    from jsonschema import Draft202012Validator

    definition = schema["$defs"]["id"]
    assert Draft202012Validator(definition).is_valid(speaker)
    parsed = parse_lyric_segments(segments(segment(speaker_id=speaker)))
    assert parsed.segments[0].speaker_id == speaker


@pytest.mark.parametrize(
    "speaker", [".singer", "_singer", "-singer", "singer/a", "singer a", "singer\n", ""]
)
def test_speaker_ids_rejected_by_lipsync_track_schema_are_rejected(speaker):
    with pytest.raises(LipsyncDataError, match="speaker_id"):
        parse_lyric_segments(segments(segment(speaker_id=speaker)))


def test_segment_sample_rate_uses_schema_field_name():
    parsed = parse_lyric_segments(segments())
    assert parsed.sample_rate_hz == 48000
    assert parsed.to_dict()["sample_rate_hz"] == 48000
    old = segments()
    old["sample_rate"] = old.pop("sample_rate_hz")
    with pytest.raises(LipsyncDataError, match="renamed to 'sample_rate_hz'"):
        parse_lyric_segments(old)
    both = segments()
    both["sample_rate"] = 48000
    with pytest.raises(LipsyncDataError, match="sample_rate_hz"):
        parse_lyric_segments(both)


@pytest.mark.parametrize("word", ["123", "zav2", "2-zav"])
@pytest.mark.parametrize("scoped", [False, True])
def test_digits_require_a_pronunciation_override(word, scoped):
    s = parse_lyric_segments(segments(segment(text=f"{word}, zavolu")))
    assert s.segments[0].words == (word, "zavolu")
    base = {word: ["uw"], "zavolu": ["z", "ah"]}
    empty = parse_pronunciation_overrides(overrides(overrides=[]))
    with pytest.raises(LipsyncDataError, match="require a pronunciation override"):
        render_aligner_label(s, "seg_001", empty, base)

    entry = {"word": word, "phonemes": ["t", "uw"]}
    if scoped:
        entry.update({"segment_id": "seg_001", "word_index": 0})
    o = parse_pronunciation_overrides(overrides(mode="phoneme", overrides=[entry]))
    assert render_aligner_label(s, "seg_001", o, base).lab == "t uw z ah\n"


@pytest.mark.parametrize(
    "symbol", ["\u2122", "\u2120", "\u00a9", "\u2116", "\u2103", "$", "+", "\u00b2", "\u2160"]
)
def test_symbols_are_rejected_before_unicode_normalization(symbol):
    for text in (f"zavolu{symbol}", f"{symbol} zavolu", f"zavolu {symbol}"):
        with pytest.raises(LipsyncDataError, match="unsupported symbol"):
            normalize_lyrics(text)
        with pytest.raises(LipsyncDataError, match="unsupported symbol"):
            parse_lyric_segments(segments(segment(text=text)))
    with pytest.raises(LipsyncDataError, match="unsupported symbol"):
        parse_pronunciation_overrides(
            overrides(overrides=[{"word": f"zavolu{symbol}", "phonemes": ["z"]}])
        )
    with pytest.raises(LipsyncDataError, match="unsupported symbol"):
        parse_dictionary(f"zavolu{symbol}\tz ah")


@pytest.mark.parametrize(
    "entry,lyric,expected",
    [
        ("ZAVOLU", "zavolu", "zavolu"),
        ("ZA\u2019VO", "za'vo", "za'vo"),
        ("\uff3a\uff21\uff36\uff2f", "zavo", "zavo"),
        ("\uFB01lo", "filo", "filo"),
        ('"Zavolu,"', "zavolu!", "zavolu"),
    ],
)
def test_base_dictionary_is_normalized_like_lyrics(entry, lyric, expected):
    base = {entry: ["z", "ah"]}
    s = parse_lyric_segments(segments(segment(text=lyric)))
    empty = parse_pronunciation_overrides(overrides(overrides=[]))
    parsed = parse_dictionary(f"{entry}\tz ah")
    assert parsed == {expected: ("z", "ah")}
    for dictionary in (base, parsed):
        label = render_aligner_label(s, "seg_001", empty, dictionary)
        assert label.lab == expected + "\n"
        assert label.dictionary == f"{expected}\tz ah\n"
    assert render_global_dictionary(empty, base) == f"{expected}\tz ah\n"
    assert base == {entry: ["z", "ah"]}


@pytest.mark.parametrize(
    "base", [{"ZAVOLU": ["z"], "zavolu": ["z"]}, {"ZA\u2019VO": ["z"], "za'vo": ["ah"]}]
)
def test_base_dictionary_rejects_normalized_duplicates(base):
    empty = parse_pronunciation_overrides(overrides(overrides=[]))
    with pytest.raises(LipsyncDataError, match="duplicate word"):
        render_global_dictionary(empty, base)


def test_dictionary_text_rejects_normalized_duplicates():
    with pytest.raises(LipsyncDataError, match="duplicate word"):
        parse_dictionary("Zavolu\tz ah\nzavolu\tz uw")
