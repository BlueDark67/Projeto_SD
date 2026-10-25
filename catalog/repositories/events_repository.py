import json
from pathlib import Path

from model.event import Event


EVENTS_FILE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "events.json"
)


class EventsRepository:
    def __init__(self, file_path: Path = EVENTS_FILE_PATH):
        self._events_by_id = self._load_events(file_path)

    def _load_events(self, file_path: Path) -> dict[int, Event]:
        content = file_path.read_text(encoding="utf-8")
        data = json.loads(content)

        if not isinstance(data, list):
            raise ValueError(
                "O ficheiro de eventos deve conter um array JSON"
            )

        events_by_id: dict[int, Event] = {}

        for item in data:
            event = Event.model_validate(item)

            if event.id in events_by_id:
                raise ValueError(
                    f"Identificador de evento duplicado: {event.id}"
                )

            events_by_id[event.id] = event

        return events_by_id

    def get_all(self) -> list[Event]:
        return [
            event.model_copy(deep=True)
            for event in self._events_by_id.values()
        ]

    def get_by_id(self, event_id: int) -> Event | None:
        event = self._events_by_id.get(event_id)

        if event is None:
            return None

        return event.model_copy(deep=True)