"""Typed MCP input constraints and output models.

These models describe the MCP transport contract only; all commerce rules and
pricing remain in the existing service layer.
"""

import math
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, RootModel, StrictBool


def _strict_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("must be an integer")
    return value


def _strict_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("must be a finite number")
    return number


def _stripped_text(max_length: int):
    def validate(value):
        if not isinstance(value, str):
            raise ValueError("must be a string")
        stripped = value.strip()
        if not stripped or len(stripped) > max_length:
            raise ValueError(f"must be non-empty and at most {max_length} characters")
        return stripped

    return validate


CuisineFilter = Annotated[
    str,
    BeforeValidator(_stripped_text(100)),
    Field(min_length=1, max_length=100),
]
DishId = Annotated[
    str,
    BeforeValidator(_stripped_text(64)),
    Field(min_length=1, max_length=64),
]
RestaurantId = Annotated[
    str,
    BeforeValidator(_stripped_text(64)),
    Field(min_length=1, max_length=64),
]
ConfirmationId = Annotated[
    str,
    BeforeValidator(_stripped_text(256)),
    Field(min_length=1, max_length=256),
]
OrderId = Annotated[
    str,
    BeforeValidator(_stripped_text(64)),
    Field(min_length=1, max_length=64),
]
Quantity = Annotated[int, BeforeValidator(_strict_int), Field(ge=1, le=99)]
MaxPriceBand = Annotated[int, BeforeValidator(_strict_int), Field(ge=1, le=4)]
MaxEtaMinutes = Annotated[int, BeforeValidator(_strict_int), Field(ge=1)]
PositiveBudget = Annotated[int, BeforeValidator(_strict_int), Field(ge=1)]
MinRating = Annotated[
    float,
    BeforeValidator(_strict_number),
    Field(ge=0, le=5, allow_inf_nan=False),
]
BooleanFlag = StrictBool


class StrictResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolErrorBody(StrictResponse):
    """Safe structured error payload returned with ``isError=true``."""

    code: str
    message: str
    details: dict[str, object]


class ToolErrorEnvelope(StrictResponse):
    error: ToolErrorBody


class ToolOutput(RootModel):
    """Root model for per-tool output schemas that accept success or error.

    ``json_schema_extra`` keeps the published ``outputSchema`` rooted at
    ``type: object``. That prevents the SDK from wrapping the schema (and
    success structured content) in a legacy ``result`` envelope, so both the
    success payload and the structured business-error envelope validate
    against the same declared output schema.
    """

    model_config = ConfigDict(json_schema_extra={"type": "object"})


class SearchRestaurant(StrictResponse):
    id: str
    name: str
    city: str
    cuisine: str
    price_band: int
    rating: float
    open_hours: str
    has_vegetarian_dishes: bool
    accepting_orders: bool
    distance_km: float
    travel_minutes: int
    prep_minutes: int
    eta_minutes: int


class SearchRestaurantsResult(StrictResponse):
    city: str
    count: int
    results: list[SearchRestaurant]


class MenuRestaurant(StrictResponse):
    id: str
    name: str
    city: str
    cuisine: str
    price_band: int
    rating: float
    open_hours: str
    accepting_orders: bool
    closure_reason: str | None
    distance_km: float
    travel_minutes: int
    eta_minutes: int | None


class MenuProfile(StrictResponse):
    diet: str
    allergens: list[str]


class MenuDish(StrictResponse):
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    price_paise: int
    prep_minutes: int
    rating: float
    allergens: list[str]
    eta_minutes: int


class MenuResult(StrictResponse):
    restaurant: MenuRestaurant
    profile: MenuProfile
    dishes: list[MenuDish]


class CartRestaurant(StrictResponse):
    id: str
    name: str
    city: str
    cuisine: str
    is_accepting_orders: bool
    closure_reason: str | None
    distance_km: float
    travel_minutes: int


class CartItem(StrictResponse):
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    prep_minutes: int
    eta_minutes: int


class CartView(StrictResponse):
    cart_id: str | None
    restaurant: CartRestaurant | None
    items: list[CartItem]
    item_count: int
    subtotal_paise: int
    total_paise: int
    eta_minutes: int | None
    budget_paise: int


class DeliveryDestination(StrictResponse):
    city: str
    address: str | None
    latitude: float
    longitude: float


class PreviewOrderResult(StrictResponse):
    confirmation_id: str
    cart_id: str
    expires_at: str
    expires_in_seconds: int
    delivery: DeliveryDestination
    restaurant: CartRestaurant
    items: list[CartItem]
    item_count: int
    subtotal_paise: int
    total_paise: int
    eta_minutes: int | None
    effective_budget_paise: int
    profile_budget_paise: int
    per_request_budget_paise: int | None
    requires_high_value_confirmation: bool
    high_value_threshold_paise: int


class OrderRestaurant(StrictResponse):
    id: str
    name: str
    city: str
    cuisine: str


class OrderItem(StrictResponse):
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    jain_friendly: bool


class OrderView(StrictResponse):
    order_id: str
    cart_id: str
    status: str
    restaurant: OrderRestaurant
    delivery: DeliveryDestination
    items: list[OrderItem]
    item_count: int
    subtotal_paise: int
    total_paise: int
    eta_minutes: int
    effective_budget_paise: int
    requires_high_value_confirmation: bool
    high_value_acknowledged: bool
    placed_at: str
    status_updated_at: str
    cancelled_at: str | None


class PlaceOrderResult(OrderView):
    idempotent_replay: bool


class TrackOrderResult(StrictResponse):
    previous_status: str
    advanced: bool
    order: OrderView


class SearchRestaurantsOutput(ToolOutput[SearchRestaurantsResult | ToolErrorEnvelope]):
    """``search_restaurants`` output: success payload or structured business error."""


class MenuOutput(ToolOutput[MenuResult | ToolErrorEnvelope]):
    """``get_menu`` output: success payload or structured business error."""


class CartViewOutput(ToolOutput[CartView | ToolErrorEnvelope]):
    """``add_to_cart`` / ``view_cart`` output: success payload or structured business error."""


class PreviewOrderOutput(ToolOutput[PreviewOrderResult | ToolErrorEnvelope]):
    """``preview_order`` output: success payload or structured business error."""


class PlaceOrderOutput(ToolOutput[PlaceOrderResult | ToolErrorEnvelope]):
    """``place_order`` output: success payload or structured business error."""


class TrackOrderOutput(ToolOutput[TrackOrderResult | ToolErrorEnvelope]):
    """``track_order`` output: success payload or structured business error."""


class CancelOrderOutput(ToolOutput[OrderView | ToolErrorEnvelope]):
    """``cancel_order`` output: success payload or structured business error."""
