"""The same daily routine on Delta tables, with the data steps in PySpark.

Four groups of tables:

- bronze: every value as it was fetched, with the time of the fetch. Rows are only added.
- silver: the newest fetched value per series, zone and hour. What the SQLite store holds.
- gold: one row per zone and hour with the inputs of a model. What `features.build_frame` builds.
- record: the models, their forecasts, the scores and the events. Forecasts and scores are
  written once.

Nothing here is imported by the rest of the package, and PySpark is not a dependency of it.
On Databricks the runtime provides Spark. Locally the development dependencies do.
"""
