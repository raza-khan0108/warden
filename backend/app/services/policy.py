"""Effective policy for a tool. Risk ALWAYS comes from the code registry; DB rows (org row, then
global row) can only tighten: disable a tool, or force approval on a read tool. A write
can never resolve to requires_approval=False, whatever the DB says."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.mcp.registry import Tool
from app.models import ToolPolicy


@dataclass(frozen=True)
class Policy:
    risk: str
    requires_approval: bool
    enabled: bool

    def __iter__(self):
        return iter((self.risk, self.requires_approval, self.enabled))


def resolve(db: Session, org_id: uuid.UUID, tool: Tool) -> Policy:
    requires = tool.risk == "write"
    enabled = True
    rows = db.scalars(
        select(ToolPolicy).where(
            ToolPolicy.tool == tool.name,
            (ToolPolicy.org_id == org_id) | ToolPolicy.org_id.is_(None),
        )
    )
    for row in rows:  # both org and global rows apply; each can only tighten
        if row.requires_approval:
            requires = True
        if not row.enabled:
            enabled = False
    if tool.risk == "write":
        requires = True  # belt and braces
    return Policy(risk=tool.risk, requires_approval=requires, enabled=enabled)
