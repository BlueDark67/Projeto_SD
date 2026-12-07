import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from controller.inventory_controller import router as inventory_router
from controller.metrics_controller import router as metrics_router
from monitoring.metrics import InventoryMetrics
from monitoring.middleware import InventoryMetricsMiddleware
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
        app.state.metrics.repository = repository
        yield

    app = FastAPI(title="TicketMEI Inventory", lifespan=lifespan)
    app.state.metrics = InventoryMetrics()
    app.add_middleware(InventoryMetricsMiddleware, metrics=app.state.metrics)
    app.include_router(inventory_router)
    app.include_router(metrics_router)
    return app


app = create_app()
