import os

from fastapi import HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError


RATE_LIMIT_REQUESTS = int(
    os.getenv("RATE_LIMIT_REQUESTS", "5")
)

RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")
)


# Operacao atomica no Redis
LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])

if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end

local ttl = redis.call('TTL', KEYS[1])

return {current, ttl}
"""


async def enforce_rate_limit(request: Request) -> None:

    client_ip = (
        request.client.host
        if request.client
        else "unknown"
    )

    redis: Redis = request.app.state.redis

    try:
        count, ttl = await redis.eval(
            LIMIT_SCRIPT,
            1,
            f"ticketmei:orders:rate:{client_ip}",
            RATE_LIMIT_WINDOW_SECONDS
        )

    except RedisError as exc:
        raise HTTPException(
            status_code=503,
            detail="Rate limiter unavailable"
        ) from exc

    if count > RATE_LIMIT_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail="Too many orders. Please try again later.",
            headers={
                "Retry-After": str(max(1, ttl))
            }
        )
# TEST MANIFEST UPDATE JOB