from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Path

from services.catalog_service import get_event_from_catalog, get_events_from_catalog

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


@router.get("/events/{event_id}")
async def get_event(event_id: Annotated[int, Path(gt=0)]):
    try:
        return await get_event_from_catalog(event_id)

    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(
                status_code=404,
                detail="Event not found"
            ) from exc

        raise HTTPException(
            status_code=502,
            detail="Catalog returned an error"
        ) from exc

    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail="Catalog service unavailable"
        ) from exc
