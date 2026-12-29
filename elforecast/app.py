"""The web service. It only reads state.json, which the daily job writes.

uvicorn elforecast.app:create_app --factory --port 8080
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from .cloud.storage import make_storage
from .config import TARGETS, ZONES, Settings

STATIC = Path(__file__).parent / "static"
REFRESH_SECONDS = 300


class StateSource:
    """Keeps the state in memory and reads it again at most every five minutes."""

    def __init__(self, storage):
        self.storage = storage
        self.state: dict | None = None
        self.read_at = 0.0

    def get(self) -> dict:
        if self.state is None or time.monotonic() - self.read_at > REFRESH_SECONDS:
            raw = self.storage.read_state()
            if raw is not None:
                self.state = json.loads(raw)
            self.read_at = time.monotonic()
        if self.state is None:
            raise HTTPException(503, "No forecast has been published yet.")
        return self.state


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    source = StateSource(make_storage(settings))
    app = FastAPI(title="Swedish electricity forecast", docs_url="/docs", redoc_url=None)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def state() -> JSONResponse:
        """Everything the page shows: forecasts, outcomes, scores, models and checks."""
        return JSONResponse(source.get(), headers={"Cache-Control": "public, max-age=60"})

    @app.get("/api/forecast")
    def forecast(
        target: str = Query("price", description="price or consumption"),
        zone: str = Query("SE3", description="SE1, SE2, SE3 or SE4"),
    ) -> dict:
        """The newest forecast for one zone: one row per hour with the median and the interval."""
        if target not in TARGETS or zone not in ZONES:
            raise HTTPException(404, "Unknown target or zone.")
        current = source.get()
        entry = current["targets"][target]
        rows = entry["zones"][zone]["forecast"]
        if not rows:
            raise HTTPException(404, "No forecast for this zone yet.")
        delivery_day = rows[-1][6]
        return {
            "target": target,
            "zone": zone,
            "unit": entry["unit"],
            "delivery_day": delivery_day,
            "on_time": not rows[-1][5],
            "model": entry["champion"]["id"] if entry["champion"] else None,
            "generated_at": current["generated_at"],
            "hours": [
                {"start_utc": row[0], "low": row[1], "median": row[2], "high": row[3]}
                for row in rows
                if row[6] == delivery_day
            ],
        }

    @app.get("/health")
    def health() -> dict:
        current = source.get()
        return {
            "generated_at": current["generated_at"],
            "champions": {
                name: (entry["champion"] or {}).get("id")
                for name, entry in current["targets"].items()
            },
        }

    return app
