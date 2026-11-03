
from fastapi import FastAPI

app = FastAPI(title="TicketMEI Order Service")


@app.get("/")
def home():
    return {"message": "TicketMEI Order Service is running"}
