from sqlalchemy import Boolean, CheckConstraint, Column, Float, Integer, String, Text

from .base import Base


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("lat BETWEEN -90 AND 90", name="ck_restaurants_lat_range"),
        CheckConstraint("lng BETWEEN -180 AND 180", name="ck_restaurants_lng_range"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="ck_restaurants_rating_range"),
    )

    id = Column(String(10), primary_key=True)
    name = Column(String(255), nullable=False)
    city = Column(String(50), nullable=False)
    cuisine = Column(String(100), nullable=False)
    description = Column(Text, nullable=False)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    rating = Column(Float, nullable=False)
    open_hours = Column(String(20), nullable=False)
    is_open = Column(Boolean, nullable=False)
    price_band = Column(Integer, nullable=False)
    suspicious = Column(Boolean, nullable=False, default=False)
    source_available = Column(Boolean, nullable=False, default=True)
