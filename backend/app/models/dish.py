from sqlalchemy import Boolean, CheckConstraint, Column, Float, Integer, String
from sqlalchemy import ForeignKey

from .base import Base


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type IN ('veg','egg','nonveg')", name="ck_dishes_veg_type"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="ck_dishes_spice_level"),
        CheckConstraint("price_paise >= 0", name="ck_dishes_price_nonneg"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep_positive"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="ck_dishes_rating_range"),
    )

    id = Column(String(10), primary_key=True)
    restaurant_id = Column(String(10), ForeignKey("restaurants.id"), nullable=False)
    name = Column(String(255), nullable=False)
    veg_type = Column(String(10), nullable=False)
    jain_friendly = Column(Boolean, nullable=False)
    spice_level = Column(Integer, nullable=False)
    price_paise = Column(Integer, nullable=False)
    prep_minutes = Column(Integer, nullable=False)
    rating = Column(Float, nullable=False)
    is_quarantined = Column(Boolean, nullable=False, default=False)
    quarantine_reason = Column(String(255), nullable=True)
    source_available = Column(Boolean, nullable=False, default=True)
