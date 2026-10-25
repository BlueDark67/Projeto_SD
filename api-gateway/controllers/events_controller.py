import httpx
from fastapi import APIRouter, HTTPException

from services.catalog_service import get_events_from_catalog

router = APIRouter()


@router.get("/events")
async def get_events():
    try:
        return await get_events_from_catalog()

    except httpx.HTTPStatusError:
        raise HTTPException(
            status_code=502,
            detail="Catalog returned an error"
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail="Catalog service unavailable"
        )