"""Load bounded conversation context and safe profile context for one turn."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from backend.app.agents.state import AgentLimits, AgentState, HistoryMessage, SafeProfile
from backend.app.services.errors import CommerceError
from backend.app.services.genie_conversations import list_recent_messages
from backend.app.services.profiles import load_profile_basics, validate_allergen_records


def load_safe_profile(db: Session, user_id: uuid.UUID) -> SafeProfile:
    """Load trusted profile fields from the existing profile services."""
    try:
        basics = load_profile_basics(db, user_id)
    except CommerceError:
        return SafeProfile(profile_available=False, allergens_resolved=False)
    try:
        records = validate_allergen_records(db, user_id)
    except ValueError:
        return SafeProfile(profile_available=False, allergens_resolved=False)
    allergens = sorted({match.canonical_allergen for row in records for match in row.matches})
    unresolved = any(row.resolution_status == "unresolved" for row in records)
    return SafeProfile(
        profile_available=True,
        city=basics.city,
        diet=basics.diet,
        allergens=allergens,
        allergens_resolved=not unresolved,
        default_budget_paise=int(basics.default_budget_paise),
        has_address=bool(basics.address),
    )


def load_bounded_history(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    limits: AgentLimits,
) -> list[HistoryMessage]:
    """Load recent user/assistant history in deterministic sequence order."""
    normalized = limits.normalized()
    rows = list_recent_messages(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        limit=normalized.history_message_limit,
    )
    selected: list[HistoryMessage] = []
    remaining = normalized.history_char_limit
    for row in reversed(rows):
        if row.role not in {"user", "assistant"}:
            continue
        content = row.content or ""
        if not content.strip():
            continue
        if len(content) > remaining:
            if selected:
                break
            content = content[:remaining]
        if not content.strip():
            break
        selected.append(HistoryMessage(role=row.role, content=content))
        remaining -= len(content)
        if remaining <= 0:
            break
    selected.reverse()
    return selected


def build_initial_state(
    *,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    user_message: str,
    history: list[HistoryMessage],
    profile: SafeProfile | None,
    limits: AgentLimits,
) -> AgentState:
    normalized = limits.normalized()
    return AgentState(
        conversation_id=str(conversation_id),
        user_id=str(user_id),
        user_message=user_message,
        history=history,
        profile=profile,
        max_tool_calls=normalized.max_tool_calls,
        max_identical_attempts=normalized.max_identical_attempts,
        max_consecutive_failures=normalized.max_consecutive_failures,
        max_model_calls=normalized.max_model_calls,
    )
