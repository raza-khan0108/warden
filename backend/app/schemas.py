"""Pydantic request/response schemas for the Warden HTTP API."""
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


# ------------------------------------------------------------------ repositories

class GithubRepoOut(BaseModel):
    """A repository visible to the org's GitHub App installation."""

    github_repo_id: int
    full_name: str
    default_branch: str
    private: bool = False
    connected: bool = Field(description="True if already connected in this org")


class RepoConnect(BaseModel):
    github_repo_id: int = Field(description="GitHub's numeric repo id")
    full_name: str = Field(min_length=3, max_length=200, description="owner/name")
    default_branch: str = Field(min_length=1, max_length=255)


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    status: str = Field(description="queued | running | completed | failed")
    error: str | None = None
    attempts: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobOut(JobSummary):
    repository_id: uuid.UUID
    repo_full_name: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class RepoOut(BaseModel):
    id: uuid.UUID
    github_repo_id: int
    full_name: str
    default_branch: str
    index_status: str = Field(description="pending | indexing | ready | failed")
    last_indexed_sha: str | None = None
    access_status: str = Field(
        default="active",
        description="active | suspended | revoked | removed: whether GitHub still grants access; "
        "non-active repos keep their documents but cannot be indexed or acted on",
    )
    is_private: bool = Field(
        description="Private repos are never sent to providers that may train on data"
    )
    auto_review_prs: bool = Field(
        default=False, description="Create a PR review draft automatically on PR webhooks"
    )
    document_count: int
    chunk_count: int
    last_job: JobSummary | None = None
    created_at: datetime


class RepoUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_private: bool | None = Field(
        default=None,
        description="true always allowed; false rejected (409) if GitHub reports the repo private",
    )
    auto_review_prs: bool | None = Field(
        default=None, description="Enable or disable automatic PR review drafts for this repo"
    )

    @model_validator(mode="after")
    def _at_least_one(self):
        if self.is_private is None and self.auto_review_prs is None:
            raise ValueError("provide is_private and/or auto_review_prs")
        return self


class PrReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    repository_id: uuid.UUID
    pr_number: int
    head_sha: str
    status: str = Field(
        description="queued | running | awaiting_approval | posted | rejected | superseded | "
        "skipped | failed"
    )
    trigger: str = Field(description="webhook | manual")
    agent_run_id: uuid.UUID | None = None
    tool_call_id: uuid.UUID | None = Field(
        default=None, description="The pending post_pr_comment call awaiting approval, if any"
    )
    findings: list[dict[str, Any]] = Field(default_factory=list)
    skip_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class RepoConnectOut(BaseModel):
    repo: RepoOut
    job: JobSummary


class IngestRequest(BaseModel):
    kind: Literal["full", "issues"] = Field(default="full", description="full | issues")


class IngestOut(BaseModel):
    job: JobSummary


class ChunkOut(BaseModel):
    id: uuid.UUID
    path: str
    source_type: str
    symbol: str | None = None
    start_line: int
    end_line: int
    embedding_model: str | None = None
    preview: str = Field(description="First 300 characters of the chunk text")


class SearchHitOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    repository_id: uuid.UUID
    repo: str = Field(description="Repository full name (owner/name)")
    path: str
    sha: str | None = Field(default=None, description="Commit the chunk was indexed at")
    start_line: int
    end_line: int
    symbol: str | None = None
    text: str
    source_type: str = Field(description="code | doc | issue | pr")
    rrf: float = Field(description="Reciprocal rank fusion score (higher is better)")
    vec_rank: int | None = Field(default=None, description="1-based rank in the vector leg")
    fts_rank: int | None = Field(
        default=None, description="1-based rank in the full-text leg; null if no FTS match"
    )
    fts_match: bool = Field(description="True if the chunk matched the full-text query")
    distance: float | None = Field(
        default=None, description="Cosine distance to the query (lower is closer); null if absent"
    )


class SearchOut(BaseModel):
    query: str
    hits: list[SearchHitOut]


# ---- chat / conversations ----


class ChatRequest(BaseModel):
    conversation_id: uuid.UUID | None = Field(
        default=None, description="Continue this conversation; omit to start a new one"
    )
    repo_id: uuid.UUID | None = Field(
        default=None, description="Restrict retrieval to one repository of the org"
    )
    message: str = Field(min_length=1, max_length=4000, description="The user's question")
    source_types: list[Literal["code", "doc", "issue", "pr"]] | None = Field(
        default=None,
        description="Kinds of source to retrieve. Default (omitted/empty): code and doc only; "
        "add issue and/or pr to include GitHub issues / pull requests",
    )


class CitationOut(BaseModel):
    path: str
    sha: str = Field(description="Full commit sha (citations in text use the first 7 chars)")
    start_line: int
    end_line: int
    repository_id: uuid.UUID
    repo: str = Field(description="Repository full name (owner/name)")
    chunk_id: uuid.UUID
    source_type: str = Field(
        default="code", description="code | doc | issue | pr (default for older messages)"
    )
    url: str | None = Field(
        default=None,
        description="GitHub html_url for issue/pr citations (open it instead of the file "
        "viewer); null for code/doc",
    )


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str = Field(description="user | assistant")
    content: str
    citations: list[CitationOut] = []
    trace_id: str | None = None
    created_at: datetime


class ConversationOut(BaseModel):
    id: uuid.UUID
    repository_id: uuid.UUID | None = None
    title: str | None = None
    created_at: datetime
    updated_at: datetime


class ConversationDetailOut(ConversationOut):
    messages: list[MessageOut]


# ---- code viewer ----


class FileOut(BaseModel):
    path: str
    sha: str | None = Field(description="Commit the stored content was indexed at")
    content: str
    language: str | None = None
    line_count: int
    stale: bool = Field(
        description="True when the requested sha differs from the indexed commit of this file"
    )
    repo: str = Field(description="Repository full name (owner/name)")
    source_type: str = Field(default="code", description="code | doc | issue | pr")
    url: str | None = Field(
        default=None,
        description="Set for issue/pr paths: GitHub html_url (content is empty, nothing to show "
        "in the viewer; link out instead)",
    )
    title: str | None = Field(default=None, description="Issue/PR title when url is set")


class BlameRangeOut(BaseModel):
    start_line: int
    end_line: int
    author: str | None = None
    login: str | None = None
    date: str | None = None
    commit_sha: str | None = None
    message_summary: str | None = None


class BlameOut(BaseModel):
    path: str
    sha: str
    ranges: list[BlameRangeOut]
    cached: bool = Field(description="True when served from blame_cache without calling GitHub")


# ---- diagram: interactive graph + AI overview ----


class GraphDefinitionOut(BaseModel):
    name: str
    kind: str
    start_line: int
    end_line: int


class GraphNodeOut(BaseModel):
    id: str = Field(description="Repo-relative path; unique")
    path: str
    label: str = Field(description="Basename, or folder/basename when two nodes share a basename")
    folder: str = Field(description="Up to the first two directory components; '' for root files")
    language: str | None = None
    in_degree: int
    out_degree: int
    definitions: list[GraphDefinitionOut] = Field(description="Up to 8, top-level first")


class GraphEdgeOut(BaseModel):
    source: str
    target: str


class GraphFolderOut(BaseModel):
    id: str
    label: str
    count: int


class GraphOut(BaseModel):
    sha: str
    truncated: bool = Field(description="True when more modules exist than were returned")
    total_modules: int
    total_edges: int
    limit: int = Field(description="Node cap applied to this response")
    max_limit: int = Field(description="Largest `limit` the server accepts (hard max)")
    can_show_more: bool = Field(
        description="True when raising `limit` (up to max_limit) would return more nodes"
    )
    nodes: list[GraphNodeOut]
    edges: list[GraphEdgeOut] = Field(description="Internal imports only; both ends are nodes")
    folders: list[GraphFolderOut]


class GraphStatusOut(BaseModel):
    """Poll envelope for the cached import graph (built by a Celery job)."""

    status: Literal["building", "ready", "failed"]
    stale: bool = Field(
        description="True when `graph` is for an older commit than `sha` while a rebuild runs"
    )
    sha: str = Field(description="The repository's current indexed commit")
    graph_sha: str | None = Field(default=None, description="Commit `graph` was built for")
    graph: GraphOut | None = Field(
        default=None, description="Present when ready, or stale while building/failed"
    )
    error: str | None = Field(default=None, description="Short reason when status is failed")
    default_limit: int
    max_limit: int


class OverviewOut(BaseModel):
    mermaid: str = Field(description="Validated Mermaid flowchart (never raw model text)")
    source: Literal["ai", "fallback"]
    provider: str | None = None
    model: str | None = None
    cached: bool
    sha: str
    message: str | None = None


# ---------------------------------------------------------------- MCP gateway

class ToolCallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tool: str
    risk: str
    status: str
    args: dict[str, Any]
    result: dict[str, Any] | None = None
    error: str | None = None
    repository_id: uuid.UUID | None = None
    agent_run_id: uuid.UUID | None = None
    requested_by: uuid.UUID | None = None
    created_at: datetime
    expires_at: datetime | None = None
    decided_at: datetime | None = None
    executed_at: datetime | None = None
    decision: Literal["approve", "reject"] | None = None
    decided_by: uuid.UUID | None = None
    decision_reason: str | None = None


class ApprovalContextOut(BaseModel):
    """What an owner needs to decide on one pending write, built from stored data only."""

    tool_call_id: uuid.UUID
    repo_full_name: str | None = None
    pr_number: int | None = Field(default=None, description="post_pr_comment only")
    pr_url: str | None = Field(
        default=None, description="Built from the stored repository name, never model output"
    )
    comment_body: str | None = Field(default=None, description="Draft comment (redacted)")
    review: PrReviewOut | None = None
    diff: str | None = Field(default=None, description="Stored PR diff, redacted, max 200000 chars")
    diff_source: Literal["stored", "unavailable"] = "unavailable"
    diff_truncated: bool = False


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)


class AuditLogOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    actor: str
    action: str
    target: str | None = None
    metadata: dict[str, Any]
    ts: datetime


# ---------------------------------------------------------------- gateway agent

class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    repo_id: uuid.UUID | None = Field(default=None, description="Limit the run to one repository")


class AgentRunOut(BaseModel):
    id: uuid.UUID
    status: Literal["running", "awaiting_approval", "completed", "failed"]
    final: str | None = None
    error: str | None = None
    steps: int
    tokens: int | None = None
    cost: float | None = None
    trace_id: str | None = None
    tool_calls: list[ToolCallOut]
