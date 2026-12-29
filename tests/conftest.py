from __future__ import annotations

import pytest

from elforecast import model
from elforecast.config import Settings
from elforecast.store import Store

from .synthetic import fill


@pytest.fixture(autouse=True)
def small_models(monkeypatch):
    """Forty trees are enough for the made-up data and keep every fit under a second."""
    monkeypatch.setattr(model, "ROUNDS", 40)
    monkeypatch.setattr(model, "THREADS", 2)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, storage="local", backtest_path=tmp_path / "none.json")


@pytest.fixture
def store(settings) -> Store:
    """Made-up data from March to mid-August 2024."""
    store = Store(settings.db_path)
    fill(store, "2024-03-01", "2024-08-15")
    return store


@pytest.fixture(scope="session")
def replayed(tmp_path_factory) -> tuple[Settings, list[dict]]:
    """Nine mornings of the daily job, 20 to 28 July 2024, on made-up data."""
    from datetime import datetime

    from elforecast.config import STOCKHOLM
    from elforecast.job import run

    directory = tmp_path_factory.mktemp("replay")
    settings = Settings(data_dir=directory, storage="local", backtest_path=directory / "none.json")
    store = Store(settings.db_path)
    fill(store, "2024-03-01", "2024-08-15")
    store.close()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(model, "ROUNDS", 40)
        patch.setattr(model, "THREADS", 2)
        summaries = [
            run(settings, now=datetime(2024, 7, day, 10, 0, tzinfo=STOCKHOLM), fetch=None)
            for day in range(20, 29)
        ]
    return settings, summaries
