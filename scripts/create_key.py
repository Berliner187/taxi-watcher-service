import asyncio

from app.db.database import async_session_maker, init_db
from app.db.models import ApiKey
from app.services.auth import generate_api_key_token


async def generate_api_key(client_name: str, tg_contact: str, monthly_limit: int = 1000):
    await init_db()
    raw_key = generate_api_key_token()

    async with async_session_maker() as session:
        key_obj = ApiKey(
            key=raw_key,
            client_name=client_name,
            contact_tg=tg_contact,
            limit_monthly=monthly_limit,
            rate_limit_per_minute=10,
        )
        session.add(key_obj)
        await session.commit()

    print("\n==========================================")
    print(f"КЛЮЧ СОЗДАН ДЛЯ: {client_name} ({tg_contact})")
    print(f"ТОКЕН (X-API-Key): {raw_key}")
    print(f"МЕСЯЧНЫЙ ЛИМИТ:   {monthly_limit} req")
    print("==========================================\n")


if __name__ == "__main__":
    import sys

    name = sys.argv[1] if len(sys.argv) > 1 else "Dart Flatter"
    tg = sys.argv[2] if len(sys.argv) > 2 else "@dart_flatter"
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 1000

    asyncio.run(generate_api_key(name, tg, limit))
