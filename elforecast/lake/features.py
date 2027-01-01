"""Silver to gold: the features of `elforecast.features.build_frame`, in PySpark.

The rules are the same. A forecast for delivery day D+1 is issued in the morning of day D, when
prices are known to the end of day D and consumption to the end of day D-1, and every lagged
value that falls later is blanked. A test builds both versions from the same data and requires
them to agree.

How the pandas steps are written here:

- The frame starts from a full grid of hours for every zone, with the data joined onto it. On a
  full grid, a shift by n rows is a shift by n hours, so `lag` over the hours of a zone is the
  pandas `shift`, also where the data has gaps.
- A statistic per Swedish calendar day is a `groupBy` on the day and is joined back by the day
  it is wanted for.
- A rolling mean is a window of rows over the hours or the days of a zone.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

import pandas as pd
from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from ..config import POINTS, STOCKHOLM, ZONE_POINTS, ZONES
from ..features import FEATURES, KNOWN_LAG_DAYS, PRICE_SCALE, RECENT_HOURS, SWEDISH_POINTS
from ..holidays import is_holiday
from .tables import Lake, day_text, instant, seconds, to_pandas, utc_index

ZONE = "Europe/Stockholm"
assert str(STOCKHOLM) == ZONE
# Hours of history before the first wanted day, enough for every lag and rolling mean.
HISTORY_DAYS = 22
FULL_DAY = 23
GERMANY = "north_germany"
assert GERMANY in POINTS

KNOWN_PRICE = KNOWN_LAG_DAYS["price"]
KNOWN_LOAD = KNOWN_LAG_DAYS["consumption"]


def price_scale(value: Column) -> Column:
    return F.asinh(value / F.lit(PRICE_SCALE))


def _day(ts: Column) -> Column:
    """The Swedish calendar day of an hour. The session time zone is UTC."""
    return F.to_date(F.from_utc_timestamp(ts, ZONE))


def _mean_if(values: Column, condition: Column) -> Column:
    return F.avg(F.when(condition, values))


def _grid(spark: SparkSession, start: date, end: date) -> tuple[DataFrame, int]:
    """Every hour from 22 days before `start` to the end of `end`, Swedish days, for every
    zone. Returns the grid and the first wanted hour in seconds since 1970."""
    first = pd.Timestamp(start, tz=STOCKHOLM).tz_convert("UTC")
    last = pd.Timestamp(end + timedelta(days=1), tz=STOCKHOLM).tz_convert("UTC")
    history_start = first - pd.Timedelta(days=HISTORY_DAYS)
    hours = int((last - history_start) / pd.Timedelta(hours=1))
    begin = int(history_start.timestamp())
    local = F.from_utc_timestamp("ts", ZONE)
    day_of_year = F.dayofyear("local")
    earliest = start - timedelta(days=HISTORY_DAYS + 1)
    calendar = (earliest + timedelta(days=i) for i in range((end - earliest).days + 2))
    holidays = [day for day in calendar if is_holiday(day)]
    grid = (
        spark.range(hours)
        .select(instant(F.lit(begin) + F.col("id") * 3600).alias("ts"))
        .withColumn("local", local)
        .select(
            "ts",
            F.to_date("local").alias("day"),
            F.hour("local").alias("hour"),
            F.weekday("local").alias("weekday"),
            F.to_date("local").isin(holidays).cast("int").alias("holiday"),
            F.sin(F.lit(2 * math.pi) * day_of_year / F.lit(365.25)).alias("doy_sin"),
            F.cos(F.lit(2 * math.pi) * day_of_year / F.lit(365.25)).alias("doy_cos"),
        )
    )
    zones = spark.createDataFrame(
        [(zone, code) for code, zone in enumerate(ZONES)], "zone STRING, zone_code INT"
    )
    return grid.crossJoin(F.broadcast(zones)), int(first.timestamp())


def _weather(weather: DataFrame, live_from: pd.Timestamp | None) -> tuple[DataFrame, DataFrame]:
    """The weather forecast per zone and hour, and the national figures per hour. From
    `live_from` on, the live forecast replaces the archived one."""
    archived = F.col("kind") == "day2"
    if live_from is None:
        rows = weather.where(archived)
    else:
        switch = instant(int(live_from.timestamp()))
        rows = weather.where(
            (archived & (F.col("ts") < switch))
            | ((F.col("kind") == "live") & (F.col("ts") >= switch))
        )
    spark = weather.sparkSession
    points = spark.createDataFrame(
        [(zone, point) for zone, zone_points in ZONE_POINTS.items() for point in zone_points],
        "zone STRING, point STRING",
    )
    by_zone = (
        rows.join(F.broadcast(points), "point")
        .groupBy("zone", "ts")
        .agg(
            F.avg("temperature").alias("temp"),
            F.avg("wind100").alias("wind100"),
            F.avg("radiation").alias("radiation"),
        )
    )
    swedish, german = F.col("point").isin(SWEDISH_POINTS), F.col("point") == GERMANY
    national = rows.groupBy("ts").agg(
        _mean_if(F.col("temperature"), swedish).alias("se_temp"),
        _mean_if(F.col("wind100"), swedish).alias("se_wind100"),
        _mean_if(F.col("wind100"), german).alias("de_wind100"),
        _mean_if(F.col("radiation"), german).alias("de_radiation"),
    )
    return by_zone, national


def _market(obs: DataFrame) -> tuple[DataFrame, DataFrame]:
    """Price, consumption and load forecast per zone and hour, and the mean price of the zones
    per hour."""
    rows = obs.where(F.col("zone").isin(list(ZONES)))

    def value(series: str) -> Column:
        return F.max(F.when(F.col("series") == series, F.col("value")))

    by_zone = rows.groupBy("zone", "ts").agg(
        value("price").alias("price"),
        value("consumption").alias("consumption"),
        value("load_forecast").alias("load_forecast"),
    )
    # A forecast of zero or less is a fault in the source, and the features take its logarithm.
    by_zone = by_zone.withColumn(
        "load_forecast", F.when(F.col("load_forecast") > 0, F.col("load_forecast"))
    )
    all_zones = by_zone.groupBy("ts").agg(F.avg("price").alias("price_all"))
    return by_zone, all_zones


def _daily(column: str, how) -> Column:
    """A statistic over a calendar day, blank for a day with fewer than 23 known hours."""
    return F.when(F.count(column) >= FULL_DAY, how(column))


def _rolling_week(column: str, days: Window) -> Column:
    """The mean of the last seven days, that day included, if at least four are known."""
    return F.when(F.count(column).over(days) >= 4, F.avg(column).over(days))


def _from_day(daily: DataFrame, days_back: int, columns: dict[str, str]) -> DataFrame:
    """Daily figures renamed and keyed by the day they are used for, `days_back` days later."""
    keys = [c for c in ("zone",) if c in daily.columns]
    return daily.select(
        *keys,
        F.date_add("day", days_back).alias("day"),
        *(F.col(source).alias(name) for source, name in columns.items()),
    )


def build_frame(
    obs: DataFrame,
    weather: DataFrame,
    target: str,
    start: date,
    end: date,
    live_from: pd.Timestamp | None = None,
) -> DataFrame:
    """One row per zone and hour for the delivery days from start to end, both included.

    `obs` and `weather` have the columns of silver.obs and silver.weather.
    """
    spark = obs.sparkSession
    grid, first = _grid(spark, start, end)
    market, all_zones = _market(obs)
    zone_weather, national = _weather(weather, live_from)
    base = (
        grid.join(market, ["zone", "ts"], "left")
        .join(all_zones, "ts", "left")
        .join(zone_weather, ["zone", "ts"], "left")
        .join(national, "ts", "left")
    )

    hours = Window.partitionBy("zone").orderBy("ts")

    def shift(column: str | Column, n: int) -> Column:
        return F.lag(column, n).over(hours)

    def lag(column: str, n: int, known_lag_days: int) -> Column:
        """The value n hours earlier, blanked where that hour was not yet known at issue time."""
        source_day = _day(F.col("ts") - F.expr(f"INTERVAL {n} HOURS"))
        return F.when(source_day <= F.date_sub("day", known_lag_days), shift(column, n))

    # The price model also gets the weather as a change from the issue day's mean.
    weather_days = (
        base.where(F.col("zone") == next(iter(ZONES)))
        .groupBy("day")
        .agg(
            _daily("se_wind100", F.avg).alias("se_wind100"),
            _daily("de_wind100", F.avg).alias("de_wind100"),
            _daily("se_temp", F.avg).alias("se_temp"),
        )
    )
    issue_day_weather = _from_day(
        weather_days,
        1,
        {"se_wind100": "se_wind_day", "de_wind100": "de_wind_day", "se_temp": "se_temp_day"},
    )

    day_rows = Window.partitionBy("zone").orderBy("day").rowsBetween(-6, 0)
    last_24 = Window.partitionBy("zone").orderBy("ts").rowsBetween(-23, 0)
    frame = (
        base.join(F.broadcast(issue_day_weather), "day", "left")
        .withColumn(
            "temp_roll24", F.when(F.count("temp").over(last_24) >= 12, F.avg("temp").over(last_24))
        )
        .withColumn("se_wind_change", F.col("se_wind100") - F.col("se_wind_day"))
        .withColumn("de_wind_change", F.col("de_wind100") - F.col("de_wind_day"))
        .withColumn("se_temp_change", F.col("se_temp") - F.col("se_temp_day"))
        .withColumn("c_recent", lag("consumption", RECENT_HOURS, KNOWN_LOAD))
        .withColumn("c_lag7d", lag("consumption", 168, KNOWN_LOAD))
    )

    if target == "price":
        days = (
            base.groupBy("zone", "day")
            .agg(
                _daily("price", F.avg).alias("mean"),
                _daily("price", F.min).alias("low"),
                _daily("price", F.max).alias("high"),
            )
            .withColumn("week", _rolling_week("mean", day_rows))
        )
        issue_day = _from_day(
            days,
            KNOWN_PRICE,
            {"mean": "p_day_mean", "low": "p_day_low", "high": "p_day_high", "week": "p_week"},
        )
        frame = (
            frame.join(issue_day, ["zone", "day"], "left")
            # The reference level. Without it (a missing day) the forecast is not relative.
            .withColumn("ref", F.coalesce(price_scale(F.col("p_day_mean")), F.lit(0.0)))
            .withColumn("naive", lag("price", 24, KNOWN_PRICE))
            .withColumn("naive_week", lag("price", 168, KNOWN_PRICE))
        )
        relative = {
            "p_lag1d_rel": F.col("naive"),
            "p_lag2d_rel": lag("price", 48, KNOWN_PRICE),
            "p_lag7d_rel": F.col("naive_week"),
            "p_all_lag1d_rel": lag("price_all", 24, KNOWN_PRICE),
            "p_day_min_rel": F.col("p_day_low"),
            "p_day_max_rel": F.col("p_day_high"),
            "p_week_mean_rel": F.col("p_week"),
        }
        for name, value in relative.items():
            frame = frame.withColumn(name, price_scale(value) - F.col("ref"))
        frame = frame.withColumn("y", F.col("price"))
        extra = ["naive", "naive_week"]
    else:
        days = (
            base.groupBy("zone", "day")
            .agg(
                _daily("consumption", F.avg).alias("mean"),
                _daily("load_forecast", F.avg).alias("forecast"),
            )
            .withColumn("week", _rolling_week("mean", day_rows))
        )
        known_day = _from_day(
            days,
            KNOWN_LOAD,
            {"mean": "c_day_mean", "forecast": "lf_day_mean", "week": "c_week_mean"},
        )
        log_forecast = F.log("load_forecast")
        frame = (
            frame.join(known_day, ["zone", "day"], "left")
            .withColumn("ref", F.log("c_week_mean"))
            .withColumn("c_recent_rel", F.log("c_recent") - F.col("ref"))
            .withColumn("c_lag7d_rel", F.log("c_lag7d") - F.col("ref"))
            .withColumn("c_lag14d_rel", F.log(lag("consumption", 336, KNOWN_LOAD)) - F.col("ref"))
            .withColumn("c_day_mean_rel", F.log("c_day_mean") - F.col("ref"))
            .withColumn("temp_recent", shift("temp", RECENT_HOURS))
            .withColumn("temp_lag7d", shift("temp", 168))
            .withColumn("lf_rel", log_forecast - F.col("ref"))
            # How far the grid operator's forecast was off on the last day with a known outcome.
            .withColumn("lf_error_recent", F.log("c_recent") - shift(log_forecast, RECENT_HOURS))
            .withColumn("lf_error_day", F.log("c_day_mean") - F.log("lf_day_mean"))
            .withColumn("y", F.col("consumption"))
            # Naive forecast: the same hour one week earlier.
            .withColumn("naive", F.col("c_lag7d"))
            .withColumn("naive_week", F.col("c_lag7d"))
            # The grid operator's own forecast, as a second forecast to compare against.
            .withColumn("operator", F.col("load_forecast"))
        )
        extra = ["naive", "naive_week", "operator"]

    columns = ["ts", "zone", F.col("day").alias("target_date")]
    changes = ["se_wind_change", "de_wind_change", "se_temp_change"]
    columns += list(
        dict.fromkeys([*FEATURES[target], *changes, "c_recent", "c_lag7d", "ref", "y", *extra])
    )
    # A row without a weather forecast or a reference level cannot be predicted.
    wanted = (F.col("ts") >= instant(first)) & F.col("temp").isNotNull() & F.col("ref").isNotNull()
    return frame.where(wanted).select(*columns)


def table(target: str) -> str:
    return f"gold.features_{target}"


def write(frame: DataFrame, lake: Lake, target: str) -> None:
    """Replace the gold table. Delta keeps the versions it replaces for a while."""
    frame.write.format("delta").mode("overwrite").option("overwriteSchema", "true").saveAsTable(
        lake.table(table(target))
    )


def read(spark: SparkSession, lake: Lake, target: str) -> pd.DataFrame:
    """The gold table as the pandas frame the models take, in the row order pandas builds."""
    rows = spark.table(lake.table(table(target)))
    others = [c for c in rows.columns if c not in ("ts", "target_date")]
    frame = to_pandas(rows.select(seconds("ts"), day_text("target_date"), *others))
    frame["ts"] = utc_index(frame["ts"])
    return frame.sort_values(["zone_code", "ts"]).reset_index(drop=True)
