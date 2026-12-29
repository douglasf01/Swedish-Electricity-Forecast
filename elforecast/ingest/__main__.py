"""`python -m elforecast.ingest --backfill` loads the history, without it only the last days."""

from __future__ import annotations

import argparse
from datetime import datetime

from ..config import STOCKHOLM, Settings
from ..store import Store
from . import backfill, update


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill", action="store_true")
    args = parser.parse_args()
    store = Store(Settings().db_path)
    today = datetime.now(STOCKHOLM).date()
    print(backfill(store, today) if args.backfill else update(store, today))
    store.close()


if __name__ == "__main__":
    main()
