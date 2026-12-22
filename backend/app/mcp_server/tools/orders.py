"""Order preview, placement, tracking and cancellation MCP tools."""

from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations

from backend.app.mcp_server.schemas import (
    BooleanFlag,
    CancelOrderOutput,
    ConfirmationId,
    OrderId,
    PlaceOrderOutput,
    PositiveBudget,
    PreviewOrderOutput,
    TrackOrderOutput,
)
from backend.app.mcp_server.tools.common import execute_tool
from backend.app.services import orders

PREVIEW_ORDER_DESCRIPTION = (
    "Validate the authenticated user's current cart and create a short-lived "
    "order confirmation (15 minutes). Recalculates prices, ETA, effective "
    "budget, and the delivery destination snapshot from the database; never "
    "accepts client-supplied prices/items/totals. Returns confirmation_id, "
    "order summary, delivery destination, totals in integer paise, and "
    "requires_high_value_confirmation (true when the total is strictly above "
    "200000 paise / Rs 2,000). Creating a preview does NOT place an order."
)

PLACE_ORDER_DESCRIPTION = (
    "Place an order using a confirmation_id returned by preview_order. "
    "IMPORTANT: Do not call this tool automatically after preview_order. The "
    "calling assistant must first display the previewed order summary and "
    "obtain the customer's explicit approval before invoking place_order. "
    "Set acknowledge_high_value=true ONLY when the customer explicitly agrees "
    "to an order total above Rs 2,000; never set it automatically. Reuses the "
    "existing backend confirmation checks: expiry, one-time atomic consumption, "
    "cart/price/delivery validation, budget limits, and idempotent replay. "
    "Repeating the same confirmation returns the existing order with "
    "idempotent_replay=true and does not create a second order."
)

TRACK_ORDER_DESCRIPTION = (
    "Track an order owned by the authenticated user. This deterministic "
    "simulator advances one state per call: PLACED -> ACCEPTED -> PREPARING -> "
    "OUT_FOR_DELIVERY -> DELIVERED. DELIVERED and CANCELLED orders do not "
    "advance (advanced=false). Only the order owner can track it."
)

CANCEL_ORDER_DESCRIPTION = (
    "Cancel an order owned by the authenticated user. Cancellation is allowed "
    "only while status is PLACED or ACCEPTED; PREPARING, OUT_FOR_DELIVERY and "
    "DELIVERED return ORDER_NOT_CANCELLABLE. Repeating cancel on an already "
    "CANCELLED order is idempotent and returns the existing order."
)


def register_order_tools(mcp) -> None:
    @mcp.tool(description=PREVIEW_ORDER_DESCRIPTION)
    def preview_order(
        ctx: Context,
        per_request_budget_paise: PositiveBudget | None = None,
    ) -> PreviewOrderOutput:
        return execute_tool(
            "preview_order",
            lambda session, user_id: orders.preview_order(
                session,
                user_id,
                per_request_budget_paise=per_request_budget_paise,
            ),
            PreviewOrderOutput,
        )

    @mcp.tool(description=PLACE_ORDER_DESCRIPTION)
    def place_order(
        ctx: Context,
        confirmation_id: ConfirmationId,
        acknowledge_high_value: BooleanFlag = False,
    ) -> PlaceOrderOutput:
        def operation(session, user_id):
            view, replayed = orders.place_order_outcome(
                session,
                user_id,
                confirmation_id,
                acknowledge_high_value=acknowledge_high_value,
            )
            return {**view, "idempotent_replay": replayed}

        return execute_tool("place_order", operation, PlaceOrderOutput)

    @mcp.tool(description=TRACK_ORDER_DESCRIPTION)
    def track_order(
        ctx: Context,
        order_id: OrderId,
    ) -> TrackOrderOutput:
        return execute_tool(
            "track_order",
            lambda session, user_id: orders.track_order(session, user_id, order_id),
            TrackOrderOutput,
        )

    @mcp.tool(
        description=CANCEL_ORDER_DESCRIPTION,
        annotations=ToolAnnotations(destructive_hint=True),
    )
    def cancel_order(
        ctx: Context,
        order_id: OrderId,
    ) -> CancelOrderOutput:
        return execute_tool(
            "cancel_order",
            lambda session, user_id: orders.cancel_order(session, user_id, order_id),
            CancelOrderOutput,
        )
