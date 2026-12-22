"""Request schemas for the Stage 4 order endpoints."""

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _validate_budget(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("per_request_budget_paise must be an integer")
    if value < 1:
        raise ValueError("per_request_budget_paise must be at least 1")
    return value


class PreviewOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    per_request_budget_paise: int | None = None

    @field_validator("per_request_budget_paise", mode="before")
    @classmethod
    def _check_budget(cls, value):
        return _validate_budget(value)


class PlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(min_length=1, max_length=256)
    acknowledge_high_value: bool = False

    @field_validator("confirmation_id")
    @classmethod
    def _strip_confirmation_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("confirmation_id must be non-empty")
        return value

    @field_validator("acknowledge_high_value", mode="before")
    @classmethod
    def _strict_bool(cls, value):
        if not isinstance(value, bool):
            raise ValueError("acknowledge_high_value must be a boolean")
        return value
