"""A canonical form and digest of a game's state, for comparing two runs.

Two runs of the game agree exactly when their `GameState`s are equal, but
the states live in different processes (the desktop and the phone), so they
are compared by a digest of a canonical dump. The dump walks the state's own
fields — nothing is chosen or left out — and orders anything unordered, so
it does not depend on hash seeds or dict insertion order.
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
from typing import Any


def canonical(value: Any) -> Any:
    """``value`` as plain JSON data, deterministically ordered."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "__type__": type(value).__name__,
            **{f.name: canonical(getattr(value, f.name))
               for f in dataclasses.fields(value)},
        }
    if isinstance(value, dict):
        items = [(json.dumps(canonical(k), sort_keys=True), canonical(v))
                 for k, v in value.items()]
        return {"__dict__": sorted(items, key=lambda kv: kv[0])}
    if isinstance(value, (set, frozenset)):
        return {"__set__": sorted(
            (canonical(v) for v in value),
            key=lambda v: json.dumps(v, sort_keys=True))}
    if isinstance(value, (list, tuple)) or type(value).__name__ == "deque":
        return [canonical(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": bytes(value).hex()}
    raise TypeError(f"no canonical form for {type(value).__name__}")


def digest(value: Any) -> str:
    """A short, stable fingerprint of ``value``'s canonical form."""
    text = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
