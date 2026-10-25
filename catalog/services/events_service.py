from model.event import Event
from repositories.events_repository import EventsRepository


class EventsService:
    def __init__(self, repository: EventsRepository):
        self._repository = repository

    def get_all(self) -> list[Event]:
        return self._repository.get_all()

    def get_by_id(self, event_id: int) -> Event | None:
        return self._repository.get_by_id(event_id)