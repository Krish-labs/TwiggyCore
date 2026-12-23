"""Pydantic request/response models for the Genie BFF."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GenieSessionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authenticated: Literal[True] = True
    user_id: str
    email: str | None = None
    city: str
    diet: str
    default_budget_paise: int
    allergens: list[str] = Field(default_factory=list)
    session_expires_at: datetime
    csrf_token: str


class GenieConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None


class GenieTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message content must be non-empty")
        return cleaned


class GenieTurnResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    message: str
    status: Literal["completed", "approval_required", "error", "in_progress"]
    error_code: str | None = None
    turn_id: str | None = None


class GeniePendingOrderResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    summary: dict[str, Any]
    total_paise: int
    currency: Literal["INR"] = "INR"
    expires_at: datetime
    status: str
    approval_required: bool
    high_value_acknowledgement_required: bool
    order_id: str | None = None


class GenieConversationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    title: str | None
    created_at: datetime
    updated_at: datetime


class GenieMessageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    conversation_id: str
    sequence: int
    role: str
    content: str
    created_at: datetime


class GenieConversationEventResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    conversation_id: str
    sequence: int
    event_type: str
    payload: Any
    created_at: datetime
