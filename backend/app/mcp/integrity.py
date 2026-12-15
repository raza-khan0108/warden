"""Binds an approval to exactly what was requested.

The digest covers the tool, the repository full name, the GitHub installation id and the stored
(already redacted) arguments, as canonical JSON. It is stored on the tool call when requested,
copied onto the approval when a human approves, and recomputed from database-derived values
right before a write runs. Any difference means the call was altered after approval."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def call_digest(tool: str, repo_full_name: str, installation_id: int, args: Any) -> str:
    blob = json.dumps(
        {"tool": tool, "repo": repo_full_name, "installation_id": int(installation_id),
         "args": args},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def digests_equal(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a, b)
