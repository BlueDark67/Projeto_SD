import httpx

from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse

from services.order_service import create_order_in_service
from services.rate_limiter import enforce_rate_limit


router = APIRouter()


@router.post("/orders")
async def create_order(
    order_data: dict,
    request: Request,
    _limit: None = Depends(enforce_rate_limit)
):
    try:
        response = await create_order_in_service(order_data)

        return JSONResponse(
            status_code=response.status_code,
            content=response.json()
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail="Order service unavailable"
        )