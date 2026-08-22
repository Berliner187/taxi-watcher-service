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
    """Создаёт все таблицы при старте приложения."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    """FastAPI-зависимость: асинхронная сессия SQLAlchemy."""
    async with async_session_maker() as session:
        yield session


async def seed_demo_data():
    """Создаёт демо-данные для локального теста, если БД пуста:
    - 1 B2B-юзер (demo@taxi-watcher.ru / demo123)
    - 1 API-ключ с лимитом 1000/мес
    - ~80 рандомных логов за последние 30 дней (чтобы графики были живыми)
    """
    if not settings.SEED_DEMO_DATA:
        return

    # Ленивый импорт, чтобы избежать циклической зависимости
    from app.db.models import ApiKey, B2BUser, RequestLog
    from app.services.auth import hash_password, generate_api_key_token

    async with async_session_maker() as session:
        # Проверяем, есть ли хоть один B2B-юзер
        count = await session.scalar(select(func.count(B2BUser.id)))
        if count and count > 0:
            return  # Уже есть данные — не трогаем

        # 1. Демо-юзер
        user = B2BUser(
            email=settings.DEMO_USER_EMAIL,
            password_hash=hash_password(settings.DEMO_USER_PASSWORD),
            company_name="Demo Logistics Co.",
        )
        session.add(user)
        await session.flush()

        # 2. Демо-ключ
        raw_key = generate_api_key_token()
        api_key = ApiKey(
            key=raw_key,
            client_name="Demo Logistics Co.",
            contact_tg="@demo_client",
            limit_monthly=1000,
            rate_limit_per_minute=10,
            is_active=True,
            b2b_user_id=user.id,
        )
        session.add(api_key)
        await session.flush()

        # 3. Генерируем ~80 логов за последние 30 дней
        now = datetime.utcnow()
        rng = random.Random(42)
        endpoints = ["/api/v1/estimate"]
        for _ in range(80):
            days_ago = rng.randint(0, 29)
            seconds_offset = rng.randint(0, 86400 - 1)
            created = now - timedelta(days=days_ago, seconds=seconds_offset)
            status = 200 if rng.random() > 0.08 else rng.choice([429, 400, 500])
            rt = rng.randint(120, 850)
            log = RequestLog(
                api_key_id=api_key.id,
                endpoint=rng.choice(endpoints),
                status_code=status,
                response_time_ms=rt,
                created_at=created,
            )
            session.add(log)

        await session.commit()

    print("[SEED] Демо-данные созданы:")
    print(f"       Логин B2B: {settings.DEMO_USER_EMAIL} / {settings.DEMO_USER_PASSWORD}")
    print(f"       API-ключ:  {raw_key}")
    print(f"       Админ:    {settings.ADMIN_USERNAME} / {settings.ADMIN_PASSWORD}")
