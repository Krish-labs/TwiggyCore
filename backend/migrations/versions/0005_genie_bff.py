"""Stage 6 Phase 2 Genie BFF sessions and conversations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "genie_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "auth_token_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("auth_tokens.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("session_token_hash", sa.String(64), nullable=False),
        sa.Column("token_nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("token_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("csrf_token", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("session_token_hash", name="uq_genie_sessions_session_token_hash"),
        sa.CheckConstraint("expires_at > created_at", name="ck_genie_sessions_expiry"),
        sa.CheckConstraint("length(token_nonce) = 12", name="ck_genie_sessions_nonce_length"),
        sa.CheckConstraint(
            "length(token_ciphertext) > 0", name="ck_genie_sessions_ciphertext_nonempty"
        ),
        sa.CheckConstraint("length(csrf_token) > 0", name="ck_genie_sessions_csrf_nonempty"),
    )
    op.create_index("ix_genie_sessions_user_id", "genie_sessions", ["user_id"])
    op.create_index("ix_genie_sessions_auth_token_id", "genie_sessions", ["auth_token_id"])
    op.create_index("ix_genie_sessions_expires_at", "genie_sessions", ["expires_at"])

    op.create_table(
        "genie_conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_genie_conversations_user_id_updated_at",
        "genie_conversations",
        ["user_id", "updated_at"],
    )

    op.create_table(
        "genie_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "conversation_id", "sequence", name="uq_genie_messages_conversation_sequence"
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_genie_messages_sequence_positive"),
        sa.CheckConstraint(
            "role IN ('system','user','assistant','tool')", name="ck_genie_messages_role"
        ),
        sa.CheckConstraint("length(content) > 0", name="ck_genie_messages_content_nonempty"),
    )

    op.create_table(
        "genie_conversation_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("genie_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "conversation_id",
            "sequence",
            name="uq_genie_conversation_events_conversation_sequence",
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_genie_conversation_events_sequence_positive"),
        sa.CheckConstraint(
            "length(event_type) > 0", name="ck_genie_conversation_events_type_nonempty"
        ),
    )


def downgrade():
    op.drop_table("genie_conversation_events")
    op.drop_table("genie_messages")
    op.drop_index("ix_genie_conversations_user_id_updated_at", table_name="genie_conversations")
    op.drop_table("genie_conversations")
    op.drop_index("ix_genie_sessions_expires_at", table_name="genie_sessions")
    op.drop_index("ix_genie_sessions_auth_token_id", table_name="genie_sessions")
    op.drop_index("ix_genie_sessions_user_id", table_name="genie_sessions")
    op.drop_table("genie_sessions")
