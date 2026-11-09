"""Сервис статистики: агрегации по request_logs и пакетам (quota_grants) за произвольный период.

Все публичные функции — async и отдают готовые словари для JSON.
Время в БД — UTC (datetime.utcnow). Период задаётся ЛОКАЛЬНЫМИ датами клиента + смещением
часового пояса в минутах, поэтому «сегодня» и «день» совпадают с тем, что видит человек.

Внимание: группировка по часам/дням использует strftime — это SQLite (как и DATABASE_URL проекта).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import select, func, case, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, B2BUser, Lead, QuotaGrant, RequestLog
from app.services.limiter import effective_expiry

MAX_SPAN_DAYS = 400
LOW_BALANCE_RATIO = 0.2       # «мало»: остаток ≤ 20% от всего выданного
EXPIRING_DAYS = 7


# ---------------------------------------------------------------------------
#  Период
# ---------------------------------------------------------------------------

@dataclass
class Period:
    start: datetime        # UTC, включительно
    end: datetime          # UTC, исключительно
    prev_start: datetime   # предыдущий период той же длины
    prev_end: datetime
    tz_offset: int         # минуты к востоку от UTC (Москва = 180)
    gran: str              # "hour" | "day"
    days: int
    local_start: date
    local_end: date

    def as_dict(self) -> dict:
        return {
            "start": self.local_start.isoformat(),
            "end": self.local_end.isoformat(),
            "days": self.days,
            "gran": self.gran,
            "tz_offset": self.tz_offset,
        }


def parse_period(start: str | None, end: str | None, tz_offset: int = 0) -> Period:
    """start/end — локальные даты YYYY-MM-DD (включительно). По умолчанию — последние 30 дней.
    Бросает ValueError с понятным текстом."""
    try:
        tz_offset = int(tz_offset or 0)
    except (TypeError, ValueError):
        tz_offset = 0
    tz_offset = max(-840, min(840, tz_offset))
    off = timedelta(minutes=tz_offset)
    today_local = (datetime.utcnow() + off).date()

    try:
        d_end = date.fromisoformat(end) if end else today_local
        d_start = date.fromisoformat(start) if start else d_end - timedelta(days=29)
    except ValueError:
        raise ValueError("Некорректная дата, ожидается формат YYYY-MM-DD")

    if d_end < d_start:
        raise ValueError("Конец периода раньше начала")
    days = (d_end - d_start).days + 1
    if days > MAX_SPAN_DAYS:
        raise ValueError(f"Период не может быть длиннее {MAX_SPAN_DAYS} дней")

    start_utc = datetime.combine(d_start, time.min) - off
    end_utc = datetime.combine(d_end + timedelta(days=1), time.min) - off
    span = end_utc - start_utc
    return Period(
        start=start_utc, end=end_utc,
        prev_start=start_utc - span, prev_end=start_utc,
        tz_offset=tz_offset,
        gran="hour" if days <= 2 else "day",
        days=days, local_start=d_start, local_end=d_end,
    )


def iso(dt: datetime | None) -> str | None:
    """UTC-время в ISO с «Z», чтобы JS правильно перевёл в локальное."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _delta_pct(cur: int, prev: int) -> float | None:
    if prev <= 0:
        return None
    return round((cur - prev) / prev * 100, 1)


def _scope(stmt, key_ids: list[int] | None):
    if key_ids is not None:
        stmt = stmt.where(RequestLog.api_key_id.in_(key_ids))
    return stmt


def _in_range(start: datetime, end: datetime):
    return and_(RequestLog.created_at >= start, RequestLog.created_at < end)


_IS_ERROR = case((RequestLog.status_code >= 400, 1), else_=0)


# ---------------------------------------------------------------------------
#  Отчёт: KPI + график + разбивка по статусам
# ---------------------------------------------------------------------------

async def _totals(db: AsyncSession, start: datetime, end: datetime, key_ids: list[int] | None) -> dict:
    stmt = select(
        func.count(RequestLog.id),
        func.coalesce(func.sum(_IS_ERROR), 0),
        func.coalesce(func.avg(RequestLog.response_time_ms), 0),
        func.count(func.distinct(RequestLog.api_key_id)),
    ).where(_in_range(start, end))
    row = (await db.execute(_scope(stmt, key_ids))).one()
    return {
        "requests": int(row[0] or 0),
        "errors": int(row[1] or 0),
        "avg_ms": round(float(row[2] or 0)),
        "active_keys": int(row[3] or 0),
    }


async def _p95(db: AsyncSession, start: datetime, end: datetime, key_ids: list[int] | None, n: int) -> int:
    if n <= 0:
        return 0
    idx = max(math.ceil(n * 0.95) - 1, 0)
    stmt = (
        select(RequestLog.response_time_ms)
        .where(_in_range(start, end))
        .order_by(RequestLog.response_time_ms)
        .offset(idx).limit(1)
    )
    return int(await db.scalar(_scope(stmt, key_ids)) or 0)


async def _series(db: AsyncSession, p: Period, key_ids: list[int] | None) -> list[dict]:
    fmt = "%Y-%m-%d" if p.gran == "day" else "%Y-%m-%d %H"
    bucket = func.strftime(fmt, RequestLog.created_at, f"{p.tz_offset:+d} minutes").label("b")
    stmt = (
        select(bucket, func.count(RequestLog.id), func.coalesce(func.sum(_IS_ERROR), 0))
        .where(_in_range(p.start, p.end))
        .group_by(bucket)
    )
    rows = (await db.execute(_scope(stmt, key_ids))).all()
    found = {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in rows}

    out = []
    if p.gran == "day":
        for i in range(p.days):
            label = (p.local_start + timedelta(days=i)).isoformat()
            total, errors = found.get(label, (0, 0))
            out.append({"t": label, "total": total, "errors": errors})
    else:
        base = datetime.combine(p.local_start, time.min)
        for i in range(p.days * 24):
            label = (base + timedelta(hours=i)).strftime("%Y-%m-%d %H")
            total, errors = found.get(label, (0, 0))
            out.append({"t": label, "total": total, "errors": errors})
    return out


async def _status_split(db: AsyncSession, p: Period, key_ids: list[int] | None) -> dict:
    grp = case(
        (RequestLog.status_code < 400, "ok"),
        (RequestLog.status_code == 429, "429"),
        (RequestLog.status_code < 500, "4xx"),
        else_="5xx",
    ).label("g")
    stmt = select(grp, func.count(RequestLog.id)).where(_in_range(p.start, p.end)).group_by(grp)
    rows = (await db.execute(_scope(stmt, key_ids))).all()
    out = {"ok": 0, "4xx": 0, "429": 0, "5xx": 0}
    for g, c in rows:
        out[g] = int(c or 0)
    return out


async def get_report(db: AsyncSession, p: Period, key_ids: list[int] | None = None) -> dict:
    """KPI + временной ряд + статусы. key_ids=None — по всем ключам."""
    if key_ids is not None and not key_ids:
        return {
            "kpis": {"requests": 0, "prev_requests": 0, "delta_pct": None, "errors": 0,
                     "success_rate": 100.0, "avg_ms": 0, "p95_ms": 0, "active_keys": 0},
            "series": _zero_series(p),
            "status_split": {"ok": 0, "4xx": 0, "429": 0, "5xx": 0},
        }

    cur = await _totals(db, p.start, p.end, key_ids)
    prev = await _totals(db, p.prev_start, p.prev_end, key_ids)
    n = cur["requests"]
    return {
        "kpis": {
            "requests": n,
            "prev_requests": prev["requests"],
            "delta_pct": _delta_pct(n, prev["requests"]),
            "errors": cur["errors"],
            "success_rate": round((n - cur["errors"]) / n * 100, 1) if n else 100.0,
            "avg_ms": cur["avg_ms"],
            "p95_ms": await _p95(db, p.start, p.end, key_ids, n),
            "active_keys": cur["active_keys"],
        },
        "series": await _series(db, p, key_ids),
        "status_split": await _status_split(db, p, key_ids),
    }


def _zero_series(p: Period) -> list[dict]:
    if p.gran == "day":
        return [{"t": (p.local_start + timedelta(days=i)).isoformat(), "total": 0, "errors": 0}
                for i in range(p.days)]
    base = datetime.combine(p.local_start, time.min)
    return [{"t": (base + timedelta(hours=i)).strftime("%Y-%m-%d %H"), "total": 0, "errors": 0}
            for i in range(p.days * 24)]


# ---------------------------------------------------------------------------
#  Ключи: баланс пакетов, состояние, прогноз
# ---------------------------------------------------------------------------

def key_state(is_active: bool, expires_at: datetime | None, granted: int, remaining: int, now: datetime) -> str:
    """disabled | expired | empty | exhausted | low | expiring | active"""
    if not is_active:
        return "disabled"
    expiry = effective_expiry(expires_at)
    if expiry and expiry <= now:
        return "expired"
    if granted <= 0:
        return "empty"
    if remaining <= 0:
        return "exhausted"
    if remaining / granted <= LOW_BALANCE_RATIO:
        return "low"
    if expiry and (expiry - now) <= timedelta(days=EXPIRING_DAYS):
        return "expiring"
    return "active"


ACCESS_OPEN_STATES = ("active", "low", "expiring")


async def get_clients_overview(
    db: AsyncSession,
    p: Period,
    key_ids: list[int] | None = None,
) -> list[dict]:
    """Сводка по ключам с балансом пакета и статистикой за период. Фиксированное число запросов к БД."""
    if key_ids is not None and not key_ids:
        return []

    now = datetime.utcnow()
    keys_stmt = select(ApiKey).order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    if key_ids is not None:
        keys_stmt = keys_stmt.where(ApiKey.id.in_(key_ids))
    keys = (await db.execute(keys_stmt)).scalars().all()
    if not keys:
        return []
    ids = [k.id for k in keys]

    grants_rows = (await db.execute(
        select(QuotaGrant.api_key_id, func.sum(QuotaGrant.amount), func.count(QuotaGrant.id))
        .where(QuotaGrant.api_key_id.in_(ids)).group_by(QuotaGrant.api_key_id)
    )).all()
    grants = {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in grants_rows}

    used_rows = (await db.execute(
        select(RequestLog.api_key_id, func.count(RequestLog.id), func.max(RequestLog.created_at))
        .where(RequestLog.api_key_id.in_(ids)).group_by(RequestLog.api_key_id)
    )).all()
    used = {r[0]: (int(r[1] or 0), r[2]) for r in used_rows}

    period_rows = (await db.execute(
        select(RequestLog.api_key_id, func.count(RequestLog.id), func.coalesce(func.sum(_IS_ERROR), 0))
        .where(RequestLog.api_key_id.in_(ids), _in_range(p.start, p.end))
        .group_by(RequestLog.api_key_id)
    )).all()
    period = {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in period_rows}

    week_ago = now - timedelta(days=7)
    week_rows = (await db.execute(
        select(RequestLog.api_key_id, func.count(RequestLog.id))
        .where(RequestLog.api_key_id.in_(ids), RequestLog.created_at >= week_ago)
        .group_by(RequestLog.api_key_id)
    )).all()
    week = {r[0]: int(r[1] or 0) for r in week_rows}

    user_ids = {k.b2b_user_id for k in keys if k.b2b_user_id}
    emails: dict[int, tuple[str, str | None]] = {}
    if user_ids:
        for uid, email, company in (await db.execute(
            select(B2BUser.id, B2BUser.email, B2BUser.company_name).where(B2BUser.id.in_(user_ids))
        )).all():
            emails[uid] = (email, company)

    result = []
    for k in keys:
        granted, grants_count = grants.get(k.id, (0, 0))
        used_total, last_dt = used.get(k.id, (0, None))
        remaining = max(granted - used_total, 0)
        p_req, p_err = period.get(k.id, (0, 0))

        age_days = max((now - k.created_at).total_seconds() / 86400, 1) if k.created_at else 7
        avg_daily = week.get(k.id, 0) / min(7, age_days)
        forecast_days = round(remaining / avg_daily, 1) if avg_daily > 0 and remaining > 0 else None

        state = key_state(k.is_active, k.expires_at, granted, remaining, now)
        email, company = emails.get(k.b2b_user_id, (None, None))
        expiry = effective_expiry(k.expires_at)

        result.append({
            "id": k.id,
            "client_name": k.client_name,
            "contact_tg": k.contact_tg,
            "key_preview": k.key[:12] + "••••" + k.key[-4:],
            "b2b_user_id": k.b2b_user_id,
            "b2b_user_email": email,
            "b2b_company": company,
            "is_active": bool(k.is_active),
            "rate_limit_per_minute": k.rate_limit_per_minute,
            "created_at": iso(k.created_at),
            "expires_at": k.expires_at.strftime("%Y-%m-%d") if k.expires_at else None,
            "expires_in_days": math.ceil((expiry - now).total_seconds() / 86400) if expiry else None,
            "granted": granted,
            "used": used_total,
            "remaining": remaining,
            "used_percent": round(min(used_total / granted * 100, 100), 1) if granted else 0.0,
            "grants_count": grants_count,
            "period_requests": p_req,
            "period_errors": p_err,
            "last_request_at": iso(last_dt),
            "avg_daily_7d": round(avg_daily, 1),
            "forecast_days": forecast_days,
            "forecast_date": (now + timedelta(days=forecast_days)).strftime("%Y-%m-%d") if forecast_days else None,
            "state": state,
            "access": state in ACCESS_OPEN_STATES,
        })
    return result


async def get_grants(db: AsyncSession, key_id: int, with_notes: bool = True) -> list[dict]:
    """История выдач, новые сверху, с накопительным итогом после каждой выдачи."""
    rows = (await db.execute(
        select(QuotaGrant).where(QuotaGrant.api_key_id == key_id)
        .order_by(QuotaGrant.created_at.asc(), QuotaGrant.id.asc())
    )).scalars().all()
    running = 0
    out = []
    for g in rows:
        running += g.amount
        item = {"id": g.id, "amount": g.amount, "total_after": running, "created_at": iso(g.created_at)}
        if with_notes:
            item["note"] = g.note
        out.append(item)
    out.reverse()
    return out


# ---------------------------------------------------------------------------
#  Лента запросов
# ---------------------------------------------------------------------------

async def get_activity(
    db: AsyncSession,
    p: Period,
    key_ids: list[int] | None = None,
    group: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """Лента запросов за период. group: ok | err | 429 | 5xx | None."""
    if key_ids is not None and not key_ids:
        return {"items": [], "has_more": False}
    limit = max(1, min(int(limit), 200))
    offset = max(int(offset), 0)

    stmt = (
        select(RequestLog, ApiKey.client_name)
        .join(ApiKey, RequestLog.api_key_id == ApiKey.id, isouter=True)
        .where(_in_range(p.start, p.end))
    )
    if group == "ok":
        stmt = stmt.where(RequestLog.status_code < 400)
    elif group == "err":
        stmt = stmt.where(RequestLog.status_code >= 400)
    elif group == "429":
        stmt = stmt.where(RequestLog.status_code == 429)
    elif group == "5xx":
        stmt = stmt.where(RequestLog.status_code >= 500)
    stmt = _scope(stmt, key_ids)
    stmt = stmt.order_by(RequestLog.created_at.desc(), RequestLog.id.desc()).offset(offset).limit(limit + 1)

    rows = (await db.execute(stmt)).all()
    has_more = len(rows) > limit
    items = [
        {
            "id": log.id,
            "key_id": log.api_key_id,
            "client_name": name or "—",
            "endpoint": log.endpoint,
            "status_code": log.status_code,
            "response_time_ms": log.response_time_ms,
            "created_at": iso(log.created_at),
        }
        for log, name in rows[:limit]
    ]
    return {"items": items, "has_more": has_more}


# ---------------------------------------------------------------------------
#  Глобальные счётчики для админки
# ---------------------------------------------------------------------------

async def get_global_counts(db: AsyncSession) -> dict:
    total_keys = await db.scalar(select(func.count(ApiKey.id))) or 0
    active_keys = await db.scalar(select(func.count(ApiKey.id)).where(ApiKey.is_active.is_(True))) or 0
    total_users = await db.scalar(select(func.count(B2BUser.id))) or 0
    total_leads = await db.scalar(select(func.count(Lead.id))) or 0
    return {
        "keys_total": int(total_keys),
        "keys_active": int(active_keys),
        "users_total": int(total_users),
        "leads_total": int(total_leads),
    }