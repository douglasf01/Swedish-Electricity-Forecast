"""Carry a SQLite store over to the lake.

The fetched values go into bronze, once, marked as coming from the SQLite file. The record
(models, forecasts, scores and events) replaces whatever the lake holds, so the move can be
rehearsed and then repeated on the day the lake takes over. The model files are copied along.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pandas as pd
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from .silver import WEATHER_VALUES, refresh
from .store import LakeStore
from .tables import Lake, epochs, instant, nan_to_null

RECORD = ("record.models", "record.forecasts", "record.scores", "record.events")


def _epochs(texts: pd.Series):
    return epochs(pd.to_datetime(texts, utc=True))


def _seed_bronze(spark: SparkSession, lake: Lake, db: sqlite3.Connection) -> dict:
    """The observations and the weather, if bronze is still empty."""
    if spark.table(lake.table("bronze.market")).limit(1).count():
        return {"obs": 0, "weather": 0}
    store = LakeStore(spark, lake, source="sqlite")
    obs = pd.read_sql_query("SELECT series, zone, ts, value FROM obs", db)
    obs["ts"] = pd.to_datetime(obs["ts"], utc=True)
    for (series, zone), rows in obs.groupby(["series", "zone"]):
        store.put_obs(series, zone, rows.set_index("ts")["value"])
    weather = pd.read_sql_query("SELECT * FROM weather", db)
    weather["ts"] = pd.to_datetime(weather["ts"], utc=True)
    for (kind, point), rows in weather.groupby(["kind", "point"]):
        store.put_weather(kind, point, rows.set_index("ts")[WEATHER_VALUES].astype(float))
    store.close()
    return {"obs": len(obs), "weather": len(weather)}


def _replace(spark: SparkSession, lake: Lake, name: str, frame: pd.DataFrame, schema: str, cast):
    rows = cast(spark.createDataFrame(frame, schema)) if len(frame) else None
    spark.sql(f"DELETE FROM {lake.table(name)}")
    if rows is not None:
        rows.write.format("delta").mode("append").saveAsTable(lake.table(name))
    return len(frame)


def _replace_record(spark: SparkSession, lake: Lake, db: sqlite3.Connection) -> dict:
    moved = {}

    models = pd.read_sql_query("SELECT * FROM models", db)
    models["created_at"] = _epochs(models["created_at"])
    moved["models"] = _replace(
        spark,
        lake,
        "record.models",
        models,
        "model_id STRING, target STRING, role STRING, created_at BIGINT, trained_through STRING, "
        "n_rows BIGINT, meta STRING",
        lambda rows: rows.withColumn("created_at", instant(F.col("created_at"))).withColumn(
            "trained_through", F.to_date("trained_through")
        ),
    )

    forecasts = pd.read_sql_query("SELECT * FROM forecasts", db)
    forecasts["ts"] = _epochs(forecasts["ts"])
    forecasts["issued_at"] = _epochs(forecasts["issued_at"])
    forecasts["late"] = forecasts["late"].astype(bool)
    forecasts["naive"] = forecasts["naive"].astype(float)
    moved["forecasts"] = _replace(
        spark,
        lake,
        "record.forecasts",
        forecasts,
        "model_id STRING, role STRING, target STRING, zone STRING, ts BIGINT, target_date STRING, "
        "issued_at BIGINT, late BOOLEAN, q_low DOUBLE, q_mid DOUBLE, q_high DOUBLE, naive DOUBLE",
        lambda rows: (
            nan_to_null(rows, ["naive"])
            .withColumn("ts", instant(F.col("ts")))
            .withColumn("target_date", F.to_date("target_date"))
            .withColumn("issued_at", instant(F.col("issued_at")))
        ),
    )

    scores = pd.read_sql_query("SELECT * FROM scores", db)
    scores["scored_at"] = _epochs(scores["scored_at"])
    scores["mae_naive"] = scores["mae_naive"].astype(float)
    moved["scores"] = _replace(
        spark,
        lake,
        "record.scores",
        scores,
        "model_id STRING, role STRING, target STRING, zone STRING, target_date STRING, "
        "hours INT, mae DOUBLE, mae_naive DOUBLE, pinball DOUBLE, covered DOUBLE, width DOUBLE, "
        "scored_at BIGINT",
        lambda rows: (
            nan_to_null(rows, ["mae_naive"])
            .withColumn("target_date", F.to_date("target_date"))
            .withColumn("scored_at", instant(F.col("scored_at")))
        ),
    )

    events = pd.read_sql_query("SELECT id AS seq, at, kind, target, detail FROM events", db)
    events["at"] = _epochs(events["at"])
    events["target"] = events["target"].astype(object).where(events["target"].notna(), None)
    moved["events"] = _replace(
        spark,
        lake,
        "record.events",
        events,
        "seq BIGINT, at BIGINT, kind STRING, target STRING, detail STRING",
        lambda rows: rows.withColumn("at", instant(F.col("at"))),
    )
    return moved


def _copy_models(source: Path, destination: Path) -> int:
    """Make `destination` hold the model folders of `source` and no others. A folder that is
    already there is replaced, since a model of the lake's own can have the same name."""
    destination.mkdir(parents=True, exist_ok=True)
    for path in destination.iterdir():
        if path.is_dir():
            shutil.rmtree(path)
    wanted = [path for path in source.iterdir() if path.is_dir()] if source.exists() else []
    for path in wanted:
        shutil.copytree(path, destination / path.name)
    return len(wanted)


def migrate(
    spark: SparkSession, lake: Lake, sqlite_path: Path, models: Path, data_dir: Path
) -> dict:
    """`sqlite_path` and `models` are the database and the model folder of the SQLite service.
    `data_dir` is where the lake keeps its model files."""
    LakeStore(spark, lake)
    db = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    moved = {"bronze": _seed_bronze(spark, lake, db)}
    moved["silver"] = refresh(spark, lake)
    moved["record"] = _replace_record(spark, lake, db)
    db.close()
    moved["models"] = _copy_models(models, data_dir / "models")
    return moved
