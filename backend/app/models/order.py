import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

HIGH_VALUE_THRESHOLD_PAISE = 200_000
ORDER_STATUSES = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
)
LIFECYCLE_ORDER = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE_ORDER_STATUSES = ("PLACED", "ACCEPTED")


class OrderConfirmation(Base):
    __tablename__ = "order_confirmations"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        CheckConstraint("item_count > 0", name="ck_order_confirmations_item_count_positive"),
        CheckConstraint("subtotal_paise >= 0", name="ck_order_confirmations_subtotal_nonneg"),
        CheckConstraint("total_paise >= 0", name="ck_order_confirmations_total_nonneg"),
        CheckConstraint(
            "total_paise >= subtotal_paise", name="ck_order_confirmations_total_ge_subtotal"
        ),
        CheckConstraint(
            "effective_budget_paise > 0", name="ck_order_confirmations_budget_positive"
        ),
        CheckConstraint(
            "per_request_budget_paise IS NULL OR per_request_budget_paise > 0",
            name="ck_order_confirmations_per_request_budget_positive",
        ),
        CheckConstraint(
            "requires_high_value_confirmation = (total_paise > 200000)",
            name="ck_order_confirmations_high_value_flag",
        ),
        CheckConstraint(
            "delivery_latitude BETWEEN -90 AND 90",
            name="ck_order_confirmations_latitude_range",
        ),
        CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180",
            name="ck_order_confirmations_longitude_range",
        ),
        Index("ix_order_confirmations_user_id", "user_id"),
        Index("ix_order_confirmations_consumed_expires", "consumed_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(10), ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False
    )
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    cart_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    cart_snapshot: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    effective_budget_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    per_request_budget_paise: Mapped[int | None] = mapped_column(BigInteger)
    requires_high_value_confirmation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    delivery_city: Mapped[str] = mapped_column(String(32), nullable=False)
    delivery_address: Mapped[str | None] = mapped_column(Text)
    delivery_latitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    delivery_longitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    order = relationship(
        "Order", back_populates="confirmation", uselist=False, passive_deletes=True
    )


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("confirmation_id", name="uq_orders_confirmation_id"),
        CheckConstraint(
            "status IN ("
            "'PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED'"
            ")",
            name="ck_orders_status",
        ),
        CheckConstraint("item_count > 0", name="ck_orders_item_count_positive"),
        CheckConstraint("subtotal_paise >= 0", name="ck_orders_subtotal_nonneg"),
        CheckConstraint("total_paise >= 0", name="ck_orders_total_nonneg"),
        CheckConstraint("total_paise >= subtotal_paise", name="ck_orders_total_ge_subtotal"),
        CheckConstraint("effective_budget_paise > 0", name="ck_orders_budget_positive"),
        CheckConstraint("distance_km >= 0", name="ck_orders_distance_nonneg"),
        CheckConstraint("travel_minutes >= 0", name="ck_orders_travel_nonneg"),
        CheckConstraint("eta_minutes >= 0", name="ck_orders_eta_nonneg"),
        CheckConstraint(
            "requires_high_value_confirmation = (total_paise > 200000)",
            name="ck_orders_high_value_flag",
        ),
        CheckConstraint(
            "NOT (total_paise > 200000 AND NOT high_value_acknowledged)",
            name="ck_orders_high_value_ack_required",
        ),
        CheckConstraint(
            "(high_value_acknowledged AND high_value_acknowledged_at IS NOT NULL) "
            "OR (NOT high_value_acknowledged AND high_value_acknowledged_at IS NULL)",
            name="ck_orders_high_value_ack_consistency",
        ),
        CheckConstraint(
            "(status = 'CANCELLED' AND cancelled_at IS NOT NULL) "
            "OR (status <> 'CANCELLED' AND cancelled_at IS NULL)",
            name="ck_orders_cancelled_at_consistency",
        ),
        CheckConstraint("delivery_latitude BETWEEN -90 AND 90", name="ck_orders_latitude_range"),
        CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180", name="ck_orders_longitude_range"
        ),
        Index("ix_orders_user_id_created_at", "user_id", "created_at"),
        Index("ix_orders_restaurant_id", "restaurant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(10), ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False
    )
    confirmation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("order_confirmations.id", ondelete="RESTRICT"), nullable=False
    )
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PLACED")
    cart_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    restaurant_name: Mapped[str] = mapped_column(Text, nullable=False)
    restaurant_city: Mapped[str] = mapped_column(String(50), nullable=False)
    restaurant_cuisine: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_city: Mapped[str] = mapped_column(String(32), nullable=False)
    delivery_address: Mapped[str | None] = mapped_column(Text)
    delivery_latitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    delivery_longitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    effective_budget_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    distance_km: Mapped[object] = mapped_column(Numeric(9, 2), nullable=False)
    travel_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    eta_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    requires_high_value_confirmation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    high_value_acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    high_value_acknowledged_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    status_updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    cancelled_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    confirmation = relationship("OrderConfirmation", back_populates="order")
    items = relationship(
        "OrderItem",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderItem.dish_id",
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity BETWEEN 1 AND 99", name="ck_order_items_quantity_range"),
        CheckConstraint("unit_price_paise >= 0", name="ck_order_items_unit_price_nonneg"),
        CheckConstraint(
            "line_total_paise = unit_price_paise * quantity", name="ck_order_items_line_total"
        ),
        Index("ix_order_items_dish_id", "dish_id"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    dish_id: Mapped[str] = mapped_column(
        String(10), ForeignKey("dishes.id", ondelete="RESTRICT"), primary_key=True
    )
    dish_name: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    line_total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    order = relationship("Order", back_populates="items")
