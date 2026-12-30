import os
import math
from asyncio import to_thread
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from controller.home_controller import router as home_router
from controller.metrics_controller import router as metrics_router
from controller.payments_controller import router as payments_router
from monitoring.metrics import PaymentMetrics
from monitoring.middleware import PaymentMetricsMiddleware
from repositories.payments_repository import PaymentsRepository
from services.payments_service import PaymentsService


def _safe_validation_input(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _safe_validation_input(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_safe_validation_input(item) for item in value]
    return value


async def validation_error_handler(request: Request, exc: RequestValidationError):
    if request.url.path == "/payments/configure-faults":
        # Preserve the standard validation envelope, but never echo NaN/Infinity
        # as JSON numbers: Starlette's JSONResponse cannot serialize them.
        errors = _safe_validation_input(jsonable_encoder(exc.errors()))
        return JSONResponse(status_code=422, content={"detail": errors})
    return await request_validation_exception_handler(request, exc)


def create_app(database_path: str | Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        path = database_path if database_path is not None else os.getenv(
            "PAYMENT_DATABASE_PATH", "data/payments.db",
        )
        repository = PaymentsRepository(path)
        await to_thread(repository.initialize)
        with repository.session():
            app.state.payments_service = PaymentsService(repository)
            yield

    app = FastAPI(title="TicketMEI Payment", lifespan=lifespan)
    app.state.metrics = PaymentMetrics()
    app.add_middleware(PaymentMetricsMiddleware, metrics=app.state.metrics)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.include_router(home_router)
    app.include_router(payments_router)
    app.include_router(metrics_router)
    return app


app = create_app()
