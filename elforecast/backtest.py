"""Walk-forward backtest: what the live routine would have scored over the past year.

Every Monday the model is refitted on the delivery days whose outcomes were known by then, and
it then forecasts Tuesday to the following Monday, one day at a time, with the features each
day would have had. This is the weekly retraining of the live job without the champion and
challenger comparison.

    python -m elforecast.backtest --weeks 52
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from .config import STOCKHOLM, TARGETS, UNITS, WEATHER_START, ZONES, Settings
from .features import build_frame, last_training_day, load_inputs
from .metrics import score
from .model import QuantileModel
from .store import Store


def last_complete_day(frame: pd.DataFrame) -> date:
    """The last delivery day with an outcome for every zone and hour."""
    known = frame.groupby("target_date")["y"].apply(lambda y: y.notna().all())
    return date.fromisoformat(known[known].index.max())


def walk_forward(frame: pd.DataFrame, target: str, weeks: int, path: Path) -> pd.DataFrame:
    """Forecast `weeks` weeks and return all rows. Each finished week is appended to `path`,
    and weeks already in that file are skipped, so an interrupted run continues where it was."""
    end = last_complete_day(frame)
    # The last issue day is the latest Monday whose forecast week is complete.
    last_issue = end - timedelta(days=7)
    last_issue -= timedelta(days=last_issue.weekday())
    done = set(pd.read_csv(path, usecols=["issue"])["issue"]) if path.exists() else set()
    for week in range(weeks - 1, -1, -1):
        issue = last_issue - timedelta(weeks=week)
        if issue.isoformat() in done:
            continue
        train = frame[frame["target_date"] <= last_training_day(target, issue).isoformat()]
        first, last = issue + timedelta(days=1), issue + timedelta(days=7)
        test = frame[frame["target_date"].between(first.isoformat(), last.isoformat())]
        started = time.time()
        model = QuantileModel(target).fit(train)
        columns = ["ts", "zone", "target_date", "y", "naive", "naive_week"]
        columns += [name for name in ("operator",) if name in test]
        rows = pd.concat([test[columns], model.predict(test)], axis=1).assign(
            issue=issue.isoformat()
        )
        rows.to_csv(path, mode="a", header=not path.exists(), index=False)
        week_score = score(rows)
        print(
            f"{target} {first}..{last} rows={len(train)} skill={week_score['skill']:.2f} "
            f"covered={week_score['covered']:.2f} {time.time() - started:.0f}s",
            flush=True,
        )
    predictions = pd.read_csv(path)
    wanted = (last_issue - timedelta(weeks=weeks - 1)).isoformat()
    return predictions[predictions["issue"].between(wanted, last_issue.isoformat())]


def rounded(scores: dict[str, float]) -> dict[str, float]:
    return {name: round(value, 4) for name, value in scores.items()}


def summarise(predictions: pd.DataFrame, target: str) -> dict:
    by_month = predictions.assign(month=predictions["target_date"].str[:7]).groupby("month")
    summary = {
        "unit": UNITS[target],
        "first_day": predictions["target_date"].min(),
        "last_day": predictions["target_date"].max(),
        "all": rounded(score(predictions)),
        "zones": {z: rounded(score(predictions[predictions["zone"] == z])) for z in ZONES},
        "months": {month: rounded(score(group)) for month, group in by_month},
    }
    if target == "price":
        weekly = predictions.assign(naive=predictions["naive_week"])
        summary["mae_naive_week"] = round(score(weekly)["mae_naive"], 4)
    if "operator" in predictions:
        summary["operator"] = against_operator(predictions)
    return summary


def against_operator(predictions: pd.DataFrame) -> dict:
    """The grid operator's own day-ahead forecast as the forecast to beat, on the hours where
    it exists. `mae` is the model's error on those same hours."""
    rows = predictions.dropna(subset=["operator", "y", "q_mid"])

    def errors(part: pd.DataFrame) -> dict[str, float]:
        mae = float((part["y"] - part["q_mid"]).abs().mean())
        operator = float((part["y"] - part["operator"]).abs().mean())
        return {
            "hours": len(part),
            "mae": round(mae, 4),
            "mae_operator": round(operator, 4),
            "skill": round(1 - mae / operator, 4),
        }

    return {
        "all": errors(rows),
        "zones": {zone: errors(rows[rows["zone"] == zone]) for zone in ZONES},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weeks", type=int, default=52)
    parser.add_argument("--out", type=Path, default=Path("results/backtest.json"))
    parser.add_argument(
        "--resume",
        action="store_true",
        help="keep the weeks an interrupted run already forecast (same code and data only)",
    )
    args = parser.parse_args()

    settings = Settings()
    store = Store(settings.db_path)
    start = datetime.strptime(WEATHER_START, "%Y-%m-%d").date()
    today = datetime.now(STOCKHOLM).date()
    inputs = load_inputs(store, (pd.Timestamp(start) - pd.Timedelta(days=30)).isoformat() + "Z")

    results = {"weeks": args.weeks, "run_on": today.isoformat(), "targets": {}}
    for target in TARGETS:
        frame = build_frame(inputs, target, start, today + timedelta(days=1))
        path = settings.data_dir / f"backtest_{target}.csv"
        if not args.resume:
            path.unlink(missing_ok=True)
        predictions = walk_forward(frame, target, args.weeks, path)
        results["targets"][target] = summarise(predictions, target)
        print(json.dumps(results["targets"][target]["all"]))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n")
    store.close()


if __name__ == "__main__":
    main()
