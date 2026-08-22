# Taxi Watcher B2B Platform & API Gateway

FastAPI-сервис: B2C лендинг, B2B лендинг, сбор лидов в SQLite + Telegram,
B2B API `POST /api/v1/estimate` с двухуровневым rate-limiting (Redis) и
кэшем одинаковых маршрутов, а также **личные кабинеты** (ЛК) для админа
и B2B-клиентов с управлением ключами и статистикой запросов.

## Структура

```
app/
├── config.py             # Валидация .env (pydantic-settings)
├── main.py               # Точка входа, роутинг, статика, lifespan, сессии
├── templating.py         # Общий экземпляр Jinja2Templates
├── api/
│   ├── dependencies.py   # X-API-Key + лимиты Redis; auth-зависимости
│   └── v1/
│       ├── estimate.py   # POST /api/v1/estimate
│       ├── admin.py      # ЛК админа: HTML + JSON API
│       └── b2b.py        # ЛК B2B-клиента: HTML + JSON API
├── db/
│   ├── database.py       # Engine, сессии, сид демо-данных
│   └── models.py         # ApiKey, B2BUser, Lead, RequestLog
├── services/
│   ├── auth.py           # Хэширование паролей (pbkdf2), сессии
│   ├── limiter.py        # RPM sliding window + месячная квота + get_usage
│   ├── stats.py          # Агрегации: по дням, по клиентам, тоталы
│   ├── telegram.py       # Отправка лидов в Telegram через прокси
│   └── yandex.py         # Геокодинг + расчёт цен + Redis-кэш (180 c)
└── templates/            # index.html, b2b_landing.html, admin_login,
                           # admin_dashboard.html, b2b_login.html, b2b_dashboard.html
scripts/create_key.py     # CLI-генерация API-ключей клиентам
```

## Быстрый старт (локально)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Redis (Linux):
sudo apt install -y redis-server && sudo systemctl enable --now redis-server

cp .env.example .env   # и заполни реальные значения
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

При первом старте (если `SEED_DEMO_DATA=True`) автоматически создаются:

| Роль       | Логин                   | Пароль    | URL                       |
|------------|-------------------------|-----------|---------------------------|
| Админ      | `admin`                 | `admin`   | http://127.0.0.1:8000/admin/login |
| B2B-клиент | `demo@taxi-watcher.ru`  | `demo123` | http://127.0.0.1:8000/b2b/login  |

Плюс генерируется демо API-ключ (1000 запросов/мес) и ~80 тестовых логов
за последние 30 дней — чтобы графики и таблицы были живыми сразу.

## Личный кабинет администратора (`/admin`)

- **Статистика**: всего запросов, сегодня, за месяц, avg отклик, % ошибок,
  кол-во ключей и B2B-юзеров
- **График**: запросы по дням за 30 дней
- **Клиенты и ключи**: таблица всех ключей с квотой, статусом, RPM,
  использовано/лимит, запросы сегодня/всего
- **CRUD ключей**: создание, редактирование (лимиты, статус, expiry),
  ротация токена, удаление, просмотр полного ключа
- **B2B-юзеры**: создание, просмотр, удаление (с каскадным удалением ключей)
- **Активность**: лента последних 50 запросов (время, клиент, статус, latency)
- **Лиды**: заявки с B2B-лендинга

JSON API: `GET/POST /admin/api/clients`, `PATCH/DELETE /admin/api/clients/{id}`,
`POST /admin/api/clients/{id}/rotate`, `GET /admin/api/clients/{id}/stats`,
`GET /admin/api/stats`, `GET /admin/api/activity`, `GET /admin/api/leads`,
`GET/POST /admin/api/users`, `DELETE /admin/api/users/{id}`.

## Личный кабинет B2B-клиента (`/b2b/dashboard`)

- **Свои ключи**: превью, статус, квота за месяц (used/limit/percent),
  остаток, RPM, всего запросов за всё время
- **Управление**: показать полный ключ, сгенерировать новый токен (ротация),
  включить/выключить свой ключ
- **Статистика по ключу**: всего/сегодня/за месяц, avg отклик, квота,
  график по дням (30 дней), последние 15 логов
- **Быстрый старт**: готовый curl-пример с подсказкой по лимитам

JSON API: `GET /b2b/api/keys`, `GET /b2b/api/keys/{id}/reveal`,
`GET /b2b/api/keys/{id}/stats`, `POST /b2b/api/keys/{id}/rotate`,
`PATCH /b2b/api/keys/{id}`.

## Выпуск ключа клиенту (CLI)

```bash
python -m scripts.create_key "Dart Flatter" "@dart_tg" 1000
```

Или через админ-панель: `/admin` → «Создать ключ».

## Пример запроса к API

```bash
curl -X POST http://127.0.0.1:8000/api/v1/estimate \
  -H "X-API-Key: tw_live_<токен>" \
  -H "Content-Type: application/json" \
  -d '{"from_address":"Москва, улица Леси Украинки, 4к1","to_address":"Москва, Люсиновская улица, 7/8с1","tariff":"econom"}'
```

Лимиты: 429 при превышении RPM (по умолчанию 10/мин) или месячной квоты.
Повторный вызов того же маршрута в течение 180 c отдаётся из Redis-кэша.

## Прод (systemd, без Docker)

```bash
sudo cp taxi-watcher.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now taxi-watcher
sudo systemctl status taxi-watcher
```

В проде **обязательно** поменяйте `SESSION_SECRET`, `ADMIN_USERNAME`,
`ADMIN_PASSWORD` и поставьте `SEED_DEMO_DATA=False`.

## Интеграция реального парсера Яндекса

В `app/services/yandex.py` метод `_execute_yandex_pipeline` — точка входа для
твоего текущего парсера (`get_taxi_zone_info -> parse_data`). Если
`YANDEX_API_KEY` не задан, работает детерминированный расчёт от хэша адресов
(`_deterministic_estimate`), чтобы сервис был рабочим «из коробки».
