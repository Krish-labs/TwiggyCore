"""Stage 4 order API: preview, placement, history, tracking and cancellation."""

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.app.api.routes import current_auth
from backend.app.core.database import get_db
from backend.app.models import AuthToken
from backend.app.schemas.orders import PlaceOrderRequest, PreviewOrderRequest
from backend.app.services import orders

router = APIRouter(prefix="/api/v1")


@router.post("/orders/preview")
def preview_order(
    payload: PreviewOrderRequest | None = Body(default=None),
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    per_request_budget = payload.per_request_budget_paise if payload is not None else None
    return orders.preview_order(db, auth.user_id, per_request_budget_paise=per_request_budget)


@router.post("/orders", status_code=201)
def place_order(
    payload: PlaceOrderRequest,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    result, replayed = orders.place_order_outcome(
        db,
        auth.user_id,
        payload.confirmation_id,
        acknowledge_high_value=payload.acknowledge_high_value,
    )
    if replayed:
        return JSONResponse(status_code=200, content=result)
    return result


@router.get("/orders")
def list_orders(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return orders.list_orders(db, auth.user_id, limit=limit, offset=offset)


@router.get("/orders/{order_id}")
def get_order(
    order_id: str,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return orders.get_order(db, auth.user_id, order_id)


@router.post("/orders/{order_id}/track")
def track_order(
    order_id: str,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return orders.track_order(db, auth.user_id, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel_order(
    order_id: str,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return orders.cancel_order(db, auth.user_id, order_id)
