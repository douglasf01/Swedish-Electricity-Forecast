"""The daily routine. Run it every morning before 12:00 Swedish time.

    python -m elforecast.job

1. Fetch new prices, consumption, load forecasts and weather.
2. Score every earlier forecast whose outcomes have arrived.
3. Check for drift in the inputs, the errors and the intervals, and that the grid operator's
   load forecast for tomorrow has been published.
4. Judge the challenger against the champion once it has shadowed long enough, and promote it
   only if it scored better on the same days.
5. Train a new challenger when there is none.
6. Forecast tomorrow with both models. Only the champion's forecast is published.
7. Write state.json for the web page.

Every step can be repeated. A forecast that is already stored is never overwritten.
"""

from __future__ import annotations

import logging
import shutil
from datetime import date, datetime, timedelta

import pandas as pd

from . import ingest
from .cloud.storage import make_storage
from .config import STOCKHOLM, TARGETS, WEATHER_START, Settings
from .features import build_frame, last_training_day, load_inputs
from .model import QuantileModel
from .monitor import compare, error_checks, input_check, load_forecast_check, score_pending
from .publish import build_state, write_state
from .store import Store, iso

log = logging.getLogger("elforecast.job")


def first_day() -> date:
    """The first delivery day the feature frames cover."""
    return datetime.strptime(WEATHER_START, "%Y-%m-%d").date()


def pandas_frames(store, today: date):
    """A function that builds the feature frame of a target with pandas, for every delivery
    day up to tomorrow. The live weather forecast is used from today on."""
    start = first_day()
    since = iso(pd.Timestamp(start, tz="UTC") - pd.Timedelta(days=30))
    inputs = load_inputs(store, since, live_from=pd.Timestamp(today, tz=STOCKHOLM))
    return lambda target: build_frame(inputs, target, start, today + timedelta(days=1))


def train(
    store: Store, settings: Settings, frame: pd.DataFrame, target: str, role: str, today: date
) -> str:
    """Fit on every delivery day whose outcome is known, and register the model."""
    last = last_training_day(target, today).isoformat()
    rows = frame[frame["y"].notna() & (frame["target_date"] <= last)]
    model = QuantileModel(target).fit(rows, settings.calibration_days)
    model_id = f"{target}-{today:%Y%m%d}"
    taken = {row["model_id"] for row in store.models()}
    suffix = 2
    while model_id in taken:
        model_id = f"{target}-{today:%Y%m%d}-{suffix}"
        suffix += 1
    model.save(settings.model_dir / model_id)
    store.add_model(
        model_id, target, role, model.meta["trained_through"], model.meta["n_rows"], model.meta
    )
    store.add_event(
        "trained",
        target,
        {"model": model_id, "role": role, "trained_through": model.meta["trained_through"]},
    )
    log.info("trained %s as %s through %s", model_id, role, model.meta["trained_through"])
    return model_id


def retire(store: Store, settings: Settings, model_id: str) -> None:
    store.set_role(model_id, "retired")
    shutil.rmtree(settings.model_dir / model_id, ignore_errors=True)


def judge(store: Store, settings: Settings, target: str, alert: bool) -> None:
    """Promote the challenger if it beat the champion on the days both were scored."""
    champion = store.model_with_role(target, "champion")
    challenger = store.model_with_role(target, "challenger")
    if champion is None or challenger is None:
        return
    result = compare(store.scores(target), champion["model_id"], challenger["model_id"])
    needed = settings.shadow_days_on_alert if alert else settings.shadow_days
    if result["days"] < needed:
        return
    detail = {
        "champion": champion["model_id"],
        "challenger": challenger["model_id"],
        "days": result["days"],
        "pinball_champion": result["champion"],
        "pinball_challenger": result["challenger"],
    }
    if result["challenger"] < result["champion"]:
        retire(store, settings, champion["model_id"])
        store.set_role(challenger["model_id"], "champion")
        store.add_event("promoted", target, detail)
        log.info("promoted %s over %s: %s", challenger["model_id"], champion["model_id"], result)
    else:
        retire(store, settings, challenger["model_id"])
        store.add_event("rejected", target, detail)
        log.info("kept %s, rejected %s: %s", champion["model_id"], challenger["model_id"], result)


def forecast(
    store: Store,
    settings: Settings,
    frame: pd.DataFrame,
    target: str,
    role: str,
    tomorrow: date,
    issued_at: pd.Timestamp,
    late: bool,
) -> int:
    row = store.model_with_role(target, role)
    if row is None:
        return 0
    rows = frame[frame["target_date"] == tomorrow.isoformat()]
    if rows.empty:
        log.error("no inputs to forecast %s for %s", target, tomorrow)
        return 0
    model = QuantileModel.load(settings.model_dir / row["model_id"])
    prediction = model.predict(rows)
    records = [
        (
            row["model_id"],
            role,
            target,
            zone,
            iso(ts),
            tomorrow.isoformat(),
            iso(issued_at),
            int(late),
            float(low),
            float(mid),
            float(high),
            None if pd.isna(naive) else float(naive),
        )
        for zone, ts, naive, low, mid, high in zip(
            rows["zone"],
            rows["ts"],
            rows["naive"],
            prediction["q_low"],
            prediction["q_mid"],
            prediction["q_high"],
            strict=True,
        )
    ]
    return store.put_forecasts(records)


def run(
    settings: Settings, now: datetime | None = None, fetch=ingest.sync, store=None, frames=None
) -> dict:
    """One daily run. `now` and `fetch` are parameters so that tests can replay days offline.

    `store` and `frames` let the same routine run on other tables than the SQLite file: `store`
    answers to the calls of `Store`, and `frames` returns the feature frame of a target. Without
    them the SQLite store is used and the frames are built with pandas.
    """
    now = now or datetime.now(STOCKHOLM)
    now = now.astimezone(STOCKHOLM)
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    late = now.hour >= settings.gate_hour
    store = store or Store(settings.db_path)
    summary: dict = {"today": today.isoformat(), "late": late}

    if fetch is not None:
        summary["fetched"] = fetch(store, today)
    summary["scored"] = score_pending(store)

    frames = frames or pandas_frames(store, today)

    checks: dict[str, list[dict]] = {}
    for target in TARGETS:
        frame = frames(target)
        scores = store.scores(target)
        checks[target] = error_checks(scores)
        alert = any(c["status"] == "alert" and c["name"] != "intervals" for c in checks[target])

        judge(store, settings, target, alert)
        champion = store.model_with_role(target, "champion")
        if champion is None:
            train(store, settings, frame, target, "champion", today)
        elif store.model_with_role(target, "challenger") is None:
            last = last_training_day(target, today).isoformat()
            newest = frame.loc[
                frame["y"].notna() & (frame["target_date"] <= last), "target_date"
            ].max()
            # A challenger is only worth training once there is data the champion has not seen.
            if newest > champion["trained_through"]:
                train(store, settings, frame, target, "challenger", today)

        champion = store.model_with_role(target, "champion")
        ranges = QuantileModel.load(settings.model_dir / champion["model_id"]).meta["ranges"]
        week_ago = (today - timedelta(days=6)).isoformat()
        checks[target].insert(0, input_check(frame[frame["target_date"] >= week_ago], ranges))
        if target == "consumption":
            delivery_day = frame[frame["target_date"] == tomorrow.isoformat()]
            checks[target].insert(1, load_forecast_check(delivery_day))
        for check in checks[target]:
            if check["status"] == "alert":
                log.warning("ALERT %s %s: %s", target, check["name"], check["text"])
                store.add_event("alert", target, {"check": check["name"], "text": check["text"]})

        issued = pd.Timestamp(now)
        summary[target] = {
            role: forecast(store, settings, frame, target, role, tomorrow, issued, late)
            for role in ("champion", "challenger")
        }

    write_state(build_state(store, settings, today, checks), settings)
    store.close()
    log.info("run finished: %s", summary)
    return summary


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs every request at INFO, which buries the job's own lines.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()
    storage = make_storage(settings)
    storage.pull()
    run(settings)
    storage.push()


if __name__ == "__main__":
    main()
