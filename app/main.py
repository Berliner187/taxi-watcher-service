from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Form, BackgroundTasks, Depends
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.database import init_db, get_db, seed_demo_data
from app.db.models import Lead
from app.api.v1.estimate import router as v1_router
from app.api.v1.admin import router as admin_router
from app.api.v1.b2b import router as b2b_router
from app.services.telegram import send_telegram_lead
from app.services.docs import render_docs, read_docs_raw, docs_meta
from app.templating import templates


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await seed_demo_data()
    yield


app = FastAPI(
    title="Taxi Watcher Core",
    description="B2B Infrastructure & B2C Platforms",
    lifespan=lifespan,
)

# Сессии (signed cookies)
app.add_middleware(SessionMiddleware, secret_key=settings.SESSION_SECRET)

# Монтирование статики и роутов
app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(v1_router, prefix="/api/v1")
app.include_router(admin_router)
app.include_router(b2b_router)


# --- HTML РОУТЫ ---

@app.get("/", response_class=HTMLResponse)
async def serve_b2c_landing(request: Request):
    """B2C Лендинг для обычных пользователей бота"""
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/b2b", response_class=HTMLResponse)
async def serve_b2b_landing(request: Request):
    """B2B Лендинг для продажи API"""
    return templates.TemplateResponse(request=request, name="b2b_landing.html")


# --- ДОКУМЕНТАЦИЯ API ---
# Внимание: `/docs` занят Swagger UI FastAPI — страница живёт на `/api/docs`.

@app.get("/api/docs", response_class=HTMLResponse)
async def api_docs_page(request: Request):
    """Справочник API: docs/API.md, отрендеренный в matte-стиле дашбордов."""
    return templates.TemplateResponse(
        request=request,
        name="docs.html",
        context={
            "docs_html": render_docs(),
            "docs_meta": docs_meta(),
        },
    )


@app.get("/api/docs/API.md")
async def api_docs_raw():
    """Сырой markdown документации (скачать / вставить в свой сайт)."""
    return Response(content=read_docs_raw(), media_type="text/markdown; charset=utf-8")


# --- HEALTH CHECK (для systemd / мониторинга) ---

@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


# --- СБОР ЛИДОВ ---

@app.post("/api/leads")
async def handle_lead_submission(
    background_tasks: BackgroundTasks,
    email: str = Form(...),
    tg_contact: str = Form(""),
    company: str = Form(""),
    db: AsyncSession = Depends(get_db),
):
    # 1. Запись в SQLite
    lead = Lead(email=email, tg_contact=tg_contact, company=company)
    db.add(lead)
    await db.commit()

    # 2. Отправка в Telegram через фоновую задачу
    background_tasks.add_task(send_telegram_lead, email, tg_contact, company)

    return JSONResponse(status_code=200, content={"status": "success"})
