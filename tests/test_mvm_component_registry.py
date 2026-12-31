import ast
import copy
import json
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
    raw = json.loads((ROOT / "configs/mvm_components.json").read_text(encoding="utf-8"))
    assert reg.to_dict() == raw
    ids = {c.id for c in reg.components}
    assert {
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
    } <= ids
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
    assert versions["blender"] == "5.2 LTS"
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
        version="1.0",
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
        "sample_rate": 48000,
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
    ["", "   ", "...", "zavolu 123", "zavolu/mibeka", "zav\u00e9", "za\nvo", None],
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
        ({"sample_rate": 44100}, "sample_rate"),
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
    allowed = {
        "__future__",
        "json",
        "math",
        "re",
        "collections",
        "dataclasses",
        "functools",
        "pathlib",
        "typing",
        "fractions",
        "unicodedata",
        "animepipe",
    }
    package = Path(registry_module.__file__).parent
    for path in sorted(package.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{path.name} imports {name}"
    assert len(ARPABET) == len(set(ARPABET)) == 42
