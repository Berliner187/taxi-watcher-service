import random
from datetime import datetime, timedelta

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=settings.DEBUG)
async_session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


async def init_db():
    """Создаёт все таблицы (в т.ч. новую quota_grants) и разово переносит старые лимиты в пакеты."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _migrate_legacy_limits()


async def _migrate_legacy_limits():
    """Старая схема: limit_monthly на ключе. Новая: пакеты (QuotaGrant).

    Для каждого ключа с limit_monthly > 0 и без пакетов создаём пакет так, чтобы остаток
    стал равен прежнему лимиту (выдано = лимит + уже сделанные запросы), и обнуляем
    limit_monthly. Повторный запуск безопасен: обнулённые ключи пропускаются.
    """
    from app.db.models import ApiKey, QuotaGrant, RequestLog

    async with async_session_maker() as session:
        keys = (await session.execute(select(ApiKey).where(ApiKey.limit_monthly > 0))).scalars().all()
        if not keys:
            return
        for k in keys:
            has_grants = await session.scalar(
                select(func.count(QuotaGrant.id)).where(QuotaGrant.api_key_id == k.id)
            )
            if not has_grants:
                used = await session.scalar(
                    select(func.count(RequestLog.id)).where(RequestLog.api_key_id == k.id)
                ) or 0
                session.add(QuotaGrant(
                    api_key_id=k.id,
                    amount=int(k.limit_monthly) + int(used),
                    note="Миграция: остаток равен прежнему месячному лимиту",
                ))
            k.limit_monthly = 0
        await session.commit()


async def get_db():
    """FastAPI-зависимость: асинхронная сессия SQLAlchemy."""
    async with async_session_maker() as session:
        yield session


async def seed_demo_data():
    """Создаёт демо-данные для локального теста, если БД пуста:
    - 1 B2B-юзер (demo@taxi-watcher.ru / demo123)
    - 1 API-ключ с пакетом на 2000 запросов
    - ~80 рандомных логов за последние 30 дней (чтобы графики были живыми)
    """
    if not settings.SEED_DEMO_DATA:
        return

    # Ленивый импорт, чтобы избежать циклической зависимости
    from app.db.models import ApiKey, B2BUser, RequestLog, QuotaGrant
    from app.services.auth import hash_password, generate_api_key_token

    async with async_session_maker() as session:
        count = await session.scalar(select(func.count(B2BUser.id)))
        if count and count > 0:
            return  # Уже есть данные — не трогаем

        user = B2BUser(
            email=settings.DEMO_USER_EMAIL,
            password_hash=hash_password(settings.DEMO_USER_PASSWORD),
            company_name="Demo Logistics Co.",
        )
        session.add(user)
        await session.flush()

        raw_key = generate_api_key_token()
        api_key = ApiKey(
            key=raw_key,
            client_name="Demo Logistics Co.",
            contact_tg="@demo_client",
            limit_monthly=0,
            rate_limit_per_minute=10,
            is_active=True,
            b2b_user_id=user.id,
        )
        session.add(api_key)
        await session.flush()

        now = datetime.utcnow()
        session.add(QuotaGrant(
            api_key_id=api_key.id,
            amount=2000,
            note="Демо-пакет",
            created_at=now - timedelta(days=30),
        ))

        rng = random.Random(42)
        endpoints = ["/api/v1/estimate"]
        for _ in range(80):
            days_ago = rng.randint(0, 29)
            seconds_offset = rng.randint(0, 86400 - 1)
            created = now - timedelta(days=days_ago, seconds=seconds_offset)
            status = 200 if rng.random() > 0.08 else rng.choice([429, 400, 500])
            rt = rng.randint(120, 850)
            session.add(RequestLog(
                api_key_id=api_key.id,
                endpoint=rng.choice(endpoints),
                status_code=status,
                response_time_ms=rt,
                created_at=created,
            ))

        await session.commit()

    print("[SEED] Демо-данные созданы:")
    print(f"       Логин B2B: {settings.DEMO_USER_EMAIL} / {settings.DEMO_USER_PASSWORD}")
    print(f"       API-ключ:  {raw_key}")
    print(f"       Админ:    {settings.ADMIN_USERNAME} / {settings.ADMIN_PASSWORD}")