from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from main import app
from services import catalog_service


EVENT = {
    "id": 1,
    "name": "Concerto de Lisboa",
    "venue_type": "Auditório",
    "venue": "Auditório Municipal",
    "description": "Concerto de apresentação",
    "city": "Lisboa",
    "date": "2026-12-01T20:00:00+00:00",
    "base_price": "25.50",
    "total_tickets": 100,
}


@pytest.fixture
def catalog_http(monkeypatch):
    respond = Mock(return_value=httpx.Response(200, json=EVENT))
    async_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        catalog_service.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=transport, **kwargs),
    )
    monkeypatch.setattr(catalog_service, "CATALOG_URL", "http://catalog:8001")
    return respond


@pytest.fixture
def client(catalog_http):
    with TestClient(app) as test_client:
        yield test_client


def test_event_detail_is_forwarded_without_changing_payload(client, catalog_http):
    response = client.get("/events/1")

    assert response.status_code == 200
    assert response.json() == EVENT
    catalog_http.assert_called_once()
    request = catalog_http.call_args.args[0]
    assert request.method == "GET"
    assert str(request.url) == "http://catalog:8001/events/1"
    assert all(value == 5.0 for value in request.extensions["timeout"].values())


@pytest.mark.parametrize("event_id", ["0", "-1", "abc", "1.5"])
def test_invalid_event_id_does_not_call_catalog(client, catalog_http, event_id):
    response = client.get(f"/events/{event_id}")

    assert response.status_code == 422
    catalog_http.assert_not_called()


@pytest.mark.parametrize(
    ("catalog_status", "gateway_status", "detail"),
    [
        (404, 404, "Event not found"),
        (400, 502, "Catalog returned an error"),
        (422, 502, "Catalog returned an error"),
        (500, 502, "Catalog returned an error"),
        (503, 502, "Catalog returned an error"),
    ],
)
def test_catalog_http_errors_are_translated(
    client, catalog_http, catalog_status, gateway_status, detail
):
    catalog_http.return_value = httpx.Response(
        catalog_status, json={"detail": "Upstream error"}
    )

    response = client.get("/events/1")

    assert response.status_code == gateway_status
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_catalog_connection_failure_returns_503(client, catalog_http, error):
    catalog_http.side_effect = error("Catalog unavailable")

    response = client.get("/events/1")

    assert response.status_code == 503
    assert response.json() == {"detail": "Catalog service unavailable"}


def test_event_listing_still_works(client, catalog_http):
    catalog_http.return_value = httpx.Response(200, json=[EVENT])

    response = client.get("/events")

    assert response.status_code == 200
    assert response.json() == [EVENT]
    assert str(catalog_http.call_args.args[0].url) == "http://catalog:8001/events"


def test_listing_refreshes_after_one_second(client, catalog_http, monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(catalog_service, "monotonic", clock)
    catalog_http.return_value = httpx.Response(200, json=[EVENT])
    assert client.get("/events").json() == [EVENT]
    catalog_http.return_value = httpx.Response(200, json=[])
    assert client.get("/events").json() == [EVENT]
    catalog_http.assert_called_once()
    clock.return_value = 101.0
    assert client.get("/events").json() == []
    assert catalog_http.call_count == 2


@pytest.mark.parametrize("response", [httpx.Response(500), httpx.Response(200, json={})])
def test_listing_does_not_cache_failures(client, catalog_http, response):
    catalog_http.side_effect = [response, httpx.Response(200, json=[EVENT])]
    assert client.get("/events").status_code == 502
    assert client.get("/events").json() == [EVENT]


def test_detail_metrics_group_different_event_ids(client, catalog_http):
    def detail_samples():
        return {
            sample.name: sample.value
            for family in text_string_to_metric_families(client.get("/metrics").text)
            for sample in family.samples
            if sample.labels.get("endpoint") == "/events/{event_id}"
            and sample.name in {
                "gateway_requests_total",
                "gateway_request_duration_seconds_count",
            }
            and sample.labels.get("http_status", "200") == "200"
        }

    before = detail_samples()
    assert client.get("/events/1").status_code == 200
    assert client.get("/events/2").status_code == 200
    after = detail_samples()

    for metric in (
        "gateway_requests_total",
        "gateway_request_duration_seconds_count",
    ):
        assert after[metric] == before.get(metric, 0) + 2

    metrics = client.get("/metrics").text
    assert 'endpoint="/events/1"' not in metrics
    assert 'endpoint="/events/2"' not in metrics
