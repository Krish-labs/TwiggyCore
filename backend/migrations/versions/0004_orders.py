"""Stage 4 orders, order items and confirmations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "order_confirmations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "restaurant_id",
            sa.String(10),
            sa.ForeignKey("restaurants.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_hash", sa.String(64), nullable=False),
        sa.Column("cart_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("subtotal_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("effective_budget_paise", sa.BigInteger(), nullable=False),
        sa.Column("per_request_budget_paise", sa.BigInteger(), nullable=True),
        sa.Column("requires_high_value_confirmation", sa.Boolean(), nullable=False),
        sa.Column("delivery_city", sa.String(32), nullable=False),
        sa.Column("delivery_address", sa.Text(), nullable=True),
        sa.Column("delivery_latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("delivery_longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        sa.CheckConstraint("item_count > 0", name="ck_order_confirmations_item_count_positive"),
        sa.CheckConstraint("subtotal_paise >= 0", name="ck_order_confirmations_subtotal_nonneg"),
        sa.CheckConstraint("total_paise >= 0", name="ck_order_confirmations_total_nonneg"),
        sa.CheckConstraint(
            "total_paise >= subtotal_paise", name="ck_order_confirmations_total_ge_subtotal"
        ),
        sa.CheckConstraint(
            "effective_budget_paise > 0", name="ck_order_confirmations_budget_positive"
        ),
        sa.CheckConstraint(
            "per_request_budget_paise IS NULL OR per_request_budget_paise > 0",
            name="ck_order_confirmations_per_request_budget_positive",
        ),
        sa.CheckConstraint(
            "requires_high_value_confirmation = (total_paise > 200000)",
            name="ck_order_confirmations_high_value_flag",
        ),
        sa.CheckConstraint(
            "delivery_latitude BETWEEN -90 AND 90",
            name="ck_order_confirmations_latitude_range",
        ),
        sa.CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180",
            name="ck_order_confirmations_longitude_range",
        ),
    )
    op.create_index("ix_order_confirmations_user_id", "order_confirmations", ["user_id"])
    op.create_index(
        "ix_order_confirmations_consumed_expires",
        "order_confirmations",
        ["consumed_at", "expires_at"],
    )

    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "restaurant_id",
            sa.String(10),
            sa.ForeignKey("restaurants.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "confirmation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("order_confirmations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("cart_hash", sa.String(64), nullable=False),
        sa.Column("restaurant_name", sa.Text(), nullable=False),
        sa.Column("restaurant_city", sa.String(50), nullable=False),
        sa.Column("restaurant_cuisine", sa.Text(), nullable=False),
        sa.Column("delivery_city", sa.String(32), nullable=False),
        sa.Column("delivery_address", sa.Text(), nullable=True),
        sa.Column("delivery_latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("delivery_longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("subtotal_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("effective_budget_paise", sa.BigInteger(), nullable=False),
        sa.Column("distance_km", sa.Numeric(9, 2), nullable=False),
        sa.Column("travel_minutes", sa.Integer(), nullable=False),
        sa.Column("eta_minutes", sa.Integer(), nullable=False),
        sa.Column("requires_high_value_confirmation", sa.Boolean(), nullable=False),
        sa.Column("high_value_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("high_value_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status_updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("confirmation_id", name="uq_orders_confirmation_id"),
        sa.CheckConstraint(
            "status IN ("
            "'PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED'"
            ")",
            name="ck_orders_status",
        ),
        sa.CheckConstraint("item_count > 0", name="ck_orders_item_count_positive"),
        sa.CheckConstraint("subtotal_paise >= 0", name="ck_orders_subtotal_nonneg"),
        sa.CheckConstraint("total_paise >= 0", name="ck_orders_total_nonneg"),
        sa.CheckConstraint("total_paise >= subtotal_paise", name="ck_orders_total_ge_subtotal"),
        sa.CheckConstraint("effective_budget_paise > 0", name="ck_orders_budget_positive"),
        sa.CheckConstraint("distance_km >= 0", name="ck_orders_distance_nonneg"),
        sa.CheckConstraint("travel_minutes >= 0", name="ck_orders_travel_nonneg"),
        sa.CheckConstraint("eta_minutes >= 0", name="ck_orders_eta_nonneg"),
        sa.CheckConstraint(
            "requires_high_value_confirmation = (total_paise > 200000)",
            name="ck_orders_high_value_flag",
        ),
        sa.CheckConstraint(
            "NOT (total_paise > 200000 AND NOT high_value_acknowledged)",
            name="ck_orders_high_value_ack_required",
        ),
        sa.CheckConstraint(
            "(high_value_acknowledged AND high_value_acknowledged_at IS NOT NULL) "
            "OR (NOT high_value_acknowledged AND high_value_acknowledged_at IS NULL)",
            name="ck_orders_high_value_ack_consistency",
        ),
        sa.CheckConstraint(
            "(status = 'CANCELLED' AND cancelled_at IS NOT NULL) "
            "OR (status <> 'CANCELLED' AND cancelled_at IS NULL)",
            name="ck_orders_cancelled_at_consistency",
        ),
        sa.CheckConstraint("delivery_latitude BETWEEN -90 AND 90", name="ck_orders_latitude_range"),
        sa.CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180", name="ck_orders_longitude_range"
        ),
    )
    op.create_index("ix_orders_user_id_created_at", "orders", ["user_id", "created_at"])
    op.create_index("ix_orders_restaurant_id", "orders", ["restaurant_id"])

    op.create_table(
        "order_items",
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "dish_id",
            sa.String(10),
            sa.ForeignKey("dishes.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("dish_name", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price_paise", sa.BigInteger(), nullable=False),
        sa.Column("line_total_paise", sa.BigInteger(), nullable=False),
        sa.Column("veg_type", sa.String(16), nullable=False),
        sa.Column("jain_friendly", sa.Boolean(), nullable=False),
        sa.CheckConstraint("quantity BETWEEN 1 AND 99", name="ck_order_items_quantity_range"),
        sa.CheckConstraint("unit_price_paise >= 0", name="ck_order_items_unit_price_nonneg"),
        sa.CheckConstraint(
            "line_total_paise = unit_price_paise * quantity", name="ck_order_items_line_total"
        ),
    )
    op.create_index("ix_order_items_dish_id", "order_items", ["dish_id"])


def downgrade():
    op.drop_index("ix_order_items_dish_id", table_name="order_items")
    op.drop_table("order_items")
    op.drop_index("ix_orders_restaurant_id", table_name="orders")
    op.drop_index("ix_orders_user_id_created_at", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_order_confirmations_consumed_expires", table_name="order_confirmations")
    op.drop_index("ix_order_confirmations_user_id", table_name="order_confirmations")
    op.drop_table("order_confirmations")
