from fastapi import APIRouter


router = APIRouter(tags=["Service"])


@router.get("/")
def home():
    return {"message": "TicketMEI Payment Service is running"}
