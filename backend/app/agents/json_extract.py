"""Tolerant extraction of ONE JSON object from model output.

Accepts markdown fences and leading/trailing prose: the first balanced top-level `{...}` is cut
out with a string/escape-aware scanner (iterative, linear time, no regex backtracking, no
recursion) and parsed with json.loads. Rejected (error code returned, never raised):
empty input, oversize input, an array (or any non-object) root, truncated/unbalanced JSON,
invalid JSON, and a second, different JSON object after the first. Shape validation of the
object (tool/args/final) stays with the caller.
"""

from __future__ import annotations

import json
from typing import Any

MAX_INPUT_CHARS = 200_000

E_EMPTY = "empty output"
E_TOO_LONG = "output too long"
E_NO_OBJECT = "no JSON object found"
E_ARRAY = "output root is an array, not an object"
E_TRUNCATED = "JSON object is truncated or unbalanced"
E_INVALID = "output is not valid JSON"
E_MULTIPLE = "output contains more than one JSON object"


def _balanced_end(text: str, start: int) -> int | None:
    """Index just past the `}` closing the `{` at `start`, or None if never closed."""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def _has_second_object(rest: str) -> bool:
    """True if `rest` holds another balanced, valid JSON object (prose braces are ignored)."""
    pos = rest.find("{")
    while pos != -1:
        end = _balanced_end(rest, pos)
        if end is None:
            return False
        try:
            if isinstance(json.loads(rest[pos:end]), dict):
                return True
        except (ValueError, RecursionError):
            pass
        pos = rest.find("{", pos + 1)
    return False


def extract_json_object(text: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Return (object, None) or (None, error message)."""
    if not isinstance(text, str) or not text.strip():
        return None, E_EMPTY
    if len(text) > MAX_INPUT_CHARS:
        return None, E_TOO_LONG
    first = -1
    for i, ch in enumerate(text):
        if ch in "{[":
            first = i
            break
    if first == -1:
        return None, E_NO_OBJECT
    if text[first] == "[":
        return None, E_ARRAY
    end = _balanced_end(text, first)
    if end is None:
        return None, E_TRUNCATED
    try:
        obj = json.loads(text[first:end])
    except (ValueError, RecursionError):
        return None, E_INVALID
    if not isinstance(obj, dict):  # pragma: no cover - a balanced {..} parses to dict or fails
        return None, E_INVALID
    if _has_second_object(text[end:]):
        return None, E_MULTIPLE
    return obj, None
