from fastapi import APIRouter, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest


router = APIRouter(tags=["Monitoring"])


@router.get("/livez")
async def liveness():
    return Response(status_code=200)


@router.get("/readyz")
async def readiness(request: Request):
    # A local node stays ready during elections, even without a known leader.
    ready = getattr(request.app.state, "inventory_service", None) is not None
    return Response(status_code=200 if ready else 503)


@router.get("/metrics", response_class=Response)
def get_metrics(request: Request):
    return Response(
        content=generate_latest(request.app.state.metrics.registry),
        headers={"Content-Type": CONTENT_TYPE_LATEST},
    )
