from fastapi import FastAPI
from controllers.events_controller import router as events_router

app = FastAPI(title="TicketMEI API Gateway")

app.include_router(events_router)

@app.get("/")
def home():
    return {"message": "TicketMEI API Gateway is running"}