"""`python -m elforecast.lake <step>` runs one step of the daily run on the lake.

    python -m elforecast.lake all --local data/lake        the whole run on this machine
    python -m elforecast.lake migrate --local data/lake    carry over data/elforecast.sqlite
    python -m elforecast.lake check --local data/lake      compare gold with the pandas features

On Databricks each step is a task of the job in `databricks.yml`, which passes `--catalog`
and the folders.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from ..config import STOCKHOLM, Settings
from ..ingest import entsoe
from . import pipeline, session
from .migrate import migrate
from .tables import Lake

STEPS = ("bronze", "silver", "gold", "forecast", "all", "check", "migrate")
log = logging.getLogger("elforecast.lake")


def _token_from_databricks(scope: str, key: str) -> None:
    """Put the ENTSO-E token from a Databricks secret scope where the client looks for it."""
    if os.environ.get(entsoe.TOKEN_VARIABLE):
        return
    from databricks.sdk.runtime import dbutils

    os.environ[entsoe.TOKEN_VARIABLE] = dbutils.secrets.get(scope, key)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=STEPS)
    parser.add_argument("--catalog", help="Unity Catalog catalog that holds the tables")
    parser.add_argument("--local", type=Path, help="run on this machine and keep everything here")
    parser.add_argument("--data", type=Path, help="folder for the model files and state.json")
    parser.add_argument("--publish", type=Path, help="folder the web service reads state.json from")
    parser.add_argument("--backtest", type=Path, help="path of results/backtest.json")
    parser.add_argument("--secret-scope", help="Databricks secret scope with the ENTSO-E token")
    parser.add_argument("--secret-key", default="entsoe-token")
    parser.add_argument("--sqlite", type=Path, help="migrate: the SQLite database to carry over")
    parser.add_argument("--models", type=Path, help="migrate: its folder of model files")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("py4j").setLevel(logging.WARNING)

    if args.local:
        spark = session.local(args.local / "warehouse")
        data = args.data or args.local
    else:
        if not args.catalog or not args.data:
            parser.error("give --local, or --catalog and --data")
        spark = session.databricks()
        data = args.data
    lake = Lake(catalog=args.catalog)
    defaults = Settings()
    settings = Settings(
        data_dir=data, storage="local", backtest_path=args.backtest or defaults.backtest_path
    )
    today = datetime.now(STOCKHOLM).date()
    if args.secret_scope and args.step in ("bronze", "all"):
        _token_from_databricks(args.secret_scope, args.secret_key)

    if args.step == "bronze":
        result = pipeline.bronze(spark, lake, today)
    elif args.step == "silver":
        result = pipeline.refine(spark, lake)
    elif args.step == "gold":
        result = pipeline.gold(spark, lake, today)
    elif args.step == "forecast":
        result = pipeline.forecast(spark, lake, settings, args.publish)
    elif args.step == "check":
        result = pipeline.check(spark, lake, today)
    elif args.step == "all":
        result = pipeline.run(spark, lake, settings, args.publish)
    else:
        source = args.sqlite or defaults.db_path
        with tempfile.TemporaryDirectory() as folder:
            # SQLite locks the file it opens, which a mounted volume may not allow.
            copy = Path(shutil.copy(source, folder))
            result = migrate(spark, lake, copy, args.models or source.parent / "models", data)
    log.info("%s: %s", args.step, result)


if __name__ == "__main__":
    main()
