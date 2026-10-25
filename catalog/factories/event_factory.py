import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from faker import Faker

from model.event import Event

VENUE_TYPES_FILE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "venue_types.json"
)

class EventFactory:
    
    with open(VENUE_TYPES_FILE_PATH, "r", encoding="utf-8") as f:
        VENUES_TYPES = json.load(f)

    def __init__(
        self,
        seed: int | None = None,
        reference_date: datetime | None = None,
    ):
        self.fake = Faker("pt_PT")
        self.fake.seed_instance(seed)

        self.reference_date = (
            reference_date
            if reference_date is not None
            else datetime.now(timezone.utc)
        )

        if (
            self.reference_date.tzinfo is None
            or self.reference_date.utcoffset() is None
        ):
            raise ValueError("reference_date deve incluir fuso horário")

    def create(
        self,
        *,
        event_id: int,
        name: str | None = None,
        venue_type: str | None = None,
        venue: str | None = None,
        description: str | None = None,
        city: str | None = None,
        date: datetime | None = None,
        base_price: Decimal | str | None = None,
        total_tickets: int | None = None,
    ) -> Event:
        if venue_type is None:
            venue_type = self.fake.random_element(self.VENUES_TYPES)

        if city is None:
            city = self.fake.city()
        
        if name is None:
            name = f"{venue_type} de {city}"

        if venue is None:
            venue = f"{venue_type} de {self.fake.company()}"

        if description is None:
            description = self.fake.paragraph(nb_sentences=5)

        if date is None:
            date = self.reference_date + timedelta(
                days=self.fake.random_int(min=1, max=365),
                hours=self.fake.random_int(min=0, max=23),
            )

        if base_price is None:
            cents = self.fake.random_int(min=0, max=15000)
            base_price = Decimal(cents) / Decimal("100")

        if total_tickets is None:
            total_tickets = self.fake.random_int(min=1, max=1000)

        return Event(
            id=event_id,
            name=name,
            venue_type=venue_type,
            venue=venue,
            date=date,
            description=description,
            city=city,
            base_price=base_price,
            total_tickets=total_tickets,
        )