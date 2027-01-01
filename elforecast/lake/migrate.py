"""Carry a SQLite store over to the lake.

The fetched values go into bronze if it is still empty, marked as coming from the SQLite
file. The record (models, forecasts, scores and events) replaces whatever the lake holds, so
the move can be repeated. The model files are copied along.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pandas as pd
from pyspark.sql import SparkSession

from .silver import WEATHER_VALUES, refresh
from .store import LakeStore
from .tables import Lake, ensure, epochs, incoming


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


def _replace(spark: SparkSession, lake: Lake, name: str, frame: pd.DataFrame) -> int:
    spark.sql(f"DELETE FROM {lake.table(name)}")
    if len(frame):
        rows = incoming(spark, name, frame)
        rows.write.format("delta").mode("append").saveAsTable(lake.table(name))
    return len(frame)


def _replace_record(spark: SparkSession, lake: Lake, db: sqlite3.Connection) -> dict:
    models = pd.read_sql_query("SELECT * FROM models", db)
    models["created_at"] = _epochs(models["created_at"])

    forecasts = pd.read_sql_query("SELECT * FROM forecasts", db)
    forecasts["ts"] = _epochs(forecasts["ts"])
    forecasts["issued_at"] = _epochs(forecasts["issued_at"])
    forecasts["late"] = forecasts["late"].astype(bool)
    forecasts["naive"] = forecasts["naive"].astype(float)

    scores = pd.read_sql_query("SELECT * FROM scores", db)
    scores["scored_at"] = _epochs(scores["scored_at"])
    scores["mae_naive"] = scores["mae_naive"].astype(float)

    events = pd.read_sql_query("SELECT id AS seq, at, kind, target, detail FROM events", db)
    events["at"] = _epochs(events["at"])
    events["target"] = events["target"].astype(object).where(events["target"].notna(), None)

    record = {"models": models, "forecasts": forecasts, "scores": scores, "events": events}
    return {name: _replace(spark, lake, f"record.{name}", rows) for name, rows in record.items()}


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
    ensure(spark, lake)
    db = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    moved = {"bronze": _seed_bronze(spark, lake, db)}
    moved["silver"] = refresh(spark, lake)
    moved["record"] = _replace_record(spark, lake, db)
    db.close()
    moved["models"] = _copy_models(models, data_dir / "models")
    return moved
