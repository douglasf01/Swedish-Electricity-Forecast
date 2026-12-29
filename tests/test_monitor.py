import pandas as pd
import pytest

from elforecast import monitor
from elforecast.store import Store, iso


def add_forecast(store: Store, model_id: str, day: str, late: int = 0, offset: float = 0.0) -> None:
    hours = pd.date_range(f"{day}T00:00:00Z", periods=24, freq="h")
    actual = store.obs("price", iso(hours[0]))["SE3"]
    store.put_forecasts(
        (
            model_id,
            "champion",
            "price",
            "SE3",
            iso(ts),
            day,
            iso(hours[0]),
            late,
            actual[ts] - 5 + offset,
            actual[ts] + offset,
            actual[ts] + 5 + offset,
            actual[ts] + 10,
        )
        for ts in hours
    )


def test_scores_are_written_once_and_never_change(store):
    add_forecast(store, "m1", "2024-07-10", offset=2.0)
    assert monitor.score_pending(store) == 1
    first = store.scores("price")
    assert first["mae"].iloc[0] == pytest.approx(2.0)
    assert first["mae_naive"].iloc[0] == pytest.approx(10.0)
    assert first["covered"].iloc[0] == 1.0

    # A later correction of the outcomes must not move the stored score.
    store.db.execute("UPDATE obs SET value = value + 50 WHERE series = 'price'")
    store.db.commit()
    assert monitor.score_pending(store) == 0
    pd.testing.assert_frame_equal(store.scores("price"), first)


def test_a_day_is_not_scored_before_all_its_outcomes_are_in(store):
    add_forecast(store, "m1", "2024-07-10")
    store.db.execute("DELETE FROM obs WHERE series = 'price' AND ts = '2024-07-10T23:00:00Z'")
    store.db.commit()
    assert monitor.score_pending(store) == 0


def test_late_forecasts_are_never_scored(store):
    add_forecast(store, "m1", "2024-07-10", late=1)
    assert monitor.score_pending(store) == 0
    assert store.scores("price").empty


def test_outside_range_counts_per_zone():
    frame = pd.DataFrame({"zone": ["SE1", "SE1", "SE4", "SE4"], "temp": [0.0, 30.0, 0.0, 30.0]})
    ranges = {"temp": {"SE1": [-5.0, 20.0], "SE4": [-5.0, 35.0]}}
    assert monitor.outside_range(frame, ranges) == {"temp": 0.25}
    assert monitor.input_check(frame, ranges)["status"] == "ok"

    narrow = {"temp": {"SE1": [-5.0, 20.0], "SE4": [-5.0, 20.0]}}
    check = monitor.input_check(frame, narrow)
    assert check["status"] == "alert" and check["value"] == 0.5


def score_rows(
    model_id: str,
    role: str,
    days: int,
    mae: float,
    naive: float = 10.0,
    pinball: float = 1.0,
    covered: float = 0.9,
    start: str = "2024-07-01",
) -> pd.DataFrame:
    dates = pd.date_range(start, periods=days).strftime("%Y-%m-%d")
    return pd.DataFrame(
        {
            "model_id": model_id,
            "role": role,
            "target": "price",
            "zone": "SE3",
            "target_date": dates,
            "hours": 24,
            "mae": mae,
            "mae_naive": naive,
            "pinball": pinball,
            "covered": covered,
            "width": 20.0,
        }
    )


def statuses(scores: pd.DataFrame) -> dict[str, str]:
    return {check["name"]: check["status"] for check in monitor.error_checks(scores)}


def test_error_checks_wait_for_a_week_of_scores():
    assert set(statuses(score_rows("m1", "champion", 6, 5.0)).values()) == {"waiting"}


def test_error_checks_pass_on_a_steady_record():
    assert statuses(score_rows("m1", "champion", 40, 5.0)) == {
        "against naive": "ok",
        "error level": "ok",
        "intervals": "ok",
    }


def test_error_checks_alert_when_the_last_week_is_worse():
    steady = score_rows("m1", "champion", 33, 5.0)
    bad = score_rows("m1", "champion", 7, 12.0, covered=0.6, start="2024-08-03")
    result = statuses(pd.concat([steady, bad]))
    assert result == {"against naive": "alert", "error level": "alert", "intervals": "alert"}


def test_checks_only_look_at_champion_forecasts():
    champion = score_rows("m1", "champion", 40, 5.0)
    shadow = score_rows("m2", "challenger", 40, 50.0, covered=0.1)
    assert statuses(pd.concat([champion, shadow]))["against naive"] == "ok"


def test_compare_uses_the_days_both_models_were_scored():
    champion = score_rows("m1", "champion", 10, 5.0, pinball=2.0)
    challenger = score_rows("m2", "challenger", 4, 5.0, pinball=1.5, start="2024-07-07")
    result = monitor.compare(pd.concat([champion, challenger]), "m1", "m2")
    assert result == {"days": 4, "champion": 2.0, "challenger": 1.5}
    assert monitor.compare(champion, "m1", "m2")["days"] == 0


def test_a_late_load_forecast_raises_an_alert():
    there = pd.DataFrame({"operator": [9000.0] * 24})
    assert monitor.load_forecast_check(there)["status"] == "ok"
    late = pd.DataFrame({"operator": [9000.0] * 12 + [None] * 12})
    check = monitor.load_forecast_check(late)
    assert check["status"] == "alert" and check["value"] == 0.5
    assert monitor.load_forecast_check(late.iloc[:0])["status"] == "waiting"
