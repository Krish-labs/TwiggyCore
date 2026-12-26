"""Persist authenticated Genie order-approval actions and outcomes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "genie_approval_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "pending_order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_pending_orders.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_conversations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_turns.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "action IN ('APPROVE','HIGH_VALUE_ACK','REJECT')",
            name="ck_genie_approval_audit_action",
        ),
        sa.CheckConstraint(
            "outcome IN ('ACCEPTED','PROCESSING','PLACED','ACKNOWLEDGEMENT_REQUIRED','EXPIRED',"
            "'DUPLICATE','REJECTED','ACTION_FAILED','PLACEMENT_FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_approval_audit_outcome",
        ),
        sa.UniqueConstraint("request_id", name="uq_genie_approval_audit_request_id"),
    )
    op.create_index(
        "ix_genie_approval_audit_pending_created",
        "genie_approval_audit",
        ["pending_order_id", "created_at"],
    )


def downgrade():
    op.drop_index("ix_genie_approval_audit_pending_created", table_name="genie_approval_audit")
    op.drop_table("genie_approval_audit")
