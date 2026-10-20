from fastapi import APIRouter

router = APIRouter()

@router.get("/events")
async def get_events():
    return {"message": "Events controller is working"}