import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from controller.inventory_controller import router as inventory_router
from repositories.inventory_repository import InventoryRepository
from services.inventory_service import InventoryService


def create_app(database_path: str | Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        path = database_path if database_path is not None else os.getenv(
            "INVENTORY_DATABASE_PATH", "data/inventory.db",
        )
        repository = InventoryRepository(path)
        repository.initialize()
        app.state.inventory_service = InventoryService(repository)
        yield

    app = FastAPI(title="TicketMEI Inventory", lifespan=lifespan)
    app.include_router(inventory_router)
    return app


app = create_app()
