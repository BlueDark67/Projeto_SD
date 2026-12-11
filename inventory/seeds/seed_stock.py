"""Load Inventory stock from the Catalog API.

Only events without stock are created; --test-event-id resets that event
(its active reservations are deleted). Do not run two copies at once.
"""
import argparse
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def http_json(method: str, url: str, body: dict | None = None):
    request = Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, None


def seed(
    catalog_url: str,
    inventory_url: str,
    test_event_id: int | None = None,
    test_tickets: int = 20,
    request=http_json,
    *,
    min_tickets: int = 0,
) -> int:
    """Return the number of events whose stock was set."""

    def call(method, url, body=None, expected=(200,)):
        status, data = request(method, url, body)
        if status not in expected:
            raise RuntimeError(f"{method} {url} returned HTTP {status}")
        return status, data

    def set_stock(event_id, total_tickets):
        call("POST", f"{inventory_url}/inventory/stock", {
            "event_id": event_id, "total_tickets": total_tickets,
        })

    _, events = call("GET", f"{catalog_url}/events")
    count = 0
    for event in events:
        if event["id"] == test_event_id:
            continue
        status, _ = call("GET", f"{inventory_url}/inventory/{event['id']}", expected=(200, 404))
        if status == 404:
            set_stock(event["id"], max(event["total_tickets"], min_tickets))
            count += 1
    if test_event_id is not None:
        set_stock(test_event_id, test_tickets)
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-url", default=os.getenv("CATALOG_URL", "http://127.0.0.1:8001"))
    parser.add_argument(
        "--inventory-url", default=os.getenv("INVENTORY_URL", "http://127.0.0.1:8005"),
    )
    parser.add_argument("--test-event-id", type=int, help="reset this event for the k6 test")
    parser.add_argument("--test-tickets", type=int, default=20)
    parser.add_argument(
        "--min-tickets", type=int, default=0,
        help="minimum stock for newly seeded events in a load-test environment",
    )
    args = parser.parse_args()
    if args.min_tickets < 0:
        parser.error("--min-tickets must be non-negative")
    count = seed(
        args.catalog_url, args.inventory_url, args.test_event_id, args.test_tickets,
        min_tickets=args.min_tickets,
    )
    print(f"Stock set for {count} events")


if __name__ == "__main__":
    main()
