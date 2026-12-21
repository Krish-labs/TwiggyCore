from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String
from sqlalchemy.schema import PrimaryKeyConstraint

from .base import Base

KNOWN_ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")


class DishAllergen(Base):
    __tablename__ = "dish_allergens"
    __table_args__ = (
        PrimaryKeyConstraint("dish_id", "allergen"),
        CheckConstraint(
            "allergen IN ('dairy','gluten','soy','peanut','tree_nut','egg','shellfish')",
            name="ck_dish_allergens_allergen",
        ),
        Index("ix_dish_allergens_allergen_dish_id", "allergen", "dish_id"),
    )

    dish_id = Column(String(10), ForeignKey("dishes.id"), nullable=False)
    allergen = Column(String(50), nullable=False)
