"""The Spark session. Databricks provides one. Locally one is started with Delta Lake."""

from __future__ import annotations

from pathlib import Path

from pyspark.sql import SparkSession


def configure(spark: SparkSession) -> SparkSession:
    # Every timestamp is an hour in UTC, and the Swedish calendar day is worked out from it.
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    return spark


def databricks() -> SparkSession:
    return configure(SparkSession.builder.getOrCreate())


def local(warehouse: Path | str) -> SparkSession:
    """A session on this machine that keeps its tables under `warehouse`. The first start
    downloads the Delta Lake jars."""
    from delta import configure_spark_with_delta_pip

    warehouse = Path(warehouse)
    builder = (
        SparkSession.builder.master("local[2]")
        .appName("elforecast")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config(
            "spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog"
        )
        .config("spark.sql.warehouse.dir", str(warehouse))
        # Remember the tables between runs, in a small database next to them.
        .config("spark.sql.catalogImplementation", "hive")
        .config(
            "spark.hadoop.javax.jdo.option.ConnectionURL",
            f"jdbc:derby:;databaseName={warehouse.resolve() / 'metastore'};create=true",
        )
        .config(
            "spark.driver.extraJavaOptions",
            f"-Dderby.stream.error.file={warehouse.resolve() / 'derby.log'}",
        )
        .config("spark.sql.execution.arrow.pyspark.enabled", "true")
        # The data is small. Spark's defaults split it into hundreds of tasks.
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.databricks.delta.snapshotPartitions", "1")
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
    )
    spark = configure_spark_with_delta_pip(builder).getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")
    return configure(spark)
