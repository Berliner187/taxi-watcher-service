import httpx
from app.config import settings


async def send_telegram_lead(email: str, tg_contact: str = "", company: str = ""):
    """Отправляет уведомление о новом B2B-лиде в Telegram через HTTP-прокси"""
    if not settings.TG_BOT_TOKEN or not settings.TG_CHAT_ID:
        print("[WARNING] TG_BOT_TOKEN или TG_CHAT_ID не заполнены в .env")
        return

    text = (
        f"⚡ *НОВАЯ ЗАЯВКА НА B2B API*\n\n"
        f"📧 *Email:* `{email}`\n"
        f"✈️ *Telegram:* `{tg_contact or 'не указан'}`\n"
        f"🏢 *Компания/Проект:* `{company or 'не указано'}`"
    )

    proxy_url = settings.get_proxy_url()
    url = f"https://api.telegram.org/bot{settings.TG_BOT_TOKEN}/sendMessage"

    try:
        # httpx пробрасывает прокси через аргумент proxy
        async with httpx.AsyncClient(proxy=proxy_url, timeout=10.0) as client:
            response = await client.post(
                url,
                json={
                    "chat_id": settings.TG_CHAT_ID,
                    "text": text,
                    "parse_mode": "Markdown",
                },
            )

            if response.status_code == 200:
                print(f"[SUCCESS] Заявка успешно отправлена в ТГ для {email}")
            else:
                print(f"[TG ERROR] Статус: {response.status_code}, Ответ: {response.text}")

    except Exception as e:
        print(f"[PROXY/TG ERROR] Не удалось отправить сообщение в ТГ: {e}")
