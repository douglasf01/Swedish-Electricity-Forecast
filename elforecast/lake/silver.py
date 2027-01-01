"""Bronze to silver: the newest fetched value per key.

Each daily update fetches the last days again, so bronze holds several versions of the same
hour. Silver keeps the one fetched last, which is what `INSERT OR REPLACE` does in the SQLite
store. Bronze keeps them all, so what was known at an earlier moment can still be read.
"""

from __future__ import annotations

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from .tables import Lake, ensure

KEYS = {"market": ["series", "zone", "ts"], "weather": ["kind", "point", "ts"]}
WEATHER_VALUES = ["temperature", "wind10", "wind100", "radiation"]


def latest(rows: DataFrame, keys: list[str], as_of=None) -> DataFrame:
    """One row per key: the one fetched last, or last before `as_of` (a timestamp column or
    literal) to see the data as it stood then."""
    if as_of is not None:
        rows = rows.where(F.col("fetched_at") <= as_of)
    others = [c for c in rows.columns if c not in keys]
    newest = rows.groupBy(*keys).agg(F.max_by(F.struct(*others), F.col("fetched_at")).alias("row"))
    return newest.select(*keys, "row.*")


def clean_market(bronze: DataFrame) -> DataFrame:
    """Rows with a value, in the shape of silver.obs."""
    rows = bronze.where(F.col("value").isNotNull() & ~F.isnan("value"))
    return latest(rows, KEYS["market"]).select("series", "zone", "ts", "value", "fetched_at")


def clean_weather(bronze: DataFrame) -> DataFrame:
    """Rows with at least one value, in the shape of silver.weather."""
    for column in WEATHER_VALUES:
        bronze = bronze.withColumn(column, F.when(~F.isnan(column), F.col(column)))
    rows = bronze.where(F.coalesce(*WEATHER_VALUES).isNotNull())
    return latest(rows, KEYS["weather"]).select(
        "kind", "point", "ts", *WEATHER_VALUES, "fetched_at"
    )


def _merge(spark: SparkSession, source: DataFrame, target: str, keys: list[str]) -> dict:
    source.createOrReplaceTempView("silver_source")
    match = " AND ".join(f"t.{key} = s.{key}" for key in keys)
    result = spark.sql(
        f"""
        MERGE INTO {target} t USING silver_source s ON {match}
        WHEN MATCHED AND s.fetched_at > t.fetched_at THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *
        """
    ).first()
    spark.catalog.dropTempView("silver_source")
    return {"updated": result["num_updated_rows"], "inserted": result["num_inserted_rows"]}


def _new_rows(spark: SparkSession, bronze: str, silver: str) -> DataFrame:
    """Bronze rows from the newest fetch that silver has seen and later. Taking that fetch
    again costs little and means a run that stopped halfway is picked up."""
    seen = spark.table(silver).agg(F.max("fetched_at").alias("seen"))
    rows = spark.table(bronze).crossJoin(seen)
    return rows.where(F.col("seen").isNull() | (F.col("fetched_at") >= F.col("seen"))).drop("seen")


def refresh(spark: SparkSession, lake: Lake) -> dict:
    """Bring silver up to date with bronze. Repeating it changes nothing."""
    ensure(spark, lake)
    market = _new_rows(spark, lake.table("bronze.market"), lake.table("silver.obs"))
    weather = _new_rows(spark, lake.table("bronze.weather"), lake.table("silver.weather"))
    return {
        "obs": _merge(spark, clean_market(market), lake.table("silver.obs"), KEYS["market"]),
        "weather": _merge(
            spark, clean_weather(weather), lake.table("silver.weather"), KEYS["weather"]
        ),
    }
