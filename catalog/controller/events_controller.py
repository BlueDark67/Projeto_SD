from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from model.event import Event
from services.events_service import EventsService


router = APIRouter(
    prefix="/events",
    tags=["Events"],
)


def get_events_service(request: Request) -> EventsService:
    return request.app.state.events_service

# GET /events
@router.get("", response_model=list[Event])
def get_events(
    service: Annotated[EventsService, Depends(get_events_service)],
):
    return service.get_all()

# GET /events/{event_id}
@router.get("/{event_id}", response_model=Event)
def get_event(
    event_id: Annotated[int, Path(gt=0)],
    service: Annotated[EventsService, Depends(get_events_service)],
):
    event = service.get_by_id(event_id)

    if event is None:
        raise HTTPException(
            status_code=404,
            detail="Event not found",
        )

    return event