"""Личный кабинет администратора: HTML-страница + JSON API. Маршруты под префиксом /admin.

Страница (admin_dashboard.html) — оболочка; все данные приходят из /admin/api/* и зависят
от выбранного периода (?start=YYYY-MM-DD&end=YYYY-MM-DD&tz=<минуты к востоку от UTC>).
"""
import secrets
from datetime import date, datetime

from fastapi import APIRouter, Request, Depends, HTTPException, Form, Query
from fastapi.responses import RedirectResponse, HTMLResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.database import get_db
from app.db.models import ApiKey, B2BUser, Lead, QuotaGrant
from app.services.auth import hash_password, generate_api_key_token, is_admin
from app.services import stats as st
from app.services.limiter import RateLimiter
from app.api.dependencies import get_admin_session
from app.templating import templates

router = APIRouter(prefix="/admin", tags=["Admin"])

MAX_GRANT = 10_000_000


# ---------------------------------------------------------------------------
#  Схемы
# ---------------------------------------------------------------------------

class ClientCreate(BaseModel):
    client_name: str = Field(..., min_length=1, max_length=128)
    contact_tg: str | None = Field(None, max_length=128)
    rate_limit_per_minute: int = Field(10, ge=1, le=100_000)
    b2b_user_id: int | None = None
    expires_at: date | None = None
    is_active: bool = True
    initial_amount: int = Field(0, ge=0, le=MAX_GRANT)
    note: str | None = Field(None, max_length=256)

    @field_validator("client_name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("client_name обязателен")
        return v


class ClientUpdate(BaseModel):
    client_name: str | None = Field(None, min_length=1, max_length=128)
    contact_tg: str | None = Field(None, max_length=128)
    rate_limit_per_minute: int | None = Field(None, ge=1, le=100_000)
    b2b_user_id: int | None = None
    expires_at: date | None = None
    is_active: bool | None = None


class GrantCreate(BaseModel):
    amount: int = Field(..., ge=-MAX_GRANT, le=MAX_GRANT)
    note: str | None = Field(None, max_length=256)

    @field_validator("amount")
    @classmethod
    def _non_zero(cls, v: int) -> int:
        if v == 0:
            raise ValueError("Сумма не может быть нулевой")
        return v


class UserCreate(BaseModel):
    email: str = Field(..., min_length=3, max_length=128)
    password: str = Field(..., min_length=6, max_length=128)
    company_name: str | None = Field(None, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if "@" not in v or v.startswith("@") or v.endswith("@"):
            raise ValueError("Некорректный email")
        return v


class UserUpdate(BaseModel):
    email: str | None = Field(None, min_length=3, max_length=128)
    company_name: str | None = Field(None, max_length=128)
    is_active: bool | None = None
    password: str | None = Field(None, min_length=6, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip().lower()
        if "@" not in v or v.startswith("@") or v.endswith("@"):
            raise ValueError("Некорректный email")
        return v


# ---------------------------------------------------------------------------
#  Хелперы
# ---------------------------------------------------------------------------

def _period(start: str | None, end: str | None, tz: int) -> st.Period:
    try:
        return st.parse_period(start, end, tz)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _get_key(db: AsyncSession, key_id: int) -> ApiKey:
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")
    return key_obj


def _dt(d: date | None) -> datetime | None:
    return datetime(d.year, d.month, d.day) if d else None


# ---------------------------------------------------------------------------
#  HTML-страницы
# ---------------------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
async def admin_login_page(request: Request):
    if is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    return templates.TemplateResponse(request=request, name="admin_login.html", context={"error": None})


@router.post("/login")
async def admin_login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    ok_user = secrets.compare_digest(username.encode(), settings.ADMIN_USERNAME.encode())
    ok_pass = secrets.compare_digest(password.encode(), settings.ADMIN_PASSWORD.encode())
    if ok_user and ok_pass:
        request.session.update({"role": "admin", "username": username})
        return RedirectResponse("/admin", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="admin_login.html",
        context={"error": "Неверный логин или пароль"},
        status_code=401,
    )


@router.post("/logout")
async def admin_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def admin_dashboard(request: Request, _: dict = Depends(get_admin_session)):
    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={"admin_username": request.session.get("username")},
    )


# ---------------------------------------------------------------------------
#  JSON API: обзор и статистика
# ---------------------------------------------------------------------------

@router.get("/api/overview")
async def api_overview(
    start: str | None = None,
    end: str | None = None,
    tz: int = Query(0),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Всё для главного экрана за выбранный период."""
    p = _period(start, end, tz)
    report = await st.get_report(db, p, None)
    clients = await st.get_clients_overview(db, p, None)
    counts = await st.get_global_counts(db)
    counts["granted_total"] = sum(c["granted"] for c in clients)
    counts["used_total"] = sum(c["used"] for c in clients)
    counts["remaining_total"] = sum(c["remaining"] for c in clients)
    return {"period": p.as_dict(), **report, "counts": counts, "clients": clients}


@router.get("/api/activity")
async def api_activity(
    start: str | None = None,
    end: str | None = None,
    tz: int = Query(0),
    key_id: int | None = None,
    group: str | None = Query(None, pattern="^(ok|err|429|5xx)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    p = _period(start, end, tz)
    return await st.get_activity(db, p, [key_id] if key_id else None, group, limit, offset)


# ---------------------------------------------------------------------------
#  JSON API: клиенты (ключи) и пакеты
# ---------------------------------------------------------------------------

@router.get("/api/clients")
async def api_clients(
    start: str | None = None,
    end: str | None = None,
    tz: int = Query(0),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    return await st.get_clients_overview(db, _period(start, end, tz), None)


@router.post("/api/clients")
async def api_create_client(
    payload: ClientCreate,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Создаёт ключ; если initial_amount > 0 — сразу выдаёт стартовый пакет."""
    if payload.b2b_user_id is not None:
        if not await db.scalar(select(B2BUser.id).where(B2BUser.id == payload.b2b_user_id)):
            raise HTTPException(status_code=400, detail="B2B-пользователь не найден")

    raw_key = generate_api_key_token()
    key_obj = ApiKey(
        key=raw_key,
        client_name=payload.client_name,
        contact_tg=(payload.contact_tg or None),
        limit_monthly=0,
        rate_limit_per_minute=payload.rate_limit_per_minute,
        is_active=payload.is_active,
        expires_at=_dt(payload.expires_at),
        b2b_user_id=payload.b2b_user_id,
    )
    db.add(key_obj)
    await db.flush()
    if payload.initial_amount > 0:
        db.add(QuotaGrant(
            api_key_id=key_obj.id,
            amount=payload.initial_amount,
            note=(payload.note or "Стартовый пакет"),
        ))
    await db.commit()
    await RateLimiter.forget(key_obj.id)
    return {"status": "created", "id": key_obj.id, "key": raw_key}


@router.get("/api/clients/{key_id}/report")
async def api_client_report(
    key_id: int,
    start: str | None = None,
    end: str | None = None,
    tz: int = Query(0),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Карточка клиента: баланс, KPI/график за период, история выдач, последние запросы."""
    await _get_key(db, key_id)
    p = _period(start, end, tz)
    rows = await st.get_clients_overview(db, p, [key_id])
    return {
        "period": p.as_dict(),
        "client": rows[0],
        **await st.get_report(db, p, [key_id]),
        "grants": await st.get_grants(db, key_id, with_notes=True),
        "recent": await st.get_activity(db, p, [key_id], None, 20, 0),
    }


@router.patch("/api/clients/{key_id}")
async def api_update_client(
    key_id: int,
    payload: ClientUpdate,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await _get_key(db, key_id)
    data = payload.model_dump(exclude_unset=True)

    if "client_name" in data:
        name = (data["client_name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="client_name не может быть пустым")
        key_obj.client_name = name
    if "contact_tg" in data:
        key_obj.contact_tg = data["contact_tg"] or None
    if data.get("rate_limit_per_minute") is not None:
        key_obj.rate_limit_per_minute = data["rate_limit_per_minute"]
    if data.get("is_active") is not None:
        key_obj.is_active = data["is_active"]
    if "expires_at" in data:
        key_obj.expires_at = _dt(data["expires_at"])
    if "b2b_user_id" in data:
        uid = data["b2b_user_id"]
        if uid is not None and not await db.scalar(select(B2BUser.id).where(B2BUser.id == uid)):
            raise HTTPException(status_code=400, detail="B2B-пользователь не найден")
        key_obj.b2b_user_id = uid

    await db.commit()
    return {"status": "updated", "id": key_obj.id}


@router.post("/api/clients/{key_id}/grants")
async def api_add_grant(
    key_id: int,
    payload: GrantCreate,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Выдать запросы (складывается с остатком). Отрицательное значение — корректировка."""
    await _get_key(db, key_id)
    granted = int(await db.scalar(
        select(func.coalesce(func.sum(QuotaGrant.amount), 0)).where(QuotaGrant.api_key_id == key_id)
    ) or 0)
    if granted + payload.amount < 0:
        raise HTTPException(status_code=400, detail="Суммарно выдано не может быть меньше нуля")
    grant = QuotaGrant(api_key_id=key_id, amount=payload.amount, note=(payload.note or None))
    db.add(grant)
    await db.commit()
    return {"status": "created", "id": grant.id, "granted": granted + payload.amount}


@router.get("/api/clients/{key_id}/reveal")
async def api_client_reveal(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await _get_key(db, key_id)
    return {"id": key_obj.id, "key": key_obj.key}


@router.post("/api/clients/{key_id}/rotate")
async def api_rotate_client(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Новый токен. Баланс и статистика сохраняются (они привязаны к id ключа)."""
    key_obj = await _get_key(db, key_id)
    new_token = generate_api_key_token()
    key_obj.key = new_token
    await db.commit()
    return {"status": "rotated", "id": key_obj.id, "key": new_token}


@router.delete("/api/clients/{key_id}")
async def api_delete_client(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await _get_key(db, key_id)
    await db.delete(key_obj)
    await db.commit()
    await RateLimiter.forget(key_id)
    return {"status": "deleted", "id": key_id}


# ---------------------------------------------------------------------------
#  JSON API: B2B-пользователи и лиды
# ---------------------------------------------------------------------------

@router.get("/api/users")
async def api_users(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    counts = dict((await db.execute(
        select(ApiKey.b2b_user_id, func.count(ApiKey.id))
        .where(ApiKey.b2b_user_id.isnot(None)).group_by(ApiKey.b2b_user_id)
    )).all())
    rows = await db.execute(select(B2BUser).order_by(B2BUser.created_at.desc()))
    return [
        {
            "id": u.id,
            "email": u.email,
            "company_name": u.company_name,
            "is_active": bool(u.is_active),
            "keys_count": int(counts.get(u.id, 0)),
            "created_at": st.iso(u.created_at),
        }
        for u in rows.scalars().all()
    ]


@router.post("/api/users")
async def api_create_user(
    payload: UserCreate,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    if await db.scalar(select(B2BUser.id).where(B2BUser.email == payload.email)):
        raise HTTPException(status_code=409, detail="Юзер с таким email уже существует")
    user = B2BUser(
        email=payload.email,
        password_hash=hash_password(payload.password),
        company_name=(payload.company_name or None),
    )
    db.add(user)
    await db.commit()
    return {"status": "created", "id": user.id, "email": user.email}


@router.patch("/api/users/{user_id}")
async def api_update_user(
    user_id: int,
    payload: UserUpdate,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    user = await db.scalar(select(B2BUser).where(B2BUser.id == user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    data = payload.model_dump(exclude_unset=True)
    if data.get("email") is not None and data["email"] != user.email:
        if await db.scalar(select(B2BUser.id).where(B2BUser.email == data["email"])):
            raise HTTPException(status_code=409, detail="Юзер с таким email уже существует")
        user.email = data["email"]
    if "company_name" in data:
        user.company_name = data["company_name"] or None
    if data.get("is_active") is not None:
        user.is_active = data["is_active"]
    if data.get("password"):
        user.password_hash = hash_password(data["password"])
    await db.commit()
    return {"status": "updated", "id": user.id}


@router.delete("/api/users/{user_id}")
async def api_delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    user = await db.scalar(select(B2BUser).where(B2BUser.id == user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    key_ids = list((await db.execute(select(ApiKey.id).where(ApiKey.b2b_user_id == user_id))).scalars().all())
    await db.delete(user)  # ключи удаляются каскадом
    await db.commit()
    for kid in key_ids:
        await RateLimiter.forget(kid)
    return {"status": "deleted", "id": user_id, "keys_deleted": len(key_ids)}


@router.get("/api/leads")
async def api_leads(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    rows = await db.execute(select(Lead).order_by(Lead.created_at.desc()).limit(100))
    return [
        {
            "id": l.id,
            "email": l.email,
            "tg_contact": l.tg_contact,
            "company": l.company,
            "created_at": st.iso(l.created_at),
        }
        for l in rows.scalars().all()
    ]