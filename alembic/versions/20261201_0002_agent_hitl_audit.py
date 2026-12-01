"""Add HITL pending actions and agent audit logs."""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0002"
down_revision = "20260709_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_actions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("requested_by", sa.String(36), nullable=False),
        sa.Column("action_type", sa.String(60), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("risk_level", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reviewed_by", sa.String(36)),
        sa.Column("review_note", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_pending_actions_requested_by", "pending_actions", ["requested_by"])
    op.create_index("ix_pending_actions_action_type", "pending_actions", ["action_type"])
    op.create_index("ix_pending_actions_target_id", "pending_actions", ["target_id"])
    op.create_index("ix_pending_actions_status", "pending_actions", ["status"])

    op.create_table(
        "agent_audit_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("skill_name", sa.String(80), nullable=False),
        sa.Column("tool_name", sa.String(80), nullable=False),
        sa.Column("hook_stage", sa.String(40), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("payload_summary", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_audit_logs_actor_id", "agent_audit_logs", ["actor_id"])
    op.create_index("ix_agent_audit_logs_skill_name", "agent_audit_logs", ["skill_name"])
    op.create_index("ix_agent_audit_logs_tool_name", "agent_audit_logs", ["tool_name"])
    op.create_index("ix_agent_audit_logs_created_at", "agent_audit_logs", ["created_at"])


def downgrade() -> None:
    op.drop_table("agent_audit_logs")
    op.drop_table("pending_actions")
