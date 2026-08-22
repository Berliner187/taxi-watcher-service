from datetime import datetime
from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


class B2BUser(Base):
    """B2B-клиент с доступом в личный кабинет."""
    __tablename__ = "b2b_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    company_name: Mapped[str] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    keys: Mapped[list["ApiKey"]] = relationship("ApiKey", back_populates="b2b_user_rel", cascade="all, delete-orphan")


class ApiKey(Base):
    """Учёт клиентов и их квот."""
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    client_name: Mapped[str] = mapped_column(String(128), nullable=False)
    contact_tg: Mapped[str] = mapped_column(String(128), nullable=True)
    limit_monthly: Mapped[int] = mapped_column(Integer, default=1000)
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, default=10)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    # Привязка к B2B-юзеру (nullable — для legacy-ключей из CLI)
    b2b_user_id: Mapped[int | None] = mapped_column(ForeignKey("b2b_users.id"), nullable=True, index=True)

    b2b_user_rel: Mapped["B2BUser | None"] = relationship("B2BUser", back_populates="keys")
    logs: Mapped[list["RequestLog"]] = relationship("RequestLog", back_populates="api_key_rel", cascade="all, delete-orphan")


class Lead(Base):
    """Входящие заявки с лендинга."""
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(128), nullable=False)
    tg_contact: Mapped[str] = mapped_column(String(128), nullable=True)
    company: Mapped[str] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class RequestLog(Base):
    """История вызовов API (для биллинга и отладки)."""
    __tablename__ = "request_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_key_id: Mapped[int] = mapped_column(Integer, ForeignKey("api_keys.id"), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_time_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)

    api_key_rel: Mapped["ApiKey"] = relationship("ApiKey", back_populates="logs")
