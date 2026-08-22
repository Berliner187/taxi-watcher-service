"""Сервис статистики: агрегации по таблице request_logs + Redis-квоты.
Все методы — async, отдают готовые словари для JSON-ответов и шаблонов."""
from datetime import datetime, timedelta, date
from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, B2BUser, RequestLog, Lead
from app.services.limiter import RateLimiter


async def _serialize_day(d) -> str:
    if isinstance(d, (datetime, date)):
        return d.strftime("%Y-%m-%d")
    return str(d)


async def get_global_stats(db: AsyncSession) -> dict:
    """Общая статистика по всем клиентам (для админ-дашборда)."""
    now = datetime.utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    thirty_days_ago = now - timedelta(days=30)
    yesterday_start = today_start - timedelta(days=1)
    seven_days_ago = now - timedelta(days=7)
    fourteen_days_ago = now - timedelta(days=14)
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)

    # Тоталы
    total_all = await db.scalar(select(func.count(RequestLog.id))) or 0
    total_today = await db.scalar(
        select(func.count(RequestLog.id)).where(RequestLog.created_at >= today_start)
    ) or 0
    total_month = await db.scalar(
        select(func.count(RequestLog.id)).where(RequestLog.created_at >= month_start)
    ) or 0
    total_yesterday = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.created_at >= yesterday_start, RequestLog.created_at < today_start)
        )
    ) or 0
    total_7d = await db.scalar(
        select(func.count(RequestLog.id)).where(RequestLog.created_at >= seven_days_ago)
    ) or 0
    total_prev_7d = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.created_at >= fourteen_days_ago, RequestLog.created_at < seven_days_ago)
        )
    ) or 0
    total_prev_month = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.created_at >= prev_month_start, RequestLog.created_at < month_start)
        )
    ) or 0

    avg_ms = await db.scalar(select(func.avg(RequestLog.response_time_ms))) or 0
    avg_today_ms = await db.scalar(
        select(func.avg(RequestLog.response_time_ms)).where(RequestLog.created_at >= today_start)
    ) or 0
    error_count = await db.scalar(
        select(func.count(RequestLog.id)).where(RequestLog.status_code >= 400)
    ) or 0

    total_keys = await db.scalar(select(func.count(ApiKey.id))) or 0
    active_keys = await db.scalar(select(func.count(ApiKey.id)).where(ApiKey.is_active.is_(True))) or 0
    total_users = await db.scalar(select(func.count(B2BUser.id))) or 0
    total_leads = await db.scalar(select(func.count(Lead.id))) or 0
    keys_expiring_7d = await db.scalar(
        select(func.count(ApiKey.id)).where(
            ApiKey.expires_at.isnot(None),
            ApiKey.expires_at >= now,
            ApiKey.expires_at <= now + timedelta(days=7),
        )
    ) or 0
    keys_expired = await db.scalar(
        select(func.count(ApiKey.id)).where(
            ApiKey.expires_at.isnot(None), ApiKey.expires_at < now
        )
    ) or 0

    active_clients_today = await db.scalar(
        select(func.count(func.distinct(RequestLog.api_key_id))).where(RequestLog.created_at >= today_start)
    ) or 0
    active_clients_7d = await db.scalar(
        select(func.count(func.distinct(RequestLog.api_key_id))).where(RequestLog.created_at >= seven_days_ago)
    ) or 0

    # Запросы по дням (последние 30 дней, все ключи)
    rows = await db.execute(
        select(
            func.date(RequestLog.created_at).label("day"),
            func.count(RequestLog.id).label("cnt"),
        )
        .where(RequestLog.created_at >= thirty_days_ago)
        .group_by("day")
        .order_by("day")
    )
    daily = [{"day": str(r.day), "count": r.cnt} for r in rows.all()]

    peak = max(daily, key=lambda d: d["count"]) if daily else {"day": None, "count": 0}
    avg_daily = round(sum(d["count"] for d in daily) / 30, 1)

    def _delta(cur: int, prev: int):
        if prev <= 0:
            return None
        return round((cur - prev) / prev * 100, 1)

    return {
        "total_requests": total_all,
        "today_requests": total_today,
        "yesterday_requests": total_yesterday,
        "today_delta_pct": _delta(total_today, total_yesterday),
        "month_requests": total_month,
        "prev_month_requests": total_prev_month,
        "month_delta_pct": _delta(total_month, total_prev_month),
        "last_7d_requests": total_7d,
        "prev_7d_requests": total_prev_7d,
        "week_delta_pct": _delta(total_7d, total_prev_7d),
        "avg_response_ms": round(float(avg_ms), 1),
        "avg_response_today_ms": round(float(avg_today_ms), 1),
        "error_count": error_count,
        "error_rate": round(error_count / max(total_all, 1) * 100, 2),
        "success_rate": round(100 - error_count / max(total_all, 1) * 100, 2),
        "total_keys": total_keys,
        "active_keys": active_keys,
        "total_b2b_users": total_users,
        "total_leads": total_leads,
        "keys_expiring_7d": keys_expiring_7d,
        "keys_expired": keys_expired,
        "active_clients_today": active_clients_today,
        "active_clients_7d": active_clients_7d,
        "peak_day": peak,
        "avg_daily_30d": avg_daily,
        "daily_30d": daily,
    }


async def get_client_stats(db: AsyncSession, api_key_id: int) -> dict:
    """Детальная статистика по конкретному ключу (для админа и ЛК юзера)."""
    now = datetime.utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    thirty_days_ago = now - timedelta(days=30)

    # Данные ключа
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == api_key_id))
    if not key_obj:
        return {"error": "Key not found"}

    # Redis-квота (текущий месяц)
    redis_usage = await RateLimiter.get_usage(key_obj.key, key_obj.limit_monthly)

    # Тоталы по логам
    total = await db.scalar(
        select(func.count(RequestLog.id)).where(RequestLog.api_key_id == api_key_id)
    )
    today = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.api_key_id == api_key_id, RequestLog.created_at >= today_start)
        )
    )
    month = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.api_key_id == api_key_id, RequestLog.created_at >= month_start)
        )
    )
    avg_ms = await db.scalar(
        select(func.avg(RequestLog.response_time_ms)).where(RequestLog.api_key_id == api_key_id)
    ) or 0
    errors = await db.scalar(
        select(func.count(RequestLog.id)).where(
            and_(RequestLog.api_key_id == api_key_id, RequestLog.status_code >= 400)
        )
    )

    # По дням (30 дней)
    rows = await db.execute(
        select(
            func.date(RequestLog.created_at).label("day"),
            func.count(RequestLog.id).label("cnt"),
        )
        .where(and_(RequestLog.api_key_id == api_key_id, RequestLog.created_at >= thirty_days_ago))
        .group_by("day")
        .order_by("day")
    )
    daily = [{"day": str(r.day), "count": r.cnt} for r in rows.all()]

    # Последние 50 логов
    log_rows = await db.execute(
        select(RequestLog)
        .where(RequestLog.api_key_id == api_key_id)
        .order_by(RequestLog.created_at.desc())
        .limit(50)
    )
    recent = [
        {
            "id": l.id,
            "endpoint": l.endpoint,
            "status_code": l.status_code,
            "response_time_ms": l.response_time_ms,
            "created_at": l.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for l in log_rows.scalars().all()
    ]

    return {
        "key_id": api_key_id,
        "client_name": key_obj.client_name,
        "is_active": key_obj.is_active,
        "limit_monthly": key_obj.limit_monthly,
        "rate_limit_per_minute": key_obj.rate_limit_per_minute,
        "created_at": key_obj.created_at.strftime("%Y-%m-%d %H:%M"),
        "total_requests": total or 0,
        "today_requests": today or 0,
        "month_requests": month or 0,
        "avg_response_ms": round(float(avg_ms), 1),
        "error_count": errors or 0,
        "redis_usage": redis_usage,
        "daily_30d": daily,
        "recent_logs": recent,
    }


async def get_all_clients_overview(db: AsyncSession) -> list[dict]:
    """Краткая сводка по всем клиентам (таблица в админке)."""
    keys = await db.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
    result = []
    for k in keys.scalars().all():
        redis_usage = await RateLimiter.get_usage(k.key, k.limit_monthly)
        total = await db.scalar(
            select(func.count(RequestLog.id)).where(RequestLog.api_key_id == k.id)
        )
        today = await db.scalar(
            select(func.count(RequestLog.id)).where(
                and_(
                    RequestLog.api_key_id == k.id,
                    RequestLog.created_at >= datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0),
                )
            )
        )
        b2b_email = None
        if k.b2b_user_id:
            b2b_email = await db.scalar(select(B2BUser.email).where(B2BUser.id == k.b2b_user_id))

        expires_status = None
        if k.expires_at:
            days_left = (k.expires_at - datetime.utcnow()).days
            expires_status = "expired" if days_left < 0 else ("soon" if days_left <= 7 else "ok")

        result.append({
            "id": k.id,
            "key": k.key,
            "key_preview": k.key[:12] + "••••" + k.key[-4:],
            "client_name": k.client_name,
            "b2b_user_email": b2b_email,
            "is_active": k.is_active,
            "limit_monthly": k.limit_monthly,
            "rate_limit_per_minute": k.rate_limit_per_minute,
            "used_this_month": redis_usage["used"],
            "quota_percent": redis_usage["percent"],
            "total_requests": total or 0,
            "today_requests": today or 0,
            "created_at": k.created_at.strftime("%Y-%m-%d %H:%M"),
            "expires_at": k.expires_at.strftime("%Y-%m-%d") if k.expires_at else None,
            "expires_status": expires_status,
        })
    return result


async def get_recent_activity(db: AsyncSession, limit: int = 50) -> list[dict]:
    """Лента последних запросов (для админ-дашборда)."""
    rows = await db.execute(
        select(RequestLog, ApiKey.client_name)
        .join(ApiKey, RequestLog.api_key_id == ApiKey.id, isouter=True)
        .order_by(RequestLog.created_at.desc())
        .limit(limit)
    )
    return [
        {
            "id": log.id,
            "client_name": name or "—",
            "endpoint": log.endpoint,
            "status_code": log.status_code,
            "response_time_ms": log.response_time_ms,
            "created_at": log.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for log, name in rows.all()
    ]
