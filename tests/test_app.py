import pytest
from fastapi.testclient import TestClient

from elforecast.app import create_app


@pytest.fixture
def client(replayed) -> TestClient:
    return TestClient(create_app(replayed[0]))


def test_page_and_state(client):
    page = client.get("/")
    assert page.status_code == 200 and "Swedish electricity forecast" in page.text
    state = client.get("/api/state").json()
    assert set(state["targets"]) == {"price", "consumption"}
    assert state["zones"] == ["SE1", "SE2", "SE3", "SE4"]


def test_forecast_endpoint_returns_one_delivery_day(client):
    body = client.get("/api/forecast", params={"target": "consumption", "zone": "SE4"}).json()
    assert body["delivery_day"] == "2024-07-29" and body["on_time"] is True
    assert body["unit"] == "MWh/h" and len(body["hours"]) == 24
    assert all(hour["low"] <= hour["median"] <= hour["high"] for hour in body["hours"])
    assert body["hours"][0]["start_utc"] == "2024-07-28T22:00:00Z"


def test_unknown_zone_is_not_found(client):
    assert client.get("/api/forecast", params={"zone": "NO1"}).status_code == 404


def test_health_names_the_champions(client):
    body = client.get("/health").json()
    assert body["champions"]["price"].startswith("price-202407")


def test_no_state_yet_is_reported_as_unavailable(settings):
    assert TestClient(create_app(settings)).get("/api/state").status_code == 503
