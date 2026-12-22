from sqlalchemy import CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ApiRateLimit(Base):
    __tablename__ = "api_rate_limits"
    __table_args__ = (CheckConstraint("request_count >= 0", name="ck_api_rate_limits_count"),)
    endpoint: Mapped[str] = mapped_column(String(128), primary_key=True)
    client_key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[object] = mapped_column(DateTime(timezone=True), primary_key=True)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
