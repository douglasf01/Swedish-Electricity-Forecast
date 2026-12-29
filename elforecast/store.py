"""SQLite store. One file holds the observations, the forecasts and their scores.

All timestamps are the start of an hour in UTC, written as "2026-12-17T08:00:00Z".
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS obs (
    series TEXT NOT NULL,
    zone TEXT NOT NULL,
    ts TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (series, zone, ts)
) WITHOUT ROWID;

-- kind is 'day2' for the archived forecast made two days ahead, which the models train on,
-- and 'live' for the forecast that was current when a prediction was issued.
CREATE TABLE IF NOT EXISTS weather (
    kind TEXT NOT NULL,
    point TEXT NOT NULL,
    ts TEXT NOT NULL,
    temperature REAL,
    wind10 REAL,
    wind100 REAL,
    radiation REAL,
    PRIMARY KEY (kind, point, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS models (
    model_id TEXT PRIMARY KEY,
    target TEXT NOT NULL,
    role TEXT NOT NULL,            -- champion, challenger or retired
    created_at TEXT NOT NULL,
    trained_through TEXT NOT NULL, -- last delivery day in the training data
    n_rows INTEGER NOT NULL,
    meta TEXT NOT NULL
);

-- role is what the model was when it made the forecast. The public record is the champion rows.
CREATE TABLE IF NOT EXISTS forecasts (
    model_id TEXT NOT NULL,
    role TEXT NOT NULL,
    target TEXT NOT NULL,
    zone TEXT NOT NULL,
    ts TEXT NOT NULL,
    target_date TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    late INTEGER NOT NULL DEFAULT 0,
    q_low REAL NOT NULL,
    q_mid REAL NOT NULL,
    q_high REAL NOT NULL,
    naive REAL,
    PRIMARY KEY (model_id, zone, ts)
) WITHOUT ROWID;

-- One row per model, zone and delivery day. Written once and never changed, so later
-- corrections to the observations cannot move the track record.
CREATE TABLE IF NOT EXISTS scores (
    model_id TEXT NOT NULL,
    role TEXT NOT NULL,
    target TEXT NOT NULL,
    zone TEXT NOT NULL,
    target_date TEXT NOT NULL,
    hours INTEGER NOT NULL,
    mae REAL NOT NULL,
    mae_naive REAL,
    pinball REAL NOT NULL,
    covered REAL NOT NULL,
    width REAL NOT NULL,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (model_id, zone, target_date)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT,
    detail TEXT NOT NULL
);
"""


def now_utc() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime | pd.Timestamp) -> str:
    return pd.Timestamp(ts).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    # Observations

    def put_obs(self, series: str, zone: str, values: pd.Series) -> int:
        """Insert or replace hourly values. The index must be timezone-aware."""
        values = values.dropna()
        rows = [(series, zone, iso(ts), float(v)) for ts, v in values.items()]
        self.db.executemany("INSERT OR REPLACE INTO obs VALUES (?, ?, ?, ?)", rows)
        self.db.commit()
        return len(rows)

    def obs(self, series: str, since: str | None = None) -> pd.DataFrame:
        """Hourly values as a frame with one column per zone and a UTC index."""
        sql = "SELECT zone, ts, value FROM obs WHERE series = ?"
        args: list = [series]
        if since:
            sql += " AND ts >= ?"
            args.append(since)
        frame = pd.read_sql_query(sql, self.db, params=args)
        if frame.empty:
            return pd.DataFrame(index=pd.DatetimeIndex([], tz="UTC"))
        frame["ts"] = pd.to_datetime(frame["ts"], utc=True)
        return frame.pivot(index="ts", columns="zone", values="value").sort_index()

    def delete_obs_from(self, series: str, first: pd.Timestamp) -> int:
        """Remove every value of a series from `first` on."""
        cursor = self.db.execute(
            "DELETE FROM obs WHERE series = ? AND ts >= ?", (series, iso(first))
        )
        self.db.commit()
        return cursor.rowcount

    def last_obs(self, series: str, zone: str) -> pd.Timestamp | None:
        row = self.db.execute(
            "SELECT MAX(ts) AS ts FROM obs WHERE series = ? AND zone = ?", (series, zone)
        ).fetchone()
        return pd.Timestamp(row["ts"]) if row["ts"] else None

    # Weather

    def put_weather(self, kind: str, point: str, frame: pd.DataFrame) -> int:
        cols = ["temperature", "wind10", "wind100", "radiation"]
        frame = frame.dropna(how="all", subset=cols)
        rows = [
            (kind, point, iso(ts), *(None if pd.isna(v) else float(v) for v in values))
            for ts, values in zip(frame.index, frame[cols].itertuples(index=False), strict=True)
        ]
        self.db.executemany("INSERT OR REPLACE INTO weather VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        self.db.commit()
        return len(rows)

    def weather(self, kind: str, since: str | None = None) -> pd.DataFrame:
        sql = (
            "SELECT point, ts, temperature, wind10, wind100, radiation FROM weather WHERE kind = ?"
        )
        args: list = [kind]
        if since:
            sql += " AND ts >= ?"
            args.append(since)
        frame = pd.read_sql_query(sql, self.db, params=args)
        frame["ts"] = pd.to_datetime(frame["ts"], utc=True)
        return frame

    def last_weather(self, kind: str) -> pd.Timestamp | None:
        row = self.db.execute(
            "SELECT MAX(ts) AS ts FROM weather WHERE kind = ?", (kind,)
        ).fetchone()
        return pd.Timestamp(row["ts"]) if row["ts"] else None

    # Models

    def add_model(
        self, model_id: str, target: str, role: str, trained_through: str, n_rows: int, meta: dict
    ) -> None:
        self.db.execute(
            "INSERT INTO models VALUES (?, ?, ?, ?, ?, ?, ?)",
            (model_id, target, role, iso(now_utc()), trained_through, n_rows, json.dumps(meta)),
        )
        self.db.commit()

    def set_role(self, model_id: str, role: str) -> None:
        self.db.execute("UPDATE models SET role = ? WHERE model_id = ?", (role, model_id))
        self.db.commit()

    def model_with_role(self, target: str, role: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM models WHERE target = ? AND role = ? ORDER BY created_at DESC LIMIT 1",
            (target, role),
        ).fetchone()

    def models(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM models ORDER BY created_at DESC").fetchall()

    # Forecasts and scores

    def put_forecasts(self, rows: Iterable[tuple]) -> int:
        """Insert forecasts. One that is already stored is kept, so a rerun changes nothing."""
        cursor = self.db.executemany(
            "INSERT OR IGNORE INTO forecasts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            list(rows),
        )
        self.db.commit()
        return cursor.rowcount

    def forecasts(
        self, target: str | None = None, since_date: str | None = None, model_id: str | None = None
    ) -> pd.DataFrame:
        sql = "SELECT * FROM forecasts WHERE 1 = 1"
        args: list = []
        for clause, value in (
            ("target = ?", target),
            ("target_date >= ?", since_date),
            ("model_id = ?", model_id),
        ):
            if value:
                sql += f" AND {clause}"
                args.append(value)
        frame = pd.read_sql_query(sql, self.db, params=args)
        frame["ts"] = pd.to_datetime(frame["ts"], utc=True)
        return frame

    def unscored(self) -> pd.DataFrame:
        """Forecast days that are on time and have no score yet."""
        return pd.read_sql_query(
            """
            SELECT DISTINCT f.model_id, f.target, f.zone, f.target_date
            FROM forecasts f
            LEFT JOIN scores s
              ON s.model_id = f.model_id AND s.zone = f.zone AND s.target_date = f.target_date
            WHERE s.model_id IS NULL AND f.late = 0
            """,
            self.db,
        )

    def put_score(self, row: tuple) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row
        )
        self.db.commit()

    def scores(self, target: str | None = None) -> pd.DataFrame:
        sql = "SELECT * FROM scores"
        args: list = []
        if target:
            sql += " WHERE target = ?"
            args.append(target)
        return pd.read_sql_query(sql + " ORDER BY target_date", self.db, params=args)

    # Events

    def add_event(self, kind: str, target: str | None, detail: dict) -> None:
        self.db.execute(
            "INSERT INTO events (at, kind, target, detail) VALUES (?, ?, ?, ?)",
            (iso(now_utc()), kind, target, json.dumps(detail)),
        )
        self.db.commit()

    def events(self, limit: int = 50) -> list[dict]:
        rows = self.db.execute(
            "SELECT at, kind, target, detail FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            {"at": r["at"], "kind": r["kind"], "target": r["target"], **json.loads(r["detail"])}
            for r in rows
        ]
