from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Path, Request, Response

router = APIRouter()


@router.get("/events")
async def get_events(request: Request):
    try:
        content = await request.app.state.catalog.events()
        return Response(content, media_type="application/json")

    except (httpx.HTTPStatusError, ValueError):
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
async def get_event(request: Request, event_id: Annotated[int, Path(gt=0)]):
    try:
        return await request.app.state.catalog.event(event_id)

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
