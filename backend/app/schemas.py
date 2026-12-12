"""Pydantic request/response schemas for the Warden HTTP API."""
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.models import Role


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    github_id: int
    login: str
    email: str | None = None
    avatar_url: str | None = None


class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100, description="Display name")
    slug: str = Field(
        min_length=2,
        max_length=50,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
        description="Globally unique URL slug (lowercase letters, digits, hyphens)",
    )


class OrgOut(BaseModel):
    """An organization as seen by the current user."""

    id: uuid.UUID
    name: str
    role: Role = Field(description='The caller\'s role: "owner" or "member"')


class MemberOut(BaseModel):
    user_id: uuid.UUID
    login: str
    email: str | None = None
    avatar_url: str | None = None
    role: Role


class MemberRoleUpdate(BaseModel):
    role: Role = Field(description='New role: "owner" or "member"')


class WebhookAck(BaseModel):
    status: str = Field(description="handled | ignored")
