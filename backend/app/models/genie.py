import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class GenieSession(Base):
    __tablename__ = "genie_sessions"
    __table_args__ = (
        UniqueConstraint("session_token_hash", name="uq_genie_sessions_session_token_hash"),
        CheckConstraint("expires_at > created_at", name="ck_genie_sessions_expiry"),
        CheckConstraint("length(token_nonce) = 12", name="ck_genie_sessions_nonce_length"),
        CheckConstraint(
            "length(token_ciphertext) > 0", name="ck_genie_sessions_ciphertext_nonempty"
        ),
        CheckConstraint("length(csrf_token) > 0", name="ck_genie_sessions_csrf_nonempty"),
        Index("ix_genie_sessions_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    auth_token_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("auth_tokens.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    session_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    token_nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    token_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_activity_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))

    user = relationship("User")
    auth_token = relationship("AuthToken")


class GenieConversation(Base):
    __tablename__ = "genie_conversations"
    __table_args__ = (
        Index(
            "ix_genie_conversations_user_id_updated_at",
            "user_id",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    messages = relationship(
        "GenieMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="GenieMessage.sequence",
    )
    events = relationship(
        "GenieConversationEvent",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="GenieConversationEvent.sequence",
    )


class GenieMessage(Base):
    __tablename__ = "genie_messages"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "sequence", name="uq_genie_messages_conversation_sequence"
        ),
        CheckConstraint("sequence >= 1", name="ck_genie_messages_sequence_positive"),
        CheckConstraint(
            "role IN ('system','user','assistant','tool')", name="ck_genie_messages_role"
        ),
        CheckConstraint("length(content) > 0", name="ck_genie_messages_content_nonempty"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("genie_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    conversation = relationship("GenieConversation", back_populates="messages")


class GenieConversationEvent(Base):
    __tablename__ = "genie_conversation_events"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "sequence",
            name="uq_genie_conversation_events_conversation_sequence",
        ),
        CheckConstraint("sequence >= 1", name="ck_genie_conversation_events_sequence_positive"),
        CheckConstraint(
            "length(event_type) > 0", name="ck_genie_conversation_events_type_nonempty"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("genie_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[object] = mapped_column(_JSON_TYPE, nullable=False)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    conversation = relationship("GenieConversation", back_populates="events")


class GenieTurn(Base):
    """Idempotent, durable execution record for one submitted user turn."""

    __tablename__ = "genie_turns"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_genie_turns_user_key"),
        CheckConstraint(
            "status IN ('RUNNING','COMPLETED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_turns_status",
        ),
        Index("ix_genie_turns_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_conversations.id", ondelete="CASCADE"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="RUNNING")
    result: Mapped[object | None] = mapped_column(_JSON_TYPE)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GenieToolExecution(Base):
    """Write-ahead intent and safe outcome for each tool call in a turn."""

    __tablename__ = "genie_tool_executions"
    __table_args__ = (
        UniqueConstraint("turn_id", "call_key", name="uq_genie_tool_execution_call"),
        CheckConstraint(
            "status IN ('STARTED','SUCCEEDED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_tool_execution_status",
        ),
        Index("ix_genie_tool_executions_turn", "turn_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_turns.id", ondelete="CASCADE"), nullable=False
    )
    call_key: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="STARTED")
    safe_result: Mapped[object | None] = mapped_column(_JSON_TYPE)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))


class GeniePendingOrder(Base):
    """Server-only order approval state, including encrypted Stage 4 confirmation."""

    __tablename__ = "genie_pending_orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING_APPROVAL','AWAITING_HIGH_VALUE_ACK','READY_TO_PLACE',"
            "'PLACING','PLACED','EXPIRED','REJECTED','FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_pending_orders_status",
        ),
        CheckConstraint("total_paise >= 0", name="ck_genie_pending_orders_total_nonnegative"),
        CheckConstraint("length(confirmation_nonce) = 12", name="ck_genie_pending_orders_nonce"),
        CheckConstraint(
            "length(confirmation_ciphertext) > 0", name="ck_genie_pending_orders_ciphertext"
        ),
        CheckConstraint("expires_at > created_at", name="ck_genie_pending_orders_expiry"),
        Index("ix_genie_pending_orders_user_status", "user_id", "status"),
        Index("ix_genie_pending_orders_conversation", "conversation_id", "created_at"),
        UniqueConstraint("confirmation_hash", name="uq_genie_pending_orders_confirmation_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_conversations.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_turns.id", ondelete="RESTRICT"), nullable=False
    )
    restaurant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cart_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cart_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    destination_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    preview_summary: Mapped[object] = mapped_column(_JSON_TYPE, nullable=False)
    confirmation_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    confirmation_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING_APPROVAL")
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    placement_started_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    high_value_acknowledged_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    placed_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="RESTRICT")
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64))


class GenieApprovalAudit(Base):
    """Durable record of authenticated browser approval actions and outcomes."""

    __tablename__ = "genie_approval_audit"
    __table_args__ = (
        CheckConstraint(
            "action IN ('APPROVE','HIGH_VALUE_ACK','REJECT')",
            name="ck_genie_approval_audit_action",
        ),
        CheckConstraint(
            "outcome IN ('ACCEPTED','PROCESSING','PLACED','ACKNOWLEDGEMENT_REQUIRED','EXPIRED',"
            "'DUPLICATE','REJECTED','ACTION_FAILED','PLACEMENT_FAILED','OUTCOME_UNKNOWN')",
            name="ck_genie_approval_audit_outcome",
        ),
        UniqueConstraint("request_id", name="uq_genie_approval_audit_request_id"),
        Index("ix_genie_approval_audit_pending_created", "pending_order_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    pending_order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_pending_orders.id", ondelete="RESTRICT"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_conversations.id", ondelete="RESTRICT"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("genie_turns.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
