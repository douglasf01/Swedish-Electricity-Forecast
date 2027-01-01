"""The lake against the SQLite service: same features, same record, same rules.

These tests start a local Spark session with Delta Lake. The first run downloads the Delta
Lake jars. Without PySpark, Delta Lake or Java they are skipped.
"""

from __future__ import annotations

import itertools
import json
import shutil
from datetime import date, datetime

import pandas as pd
import pytest

pytest.importorskip("pyspark")
pytest.importorskip("delta")
if shutil.which("java") is None:
    pytest.skip("Spark needs Java", allow_module_level=True)

from pyspark.sql import functions as F

from elforecast import model
from elforecast.config import LOAD_DELAY_DAYS, STOCKHOLM, TARGETS, Settings
from elforecast.features import FEATURES, build_frame, load_inputs
from elforecast.lake import features, pipeline, session, silver
from elforecast.lake.migrate import migrate
from elforecast.lake.store import LakeStore
from elforecast.lake.tables import Lake, instant, to_pandas
from elforecast.store import Store

from .synthetic import fill

pytestmark = pytest.mark.spark
numbers = itertools.count()


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    spark = session.local(tmp_path_factory.mktemp("warehouse"))
    yield spark
    spark.stop()


def new_lake() -> Lake:
    """Its own set of tables in the shared session."""
    return Lake(prefix=f"t{next(numbers)}_")


@pytest.fixture
def lake() -> Lake:
    return new_lake()


def silver_frames(spark, lake):
    return spark.table(lake.table("silver.obs")), spark.table(lake.table("silver.weather"))


def comparable(frame: pd.DataFrame) -> pd.DataFrame:
    """With the hour as seconds since 1970, so the resolution pandas chose does not matter."""
    frame = frame.copy()
    frame["ts"] = frame["ts"].map(lambda ts: int(ts.timestamp()))
    return frame


# Silver


def fetched(spark, rows):
    frame = spark.createDataFrame(
        rows, "series STRING, zone STRING, ts BIGINT, value DOUBLE, fetched_at BIGINT"
    )
    return frame.withColumn("ts", instant(F.col("ts"))).withColumn(
        "fetched_at", instant(F.col("fetched_at"))
    )


def test_silver_keeps_the_value_fetched_last_and_bronze_what_was_known_before(spark):
    hour = 1_720_000_800
    bronze = fetched(
        spark,
        [
            ("load_forecast", "SE3", hour, 9000.0, 100),
            ("load_forecast", "SE3", hour, 9400.0, 200),  # a revision, fetched later
            ("load_forecast", "SE3", hour, None, 300),  # a later fetch without a value
            ("load_forecast", "SE3", hour + 3600, 9100.0, 100),
        ],
    )
    newest = {row["ts"].timestamp(): row["value"] for row in silver.clean_market(bronze).collect()}
    assert newest == {hour: 9400.0, hour + 3600: 9100.0}
    before = silver.latest(bronze, silver.KEYS["market"], as_of=instant(150)).collect()
    assert sorted(row["value"] for row in before) == [9000.0, 9100.0]


def test_refreshing_silver_twice_changes_nothing_and_bronze_cannot_be_rewritten(spark, lake):
    store = LakeStore(spark, lake)
    index = pd.date_range("2024-07-01", periods=48, freq="h", tz="UTC")
    store.put_obs("price", "SE3", pd.Series(range(48), index=index, dtype=float))
    store.close()
    assert silver.refresh(spark, lake)["obs"] == {"updated": 0, "inserted": 48}
    assert silver.refresh(spark, lake)["obs"] == {"updated": 0, "inserted": 0}
    # A second fetch of the last day with other values.
    store.put_obs("price", "SE3", pd.Series(100.0, index=index[24:]))
    store.close()
    assert silver.refresh(spark, lake)["obs"] == {"updated": 24, "inserted": 0}
    assert spark.table(lake.table("bronze.market")).count() == 72
    assert store.obs("price")["SE3"].tolist() == [*map(float, range(24)), *[100.0] * 24]
    assert store.last_obs("price", "SE3") == index[-1]
    with pytest.raises(Exception, match="(?i)append"):
        spark.sql(f"DELETE FROM {lake.table('bronze.market')}")


# Features


@pytest.fixture(scope="module")
def both(spark, tmp_path_factory):
    """The same made-up data in a SQLite store and in a lake, with holes in it: missing hours, a
    load forecast of zero, and a live weather forecast that differs from the archived one."""
    folder = tmp_path_factory.mktemp("both")
    store = Store(folder / "elforecast.sqlite")
    fill(store, "2024-02-01", "2024-11-10")
    for statement in (
        "DELETE FROM obs WHERE series = 'price' AND zone = 'SE2' AND ts LIKE '2024-06-1_T0%'",
        "DELETE FROM obs WHERE series = 'consumption' AND zone = 'SE4' AND ts LIKE '2024-08-0_T1%'",
        "DELETE FROM obs WHERE series = 'load_forecast' AND zone = 'SE1' AND ts LIKE '2024-09-03%'",
        "UPDATE obs SET value = 0 WHERE series = 'load_forecast' AND ts LIKE '2024-05-05T1%'",
        "UPDATE obs SET value = -5 WHERE series = 'price' AND ts LIKE '2024-05-1_T12%'",
        "DELETE FROM weather WHERE point = 'goteborg' AND ts LIKE '2024-07-2%'",
        "DELETE FROM weather WHERE point = 'lulea' AND ts LIKE '2024-04-1_T0%'",
        "UPDATE weather SET temperature = temperature + 3 WHERE kind = 'live'",
        "UPDATE weather SET wind100 = NULL WHERE kind = 'live' AND ts LIKE '2024-11-05T0%'",
        "DELETE FROM weather WHERE kind = 'live' AND ts LIKE '2024-11-04T1%'",
    ):
        store.db.execute(statement)
    store.db.commit()
    lake = new_lake()
    moved = migrate(spark, lake, store.path, folder / "models", folder / "data")
    assert moved["bronze"]["obs"] == moved["silver"]["obs"]["inserted"] > 70_000
    return store, lake


@pytest.mark.parametrize("target", TARGETS)
def test_spark_builds_the_same_features_as_pandas(spark, both, target):
    store, lake = both
    # From before the 23-hour day in March to after the 25-hour day in October, with the live
    # weather forecast taking over for the last three days.
    start, end = date(2024, 3, 20), date(2024, 11, 5)
    live_from = pd.Timestamp(date(2024, 11, 3), tz=STOCKHOLM)
    inputs = load_inputs(store, "2024-01-01T00:00:00Z", live_from=live_from)
    expected = build_frame(inputs, target, start, end)

    obs, weather = silver_frames(spark, lake)
    features.write(features.build_frame(obs, weather, target, start, end, live_from), lake, target)
    actual = features.read(spark, lake, target)

    assert set(actual.columns) == set(expected.columns)
    assert len(expected) > 20_000 and expected[FEATURES[target]].isna().any().any()
    pd.testing.assert_frame_equal(
        comparable(actual[expected.columns]), comparable(expected), check_dtype=False, rtol=1e-9
    )


def test_the_check_step_passes_on_gold_and_fails_once_silver_has_moved_on(spark, both):
    _, source = both
    lake = new_lake()
    LakeStore(spark, lake)
    for name in ("silver.obs", "silver.weather"):
        spark.table(source.table(name)).write.format("delta").mode("append").saveAsTable(
            lake.table(name)
        )
    today = date(2024, 11, 4)
    written = pipeline.gold(spark, lake, today)
    checked = pipeline.check(spark, lake, today)
    assert {target: result["rows"] for target, result in checked.items()} == written
    assert all(result["largest_difference"] < 1e-9 for result in checked.values())
    # Gold is now older than silver, which the check must notice.
    spark.sql(
        f"UPDATE {lake.table('silver.obs')} SET value = value + 1 "
        "WHERE series = 'price' AND zone = 'SE3' AND ts = '2024-09-01T10:00:00Z'"
    )
    with pytest.raises(ValueError, match="price"):
        pipeline.check(spark, lake, today)


# An ordinary day, the 23-hour day in March and the 25-hour day in October.
@pytest.mark.parametrize("day", [date(2024, 7, 10), date(2024, 3, 31), date(2024, 10, 27)])
def test_spark_features_only_use_what_was_known_at_issue_time(spark, both, day):
    _, source = both
    lake = new_lake()
    LakeStore(spark, lake)
    for name in ("silver.obs", "silver.weather"):
        spark.table(source.table(name)).write.format("delta").mode("append").saveAsTable(
            lake.table(name)
        )

    def frames() -> dict[str, pd.DataFrame]:
        obs, weather = silver_frames(spark, lake)
        return {
            target: to_pandas(features.build_frame(obs, weather, target, day, day))
            for target in TARGETS
        }

    before = frames()
    # The forecast for `day` is issued the morning before. Prices are known to the end of the
    # issue day, consumption only to the end of the day before it.
    midnight = pd.Timestamp(day, tz=STOCKHOLM)
    for series, first_unknown in (
        ("price", midnight),
        ("consumption", midnight - pd.Timedelta(days=LOAD_DELAY_DAYS)),
    ):
        spark.sql(
            f"UPDATE {lake.table('silver.obs')} SET value = value * 7 + 1000 "
            f"WHERE series = '{series}' AND ts >= timestamp_seconds({int(first_unknown.timestamp())})"
        )
    after = frames()

    for target in TARGETS:
        columns = [*FEATURES[target], "ref", "naive"]
        order = ["zone", "ts"]
        pd.testing.assert_frame_equal(
            before[target].sort_values(order)[columns].reset_index(drop=True),
            after[target].sort_values(order)[columns].reset_index(drop=True),
        )
        hours = {date(2024, 3, 31): 23, date(2024, 10, 27): 25}.get(day, 24)
        assert len(before[target]) == 4 * hours
        assert not before[target]["y"].equals(after[target]["y"])


# The record


def forecast_rows(value: float) -> list[tuple]:
    return [
        (
            "price-1",
            "champion",
            "price",
            zone,
            f"2024-07-10T{hour:02d}:00:00Z",
            "2024-07-10",
            "2024-07-09T08:00:00Z",
            0,
            value - 5,
            value,
            value + 5,
            None if hour == 0 else value,
        )
        for zone in ("SE3", "SE4")
        for hour in range(3)
    ]


def test_a_stored_forecast_or_score_is_never_replaced(spark, lake):
    store = LakeStore(spark, lake)
    assert store.put_forecasts(forecast_rows(40.0)) == 6
    assert store.put_forecasts(forecast_rows(99.0)) == 0
    forecasts = store.forecasts("price", since_date="2024-07-10", model_id="price-1")
    assert forecasts["q_mid"].eq(40.0).all() and forecasts["late"].eq(0).all()
    assert forecasts["naive"].isna().sum() == 2
    assert forecasts["ts"].min() == pd.Timestamp("2024-07-10T00:00:00Z")
    assert set(forecasts["target_date"]) == {"2024-07-10"}
    assert set(forecasts["issued_at"]) == {"2024-07-09T08:00:00Z"}
    assert store.forecasts("price", since_date="2024-07-11").empty

    assert len(store.unscored()) == 2
    score = ("price-1", "champion", "price", "SE3", "2024-07-10", 24, 5.0, 8.0, 2.0, 0.9, 30.0)
    store.put_score((*score, "2024-07-11T08:00:00Z"))
    store.put_score((*score[:6], 50.0, float("nan"), *score[8:], "2024-07-12T08:00:00Z"))
    scores = store.scores("price")
    assert len(scores) == 1 and scores["mae"].iloc[0] == 5.0
    assert scores["scored_at"].iloc[0] == "2024-07-11T08:00:00Z"
    assert store.unscored()["zone"].tolist() == ["SE4"]


def test_models_change_role_and_events_come_newest_first(spark, lake):
    store = LakeStore(spark, lake)
    store.add_model("price-1", "price", "champion", "2024-07-01", 100, {"a": 1})
    store.add_model("price-2", "price", "challenger", "2024-07-08", 110, {})
    assert store.model_with_role("price", "champion")["model_id"] == "price-1"
    assert store.model_with_role("consumption", "champion") is None
    store.set_role("price-1", "retired")
    store.set_role("price-2", "champion")
    champion = store.model_with_role("price", "champion")
    assert champion["model_id"] == "price-2" and champion["trained_through"] == "2024-07-08"
    assert champion["n_rows"] == 110
    assert {row["model_id"]: row["role"] for row in store.models()}["price-1"] == "retired"

    store.add_event("trained", "price", {"model": "price-1"})
    store.add_event("alert", None, {"check": "inputs"})
    store.close()
    store.add_event("promoted", "price", {"days": 5})
    events = store.events(2)
    assert [event["kind"] for event in events] == ["promoted", "alert"]
    assert events[0]["days"] == 5 and events[1]["target"] is None


# The daily run


def test_the_daily_run_on_the_lake_keeps_the_same_record_as_on_sqlite(spark, replayed, tmp_path):
    """Three mornings, 20 to 22 July 2024, from a lake that was carried over from the same
    made-up data. The second morning scores the first and starts a challenger."""
    sqlite_settings, summaries = replayed
    lake = new_lake()
    source = Store(tmp_path / "source.sqlite")
    fill(source, "2024-03-01", "2024-08-15")
    source.close()
    settings = Settings(
        data_dir=tmp_path / "data", storage="local", backtest_path=tmp_path / "none.json"
    )
    migrate(spark, lake, source.path, tmp_path / "no-models", settings.data_dir)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(model, "ROUNDS", 40)
        patch.setattr(model, "THREADS", 2)
        ours = [
            pipeline.run(
                spark,
                lake,
                settings,
                publish=tmp_path / "publish",
                now=datetime(2024, 7, day, 10, 0, tzinfo=STOCKHOLM),
                fetch=None,
            )
            for day in (20, 21, 22)
        ]
    assert ours == summaries[:3]

    keys = ["model_id", "zone", "ts"]
    theirs = Store(sqlite_settings.db_path)
    store = LakeStore(spark, lake)
    for target in TARGETS:
        expected = theirs.forecasts(target)
        expected = expected[expected["target_date"] <= "2024-07-23"]
        actual = store.forecasts(target)
        assert len(actual) == len(expected) == 96 * 5
        pd.testing.assert_frame_equal(
            comparable(actual).sort_values(keys).reset_index(drop=True).drop(columns="issued_at"),
            comparable(expected).sort_values(keys).reset_index(drop=True).drop(columns="issued_at"),
            check_dtype=False,
            rtol=1e-6,
        )
        columns = ["model_id", "zone", "target_date", "hours", "mae", "mae_naive", "pinball"]
        scored = theirs.scores(target)
        scored = scored[scored["target_date"] <= "2024-07-22"]
        pd.testing.assert_frame_equal(
            store.scores(target).sort_values(columns[:3])[columns].reset_index(drop=True),
            scored.sort_values(columns[:3])[columns].reset_index(drop=True),
            check_dtype=False,
            rtol=1e-6,
        )
    published = json.loads((tmp_path / "publish" / "state.json").read_text())
    assert published["targets"]["price"]["record"]["days"] == 2
    kept = {path.name for path in settings.model_dir.iterdir()}
    assert kept == {row["model_id"] for row in store.models()}
