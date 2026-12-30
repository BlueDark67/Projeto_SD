from uuid import UUID

import httpx

from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse

from services.order_service import create_order_in_service, get_order_from_service
from services.rate_limiter import enforce_rate_limit


router = APIRouter()


@router.post("/orders")
async def create_order(
    order_data: dict,
    request: Request,
    _limit: None = Depends(enforce_rate_limit)
):
    try:
        response = await create_order_in_service(request.app.state.http, order_data)

        return JSONResponse(
            status_code=response.status_code,
            content=response.json()
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail="Order service unavailable"
        )


@router.get("/orders/{order_id}")
async def get_order(request: Request, order_id: UUID):
    try:
        response = await get_order_from_service(request.app.state.http, order_id)

        return JSONResponse(
            status_code=response.status_code,
            content=response.json()
        )

    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail="Order service unavailable"
        ) from exc
