from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Конфигурация сервиса из .env (pydantic-settings)."""

    # Сервер
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    DEBUG: bool = False

    # База данных и кэш
    DATABASE_URL: str = "sqlite+aiosqlite:///./app.db"
    REDIS_URL: str = "redis://127.0.0.1:6379/0"

    # Telegram Bot (для лидов)
    TG_BOT_TOKEN: str = ""
    TG_CHAT_ID: str = ""

    # Прокси для Telegram (если сервер в РФ или нужен обход)
    PROXY_IP: str | None = None
    PROXY_PORT: str | None = None
    PROXY_USER: str | None = None
    PROXY_PASS: str | None = None

    # Яндекс Go токен / реферальный ключ
    YANDEX_API_KEY: str = ""
    CLID: str = ""
    OPENCAGE_API_KEY: str = ""

    # Личный кабинет (ЛК) — админ
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin"

    # Секрет подписи сессий (cookie). Поменяй в проде!
    SESSION_SECRET: str = "taxi-watcher-dev-secret-change-me"

    # Демо-данные для локального запуска (генерируются при первом старте,
    # если таблицы пустые): B2B-юзер + ключ + ~50 логов за 30 дней.
    SEED_DEMO_DATA: bool = True
    DEMO_USER_EMAIL: str = "demo@taxi-watcher.ru"
    DEMO_USER_PASSWORD: str = "demo123"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def get_proxy_url(self) -> str | None:
        """Собирает URL прокси с авторизацией (или без неё)."""
        if self.PROXY_IP and self.PROXY_PORT:
            if self.PROXY_USER and self.PROXY_PASS:
                return f"http://{self.PROXY_USER}:{self.PROXY_PASS}@{self.PROXY_IP}:{self.PROXY_PORT}"
            return f"http://{self.PROXY_IP}:{self.PROXY_PORT}"
        return None


settings = Settings()
