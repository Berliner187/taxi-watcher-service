"""Контроль доступа по ключу.

1. RPM (поминутный) — защита от спама и блокировок Яндекса.
2. Пакет запросов — выдачи (QuotaGrant) складываются, каждый запрос списывает 1 единицу
   (в т.ч. отданный из кэша). Срока годности у пакета нет. Когда остаток 0 — 429.

Счётчики в Redis привязаны к ID ключа, а не к строке токена: ротация ключа ничего не обнуляет.
Источник правды по расходу — таблица request_logs; Redis при отсутствии счётчика
перезаполняется из БД.
"""
import time
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import QuotaGrant, RequestLog

redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)


def effective_expiry(expires_at: datetime | None) -> datetime | None:
    """expires_at хранится как дата (полночь) и означает «последний день включительно»."""
    return expires_at + timedelta(days=1) if expires_at else None


async def get_granted(db: AsyncSession, key_id: int) -> int:
    return int(
        await db.scalar(
            select(func.coalesce(func.sum(QuotaGrant.amount), 0)).where(QuotaGrant.api_key_id == key_id)
        ) or 0
    )


async def get_used(db: AsyncSession, key_id: int) -> int:
    return int(
        await db.scalar(select(func.count(RequestLog.id)).where(RequestLog.api_key_id == key_id)) or 0
    )


class RateLimiter:
    @staticmethod
    def _used_key(key_id: int) -> str:
        return f"quota:used:{key_id}"

    @staticmethod
    async def forget(key_id: int) -> None:
        """Сбросить кэш-счётчик расхода (при создании/удалении ключа: id в SQLite может переиспользоваться)."""
        await redis_client.delete(RateLimiter._used_key(key_id))

    @staticmethod
    async def check_and_increment(db: AsyncSession, key_id: int, rpm_limit: int) -> tuple[int, int]:
        """Проверяет RPM и остаток пакета, списывает 1 запрос. Возвращает (использовано, выдано)."""
        now = int(time.time())

        # 1. Поминутный лимит
        minute_key = f"rl:minute:{key_id}:{now // 60}"
        minute_usage = await redis_client.incr(minute_key)
        if minute_usage == 1:
            await redis_client.expire(minute_key, 65)
        if minute_usage > rpm_limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded: max {rpm_limit} requests per minute.",
            )

        # 2. Остаток пакета
        granted = await get_granted(db, key_id)
        used_key = RateLimiter._used_key(key_id)
        if not await redis_client.exists(used_key):
            # NX: если параллельный запрос уже засеял счётчик — не затираем
            await redis_client.set(used_key, await get_used(db, key_id), nx=True)

        used = await redis_client.incr(used_key)
        if used > granted:
            await redis_client.decr(used_key)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Request package exhausted. Contact your account manager to top up.",
            )
        return used, granted