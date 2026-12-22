"""Cart MCP tools."""

from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations

from backend.app.mcp_server.schemas import CartViewOutput, DishId, Quantity
from backend.app.mcp_server.tools.common import execute_tool
from backend.app.services import carts

ADD_TO_CART_DESCRIPTION = (
    "Add a dish to the authenticated user's cart (quantity 1-99; strict "
    "integer). The cart accepts one restaurant at a time. Profile diet, "
    "allergen, restaurant/dish availability, quantity limits, and the profile "
    "budget are enforced by the backend; prices are always recalculated from "
    "the database. The authenticated user is determined only by the bearer token."
)

VIEW_CART_DESCRIPTION = (
    "View the authenticated user's current cart with database-recomputed "
    "integer-paise prices and ETA. An empty cart returns cart_id=null. Viewing "
    "is permitted even when the profile has unresolved allergens so the user "
    "can inspect their cart; additions and order placement remain guarded."
)


def register_cart_tools(mcp) -> None:
    @mcp.tool(description=ADD_TO_CART_DESCRIPTION)
    def add_to_cart(
        ctx: Context,
        dish_id: DishId,
        quantity: Quantity = 1,
    ) -> CartViewOutput:
        return execute_tool(
            "add_to_cart",
            lambda session, user_id: carts.add_cart_item(session, user_id, dish_id, quantity),
            CartViewOutput,
        )

    @mcp.tool(
        description=VIEW_CART_DESCRIPTION,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def view_cart(ctx: Context) -> CartViewOutput:
        return execute_tool(
            "view_cart",
            lambda session, user_id: carts.view_cart(session, user_id),
            CartViewOutput,
        )
