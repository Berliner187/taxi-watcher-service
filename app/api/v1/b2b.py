"""Личный кабинет B2B-клиента: HTML-страница + JSON API. Маршруты под префиксом /b2b
(лендинг /b2b остаётся в main.py).

Клиент видит только своё: ключи, остаток и расход запросов, статистику, ленту, даты пополнений.
Цен и внутренних заметок администратора он не получает. Доступом (вкл/выкл) управляет только админ.
"""
from fastapi import APIRouter, Request, Depends, HTTPException, Form, Query
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import ApiKey, B2BUser, QuotaGrant
from app.services.auth import verify_password, generate_api_key_token, is_b2b_user
from app.services import stats as st
from app.api.dependencies import get_current_b2b_user
from app.templating import templates

router = APIRouter(prefix="/b2b", tags=["B2B Dashboard"])

# Поля, которые клиенту видеть не нужно
_ADMIN_ONLY = {"contact_tg", "b2b_user_id", "b2b_user_email", "b2b_company", "grants_count"}


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in _ADMIN_ONLY}


def _period(start: str | None, end: str | None, tz: int) -> st.Period:
    try:
        return st.parse_period(start, end, tz)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _own_key_ids(db: AsyncSession, user: B2BUser) -> list[int]:
    res = await db.execute(select(ApiKey.id).where(ApiKey.b2b_user_id == user.id))
    return list(res.scalars().all())


async def _own_key(db: AsyncSession, user: B2BUser, key_id: int) -> ApiKey:
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj or key_obj.b2b_user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    return key_obj


# ---------------------------------------------------------------------------
#  HTML-страницы
# ---------------------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
async def b2b_login_page(request: Request):
    if is_b2b_user(request):
        return RedirectResponse("/b2b/dashboard", status_code=303)
    return templates.TemplateResponse(request=request, name="b2b_login.html", context={"error": None})


@router.post("/login")
async def b2b_login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    email = email.strip().lower()
    res = await db.execute(select(B2BUser).where(B2BUser.email == email))
    user = res.scalar_one_or_none()

    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request=request,
            name="b2b_login.html",
            context={"error": "Неверный email или пароль"},
            status_code=401,
        )
    if not user.is_active:
        return templates.TemplateResponse(
            request=request,
            name="b2b_login.html",
            context={"error": "Аккаунт деактивирован. Свяжитесь с администратором."},
            status_code=403,
        )

    request.session.update({"role": "b2b", "user_id": user.id, "email": user.email})
    return RedirectResponse("/b2b/dashboard", status_code=303)


@router.post("/logout")
async def b2b_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/b2b/login", status_code=303)


@router.get("/dashboard", response_class=HTMLResponse)
async def b2b_dashboard(request: Request, user: B2BUser = Depends(get_current_b2b_user)):
    return templates.TemplateResponse(
        request=request,
        name="b2b_dashboard.html",
        context={"email": user.email, "company": user.company_name or ""},
    )


# ---------------------------------------------------------------------------
#  JSON API
# ---------------------------------------------------------------------------

@router.get("/api/overview")
async def api_overview(
    start: str | None = None,
    end: str | None = None,
    tz: int = Query(0),
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    """Всё для кабинета за выбранный период."""
    p = _period(start, end, tz)
    key_ids = await _own_key_ids(db, user)
    report = await st.get_report(db, p, key_ids)
    keys = [_public(r) for r in await st.get_clients_overview(db, p, key_ids)]

    granted = sum(k["granted"] for k in keys)
    used = sum(k["used"] for k in keys)
    remaining = sum(k["remaining"] for k in keys)
    avg_daily = sum(k["avg_daily_7d"] for k in keys)
    forecast_days = round(remaining / avg_daily, 1) if avg_daily > 0 and remaining > 0 else None

    grants = []
    if key_ids:
        rows = (await db.execute(
            select(QuotaGrant, ApiKey.client_name)
            .join(ApiKey, QuotaGrant.api_key_id == ApiKey.id)
            .where(QuotaGrant.api_key_id.in_(key_ids), QuotaGrant.amount > 0)
            .order_by(QuotaGrant.created_at.desc(), QuotaGrant.id.desc())
            .limit(20)
        )).all()
        grants = [
            {"id": g.id, "amount": g.amount, "key_name": name, "created_at": st.iso(g.created_at)}
            for g, name in rows
        ]

    return {
        "period": p.as_dict(),
        "user": {"email": user.email, "company": user.company_name},
        **report,
        "totals": {
            "granted": granted,
            "used": used,
            "remaining": remaining,
            "used_percent": round(min(used / granted * 100, 100), 1) if granted else 0.0,
            "avg_daily_7d": round(avg_daily, 1),
            "forecast_days": forecast_days,
        },
        "keys": keys,
        "grants": grants,
    }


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
    user: B2BUser = Depends(get_current_b2b_user),
):
    p = _period(start, end, tz)
    if key_id is not None:
        await _own_key(db, user, key_id)
        ids = [key_id]
    else:
        ids = await _own_key_ids(db, user)
    return await st.get_activity(db, p, ids, group, limit, offset)


@router.get("/api/keys/{key_id}/reveal")
async def api_reveal_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    key_obj = await _own_key(db, user, key_id)
    return {"id": key_obj.id, "key": key_obj.key}


@router.post("/api/keys/{key_id}/rotate")
async def api_rotate_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    """Новый токен. Остаток запросов и статистика сохраняются."""
    key_obj = await _own_key(db, user, key_id)
    new_token = generate_api_key_token()
    key_obj.key = new_token
    await db.commit()
    return {"status": "rotated", "id": key_obj.id, "key": new_token}