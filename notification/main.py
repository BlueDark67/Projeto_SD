import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from consumers.order_created_consumer import start_consumer
from controller.metrics_controller import router as metrics_router


logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    connection = await start_consumer()

    try:
        yield
    finally:
        await connection.close()


app = FastAPI(
    title="TicketMEI Notification",
    lifespan=lifespan,
)

app.include_router(metrics_router)