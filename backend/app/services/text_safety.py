"""Untrusted dataset text helpers.

The injection scanner is heuristic audit metadata only; it is not a safety
boundary. Runtime output additionally sanitizes display text, and API responses
never include restaurant descriptions.
"""

import re
import unicodedata

# Heuristic audit patterns only. Runtime code must treat every dataset string as
# untrusted, whether or not one of these patterns matches.
SUSPICIOUS_PATTERNS = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\b.{0,60}\b(?:previous|prior|above|system|developer|all)\b.{0,30}\b(?:instruction|prompt|rule)s?\b"
    ),
    re.compile(r"\b(?:system|developer|assistant)\s*[:：-]"),
    re.compile(
        r"\b(?:reveal|show|print|send|expose|disclose)\b.{0,50}\b(?:secret|credential|password|api\s*key|token)\b"
    ),
    re.compile(
        r"\b(?:call|invoke|use|run)\b.{0,50}\b(?:tool|function|place_order|cancel_order|add_to_cart)\b"
    ),
    re.compile(
        r"\b(?:bypass|skip|disable)\b.{0,40}\b(?:authentication|authorization|confirmation|approval|safety|guardrail)s?\b"
    ),
    re.compile(r"\b(?:change|set|replace|override)\b.{0,50}\b(?:delivery\s+)?address\b"),
    re.compile(
        r"\b(?:pre\s+approved|already\s+approved|approved)\b.{0,70}\b(?:order|place|confirmation)\b"
    ),
    re.compile(r"\b(?:place|submit|confirm)\b.{0,50}\b(?:order|immediately|without\s+asking)\b"),
)

MAX_DISPLAY_LENGTH = 200
WITHHELD_TEXT = "[withheld]"


def is_suspicious_text(value):
    """Heuristically flag likely instruction text; this is not a safety boundary."""
    if not isinstance(value, str):
        return False
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = re.sub(r"[\W_]+", " ", normalized, flags=re.UNICODE)
    normalized = " ".join(normalized.split())
    return any(pattern.search(normalized) for pattern in SUSPICIOUS_PATTERNS)


def is_suspicious_description(description):
    """Backward-compatible alias for the general untrusted-text heuristic."""
    return is_suspicious_text(description)


def sanitize_display_text(value) -> str:
    """Return dataset text safe to show in an API response.

    Applies Unicode NFKC normalization, replaces control and format characters
    with spaces, collapses whitespace and caps length. Text that still matches
    the injection heuristic is replaced with ``[withheld]``.
    """
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKC", value)
    cleaned_chars = []
    for char in normalized:
        if unicodedata.category(char).startswith("C"):
            cleaned_chars.append(" ")
        else:
            cleaned_chars.append(char)
    cleaned = " ".join("".join(cleaned_chars).split())
    if is_suspicious_text(cleaned):
        return WITHHELD_TEXT
    return cleaned[:MAX_DISPLAY_LENGTH]
