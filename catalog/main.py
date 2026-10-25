from contextlib import asynccontextmanager

from fastapi import FastAPI

from controller.events_controller import router as events_router
from repositories.events_repository import EventsRepository
from seeds.events_seeder import seed_events
from services.events_service import EventsService


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed_events(
        count=100,
        min_count=20,
    )

    repository = EventsRepository()
    app.state.events_service = EventsService(repository)

    yield

app = FastAPI(
    title="TicketMEI Catalog",
    lifespan=lifespan,
)

app.include_router(events_router)