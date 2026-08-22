"""Аутентификация: хэширование паролей (stdlib pbkdf2-hmac-sha256),
генерация API-ключей, хелперы для работы с сессией Starlette."""
import hashlib
import secrets


def hash_password(password: str) -> str:
    """Хэширует пароль через PBKDF2-HMAC-SHA256 (100k итераций). Без внешних зависимостей."""
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"pbkdf2_sha256${salt}${h.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """Проверяет пароль против хэша в формате `pbkdf2_sha256$salt$hex`."""
    try:
        algo, salt, hash_val = hashed.split("$", 2)
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return secrets.compare_digest(h.hex(), hash_val)


def generate_api_key_token() -> str:
    """Генерирует новый токен в формате tw_live_<32 hex chars>."""
    return f"tw_live_{secrets.token_hex(16)}"


# --- Хелперы сессии ---

def is_admin(request) -> bool:
    return request.session.get("role") == "admin"


def is_b2b_user(request) -> bool:
    return request.session.get("role") == "b2b" and request.session.get("user_id") is not None


def require_admin(request):
    from fastapi import HTTPException, status
    if not is_admin(request):
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/admin/login"})
    return request.session


def require_b2b_user(request):
    from fastapi import HTTPException, status
    if not is_b2b_user(request):
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/b2b/login"})
    return request.session
