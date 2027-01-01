"""The store on Delta tables. It answers to the same calls as `elforecast.store.Store`, so the
daily routine, the scoring and the published state run on either without knowing which.

What differs underneath:

- Fetched values are added to bronze with the time of the fetch. Silver is brought up to date
  from bronze by `silver.refresh`, and the reads here come from silver.
- A forecast or a score that is already stored is kept. Here that is a MERGE that only
  inserts.
- Scores and events are collected during a run and written together, since every write to a
  Delta table is a commit of its own.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

import pandas as pd
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from ..store import now_utc
from .silver import WEATHER_VALUES
from .tables import (
    Lake,
    day_text,
    ensure,
    epoch,
    epochs,
    incoming,
    instant,
    iso_text,
    seconds,
    to_pandas,
    utc_index,
)


def _text(value: str) -> str:
    """A SQL text literal."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class LakeStore:
    def __init__(self, spark: SparkSession, lake: Lake, source: str = "fetch"):
        self.spark = spark
        self.lake = lake
        self.source = source
        ensure(spark, lake)
        self._market: list[pd.DataFrame] = []
        self._weather: list[pd.DataFrame] = []
        self._scores: list[tuple] = []
        self._events: list[tuple] = []

    def _table(self, name: str) -> DataFrame:
        return self.spark.table(self.lake.table(name))

    def _append(self, name: str, data) -> None:
        rows = incoming(self.spark, name, data)
        rows.write.format("delta").mode("append").saveAsTable(self.lake.table(name))

    def _insert_new(self, name: str, data, keys: list[str]) -> int:
        """Insert the rows whose key is not in the table yet. Returns how many that was."""
        incoming(self.spark, name, data).createOrReplaceTempView("new_rows")
        match = " AND ".join(f"t.{key} = s.{key}" for key in keys)
        result = self.spark.sql(
            f"MERGE INTO {self.lake.table(name)} t USING new_rows s ON {match} "
            "WHEN NOT MATCHED THEN INSERT *"
        ).first()
        self.spark.catalog.dropTempView("new_rows")
        return int(result["num_inserted_rows"])

    def close(self) -> None:
        self.flush()

    def flush(self) -> None:
        self._flush_fetched()
        self._flush_scores()
        self._flush_events()

    # Observations

    def put_obs(self, series: str, zone: str, values: pd.Series) -> int:
        """Keep hourly values for bronze. The index must be timezone-aware."""
        values = values.dropna()
        self._market.append(
            pd.DataFrame(
                {
                    "series": series,
                    "zone": zone,
                    "ts": epochs(values.index),
                    "value": values.to_numpy(dtype=float),
                }
            )
        )
        return len(values)

    def obs(self, series: str, since: str | None = None) -> pd.DataFrame:
        """Hourly values as a frame with one column per zone and a UTC index."""
        rows = self._table("silver.obs").where(F.col("series") == series)
        if since:
            rows = rows.where(F.col("ts") >= instant(epoch(since)))
        frame = to_pandas(rows.select("zone", seconds("ts"), "value"))
        if frame.empty:
            return pd.DataFrame(index=pd.DatetimeIndex([], tz="UTC"))
        frame["ts"] = utc_index(frame["ts"])
        return frame.pivot(index="ts", columns="zone", values="value").sort_index()

    def last_obs(self, series: str, zone: str) -> pd.Timestamp | None:
        rows = self._table("silver.obs").where(
            (F.col("series") == series) & (F.col("zone") == zone)
        )
        newest = rows.agg(F.max(F.unix_timestamp("ts"))).first()[0]
        return None if newest is None else pd.Timestamp(newest, unit="s", tz="UTC")

    # Weather

    def put_weather(self, kind: str, point: str, frame: pd.DataFrame) -> int:
        frame = frame.dropna(how="all", subset=WEATHER_VALUES)
        rows = pd.DataFrame({"kind": kind, "point": point, "ts": epochs(frame.index)})
        for column in WEATHER_VALUES:
            rows[column] = frame[column].to_numpy(dtype=float)
        self._weather.append(rows)
        return len(rows)

    def weather(self, kind: str, since: str | None = None) -> pd.DataFrame:
        rows = self._table("silver.weather").where(F.col("kind") == kind)
        if since:
            rows = rows.where(F.col("ts") >= instant(epoch(since)))
        frame = to_pandas(rows.select("point", seconds("ts"), *WEATHER_VALUES))
        frame["ts"] = utc_index(frame["ts"])
        return frame

    def last_weather(self, kind: str) -> pd.Timestamp | None:
        rows = self._table("silver.weather").where(F.col("kind") == kind)
        newest = rows.agg(F.max(F.unix_timestamp("ts"))).first()[0]
        return None if newest is None else pd.Timestamp(newest, unit="s", tz="UTC")

    def _flush_fetched(self) -> None:
        """Add what was fetched to bronze, all with the same fetch time."""
        fetched_at = epoch(now_utc())
        for name, parts in (("bronze.market", self._market), ("bronze.weather", self._weather)):
            parts = [part for part in parts if len(part)]
            if parts:
                rows = pd.concat(parts, ignore_index=True)
                self._append(name, rows.assign(fetched_at=fetched_at, source=self.source))
        self._market, self._weather = [], []

    # Models

    def add_model(
        self, model_id: str, target: str, role: str, trained_through: str, n_rows: int, meta: dict
    ) -> None:
        created_at = epoch(now_utc())
        row = (model_id, target, role, created_at, trained_through, n_rows, json.dumps(meta))
        self._append("record.models", [row])

    def set_role(self, model_id: str, role: str) -> None:
        models = self.lake.table("record.models")
        self.spark.sql(
            f"UPDATE {models} SET role = {_text(role)} WHERE model_id = {_text(model_id)}"
        )

    def models(self) -> list[dict]:
        """Newest first."""
        rows = self._table("record.models").select(
            "model_id",
            "target",
            "role",
            iso_text("created_at"),
            day_text("trained_through"),
            "n_rows",
            "meta",
        )
        found = [row.asDict() for row in rows.collect()]
        return sorted(found, key=lambda row: row["created_at"], reverse=True)

    def model_with_role(self, target: str, role: str) -> dict | None:
        for row in self.models():
            if row["target"] == target and row["role"] == role:
                return row
        return None

    # Forecasts and scores

    def put_forecasts(self, rows: Iterable[tuple]) -> int:
        """Insert forecasts. One that is already stored is kept, so a rerun changes nothing."""
        first = {(row[0], row[3], row[4]): row for row in reversed(list(rows))}
        records = [
            (*row[:4], epoch(row[4]), row[5], epoch(row[6]), bool(row[7]), *row[8:])
            for row in first.values()
        ]
        if not records:
            return 0
        return self._insert_new("record.forecasts", records, ["model_id", "zone", "ts"])

    def forecasts(
        self, target: str | None = None, since_date: str | None = None, model_id: str | None = None
    ) -> pd.DataFrame:
        rows = self._table("record.forecasts")
        if target:
            rows = rows.where(F.col("target") == target)
        if since_date:
            rows = rows.where(F.col("target_date") >= F.to_date(F.lit(since_date)))
        if model_id:
            rows = rows.where(F.col("model_id") == model_id)
        selected = rows.select(
            "model_id",
            "role",
            "target",
            "zone",
            seconds("ts"),
            day_text("target_date"),
            iso_text("issued_at"),
            F.col("late").cast("int").alias("late"),
            "q_low",
            "q_mid",
            "q_high",
            "naive",
        )
        frame = to_pandas(selected)
        frame["ts"] = utc_index(frame["ts"])
        return frame

    def unscored(self) -> pd.DataFrame:
        """Forecast days that are on time and have no score yet."""
        self._flush_scores()
        keys = ["model_id", "zone", "target_date"]
        pending = (
            self._table("record.forecasts")
            .where(~F.col("late"))
            .select("model_id", "target", "zone", "target_date")
            .distinct()
            .join(self._table("record.scores").select(*keys), keys, "left_anti")
        )
        return to_pandas(pending.select("model_id", "target", "zone", day_text("target_date")))

    def put_score(self, row: tuple) -> None:
        """Keep a score for the next write. The first one for a model, zone and day stands."""
        key = (row[0], row[3], row[4])
        if all((kept[0], kept[3], kept[4]) != key for kept in self._scores):
            self._scores.append(tuple(row))

    def _flush_scores(self) -> None:
        if not self._scores:
            return
        records = [
            (*row[:5], int(row[5]), *(float(v) for v in row[6:11]), epoch(row[11]))
            for row in self._scores
        ]
        self._insert_new("record.scores", records, ["model_id", "zone", "target_date"])
        self._scores = []

    def scores(self, target: str | None = None) -> pd.DataFrame:
        self._flush_scores()
        rows = self._table("record.scores")
        if target:
            rows = rows.where(F.col("target") == target)
        selected = rows.select(
            "model_id",
            "role",
            "target",
            "zone",
            day_text("target_date"),
            "hours",
            "mae",
            "mae_naive",
            "pinball",
            "covered",
            "width",
            iso_text("scored_at"),
        )
        frame = to_pandas(selected)
        return frame.sort_values("target_date", kind="stable").reset_index(drop=True)

    # Events

    def add_event(self, kind: str, target: str | None, detail: dict) -> None:
        self._events.append((epoch(now_utc()), kind, target, json.dumps(detail)))

    def _flush_events(self) -> None:
        if not self._events:
            return
        events = self.lake.table("record.events")
        first = self.spark.sql(f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {events}").first()[0]
        self._append("record.events", [(first + i, *event) for i, event in enumerate(self._events)])
        self._events = []

    def events(self, limit: int = 50) -> list[dict]:
        """Newest first."""
        self._flush_events()
        rows = (
            self._table("record.events")
            .orderBy(F.col("seq").desc())
            .limit(limit)
            .select("seq", iso_text("at"), "kind", "target", "detail")
            .collect()
        )
        return [
            {"at": r["at"], "kind": r["kind"], "target": r["target"], **json.loads(r["detail"])}
            for r in sorted(rows, key=lambda r: -r["seq"])
        ]
