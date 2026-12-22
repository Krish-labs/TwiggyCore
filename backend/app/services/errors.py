"""Structured commerce errors for the Stage 3 endpoints.

The REST layer serializes these as ``{"detail": {"code", "message", "details"}}``.
Existing Stage 1/2 endpoint error shapes are not changed.
"""


class CommerceError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict:
        return {
            "detail": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }
