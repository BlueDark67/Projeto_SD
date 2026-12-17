import logging
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from uuid import UUID

from model.payment import Payment, PaymentCreate, PaymentLookup, PaymentStatus
from model.fault_configuration import FaultConfiguration
from repositories.payments_repository import PaymentAmountConflict, PaymentCancelled
from services.payments_service import PaymentDeclined, PaymentsService


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/payments", tags=["Payments"])


def get_payments_service(request: Request) -> PaymentsService:
    return request.app.state.payments_service


@router.post(
    "/configure-faults",
    response_model=FaultConfiguration,
    summary="Replace the in-memory fault configuration",
    description=(
        "Both fields are required. Configuration resets to zero on restart. "
        "error_rate and delay_seconds apply to new attempts using one immutable "
        "snapshot. Reset both to zero to restore normal processing; attempts "
        "already in progress keep their original configuration."
    ),
)
async def configure_faults(
    configuration: FaultConfiguration,
    service: Annotated[PaymentsService, Depends(get_payments_service)],
    declines: int = Query(0, ge=0, description="Decline the next N new payment attempts with HTTP 422"),
):
    return service.fault_configuration.replace(configuration, declines)


@router.post(
    "",
    response_model=Payment,
    status_code=201,
    responses={
        200: {"model": Payment, "description": "Previously successful payment"},
        409: {"description": "Amount conflicts with the existing order"},
        500: {
            "description": "Persisted simulated failure or payment storage unavailable",
            "content": {
                "application/json": {
                    "schema": {"oneOf": [
                        {"$ref": "#/components/schemas/Payment"},
                        {
                            "type": "object",
                            "required": ["detail"],
                            "properties": {"detail": {"type": "string"}},
                        },
                    ]},
                },
            },
        },
    },
)
async def create_payment(
    payment: PaymentCreate,
    response: Response,
    service: Annotated[PaymentsService, Depends(get_payments_service)],
):
    try:
        result, created = await service.process(payment)
    except PaymentDeclined:
        raise HTTPException(status_code=422, detail="Payment declined") from None
    except PaymentCancelled:
        raise HTTPException(status_code=409, detail={"code": "PAYMENT_CANCELLED"}) from None
    except PaymentAmountConflict:
        raise HTTPException(status_code=409, detail={
            "code": "PAYMENT_AMOUNT_CONFLICT",
            "message": "A different amount is already associated with this order_id",
        }) from None
    except (OSError, sqlite3.Error):
        logger.exception("Payment storage operation failed")
        raise HTTPException(status_code=500, detail="Payment storage unavailable") from None
    if result.status == PaymentStatus.FAILED:
        response.status_code = 500
    else:
        response.status_code = 201 if created else 200
    return result


@router.post("/orders/{order_id}/cancel", response_model=PaymentLookup)
async def cancel_if_unpaid(
    order_id: UUID,
    service: Annotated[PaymentsService, Depends(get_payments_service)],
):
    return await service.cancel_if_unpaid(order_id)


@router.get(
    "/orders/{order_id}",
    response_model=PaymentLookup,
    summary="Look up the payment state of an order without processing it",
    description=(
        "Read-only. Always 200 with status SUCCESS, FAILED, PROCESSING (a request "
        "for this order is in progress in this process) or NOT_FOUND."
    ),
    responses={500: {"description": "Payment storage unavailable"}},
)
async def get_payment_by_order(
    order_id: UUID,
    service: Annotated[PaymentsService, Depends(get_payments_service)],
):
    try:
        return await service.lookup(order_id)
    except (OSError, sqlite3.Error):
        logger.exception("Payment storage operation failed")
        raise HTTPException(status_code=500, detail="Payment storage unavailable") from None
