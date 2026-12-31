"""Strict, offline JSON reading shared by the lip sync data formats."""

from __future__ import annotations

import json
import math
import os
import re
import stat
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


class LipsyncDataError(ValueError):
    """A lip sync data document is unreadable or invalid."""


def parse_json(text: str, source: str = "<json>") -> Any:
    if not isinstance(text, str):
        raise LipsyncDataError(f"{source}: expected JSON text")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise LipsyncDataError(f"{source}: duplicate JSON key {key!r}")
            result[key] = value
        return result

    def constant(value: str) -> Any:
        raise LipsyncDataError(f"{source}: non-finite JSON number {value}")

    def floating(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise LipsyncDataError(f"{source}: non-finite JSON number {value}")
        return number

    try:
        return json.loads(
            text, object_pairs_hook=pairs, parse_constant=constant, parse_float=floating
        )
    except json.JSONDecodeError as exc:
        raise LipsyncDataError(
            f"{source}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except LipsyncDataError:
        raise
    except (ValueError, RecursionError) as exc:
        raise LipsyncDataError(f"{source}: invalid JSON: {exc}") from exc


DEFAULT_MAX_BYTES = 4 * 1024 * 1024


def check_max_bytes(max_bytes: int) -> None:
    if type(max_bytes) is not int or max_bytes < 1:
        raise LipsyncDataError(
            f"max_bytes: expected a positive integer, got {max_bytes!r}"
        )


def _size_error(name: str, max_bytes: int) -> LipsyncDataError:
    return LipsyncDataError(
        f"{name}: file exceeds the {max_bytes}-byte limit; "
        "use a smaller file or increase max_bytes"
    )


def _check_regular(info: os.stat_result, name: str, max_bytes: int) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise LipsyncDataError(
            f"{name}: symbolic links are not allowed; expected a regular file"
        )
    if not stat.S_ISREG(info.st_mode):
        raise LipsyncDataError(
            f"{name}: expected a regular file; directories, FIFOs, devices "
            "and sockets are not allowed"
        )
    check_size(info.st_size, name, max_bytes)


def check_size(size: int, name: str, max_bytes: int) -> None:
    if size > max_bytes:
        raise _size_error(name, max_bytes)


def read_stream_json(stream: Any, name: str, max_bytes: int) -> Any:
    # Read one extra byte to detect a file that grew after its size was checked.
    data = stream.read(max_bytes + 1)
    check_size(len(data), name, max_bytes)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LipsyncDataError(f"{name}: file is not valid UTF-8") from exc
    return parse_json(text, name)


def read_json(path: str | Path, *, max_bytes: int = DEFAULT_MAX_BYTES) -> Any:
    """Read a bounded UTF-8 JSON document from a regular file.

    The file itself must not be a symbolic link. Symbolic links in parent
    directories are allowed. The size is checked before any content is read.
    """
    check_max_bytes(max_bytes)
    name = "<path>"
    fd: int | None = None
    try:
        source = Path(path)
        name = source.name or str(source)
        if "\x00" in str(source):
            raise LipsyncDataError(
                f"invalid file path {str(source)!r}: path contains a NUL character"
            )
        _check_regular(source.lstat(), name, max_bytes)
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_CLOEXEC", "O_NOCTTY", "O_NOFOLLOW", "O_NONBLOCK"):
            flags |= getattr(os, flag, 0)
        fd = os.open(source, flags)
        _check_regular(os.fstat(fd), name, max_bytes)
        stream = os.fdopen(fd, "rb")
        fd = None
        with stream:
            return read_stream_json(stream, name, max_bytes)
    except LipsyncDataError:
        raise
    except OSError as exc:
        raise LipsyncDataError(
            f"{name}: cannot read file: {exc.strerror or exc}"
        ) from exc
    except (TypeError, ValueError, OverflowError) as exc:
        raise LipsyncDataError(f"{name!r}: cannot read file: invalid path or limit: {exc}") from exc
    finally:
        if fd is not None:
            os.close(fd)


def obj(
    value: Any, where: str, required: Iterable[str], optional: Iterable[str] = ()
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise LipsyncDataError(f"{where}: expected an object")
    if any(not isinstance(key, str) for key in value):
        raise LipsyncDataError(f"{where}: object keys must be strings")
    req = set(required)
    missing = sorted(req - set(value))
    if missing:
        raise LipsyncDataError(
            f"{where}: missing required field(s): {', '.join(missing)}"
        )
    unknown = sorted(set(value) - req - set(optional))
    if unknown:
        raise LipsyncDataError(f"{where}: unknown field(s): {', '.join(unknown)}")
    return value


def document(
    value: Any, where: str, required: Iterable[str], optional: Iterable[str] = ()
) -> Mapping[str, Any]:
    data = obj(value, where, ("schema_version", *required), optional)
    version = data["schema_version"]
    if type(version) is not int or version != 1:
        raise LipsyncDataError(f"{where}.schema_version: expected 1, got {version!r}")
    return data


def array(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise LipsyncDataError(f"{where}: expected an array")
    return value


def string(value: Any, where: str, *, empty: bool = False) -> str:
    if not isinstance(value, str):
        raise LipsyncDataError(f"{where}: expected a string, got {value!r}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise LipsyncDataError(f"{where}: string is not valid Unicode") from exc
    if any(
        ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch in "\u2028\u2029" for ch in value
    ):
        raise LipsyncDataError(
            f"{where}: control characters and line breaks are not allowed"
        )
    if not empty and (not value or value != value.strip()):
        raise LipsyncDataError(
            f"{where}: expected a non-empty string without surrounding whitespace"
        )
    return value


def identifier(value: Any, where: str, pattern: re.Pattern[str]) -> str:
    text = string(value, where)
    if not pattern.fullmatch(text):
        raise LipsyncDataError(
            f"{where}: invalid value {text!r}; expected pattern {pattern.pattern}"
        )
    return text


def choice(value: Any, where: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise LipsyncDataError(
            f"{where}: expected one of {', '.join(choices)}, got {value!r}"
        )
    return value


def integer(value: Any, where: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise LipsyncDataError(
            f"{where}: expected an integer >= {minimum}, got {value!r}"
        )
    return value


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
