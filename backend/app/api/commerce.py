"""Stage 3 commerce API: restaurant search, menus and cart management."""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.app.api.routes import current_auth
from backend.app.core.database import get_db
from backend.app.models import AuthToken
from backend.app.schemas.commerce import AddCartItemRequest, UpdateCartItemRequest
from backend.app.services import carts, restaurants
from backend.app.services.errors import CommerceError

router = APIRouter(prefix="/api/v1")


async def commerce_error_handler(request: Request, exc: CommerceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.to_payload())


@router.get("/restaurants")
def list_restaurants(
    cuisine: str | None = Query(default=None, min_length=1, max_length=100),
    vegetarian: bool = Query(default=False),
    max_price_band: int | None = Query(default=None, ge=1, le=4),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return restaurants.search_restaurants(
        db,
        auth.user_id,
        cuisine=cuisine,
        vegetarian=vegetarian,
        max_price_band=max_price_band,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
    )


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return restaurants.get_restaurant_menu(db, auth.user_id, restaurant_id)


@router.get("/cart")
def get_cart(
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return carts.view_cart(db, auth.user_id)


@router.post("/cart/items")
def add_cart_item(
    payload: AddCartItemRequest,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return carts.add_cart_item(db, auth.user_id, payload.dish_id, payload.quantity)


@router.patch("/cart/items/{dish_id}")
def update_cart_item(
    dish_id: str,
    payload: UpdateCartItemRequest,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return carts.update_cart_item(db, auth.user_id, dish_id, payload.quantity)


@router.delete("/cart/items/{dish_id}")
def delete_cart_item(
    dish_id: str,
    auth: AuthToken = Depends(current_auth),
    db: Session = Depends(get_db),
):
    return carts.delete_cart_item(db, auth.user_id, dish_id)
