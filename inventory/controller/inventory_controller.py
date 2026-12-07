from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from model.inventory import MAX_INTEGER, Stock, StockSet
from services.inventory_service import InventoryService


router = APIRouter(prefix="/inventory", tags=["Inventory"])


def get_inventory_service(request: Request) -> InventoryService:
    return request.app.state.inventory_service


Service = Annotated[InventoryService, Depends(get_inventory_service)]


@router.post("/stock", response_model=Stock)
def set_stock(request: StockSet, service: Service):
    return service.set_stock(request)


@router.get("/{event_id}", response_model=Stock)
def get_stock(event_id: Annotated[int, Path(gt=0, le=MAX_INTEGER)], service: Service):
    stock = service.get_stock(event_id)
    if stock is None:
        raise HTTPException(status_code=404, detail={
            "code": "EVENT_NOT_FOUND",
            "message": "No stock configured for this event_id",
        })
    return stock
