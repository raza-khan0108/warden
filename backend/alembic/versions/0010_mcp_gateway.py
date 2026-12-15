"""mcp gateway: tool_policies, tool_calls, approvals, audit_logs (append-only), agent_runs state

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
EMPTY_JSON = sa.text("'{}'::jsonb")
ZERO_UUID = "00000000-0000-0000-0000-000000000000"

TOOL_CALL_STATUSES = (
    "pending_approval", "approved", "executing", "executed", "failed",
    "rejected", "expired", "denied", "completed",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _org_fk(nullable: bool = False) -> sa.Column:
    return sa.Column(
        "org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "tool_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(nullable=True),  # NULL = global default
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("risk", sa.String(), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.CheckConstraint(_in("risk", ("read", "write")), name="ck_tool_policies_risk"),
        sa.CheckConstraint(
            "risk <> 'write' OR requires_approval", name="ck_tool_policies_write_needs_approval"
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_tool_policies_org_tool ON tool_policies "
        f"(coalesce(org_id, '{ZERO_UUID}'::uuid), tool)"
    )

    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column(
            "agent_run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "requested_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("args", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("risk", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "idempotency_key", name="uq_tool_calls_org_idem"),
        sa.CheckConstraint(_in("status", TOOL_CALL_STATUSES), name="ck_tool_calls_status"),
    )
    op.create_index("ix_tool_calls_org_status", "tool_calls", ["org_id", "status"])

    op.create_table(
        "approvals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column(
            "tool_call_id", sa.Uuid(), sa.ForeignKey("tool_calls.id", ondelete="CASCADE"),
            nullable=False, unique=True,
        ),
        sa.Column(
            "decided_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.CheckConstraint(_in("decision", ("approve", "reject")), name="ck_approvals_decision"),
    )
    op.create_index("ix_approvals_org_id", "approvals", ["org_id"])

    # org_id deliberately has NO foreign key: deleting an org must not touch the audit trail.
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_index("ix_audit_logs_org_ts", "audit_logs", ["org_id", sa.text("ts DESC")])
    op.create_index("ix_audit_logs_org_action", "audit_logs", ["org_id", "action"])

    op.execute(
        """
        CREATE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only (% not allowed)', TG_OP
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )
    op.execute(
        "CREATE TRIGGER audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_append_only()"
    )

    op.add_column(
        "agent_runs",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
    )
    op.add_column(
        "agent_runs",
        sa.Column("state", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
    )
    op.add_column(
        "agent_runs", sa.Column("steps", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "agent_runs",
        sa.Column(
            "conversation_id", sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("agent_runs", "conversation_id")
    op.drop_column("agent_runs", "steps")
    op.drop_column("agent_runs", "state")
    op.drop_column("agent_runs", "user_id")

    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_truncate ON audit_logs")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update_delete ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_append_only()")
    op.drop_table("audit_logs")
    op.drop_table("approvals")
    op.drop_table("tool_calls")
    op.drop_table("tool_policies")
