"""Личный кабинет администратора: HTML-страницы + JSON API.
Маршруты под префиксом /admin."""
from datetime import datetime
from fastapi import APIRouter, Request, Depends, HTTPException, status, Form
from fastapi.responses import JSONResponse, RedirectResponse, HTMLResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.database import get_db
from app.db.models import ApiKey, B2BUser, Lead
from app.services.auth import hash_password, verify_password, generate_api_key_token, is_admin
from app.services.stats import (
    get_global_stats,
    get_client_stats,
    get_all_clients_overview,
    get_recent_activity,
)
from app.api.dependencies import get_admin_session
from app.templating import templates

router = APIRouter(prefix="/admin", tags=["Admin"])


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
    if username == settings.ADMIN_USERNAME and password == settings.ADMIN_PASSWORD:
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
async def admin_dashboard(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    stats = await get_global_stats(db)
    clients = await get_all_clients_overview(db)
    activity = await get_recent_activity(db, limit=30)
    users = await db.execute(select(B2BUser).order_by(B2BUser.created_at.desc()))
    users_list = []
    for u in users.scalars().all():
        keys_count = await db.scalar(
            select(func.count(ApiKey.id)).where(ApiKey.b2b_user_id == u.id)
        )
        users_list.append(
            {
                "id": u.id,
                "email": u.email,
                "company_name": u.company_name,
                "is_active": u.is_active,
                "keys_count": keys_count or 0,
                "created_at": u.created_at.strftime("%Y-%m-%d %H:%M"),
            }
        )
    leads = await db.execute(select(Lead).order_by(Lead.created_at.desc()).limit(20))
    leads_list = [
        {
            "id": l.id,
            "email": l.email,
            "tg_contact": l.tg_contact,
            "company": l.company,
            "created_at": l.created_at.strftime("%Y-%m-%d %H:%M"),
        }
        for l in leads.scalars().all()
    ]
    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "stats": stats,
            "clients": clients,
            "activity": activity,
            "users": users_list,
            "leads": leads_list,
            "admin_username": request.session.get("username"),
        },
    )


# ---------------------------------------------------------------------------
#  JSON API
# ---------------------------------------------------------------------------

@router.get("/api/stats")
async def api_global_stats(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    return await get_global_stats(db)


@router.get("/api/clients")
async def api_clients(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    return await get_all_clients_overview(db)


@router.post("/api/clients")
async def api_create_client(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Создаёт новый API-ключ.
    Body: { client_name, contact_tg?, limit_monthly?, rate_limit_per_minute?,
            b2b_user_id?, expires_at? (YYYY-MM-DD) }
    """
    client_name = (payload.get("client_name") or "").strip()
    if not client_name:
        raise HTTPException(status_code=400, detail="client_name обязателен")

    raw_key = generate_api_key_token()
    expires_at = None
    if payload.get("expires_at"):
        try:
            expires_at = datetime.strptime(payload["expires_at"], "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="expires_at должен быть в формате YYYY-MM-DD")

    key_obj = ApiKey(
        key=raw_key,
        client_name=client_name,
        contact_tg=payload.get("contact_tg"),
        limit_monthly=int(payload.get("limit_monthly", 1000)),
        rate_limit_per_minute=int(payload.get("rate_limit_per_minute", 10)),
        is_active=payload.get("is_active", True),
        expires_at=expires_at,
        b2b_user_id=payload.get("b2b_user_id"),
    )
    db.add(key_obj)
    await db.commit()
    return {"status": "created", "id": key_obj.id, "key": raw_key}


@router.get("/api/clients/{key_id}")
async def api_client_detail(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")
    return {
        "id": key_obj.id,
        "key": key_obj.key,
        "client_name": key_obj.client_name,
        "contact_tg": key_obj.contact_tg,
        "limit_monthly": key_obj.limit_monthly,
        "rate_limit_per_minute": key_obj.rate_limit_per_minute,
        "is_active": key_obj.is_active,
        "created_at": key_obj.created_at.strftime("%Y-%m-%d %H:%M"),
        "expires_at": key_obj.expires_at.strftime("%Y-%m-%d") if key_obj.expires_at else None,
        "b2b_user_id": key_obj.b2b_user_id,
    }


@router.get("/api/clients/{key_id}/stats")
async def api_client_stats(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    return await get_client_stats(db, key_id)


@router.get("/api/clients/{key_id}/reveal")
async def api_client_reveal(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")
    return {"id": key_obj.id, "key": key_obj.key}


@router.patch("/api/clients/{key_id}")
async def api_update_client(
    key_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")

    if "client_name" in payload:
        key_obj.client_name = payload["client_name"]
    if "contact_tg" in payload:
        key_obj.contact_tg = payload["contact_tg"]
    if "limit_monthly" in payload:
        key_obj.limit_monthly = int(payload["limit_monthly"])
    if "rate_limit_per_minute" in payload:
        key_obj.rate_limit_per_minute = int(payload["rate_limit_per_minute"])
    if "is_active" in payload:
        key_obj.is_active = bool(payload["is_active"])
    if "expires_at" in payload:
        if payload["expires_at"]:
            try:
                key_obj.expires_at = datetime.strptime(payload["expires_at"], "%Y-%m-%d")
            except ValueError:
                raise HTTPException(status_code=400, detail="expires_at: YYYY-MM-DD")
        else:
            key_obj.expires_at = None
    if "b2b_user_id" in payload:
        key_obj.b2b_user_id = payload["b2b_user_id"]

    await db.commit()
    return {"status": "updated", "id": key_obj.id}


@router.post("/api/clients/{key_id}/rotate")
async def api_rotate_client(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")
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
    key_obj = await db.scalar(select(ApiKey).where(ApiKey.id == key_id))
    if not key_obj:
        raise HTTPException(status_code=404, detail="Key not found")
    await db.delete(key_obj)
    await db.commit()
    return {"status": "deleted", "id": key_id}


@router.get("/api/activity")
async def api_activity(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    return await get_recent_activity(db, limit=50)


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
            "created_at": l.created_at.strftime("%Y-%m-%d %H:%M"),
        }
        for l in rows.scalars().all()
    ]


@router.get("/api/users")
async def api_users(
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    rows = await db.execute(select(B2BUser).order_by(B2BUser.created_at.desc()))
    result = []
    for u in rows.scalars().all():
        keys_count = await db.scalar(
            select(func.count(ApiKey.id)).where(ApiKey.b2b_user_id == u.id)
        )
        result.append({
            "id": u.id,
            "email": u.email,
            "company_name": u.company_name,
            "is_active": u.is_active,
            "created_at": u.created_at.strftime("%Y-%m-%d %H:%M"),
            "keys_count": keys_count or 0,
        })
    return result


@router.post("/api/users")
async def api_create_user(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    """Создаёт B2B-юзера.
    Body: { email, password, company_name? }
    """
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    if not email or not password:
        raise HTTPException(status_code=400, detail="email и password обязательны")

    existing = await db.scalar(select(B2BUser).where(B2BUser.email == email))
    if existing:
        raise HTTPException(status_code=409, detail="Юзер с таким email уже существует")

    user = B2BUser(
        email=email,
        password_hash=hash_password(password),
        company_name=payload.get("company_name"),
    )
    db.add(user)
    await db.commit()
    return {"status": "created", "id": user.id, "email": user.email}


@router.patch("/api/users/{user_id}")
async def api_update_user(
    user_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(get_admin_session),
):
    user = await db.scalar(select(B2BUser).where(B2BUser.id == user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if "email" in payload:
        user.email = payload["email"].strip().lower()
    if "company_name" in payload:
        user.company_name = payload["company_name"]
    if "is_active" in payload:
        user.is_active = bool(payload["is_active"])
    if "password" in payload and payload["password"]:
        user.password_hash = hash_password(payload["password"])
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
    await db.delete(user)
    await db.commit()
    return {"status": "deleted", "id": user_id}
