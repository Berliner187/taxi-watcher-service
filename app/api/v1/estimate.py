import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_valid_api_key
from app.db.database import get_db
from app.db.models import ApiKey, RequestLog
from app.services.yandex import YandexTaxiService

router = APIRouter(tags=["Estimate"])


class EstimateRequest(BaseModel):
    from_address: str = Field(..., example="Москва, улица Леси Украинки, 4к1")
    to_address: str = Field(..., example="Москва, Люсиновская улица, 7/8с1")
    tariff: str = Field(default="econom", example="econom")


class EstimateResponse(BaseModel):
    status: str
    timestamp: int
    data: dict


@router.post("/estimate", response_model=EstimateResponse)
async def calculate_taxi_price(
    payload: EstimateRequest,
    api_key: ApiKey = Depends(get_valid_api_key),
    db: AsyncSession = Depends(get_db),
):
    start_time = time.time()
    status_code = 200

    try:
        data = await YandexTaxiService.get_price_estimate(
            from_address=payload.from_address,
            to_address=payload.to_address,
            tariff=payload.tariff,
        )
        return {
            "status": "success",
            "timestamp": int(time.time()),
            "data": data,
        }
    except HTTPException as e:
        status_code = e.status_code  # раньше в лог всегда писалось 200
        raise
    except Exception as e:
        status_code = 500
        raise HTTPException(status_code=500, detail=f"Price lookup error: {str(e)}")
    finally:
        # Запись в лог = списание 1 запроса (в т.ч. если ответ отдан из кэша)
        duration_ms = int((time.time() - start_time) * 1000)
        db.add(RequestLog(
            api_key_id=api_key.id,
            endpoint="/api/v1/estimate",
            status_code=status_code,
            response_time_ms=duration_ms,
        ))
        await db.commit()