"""Durable Genie turn idempotency, tool intent, and order approval."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "genie_turns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_genie_turns_user_key"),
        sa.CheckConstraint(
            "status IN ('RUNNING','COMPLETED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_turns_status",
        ),
    )
    op.create_index("ix_genie_turns_user_id", "genie_turns", ["user_id"])
    op.create_index(
        "ix_genie_turns_conversation_created", "genie_turns", ["conversation_id", "created_at"]
    )

    op.create_table(
        "genie_tool_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_turns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("call_key", sa.String(64), nullable=False),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("safe_result", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("turn_id", "call_key", name="uq_genie_tool_execution_call"),
        sa.CheckConstraint(
            "status IN ('STARTED','SUCCEEDED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_tool_execution_status",
        ),
    )
    op.create_index(
        "ix_genie_tool_executions_turn", "genie_tool_executions", ["turn_id", "created_at"]
    )

    op.create_table(
        "genie_pending_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_turns.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("restaurant_id", sa.String(64), nullable=False),
        sa.Column("cart_id", sa.String(64), nullable=False),
        sa.Column("cart_hash", sa.String(64), nullable=False),
        sa.Column("destination_fingerprint", sa.String(64), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("preview_summary", postgresql.JSONB(), nullable=False),
        sa.Column("confirmation_hash", sa.String(64), nullable=False),
        sa.Column("confirmation_nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("confirmation_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("placement_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("high_value_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "placed_order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.UniqueConstraint("confirmation_hash", name="uq_genie_pending_orders_confirmation_hash"),
        sa.CheckConstraint("total_paise >= 0", name="ck_genie_pending_orders_total_nonnegative"),
        sa.CheckConstraint("length(confirmation_nonce) = 12", name="ck_genie_pending_orders_nonce"),
        sa.CheckConstraint(
            "length(confirmation_ciphertext) > 0", name="ck_genie_pending_orders_ciphertext"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING_APPROVAL','AWAITING_HIGH_VALUE_ACK','READY_TO_PLACE',"
            "'PLACING','PLACED','EXPIRED','REJECTED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_pending_orders_status",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_genie_pending_orders_expiry"),
    )
    op.create_index("ix_genie_pending_orders_user_id", "genie_pending_orders", ["user_id"])
    op.create_index(
        "ix_genie_pending_orders_user_status", "genie_pending_orders", ["user_id", "status"]
    )
    op.create_index(
        "ix_genie_pending_orders_conversation",
        "genie_pending_orders",
        ["conversation_id", "created_at"],
    )


def downgrade():
    op.drop_index("ix_genie_pending_orders_conversation", table_name="genie_pending_orders")
    op.drop_index("ix_genie_pending_orders_user_status", table_name="genie_pending_orders")
    op.drop_index("ix_genie_pending_orders_user_id", table_name="genie_pending_orders")
    op.drop_table("genie_pending_orders")
    op.drop_index("ix_genie_tool_executions_turn", table_name="genie_tool_executions")
    op.drop_table("genie_tool_executions")
    op.drop_index("ix_genie_turns_conversation_created", table_name="genie_turns")
    op.drop_index("ix_genie_turns_user_id", table_name="genie_turns")
    op.drop_table("genie_turns")
