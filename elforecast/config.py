"""All settings in one place. Environment variables override the defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

STOCKHOLM = ZoneInfo("Europe/Stockholm")


def load_dotenv(path: Path = Path(".env")) -> None:
    """Read KEY=value lines into the environment. A variable that is already set wins, so the
    file is only for local runs. In the cloud the values come from the platform."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_dotenv()

# The four Swedish bidding zones with their codes in ENTSO-E's system.
ZONES: dict[str, str] = {
    "SE1": "10Y1001A1001A44P",
    "SE2": "10Y1001A1001A45N",
    "SE3": "10Y1001A1001A46L",
    "SE4": "10Y1001A1001A47J",
}

# Places where the weather forecast is read. North Germany is there because wind and sun on the
# continent move the prices in southern Sweden.
POINTS: dict[str, tuple[float, float]] = {
    "lulea": (65.58, 22.15),
    "sundsvall": (62.39, 17.31),
    "stockholm": (59.33, 18.07),
    "goteborg": (57.71, 11.97),
    "malmo": (55.60, 13.00),
    "north_germany": (54.00, 9.50),
}

ZONE_POINTS: dict[str, tuple[str, ...]] = {
    "SE1": ("lulea",),
    "SE2": ("sundsvall",),
    "SE3": ("stockholm", "goteborg"),
    "SE4": ("malmo",),
}

TARGETS = ("price", "consumption")
UNITS = {"price": "EUR/MWh", "consumption": "MWh/h"}

# The interval between the lowest and the highest quantile should hold 90 % of the outcomes.
QUANTILES = (0.05, 0.5, 0.95)
COVERAGE = 0.90

# ENTSO-E publishes the load about an hour after the fact. A forecast is issued in the morning,
# so on day D the load is used up to the end of day D minus this many days, and newer values
# are not stored at all.
LOAD_DELAY_DAYS = 1

# The archive of two-day-ahead weather forecasts is complete from this date.
WEATHER_START = "2024-04-01"
# Market data is loaded from a month earlier, which covers every lag the models use.
MARKET_START = "2024-03-01"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    # "local" keeps everything in data_dir. "gcs" also copies it to and from a Cloud Storage
    # bucket on Google Cloud, and "azure" to and from Blob Storage.
    storage: str = field(default_factory=lambda: _env("STORAGE", "local"))
    gcs_bucket: str = field(default_factory=lambda: _env("GCS_BUCKET", ""))
    azure_account_url: str = field(default_factory=lambda: _env("AZURE_STORAGE_ACCOUNT_URL", ""))
    azure_container: str = field(default_factory=lambda: _env("AZURE_STORAGE_CONTAINER", "state"))

    # Day-ahead bids close at 12:00 Swedish time. A price forecast made after that is marked
    # late and never counted in the scores.
    gate_hour: int = 12
    # Days of out-of-sample forecasts used to set the width of the intervals.
    calibration_days: int = 28
    # A challenger is judged after this many scored days next to the champion, or after the
    # shorter period while an alert about the champion's errors is active.
    shadow_days: int = 5
    shadow_days_on_alert: int = 3
    backtest_path: Path = field(
        default_factory=lambda: Path(_env("BACKTEST_PATH", "results/backtest.json"))
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "elforecast.sqlite"

    @property
    def model_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "state.json"
