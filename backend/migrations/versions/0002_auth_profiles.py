"""Stage 2 authentication and profiles."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(320)),
        sa.Column("password_hash", sa.String(512)),
        sa.Column("account_status", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint(
            "(email IS NULL) = (password_hash IS NULL)", name="ck_users_credentials_pair"
        ),
    )
    op.create_check_constraint(
        "ck_users_status", "users", "account_status IN ('active','disabled')"
    )
    op.create_table(
        "user_profiles",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("address", sa.Text()),
        sa.Column("city", sa.String(32), nullable=False),
        sa.Column("diet", sa.String(16), nullable=False),
        sa.Column("default_budget_paise", sa.BigInteger(), nullable=False),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "diet IN ('veg','jain','eggetarian','nonveg')", name="ck_user_profiles_diet"
        ),
        sa.CheckConstraint("default_budget_paise > 0", name="ck_user_profiles_budget_positive"),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_user_profiles_latitude"),
        sa.CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_user_profiles_longitude"),
    )
    op.create_table(
        "user_profile_allergen_inputs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_profiles.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("raw_value", sa.Text(), nullable=False),
        sa.Column("normalized_value", sa.Text(), nullable=False),
        sa.Column("resolution_status", sa.String(16), nullable=False),
        sa.Column("input_ordinal", sa.Integer(), nullable=False),
        sa.UniqueConstraint("user_id", "input_ordinal", name="uq_profile_allergen_ordinal"),
        sa.CheckConstraint(
            "length(raw_value)>0 AND length(normalized_value)>0",
            name="ck_profile_allergen_nonempty",
        ),
        sa.CheckConstraint(
            "resolution_status IN ('resolved','unresolved')", name="ck_profile_allergen_resolution"
        ),
        sa.CheckConstraint("input_ordinal >= 0", name="ck_profile_allergen_ordinal_nonnegative"),
    )
    op.create_index(
        "ix_user_profile_allergen_inputs_user_id", "user_profile_allergen_inputs", ["user_id"]
    )
    op.create_table(
        "user_profile_allergen_matches",
        sa.Column(
            "input_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_profile_allergen_inputs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("canonical_allergen", sa.String(32), primary_key=True),
        sa.CheckConstraint(
            "canonical_allergen IN ('dairy','gluten','soy','peanut','tree_nut','egg','shellfish')",
            name="ck_profile_canonical_allergen",
        ),
    )
    op.create_index(
        "ix_profile_allergen_canonical", "user_profile_allergen_matches", ["canonical_allergen"]
    )
    op.create_table(
        "auth_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("expires_at > created_at", name="ck_auth_tokens_expiry"),
    )
    op.create_index("ix_auth_tokens_user_id", "auth_tokens", ["user_id"])
    op.create_table(
        "api_rate_limits",
        sa.Column("endpoint", sa.String(128), primary_key=True),
        sa.Column("client_key_hash", sa.String(64), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.CheckConstraint("request_count >= 0", name="ck_api_rate_limits_count"),
    )


def downgrade():
    for table in (
        "api_rate_limits",
        "auth_tokens",
        "user_profile_allergen_matches",
        "user_profile_allergen_inputs",
        "user_profiles",
        "users",
    ):
        op.drop_table(table)
