import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class UserProfile(Base):
    __tablename__ = "user_profiles"
    __table_args__ = (
        CheckConstraint(
            "diet IN ('veg','jain','eggetarian','nonveg')", name="ck_user_profiles_diet"
        ),
        CheckConstraint("default_budget_paise > 0", name="ck_user_profiles_budget_positive"),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_user_profiles_latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_user_profiles_longitude"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str] = mapped_column(String(32), nullable=False)
    diet: Mapped[str] = mapped_column(String(16), nullable=False)
    default_budget_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    latitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[object] = mapped_column(Numeric(9, 6), nullable=False)
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    user = relationship("User", back_populates="profile")
    allergen_inputs = relationship(
        "UserProfileAllergenInput",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="UserProfileAllergenInput.input_ordinal",
    )


class UserProfileAllergenInput(Base):
    __tablename__ = "user_profile_allergen_inputs"
    __table_args__ = (
        UniqueConstraint("user_id", "input_ordinal", name="uq_profile_allergen_ordinal"),
        CheckConstraint("length(raw_value) > 0", name="ck_profile_allergen_raw_nonempty"),
        CheckConstraint(
            "length(normalized_value) > 0", name="ck_profile_allergen_normalized_nonempty"
        ),
        CheckConstraint(
            "resolution_status IN ('resolved','unresolved')", name="ck_profile_allergen_resolution"
        ),
        CheckConstraint("input_ordinal >= 0", name="ck_profile_allergen_ordinal_nonnegative"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("user_profiles.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    raw_value: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value: Mapped[str] = mapped_column(Text, nullable=False)
    resolution_status: Mapped[str] = mapped_column(String(16), nullable=False)
    input_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    profile = relationship("UserProfile", back_populates="allergen_inputs")
    matches = relationship(
        "UserProfileAllergenMatch", back_populates="input", cascade="all, delete-orphan"
    )


class UserProfileAllergenMatch(Base):
    __tablename__ = "user_profile_allergen_matches"
    __table_args__ = (
        CheckConstraint(
            "canonical_allergen IN ('dairy','gluten','soy','peanut','tree_nut','egg','shellfish')",
            name="ck_profile_canonical_allergen",
        ),
    )
    input_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("user_profile_allergen_inputs.id", ondelete="CASCADE"), primary_key=True
    )
    canonical_allergen: Mapped[str] = mapped_column(String(32), primary_key=True, index=True)
    input = relationship("UserProfileAllergenInput", back_populates="matches")
