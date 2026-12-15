"""Admission control for the isolated k6 burst. Run with one Uvicorn worker."""
import asyncio
import os

import httpx
from fastapi import Request

from main import app


async def configure_payment(rate):
    async with httpx.AsyncClient() as client:
        response = await client.post(
            os.environ["PAYMENT_URL"] + "/payments/configure-faults",
            json={"error_rate": rate, "delay_seconds": 0},
        )
        response.raise_for_status()


@app.post("/test/burst")
async def prepare_burst(tickets: int, failures: int):
    await configure_payment(1)
    app.state.slots = asyncio.Semaphore(tickets)
    app.state.remaining = failures
    app.state.active = 0
    app.state.recovered = asyncio.Event()
    return {"ready": True}


@app.middleware("http")
async def admit_checkout(request: Request, call_next):
    if request.method != "POST" or request.url.path != "/orders":
        return await call_next(request)

    # Keep a slot through release. Only restore Payment once all outstanding
    # failures have finished, so the final buyers can use all the tickets.
    state = app.state
    async with state.slots:
        if state.remaining == 0:
            await state.recovered.wait()
            return await call_next(request)

        state.remaining -= 1
        state.active += 1
        try:
            return await call_next(request)
        finally:
            state.active -= 1
            if state.remaining == 0 and state.active == 0:
                await configure_payment(0)
                state.recovered.set()
