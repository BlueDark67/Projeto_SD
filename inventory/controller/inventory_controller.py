import logging
import sqlite3
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from model.inventory import (
    MAX_INTEGER, Release, ReleaseRequest, Reservation, ReserveRequest, Stock, StockSet,
)
from repositories.inventory_repository import ReservationRefused, StockInUse
from services.inventory_service import InventoryService


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/inventory", tags=["Inventory"])


def get_inventory_service(request: Request) -> InventoryService:
    return request.app.state.inventory_service


Service = Annotated[InventoryService, Depends(get_inventory_service)]


@contextmanager
def storage_errors():
    try:
        yield
    except (OSError, sqlite3.OperationalError):
        # The caller cannot know the outcome; retrying with the same data is safe.
        logger.exception("Inventory storage operation failed")
        raise HTTPException(status_code=503, detail={
            "code": "INVENTORY_UNAVAILABLE", "message": "Inventory storage unavailable",
        }) from None


@router.post("/stock", response_model=Stock)
def set_stock(request: StockSet, service: Service):
    try:
        with storage_errors():
            return service.set_stock(request)
    except StockInUse:
        raise HTTPException(status_code=409, detail={
            "code": "STOCK_IN_USE", "message": "Event has active reservations",
        }) from None


@router.post("/reserve", response_model=Reservation)
def reserve(request: ReserveRequest, service: Service):
    try:
        with storage_errors():
            return service.reserve(request)
    except ReservationRefused as refused:
        status = 404 if refused.code == "EVENT_NOT_FOUND" else 409
        raise HTTPException(status_code=status, detail={
            "code": refused.code, "message": refused.message,
        }) from None


@router.post("/release", response_model=Release)
def release(request: ReleaseRequest, service: Service):
    with storage_errors():
        return service.release(request)


@router.get("/{event_id}", response_model=Stock)
def get_stock(event_id: Annotated[int, Path(gt=0, le=MAX_INTEGER)], service: Service):
    with storage_errors():
        stock = service.get_stock(event_id)
    if stock is None:
        raise HTTPException(status_code=404, detail={
            "code": "EVENT_NOT_FOUND",
            "message": "No stock configured for this event_id",
        })
    return stock
