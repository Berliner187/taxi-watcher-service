"""Личный кабинет B2B-клиента: HTML-страницы + JSON API.
Маршруты под префиксом /b2b (лендинг /b2b остаётся в main.py)."""
from fastapi import APIRouter, Request, Depends, HTTPException, Form
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import ApiKey, B2BUser, RequestLog
from app.services.auth import hash_password, verify_password, generate_api_key_token, is_b2b_user
from app.services.limiter import RateLimiter
from app.services.stats import get_client_stats
from app.api.dependencies import get_current_b2b_user
from app.templating import templates

router = APIRouter(prefix="/b2b", tags=["B2B Dashboard"])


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
async def b2b_dashboard(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    keys_res = await db.execute(
        select(ApiKey).where(ApiKey.b2b_user_id == user.id).order_by(ApiKey.created_at.desc())
    )
    keys = []
    for k in keys_res.scalars().all():
        redis_usage = await RateLimiter.get_usage(k.key, k.limit_monthly)
        total = await db.scalar(
            select(func.count(RequestLog.id)).where(RequestLog.api_key_id == k.id)
        )
        keys.append({
            "id": k.id,
            "key_preview": k.key[:12] + "••••" + k.key[-4:],
            "client_name": k.client_name,
            "is_active": k.is_active,
            "limit_monthly": k.limit_monthly,
            "rate_limit_per_minute": k.rate_limit_per_minute,
            "used_this_month": redis_usage["used"],
            "quota_percent": redis_usage["percent"],
            "remaining": redis_usage["remaining"],
            "total_requests": total or 0,
            "created_at": k.created_at.strftime("%Y-%m-%d %H:%M"),
            "expires_at": k.expires_at.strftime("%Y-%m-%d") if k.expires_at else None,
        })

    return templates.TemplateResponse(
        request=request,
        name="b2b_dashboard.html",
        context={
            "user": user,
            "keys": keys,
            "email": user.email,
        },
    )


# ---------------------------------------------------------------------------
#  JSON API
# ---------------------------------------------------------------------------

@router.get("/api/keys")
async def api_keys(
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    res = await db.execute(
        select(ApiKey).where(ApiKey.b2b_user_id == user.id).order_by(ApiKey.created_at.desc())
    )
    result = []
    for k in res.scalars().all():
        redis_usage = await RateLimiter.get_usage(k.key, k.limit_monthly)
        total = await db.scalar(
            select(func.count(RequestLog.id)).where(RequestLog.api_key_id == k.id)
        )
        result.append({
            "id": k.id,
            "key_preview": k.key[:12] + "••••" + k.key[-4:],
            "client_name": k.client_name,
            "is_active": k.is_active,
            "limit_monthly": k.limit_monthly,
            "rate_limit_per_minute": k.rate_limit_per_minute,
            "used_this_month": redis_usage["used"],
            "quota_percent": redis_usage["percent"],
            "remaining": redis_usage["remaining"],
            "created_at": k.created_at.strftime("%Y-%m-%d %H:%M"),
            "expires_at": k.expires_at.strftime("%Y-%m-%d") if k.expires_at else None,
        })
    return result


@router.get("/api/keys/{key_id}/reveal")
async def api_reveal_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj or key_obj.b2b_user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    return {"id": key_obj.id, "key": key_obj.key}


@router.get("/api/keys/{key_id}/stats")
async def api_key_stats(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj or key_obj.b2b_user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    return await get_client_stats(db, key_id)


@router.post("/api/keys/{key_id}/rotate")
async def api_rotate_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj or key_obj.b2b_user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    new_token = generate_api_key_token()
    key_obj.key = new_token
    await db.commit()
    return {"status": "rotated", "id": key_obj.id, "key": new_token}


@router.patch("/api/keys/{key_id}")
async def api_update_key(
    key_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: B2BUser = Depends(get_current_b2b_user),
):
    """Юзер может активировать/деактивировать свой ключ."""
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj or key_obj.b2b_user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    if "is_active" in payload:
        key_obj.is_active = bool(payload["is_active"])
    await db.commit()
    return {"status": "updated", "id": key_obj.id}
