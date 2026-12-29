from datetime import date

import httpx
import pandas as pd
import pytest

from elforecast import ingest
from elforecast.config import POINTS, ZONES, load_dotenv
from elforecast.ingest import entsoe, market, weather
from elforecast.store import Store

NAMESPACE = "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"


def document(*series: str) -> str:
    return f'<Publication_MarketDocument xmlns="{NAMESPACE}">{"".join(series)}</Publication_MarketDocument>'


def time_series(
    start: str, end: str, resolution: str, points: dict[int, float], curve="A03"
) -> str:
    rows = "".join(
        f"<Point><position>{position}</position><price.amount>{value}</price.amount></Point>"
        for position, value in points.items()
    )
    return (
        f"<TimeSeries><mRID>1</mRID><curveType>{curve}</curveType><Period>"
        f"<timeInterval><start>{start}</start><end>{end}</end></timeInterval>"
        f"<resolution>{resolution}</resolution>{rows}</Period></TimeSeries>"
    )


def test_a_left_out_point_repeats_the_one_before():
    # Two hours in quarter hours, where only the changes of value are sent.
    xml = document(
        time_series("2026-12-27T23:00Z", "2026-12-28T01:00Z", "PT15M", {1: 10.0, 3: 20.0, 8: 60.0})
    )
    (block,) = entsoe.parse(xml)
    assert block.minutes == 15 and block.attributes["curveType"] == "A03"
    assert list(block.values) == [10.0, 10.0, 20.0, 20.0, 20.0, 20.0, 20.0, 60.0]
    hourly = entsoe.hourly_mean([block])
    assert list(hourly.index) == list(pd.date_range("2026-12-27T23:00Z", periods=2, freq="h"))
    assert list(hourly) == [15.0, 30.0]


def test_a_left_out_point_is_a_gap_when_every_point_should_be_sent():
    xml = document(
        time_series(
            "2026-12-27T23:00Z",
            "2026-12-28T01:00Z",
            "PT15M",
            {1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0, 5: 5.0},
            "A01",
        )
    )
    hourly = entsoe.hourly_mean(entsoe.parse(xml))
    # The second hour has one quarter of four, so it is dropped.
    assert list(hourly) == [2.5]


def test_the_finer_resolution_wins_where_two_cover_the_same_hour():
    xml = document(
        time_series("2025-09-30T22:00Z", "2025-10-01T00:00Z", "PT60M", {1: 50.0, 2: 70.0}),
        time_series(
            "2025-09-30T23:00Z", "2025-10-01T00:00Z", "PT15M", {1: 0.0, 2: 10.0, 3: 20.0, 4: 30.0}
        ),
    )
    hourly = entsoe.hourly_mean(entsoe.parse(xml))
    assert list(hourly) == [50.0, 15.0]


def test_a_25_hour_day_keeps_every_hour():
    points = {position: float(position) for position in range(1, 101)}
    xml = document(time_series("2026-10-24T22:00Z", "2026-10-25T23:00Z", "PT15M", points, "A01"))
    hourly = entsoe.hourly_mean(entsoe.parse(xml))
    assert len(hourly) == 25
    assert hourly.index[0] == pd.Timestamp("2026-10-24T22:00Z")
    assert hourly.iloc[0] == pytest.approx(2.5)


def test_an_answer_without_data_gives_no_blocks_and_a_refusal_is_raised():
    def acknowledgement(text: str) -> str:
        return (
            '<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-1:'
            f'acknowledgementdocument:7:0"><Reason><code>999</code><text>{text}</text></Reason>'
            "</Acknowledgement_MarketDocument>"
        )

    assert entsoe.parse(acknowledgement("No matching data found for Data item")) == []
    with pytest.raises(RuntimeError, match="refused"):
        entsoe.parse(acknowledgement("Unauthorized"))


def test_the_token_never_appears_in_an_error(monkeypatch):
    secret = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setenv(entsoe.TOKEN_VARIABLE, secret)
    monkeypatch.setattr(entsoe.time, "sleep", lambda seconds: None)

    def failing_get(url, params, **kwargs):
        request = httpx.Request("GET", url, params=params)
        raise httpx.ConnectTimeout(f"timed out: {request.url}", request=request)

    monkeypatch.setattr(entsoe.httpx, "get", failing_get)
    with pytest.raises(RuntimeError) as raised:
        entsoe.get({"documentType": "A44"}, tries=2)
    assert secret not in str(raised.value)
    assert "<token>" in str(raised.value) and "documentType=A44" in str(raised.value)


def test_a_missing_token_is_reported_by_name(monkeypatch):
    monkeypatch.delenv(entsoe.TOKEN_VARIABLE, raising=False)
    with pytest.raises(entsoe.MissingToken, match="ENTSO"):
        entsoe.token()


def test_dotenv_fills_only_what_is_not_set(tmp_path, monkeypatch):
    monkeypatch.setenv("ALREADY_SET", "kept")
    monkeypatch.delenv("FROM_FILE", raising=False)
    path = tmp_path / ".env"
    path.write_text('# a comment\nFROM_FILE="abc"\nALREADY_SET=changed\n')
    load_dotenv(path)
    import os

    assert os.environ["FROM_FILE"] == "abc" and os.environ["ALREADY_SET"] == "kept"
    monkeypatch.delenv("FROM_FILE")


def test_weather_answer_has_one_frame_per_point():
    hourly = {"time": ["2026-12-17T00:00", "2026-12-17T01:00"]}
    for variable in weather.VARIABLES.values():
        hourly[f"{variable}_previous_day2"] = [1.0, None]
    frames = weather.parse([{"hourly": hourly}] * len(POINTS), "_previous_day2")
    assert list(frames) == list(POINTS)
    frame = frames["stockholm"]
    assert list(frame.columns) == ["temperature", "wind10", "wind100", "radiation"]
    assert frame.index[0] == pd.Timestamp("2026-12-17T00:00Z")
    assert frame["temperature"].isna().tolist() == [False, True]


def test_only_whole_days_of_load_are_kept():
    hours = pd.date_range("2026-12-13T00:00Z", "2026-12-17T23:00Z", freq="h")
    kept = market.known(pd.Series(1.0, index=hours), date(2026, 12, 17))
    # On the 17th the 16th is the newest whole day. It ends at 23:00 UTC in winter.
    assert kept.index.max() == pd.Timestamp("2026-12-16T22:00Z")


def test_an_update_asks_for_the_last_days_again_and_for_tomorrow(tmp_path, monkeypatch):
    asked = []

    def fake_fetch(params, start, end):
        asked.append((params["documentType"], params.get("processType"), start, end))
        return []

    monkeypatch.setattr(market.entsoe, "fetch", fake_fetch)
    store = Store(tmp_path / "db.sqlite")
    stored = pd.Series([1.0], index=pd.to_datetime(["2026-12-16T22:00Z"]))
    for series in market.SERIES:
        for zone in ZONES:
            store.put_obs(series.name, zone, stored)
    market.update(store, date(2026, 12, 17))
    assert len(asked) == 12  # three series in four zones
    for_zone = {(kind, process): (start, end) for kind, process, start, end in asked}
    # Prices and the load forecast are published for tomorrow, the load only for the past.
    assert for_zone[("A44", None)] == (date(2026, 12, 6), date(2026, 12, 20))
    assert for_zone[("A65", "A01")] == (date(2026, 12, 6), date(2026, 12, 20))
    assert for_zone[("A65", "A16")] == (date(2026, 12, 6), date(2026, 12, 19))


def test_an_empty_store_gets_the_whole_history(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ingest, "backfill", lambda store, today: calls.append("backfill") or {})
    monkeypatch.setattr(ingest, "update", lambda store, today: calls.append("update") or {})
    store = Store(tmp_path / "db.sqlite")
    ingest.sync(store, date(2026, 12, 17))
    store.put_obs("price", "SE3", pd.Series([1.0], index=pd.to_datetime(["2026-12-17T00:00Z"])))
    ingest.sync(store, date(2026, 12, 17))
    assert calls == ["backfill", "update"]
