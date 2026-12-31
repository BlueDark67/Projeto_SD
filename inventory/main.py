import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from controller.inventory_controller import router as inventory_router
from controller.metrics_controller import router as metrics_router
from monitoring.metrics import InventoryMetrics
from monitoring.middleware import InventoryMetricsMiddleware
from model.inventory import StockSet
from repositories.inventory_repository import InventoryRepository
from seeds.seed_stock import http_json
from services.inventory_service import InventoryService


async def load_catalog_stock(repository: InventoryRepository, url: str) -> None:
    minimum = int(os.getenv("INVENTORY_MIN_TICKETS", "0"))
    try:
        status, events = await asyncio.to_thread(http_json, "GET", f"{url.rstrip('/')}/events")
        if status != 200 or not isinstance(events, list) or not events:
            raise RuntimeError(f"Catalog returned no usable events (HTTP {status})")
    except (OSError, ValueError, RuntimeError):
        if not repository.has_stock():
            raise
        logging.warning("Catalog unavailable, keeping persisted stock", exc_info=True)
        return

    repository.add_missing_stock([
        StockSet(event_id=event["id"], total_tickets=max(event["total_tickets"], minimum))
        for event in events
    ])


def create_app(database_path: str | Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        path = database_path if database_path is not None else os.getenv(
            "INVENTORY_DATABASE_PATH", "data/inventory.db",
        )
        repository = InventoryRepository(path)
        repository.initialize()
        if catalog_url := os.getenv("CATALOG_URL"):
            await load_catalog_stock(repository, catalog_url)
        with repository.session():
            app.state.inventory_service = InventoryService(repository)
            app.state.metrics.repository = repository
            try:
                yield
            finally:
                app.state.inventory_service = None
                app.state.metrics.repository = None

    app = FastAPI(title="TicketMEI Inventory", lifespan=lifespan)
    app.state.metrics = InventoryMetrics()
    app.add_middleware(InventoryMetricsMiddleware, metrics=app.state.metrics)
    app.include_router(inventory_router)
    app.include_router(metrics_router)
    return app


app = create_app()
