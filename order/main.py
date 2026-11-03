
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import Response
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from models.order import OrderCreate, OrderResponse, OrderStatus
from monitoring.metrics import orders_initiated_total


app = FastAPI(title="TicketMEI Order Service")

# Armazenamento temporario em memoria
orders: dict[UUID, OrderResponse] = {}


@app.get("/")
def home():
    return {"message": "TicketMEI Order Service is running"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED
)
def create_order(order: OrderCreate):
    order_id = uuid4()

    new_order = OrderResponse(
        order_id=order_id,
        event_id=order.event_id,
        quantity=order.quantity,
        email=order.email,
        status=OrderStatus.PENDING
    )

    orders[order_id] = new_order

    orders_initiated_total.labels(
        status=new_order.status.value
    ).inc()

    return new_order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: UUID):
    order = orders.get(order_id)

    if order is None:
        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    return order


@app.get("/metrics")
def metrics():
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST
    )
