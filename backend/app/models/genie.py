import uuid

from sqlalchemy import (
    JSON,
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
