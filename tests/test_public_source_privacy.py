"""Guardrails: no private project, lore, character, or bot names in the published tree.

Private terms are represented ONLY by SHA-256 hex digests of their lowercase form, so
this file (and the rest of the repository) stores no plain or split private name.
The scan covers animepipe/, tests/, configs/, and the animepipe Diataxis docs
(.py, .md, .json, and .txt files), as well as every other file under configs/.
Pre-existing repository docs and the root README stay outside this check:
* lowercase word tokens and adjacent two-word combinations joined with a space;
* for .py files, string constants (including implicitly joined literals) and joined
  adjacent string literals (tuples/lists/sets, BinOp chains, and str.join calls).
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys

import pytest
from pathlib import Path

from animepipe.ops import hygiene
from animepipe.skinning import prompt_compiler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term, private_term_hit_count

ROOT = Path(__file__).resolve().parents[1]

GENERIC_RETIRED = frozenset({"ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"})
GENERIC_HOST_PREFIXES = frozenset({"/" + "home" + "/box", "/" + "work" + "space/"})

# SHA-256 hex digests of the lowercase private terms (9 terms).
PRIVATE_TERM_HASHES = frozenset({
    "d5e70eb9b007396d7c29bc1244a57b6c8c2fbe8959986d59cc3af33278c699fd",
    "720e8c5da0dafa670f09d4be23ec8484491a6a7763103079a4d2e98500dfef84",
    "292a7cdef3731a2f1b15ff81035ecd995eabe4d8e6a8d88eaa96bc4bb613249a",
    "9f94fe8ec99e848fe7349d72257f8226a771de3655aaff0e18e075bdc367d1b6",
    "837f63a468c9eebe9c439a7233d795f6b8f7b0f0f9afcda43900b45f8349503d",
    "d55b828a8770c69e1980fbeba9c74677fe96a6df5e8c51cb1a8eb1f494f634f3",
    "337fdd5f2e6755baba8f77889f6628823fa8ed7e78365ed7fd81b646fd5fd7c0",
    "cd48778622e132e80108f63cb552570306f292c9ddaccc43bc72b872adf37cf6",
    "bf5b1a77289a1fcacf2eb34c8c1ae7a0b6243b7c58437d175ff8ca1921e1021a",
})

SYNTHETIC_HASH = "7e771570ed232659dccf112d65560b86504a4dccb7744031543b662f342c394d"

_WORD_RE = re.compile(r"[a-z0-9]+")


def _digest(value: str) -> str:
    return hashlib.sha256(value.lower().encode("utf-8")).hexdigest()


def _text_candidates(text: str) -> list[tuple[int, str]]:
    """Lowercase word tokens, adjacent token pairs joined by a space, and raw lowercase lines."""
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        words = _WORD_RE.findall(line.lower())
        out.extend((lineno, w) for w in words)
        out.extend((lineno, f"{a} {b}") for a, b in zip(words, words[1:]))
        out.append((lineno, line.strip().lower()))
    return out


def _str_const(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _flatten_add(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _flatten_add(node.left)
        right = _flatten_add(node.right)
        if left is None or right is None:
            return None
        return left + right
    value = _str_const(node)
    return None if value is None else [value]


def _joined_candidates(tree: ast.AST) -> list[tuple[int, str]]:
    """String constants plus joins of 2-3 adjacent short string constants."""
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        value = _str_const(node)
        if value is not None:
            out.append((getattr(node, "lineno", 0), value))
            continue
        groups: list[list[str]] = []
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            parts = [_str_const(e) for e in node.elts]
            groups.append([p for p in parts if p is not None])
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            flat = _flatten_add(node)
            if flat is not None:
                groups.append(flat)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"
            and len(node.args) == 1
            and isinstance(node.args[0], (ast.Tuple, ast.List))
        ):
            sep = _str_const(node.func.value)
            parts = [_str_const(e) for e in node.args[0].elts]
            if sep is not None and all(p is not None for p in parts):
                groups.append([sep.join(p for p in parts if p is not None)])
                groups.append([p for p in parts if p is not None])
        for group in groups:
            for size in (2, 3):
                for i in range(0, max(0, len(group) - size + 1)):
                    chunk = group[i : i + size]
                    out.append((node.lineno, "".join(chunk)))
                    out.append((node.lineno, " ".join(chunk)))
            if len(group) > 3:
                out.append((node.lineno, "".join(group)))
    return out


def _scan_file(path: Path, hashes: frozenset[str]) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
    hits: list[str] = []
    for lineno, cand in _text_candidates(text):
        if _digest(cand) in hashes:
            hits.append(f"{rel}:{lineno}: private term token")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if hashes is PRIVATE_TERM_HASHES:
            matched = contains_private_term(line)
        else:
            matched = private_term_hit_count(line, hashes) > 0
        if matched:
            hits.append(f"{rel}:{lineno}: private term substring")
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return hits
        for lineno, cand in _joined_candidates(tree):
            if _digest(cand) in hashes or _digest(cand.strip()) in hashes:
                hits.append(f"{rel}:{lineno}: private term in string literal or split join")
    return hits


ANIMEPIPE_DOC_DIRS = ("how-to", "reference", "explanation", "tutorials")


def _scanned_files() -> list[Path]:
    files: list[Path] = []
    for base in ("animepipe", "tests"):
        files.extend(
            p for p in (ROOT / base).rglob("*")
            if p.is_file() and p.suffix in (".py", ".md", ".json", ".txt") and "__pycache__" not in p.parts
        )
    # Configuration uses several formats, including YAML; scan every file.
    files.extend(
        p for p in (ROOT / "configs").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )
    docs = ROOT / "docs"
    index = docs / "INDEX.md"
    if index.is_file():
        files.append(index)
    for folder in ANIMEPIPE_DOC_DIRS:
        files.extend(
            p for p in (docs / folder).rglob("*")
            if p.is_file() and p.suffix in (".md", ".json", ".txt")
        )
    return sorted(set(files))


def test_private_hash_set_has_nine_entries() -> None:
    assert len(PRIVATE_TERM_HASHES) == 9
    assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in PRIVATE_TERM_HASHES)


def test_builtin_retired_terms_are_generic_only() -> None:
    assert set(hygiene.RETIRED_TERMS) == GENERIC_RETIRED
    assert set(hygiene.HOST_PATH_PATTERNS) <= {"/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/"}


def test_builtin_banned_terms_are_generic_only() -> None:
    terms = set(prompt_compiler.BUILTIN_BANNED_TERMS)
    assert terms <= GENERIC_RETIRED | GENERIC_HOST_PREFIXES, terms
    assert GENERIC_RETIRED <= terms


def test_no_private_names_in_published_tree() -> None:
    files = _scanned_files()
    rels = {p.relative_to(ROOT).as_posix() for p in files}
    assert any(r.startswith("tests/") for r in rels)
    assert any(r.startswith("docs/") for r in rels)
    assert "README.md" not in rels
    assert "animepipe/lipsync/data/mvm_components.json" in rels
    assert "tests/fixtures/synthetic_song/lyrics.txt" in rels
    assert {
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "configs").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    } <= rels
    hits: list[str] = []
    for path in files:
        hits.extend(_scan_file(path, PRIVATE_TERM_HASHES))
    assert hits == [], hits


def test_detector_catches_synthetic_plain_and_split_forms(tmp_path: Path) -> None:
    synthetic = frozenset({SYNTHETIC_HASH})
    plain = tmp_path / "plain.md"
    plain.write_text("mentions SyntheticSecret here\n", encoding="utf-8")
    assert _scan_file(plain, synthetic)
    glued = tmp_path / "glued.json"
    glued.write_text('{"note": "prefixSyntheticSecretSuffix"}\n', encoding="utf-8")
    assert _scan_file(glued, synthetic)
    split = tmp_path / "split.py"
    split.write_text(
        'A = ("syn" "theticsecret")\n'
        'B = ("synt", "heticsecret")\n'
        'C = "synt" + "hetic" + "secret"\n'
        'D = "".join(["synthetic", "secret"])\n',
        encoding="utf-8",
    )
    hits = _scan_file(split, synthetic)
    lines = {h.split(":")[1] for h in hits}
    assert {"1", "2", "3", "4"} <= lines, hits
    clean = tmp_path / "clean.py"
    clean.write_text('X = ("synt", "hetic")\n', encoding="utf-8")
    assert _scan_file(clean, synthetic) == []


@pytest.mark.parametrize(
    "relative",
    [
        "tests/fixtures/synthetic_song/lyrics.txt",
        "animepipe/lyrics.txt",
        "docs/reference/lyrics.txt",
        "configs/agents.yaml",
        "configs/nested/settings.toml",
    ],
)
def test_scan_catches_planted_synthetic_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    for folder in ("tests", "docs"):
        (tmp_path / folder).mkdir()
    (tmp_path / "tests" / "existing.txt").write_text("zavolu mibeka\n", encoding="utf-8")
    (tmp_path / "docs" / "INDEX.md").write_text("index\n", encoding="utf-8")
    for required in (
        "animepipe/lipsync/data/mvm_components.json",
        "tests/fixtures/synthetic_song/lyrics.txt",
    ):
        target = tmp_path / required
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("zavolu", encoding="utf-8")
    planted = tmp_path / relative
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("zavolu mibeka\n", encoding="utf-8")

    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(
        sys.modules[__name__], "PRIVATE_TERM_HASHES", frozenset({SYNTHETIC_HASH})
    )
    # Bound the full privacy gate to this temporary tree and its synthetic term.
    test_no_private_names_in_published_tree()

    planted.write_text("zavolu\nSyntheticSecret\n", encoding="utf-8")
    assert planted in _scanned_files()
    hits = _scan_file(planted, frozenset({SYNTHETIC_HASH}))
    assert f"{relative}:2: private term token" in hits
    with pytest.raises(AssertionError) as err:
        test_no_private_names_in_published_tree()
    assert f"{relative}:2:" in str(err.value)


def test_extra_retired_terms_are_caller_supplied(tmp_path: Path) -> None:
    placeholder = "caller_private_placeholder"
    (tmp_path / "notes.md").write_text(f"mentions {placeholder.upper()} here\n", encoding="utf-8")
    assert hygiene.audit_repo_hygiene(tmp_path).passed
    report = hygiene.audit_repo_hygiene(tmp_path, extra_retired_terms=[placeholder])
    assert [(f.kind, f.line) for f in report.findings] == [("retired_term", 1)]
