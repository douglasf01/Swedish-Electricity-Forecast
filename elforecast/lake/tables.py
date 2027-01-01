"""Names and definitions of the tables, and the conversions at the border to pandas.

Timestamps cross that border as whole seconds since 1970 and dates as text, so nothing depends
on the time zone of the machine or on how a pandas version stores a timestamp.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

SCHEMAS = ("bronze", "silver", "gold", "record")

TABLES = {
    "bronze.market": """
        series STRING NOT NULL, zone STRING NOT NULL, ts TIMESTAMP NOT NULL, value DOUBLE,
        fetched_at TIMESTAMP NOT NULL, source STRING NOT NULL""",
    # kind is 'day2' for the archived forecast made two days ahead and 'live' for the current one.
    "bronze.weather": """
        kind STRING NOT NULL, point STRING NOT NULL, ts TIMESTAMP NOT NULL, temperature DOUBLE,
        wind10 DOUBLE, wind100 DOUBLE, radiation DOUBLE, fetched_at TIMESTAMP NOT NULL,
        source STRING NOT NULL""",
    "silver.obs": """
        series STRING NOT NULL, zone STRING NOT NULL, ts TIMESTAMP NOT NULL,
        value DOUBLE NOT NULL, fetched_at TIMESTAMP NOT NULL""",
    "silver.weather": """
        kind STRING NOT NULL, point STRING NOT NULL, ts TIMESTAMP NOT NULL, temperature DOUBLE,
        wind10 DOUBLE, wind100 DOUBLE, radiation DOUBLE, fetched_at TIMESTAMP NOT NULL""",
    # role is champion, challenger or retired.
    "record.models": """
        model_id STRING NOT NULL, target STRING NOT NULL, role STRING NOT NULL,
        created_at TIMESTAMP NOT NULL, trained_through DATE NOT NULL, n_rows BIGINT NOT NULL,
        meta STRING NOT NULL""",
    # role is what the model was when it made the forecast.
    "record.forecasts": """
        model_id STRING NOT NULL, role STRING NOT NULL, target STRING NOT NULL,
        zone STRING NOT NULL, ts TIMESTAMP NOT NULL, target_date DATE NOT NULL,
        issued_at TIMESTAMP NOT NULL, late BOOLEAN NOT NULL, q_low DOUBLE NOT NULL,
        q_mid DOUBLE NOT NULL, q_high DOUBLE NOT NULL, naive DOUBLE""",
    "record.scores": """
        model_id STRING NOT NULL, role STRING NOT NULL, target STRING NOT NULL,
        zone STRING NOT NULL, target_date DATE NOT NULL, hours INT NOT NULL, mae DOUBLE NOT NULL,
        mae_naive DOUBLE, pinball DOUBLE NOT NULL, covered DOUBLE NOT NULL, width DOUBLE NOT NULL,
        scored_at TIMESTAMP NOT NULL""",
    "record.events": """
        seq BIGINT NOT NULL, at TIMESTAMP NOT NULL, kind STRING NOT NULL, target STRING,
        detail STRING NOT NULL""",
}

APPEND_ONLY = ("bronze.market", "bronze.weather")

ISO = "yyyy-MM-dd'T'HH:mm:ss'Z'"


@dataclass(frozen=True)
class Lake:
    """Where the tables are. On Databricks that is a catalog in Unity Catalog. A local Spark
    session has no catalogs of that kind, so there a prefix on the schema names keeps one set
    of tables apart from another."""

    catalog: str | None = None
    prefix: str = ""

    def schema(self, name: str) -> str:
        qualified = f"{self.prefix}{name}"
        return f"{self.catalog}.{qualified}" if self.catalog else qualified

    def table(self, name: str) -> str:
        schema, table = name.split(".")
        return f"{self.schema(schema)}.{table}"


def ensure(spark: SparkSession, lake: Lake) -> None:
    """Create whatever is missing. Safe to repeat."""
    for schema in SCHEMAS:
        spark.sql(f"CREATE SCHEMA IF NOT EXISTS {lake.schema(schema)}")
    for name, columns in TABLES.items():
        # Delta itself refuses a change or a delete of a row in an append-only table.
        properties = "TBLPROPERTIES ('delta.appendOnly' = 'true')" if name in APPEND_ONLY else ""
        spark.sql(
            f"CREATE TABLE IF NOT EXISTS {lake.table(name)} ({columns}) USING DELTA {properties}"
        )


def epoch(value) -> int:
    """Seconds since 1970 for an ISO text or a timestamp with a time zone."""
    return int(pd.Timestamp(value).tz_convert("UTC").timestamp())


def epochs(stamps):
    """Seconds since 1970 for many timestamps with a time zone, as an array."""
    return pd.DatetimeIndex(stamps).tz_convert("UTC").as_unit("s").asi8


def instant(seconds) -> Column:
    return F.timestamp_seconds(seconds if isinstance(seconds, Column) else F.lit(int(seconds)))


def seconds(column: str) -> Column:
    return F.unix_timestamp(F.col(column)).alias(column)


def iso_text(column: str) -> Column:
    return F.date_format(F.col(column), ISO).alias(column)


def day_text(column: str) -> Column:
    return F.date_format(F.col(column), "yyyy-MM-dd").alias(column)


def nan_to_null(frame: DataFrame, columns: list[str]) -> DataFrame:
    """pandas marks a missing number as NaN. Spark counts NaN as a value, so make it a null."""
    for column in columns:
        frame = frame.withColumn(column, F.when(~F.isnan(column), F.col(column)))
    return frame


def columns(name: str) -> dict[str, str]:
    """The columns of a table with their types, in order."""
    return dict(part.split()[:2] for part in TABLES[name].split(","))


def incoming(spark: SparkSession, name: str, data) -> DataFrame:
    """Rows for the table `name`, from a pandas frame or from tuples in the order of the
    table's columns. A timestamp arrives as whole seconds and a date as text."""
    types = columns(name)
    if isinstance(data, pd.DataFrame):
        data = data[list(types)]
    arriving = {"TIMESTAMP": "BIGINT", "DATE": "STRING"}
    schema = ", ".join(f"{column} {arriving.get(kind, kind)}" for column, kind in types.items())
    rows = spark.createDataFrame(data, schema)
    rows = nan_to_null(rows, [column for column, kind in types.items() if kind == "DOUBLE"])
    for column, kind in types.items():
        if kind == "TIMESTAMP":
            rows = rows.withColumn(column, instant(F.col(column)))
        elif kind == "DATE":
            rows = rows.withColumn(column, F.to_date(column))
    return rows


def to_pandas(frame: DataFrame) -> pd.DataFrame:
    """Collect to pandas, with a missing number as NaN whatever the pandas version does."""
    result = frame.toPandas()
    for field in frame.schema.fields:
        if field.dataType.typeName() == "double":
            result[field.name] = result[field.name].astype(float)
    return result


def utc_index(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, unit="s", utc=True)
