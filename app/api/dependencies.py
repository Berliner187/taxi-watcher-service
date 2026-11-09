from datetime import datetime

from fastapi import Header, HTTPException, Depends, status, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import ApiKey, B2BUser
from app.services.limiter import RateLimiter, effective_expiry
from app.services.auth import is_admin, is_b2b_user


async def get_valid_api_key(
    x_api_key: str = Header(..., alias="X-API-Key"),
    db: AsyncSession = Depends(get_db),
) -> ApiKey:
    """Валидация X-API-Key: активность, срок, RPM и остаток пакета запросов."""
    res = await db.execute(select(ApiKey).where(ApiKey.key == x_api_key))
    api_key_obj = res.scalar_one_or_none()

    if not api_key_obj or not api_key_obj.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or deactivated API Key.",
        )

    expiry = effective_expiry(api_key_obj.expires_at)
    if expiry and expiry <= datetime.utcnow():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key expired.",
        )

    await RateLimiter.check_and_increment(
        db=db,
        key_id=api_key_obj.id,
        rpm_limit=api_key_obj.rate_limit_per_minute,
    )

    return api_key_obj


def get_admin_session(request: Request) -> dict:
    """Зависимость: возвращает сессию админа или редирект на /admin/login."""
    if not is_admin(request):
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/admin/login"},
        )
    return request.session


def get_b2b_session(request: Request) -> dict:
    """Зависимость: возвращает сессию B2B-юзера или редирект на /b2b/login."""
    if not is_b2b_user(request):
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/b2b/login"},
        )
    return request.session


async def get_current_b2b_user(
    session: dict = Depends(get_b2b_session),
    db: AsyncSession = Depends(get_db),
) -> B2BUser:
    """Зависимость: возвращает объект B2BUser из сессии."""
    user_id = session.get("user_id")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/b2b/login"},
        )
    res = await db.execute(select(B2BUser).where(B2BUser.id == user_id))
    user = res.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/b2b/login"},
        )
    return user