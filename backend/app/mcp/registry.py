"""Tool registry. The ONLY source of a tool's risk: DB policy rows can tighten, never loosen."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Risk = Literal["read", "write"]


@dataclass(frozen=True)
class Tool:
    name: str
    risk: Risk
    schema: dict[str, Any]  # JSON Schema (draft 2020-12), additionalProperties: false
    handler: str  # key into the handler table in app/mcp/github_tools.py
    permissions: dict[str, str] = field(default_factory=dict)  # minimum GitHub App permissions
    description: str = ""


_TOOLS: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in _TOOLS:
        raise ValueError(f"duplicate tool {tool.name}")
    if tool.schema.get("additionalProperties") is not False:
        raise ValueError(f"tool {tool.name}: schema must set additionalProperties false")
    _TOOLS[tool.name] = tool
    return tool


def _load() -> None:
    from app.mcp import tools  # noqa: F401  (registers on import)


def get(name: str) -> Tool | None:
    if not _TOOLS:
        _load()
    return _TOOLS.get(name) if isinstance(name, str) else None


def all_tools() -> list[Tool]:
    if not _TOOLS:
        _load()
    return list(_TOOLS.values())
