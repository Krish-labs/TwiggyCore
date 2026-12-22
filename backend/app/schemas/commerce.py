"""Request schemas for the Stage 3 commerce endpoints."""

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _validate_quantity(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("quantity must be an integer")
    if not 1 <= value <= 99:
        raise ValueError("quantity must be between 1 and 99")
    return value


class AddCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(min_length=1, max_length=64)
    quantity: int = 1

    @field_validator("dish_id")
    @classmethod
    def _strip_dish_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("dish_id must be non-empty")
        return value

    @field_validator("quantity", mode="before")
    @classmethod
    def _check_quantity(cls, value):
        return _validate_quantity(value)


class UpdateCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int

    @field_validator("quantity", mode="before")
    @classmethod
    def _check_quantity(cls, value):
        return _validate_quantity(value)
