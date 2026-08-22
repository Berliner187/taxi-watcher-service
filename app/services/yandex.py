import hashlib
import json
import random
import time
from typing import Tuple, Optional
import httpx
from redis.asyncio import Redis
from fastapi import HTTPException, status

from app.config import settings

redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)

YANDEX_TAXI_INFO_URL = "https://taxi-routeinfo.taxi.yandex.net/taxi_info"
OPENCAGE_URL = "https://api.opencagedata.com/geocode/v1/json"
ARCGIS_GEOCODE_URL = "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates"

TARIFF_NAMES = {
    "econom": "Эконом",
    "comfort": "Комфорт",
    "comfortplus": "Комфорт+",
    "business": "Бизнес",
    "vip": "VIP / Premier",
    "minivan": "Минивэн",
    "cargo": "Грузовой",
    "express_d2d": "Доставка",
}


class YandexTaxiService:
    CACHE_TTL_SECONDS = 180  # Кэш 3 минуты на одинаковые запросы

    @staticmethod
    def _generate_cache_key(from_addr: str, to_addr: str, tariff: str) -> str:
        raw = f"{from_addr.strip().lower()}:{to_addr.strip().lower()}:{tariff}"
        return f"cache:route:{hashlib.md5(raw.encode()).hexdigest()}"

    @classmethod
    async def get_price_estimate(cls, from_address: str, to_address: str, tariff: str = "econom") -> dict:
        cache_key = cls._generate_cache_key(from_address, to_address, tariff)

        # 1. Проверяем кэш в Redis
        cached_result = await redis_client.get(cache_key)
        if cached_result:
            return json.loads(cached_result)

        # 2. Выполняем боевой запрос (или детерминированный фолбэк)
        if not settings.YANDEX_API_KEY:
            # Нет боевого ключа — детерминированный расчёт от хэша адресов,
            # чтобы сервис был рабочим «из коробки» (для локальной разработки / демо)
            result_data = cls._deterministic_estimate(from_address, to_address, tariff)
        else:
            result_data = await cls._execute_yandex_pipeline(from_address, to_address, tariff)

        # 3. Сохраняем в кэш
        await redis_client.setex(cache_key, cls.CACHE_TTL_SECONDS, json.dumps(result_data))
        return result_data

    @staticmethod
    async def _geocode(address: str) -> Optional[Tuple[float, float]]:
        """
        Асинхронный геокодинг:
        1. OpenCage (если задан ключ).
        2. ArcGIS (быстрый и бесплатный fallback без регистрации).
        Возвращает (latitude, longitude).
        """
        async with httpx.AsyncClient(timeout=8.0) as client:
            # 1. Пробуем OpenCage
            if settings.OPENCAGE_API_KEY:
                try:
                    resp = await client.get(
                        OPENCAGE_URL,
                        params={"q": address, "key": settings.OPENCAGE_API_KEY, "language": "ru", "limit": 1}
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("results"):
                            geom = data["results"][0]["geometry"]
                            return float(geom["lat"]), float(geom["lng"])
                except Exception as e:
                    print(f"[GEOCODE_OPENCAGE_ERROR] {e}")

            # 2. Бесплатный резервный ArcGIS (тот самый geocoder.arcgis из твоего бота)
            try:
                resp = await client.get(
                    ARCGIS_GEOCODE_URL,
                    params={"SingleLine": address, "f": "json", "maxLocations": 1}
                )
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates")
                    if candidates:
                        loc = candidates[0]["location"]
                        return float(loc["y"]), float(loc["x"])  # y = lat, x = lon
            except Exception as e:
                print(f"[GEOCODE_ARCGIS_ERROR] {e}")

        return None

    @classmethod
    async def _execute_yandex_pipeline(cls, from_address: str, to_address: str, tariff: str) -> dict:
        # Шаг 1. Геокодинг обеих точек
        from_coords = await cls._geocode(from_address)
        to_coords = await cls._geocode(to_address)

        if not from_coords or not to_coords:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to geocode addresses. From: {bool(from_coords)}, To: {bool(to_coords)}"
            )

        from_lat, from_lon = from_coords
        to_lat, to_lon = to_coords

        # Шаг 2. Запрос в API Яндекс.Такси
        # ВНИМАНИЕ: в rll передается lon,lat~lon,lat
        rll_param = f"{from_lon},{from_lat}~{to_lon},{to_lat}"
        
        params = {
            "clid": settings.CLID,
            "apikey": settings.YANDEX_API_KEY,
            "rll": rll_param,
            "class": tariff
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            try:
                response = await client.get(YANDEX_TAXI_INFO_URL, params=params)
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Upstream network error: {str(e)}"
                )

        if response.status_code == 429:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Yandex upstream rate limit reached."
            )

        if response.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Yandex API error: status {response.status_code}, response: {response.text}"
            )

        data = response.json()

        if "options" not in data or not data["options"]:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No tariffs available for this route."
            )

        # Ищем запрошенный тариф, либо берем первый доступный
        selected_option = None
        for opt in data["options"]:
            if opt.get("class_name") == tariff:
                selected_option = opt
                break
        
        if not selected_option:
            selected_option = data["options"][0]

        # Парсим поля в точности как в твоем боте
        price = round(selected_option["price"])
        min_price = round(selected_option.get("min_price", price))
        waiting_sec = selected_option.get("waiting_time", 0)
        wait_time_str = f"~ {round(waiting_sec // 60)} мин" if waiting_sec else "~ 3 мин"
        
        class_name = selected_option.get("class_name", tariff)
        class_text = selected_option.get("class_text", TARIFF_NAMES.get(class_name, class_name.capitalize()))

        dist_meters = data.get("distance", 0)
        distance_str = f"{round(dist_meters / 1000, 2):.2f}".replace('.', ',') + " км"
        duration_str = data.get("time_text", f"{round(data.get('time', 0) // 60)} мин")
        currency = data.get("currency", "RUB")

        return {
            "from": from_address,
            "to": to_address,
            "tariff": class_name,
            "tariff_name": class_text,
            "price": price,                       # Текущая цена с учетом спроса (2050)
            "base_price": min_price,              # Базовая цена без повышенного спроса (1339)
            "surge_active": price > min_price,    # Флаг высокого спроса
            "currency": currency,
            "distance": distance_str,
            "duration": duration_str,
            "wait_time": wait_time_str,
            "cached_at": int(time.time())
        }

    # ------------------------------------------------------------------
    #  Детерминированный расчёт (фолбэк без боевого ключа Яндекса)
    # ------------------------------------------------------------------
    _TARIFF_MULTIPLIERS = {
        "econom": 1.0,
        "comfort": 1.45,
        "comfortplus": 1.85,
        "business": 2.6,
        "vip": 3.4,
        "minivan": 2.1,
        "cargo": 2.3,
        "express_d2d": 1.2,
    }

    @classmethod
    def _deterministic_estimate(cls, from_address: str, to_address: str, tariff: str) -> dict:
        """Стаб генерирует воспроизводимую (от хэша адресов) цену без реального
        запроса к Яндексу. Удобно для локальной разработки и демо ЛК."""
        seed = int(hashlib.md5(f"{from_address}{to_address}{tariff}".encode()).hexdigest(), 16)

        rng = random.Random(seed)
        base_price = 250 + rng.randint(0, 1750)

        mult = cls._TARIFF_MULTIPLIERS.get(tariff, 1.0)
        base_price = int(base_price * mult)

        # Surge: ~35% шанс повышенного спроса, кэф 1.1–1.8
        surge_active = rng.random() < 0.35
        if surge_active:
            surge_mult = 1.1 + rng.random() * 0.7
            price = int(base_price * surge_mult)
        else:
            price = base_price

        distance_km = round(1 + rng.random() * 35, 2)
        duration_min = int(distance_km * (2 + rng.random()))
        wait_sec = rng.randint(60, 600)

        class_text = TARIFF_NAMES.get(tariff, tariff.capitalize())

        return {
            "from": from_address,
            "to": to_address,
            "tariff": tariff,
            "tariff_name": class_text,
            "price": price,
            "base_price": base_price,
            "surge_active": surge_active,
            "currency": "RUB",
            "distance": f"{distance_km:.2f}".replace(".", ",") + " км",
            "duration": f"~ {duration_min} мин",
            "wait_time": f"~ {wait_sec // 60} мин",
            "cached_at": int(time.time()),
        }