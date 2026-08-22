import time
from redis.asyncio import Redis
from fastapi import HTTPException, status

from app.config import settings

redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)


class RateLimiter:
    """Двухуровневый контроль лимитов:

    1. Sliding Window (поминутный) — защита от спама и блокировок Яндекса.
    2. Monthly Bucket (помесячный) — счётчик фактического расхода оплаченного пакета.
    """

    @staticmethod
    async def check_and_increment(key_str: str, monthly_limit: int, rpm_limit: int):
        now = int(time.time())
        current_month = time.strftime("%Y-%m")

        # 1. Поминутный лимит (Rate Limit / RPM)
        minute_key = f"rl:minute:{key_str}:{now // 60}"
        minute_usage = await redis_client.incr(minute_key)
        if minute_usage == 1:
            await redis_client.expire(minute_key, 65)

        if minute_usage > rpm_limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded: max {rpm_limit} requests per minute."
            )

        # 2. Помесячный лимит квоты
        quota_key = f"quota:monthly:{key_str}:{current_month}"
        current_quota = await redis_client.incr(quota_key)
        if current_quota == 1:
            # Живёт 32 дня
            await redis_client.expire(quota_key, 32 * 86400)

        if current_quota > monthly_limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Monthly quota exceeded ({monthly_limit} requests). Please upgrade your plan."
            )

        return current_quota, monthly_limit

    @staticmethod
    async def get_usage(key_str: str, monthly_limit: int) -> dict:
        """Возвращает текущее потребление по ключу (для ЛК)."""
        import time
        current_month = time.strftime("%Y-%m")
        quota_key = f"quota:monthly:{key_str}:{current_month}"

        used = await redis_client.get(quota_key)
        used = int(used) if used else 0
        remaining = max(monthly_limit - used, 0)
        percent = round((used / monthly_limit) * 100, 1) if monthly_limit else 0

        return {
            "used": used,
            "limit": monthly_limit,
            "remaining": remaining,
            "percent": percent,
            "month": current_month,
        }
