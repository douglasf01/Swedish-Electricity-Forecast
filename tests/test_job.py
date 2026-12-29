import json
from datetime import datetime

import pytest

from elforecast.config import STOCKHOLM, TARGETS
from elforecast.job import judge, run
from elforecast.store import Store

from .test_monitor import score_rows


def test_first_morning_trains_a_champion_and_forecasts_tomorrow(replayed):
    _, summaries = replayed
    first = summaries[0]
    assert first["late"] is False and first["scored"] == 0
    # 24 hours in four zones from the champion, and no challenger yet.
    assert first["price"] == {"champion": 96, "challenger": 0}
    assert first["consumption"] == {"champion": 96, "challenger": 0}


def test_second_morning_scores_and_starts_a_challenger(replayed):
    _, summaries = replayed
    second = summaries[1]
    assert second["scored"] == 8  # two targets, four zones
    assert second["price"] == {"champion": 96, "challenger": 96}


def test_the_challenger_is_judged_after_five_shared_days(replayed):
    settings, _ = replayed
    store = Store(settings.db_path)
    events = store.events(200)
    for target in TARGETS:
        verdicts = [
            e for e in events if e["target"] == target and e["kind"] in ("promoted", "rejected")
        ]
        assert len(verdicts) == 1
        assert verdicts[0]["days"] == 5
        model_ids = {row["model_id"] for row in store.models()}
        assert verdicts[0]["champion"] in model_ids and verdicts[0]["challenger"] in model_ids
        roles = [row["role"] for row in store.models() if row["target"] == target]
        assert roles.count("champion") == 1 and roles.count("challenger") == 1
        assert roles.count("retired") == 1
        won = verdicts[0]["pinball_challenger"] < verdicts[0]["pinball_champion"]
        assert verdicts[0]["kind"] == ("promoted" if won else "rejected")
    # The files of retired models are removed, the others are kept.
    kept = {path.name for path in settings.model_dir.iterdir()}
    assert kept == {row["model_id"] for row in store.models() if row["role"] != "retired"}


def test_the_public_record_holds_champion_forecasts_only(replayed):
    settings, _ = replayed
    state = json.loads(settings.state_path.read_text())
    for target in TARGETS:
        record = state["targets"][target]["record"]
        assert record["days"] == 8
        assert record["hours"] == 8 * 96
        assert record["first_day"] == "2024-07-21" and record["last_day"] == "2024-07-28"
        assert record["mae"] > 0 and record["mae_naive"] > 0
        assert 0.6 <= record["covered"] <= 1
        names = [check["name"] for check in state["targets"][target]["checks"]]
        expected = ["inputs", "against naive", "error level", "intervals"]
        if target == "consumption":
            expected.insert(1, "load forecast")
        assert names == expected
        newest = state["targets"][target]["zones"]["SE3"]["forecast"][-1]
        assert newest[6] == "2024-07-29" and newest[5] == 0


def test_a_rerun_the_same_morning_changes_no_forecast(replayed):
    settings, _ = replayed
    store = Store(settings.db_path)
    before = store.forecasts("price").sort_values(["model_id", "zone", "ts"]).reset_index(drop=True)
    store.close()
    again = run(settings, now=datetime(2024, 7, 28, 11, 30, tzinfo=STOCKHOLM), fetch=None)
    assert again["price"] == {"champion": 0, "challenger": 0}
    after = Store(settings.db_path).forecasts("price")
    after = after.sort_values(["model_id", "zone", "ts"]).reset_index(drop=True)
    assert before.equals(after)


def test_a_run_after_noon_is_marked_late(settings, store):
    store.close()
    summary = run(settings, now=datetime(2024, 7, 20, 13, 5, tzinfo=STOCKHOLM), fetch=None)
    assert summary["late"] is True
    forecasts = Store(settings.db_path).forecasts("price")
    assert len(forecasts) == 96 and forecasts["late"].eq(1).all()


def registry_with_scores(settings, store, challenger_loss: float, days: int) -> None:
    for model_id, role in (("old", "champion"), ("new", "challenger")):
        store.add_model(model_id, "price", role, "2024-07-01", 100, {})
        (settings.model_dir / model_id).mkdir(parents=True)
    rows = [
        score_rows("old", "champion", days, 5.0, pinball=2.0),
        score_rows("new", "challenger", days, 5.0, pinball=challenger_loss),
    ]
    for frame in rows:
        for row in frame.itertuples(index=False):
            store.put_score(
                (
                    row.model_id,
                    row.role,
                    row.target,
                    row.zone,
                    row.target_date,
                    row.hours,
                    row.mae,
                    row.mae_naive,
                    row.pinball,
                    row.covered,
                    row.width,
                    "now",
                )
            )


def roles(store) -> dict[str, str]:
    return {row["model_id"]: row["role"] for row in store.models()}


def test_judge_promotes_a_challenger_that_scored_better(settings, store):
    registry_with_scores(settings, store, challenger_loss=1.5, days=5)
    judge(store, settings, "price", alert=False)
    assert roles(store) == {"old": "retired", "new": "champion"}
    assert not (settings.model_dir / "old").exists()


def test_judge_keeps_the_champion_when_the_challenger_is_no_better(settings, store):
    registry_with_scores(settings, store, challenger_loss=2.0, days=5)
    judge(store, settings, "price", alert=False)
    assert roles(store) == {"old": "champion", "new": "retired"}


@pytest.mark.parametrize(("alert", "expected"), [(False, "challenger"), (True, "champion")])
def test_an_alert_shortens_the_shadow_period(settings, store, alert, expected):
    registry_with_scores(settings, store, challenger_loss=1.5, days=3)
    judge(store, settings, "price", alert=alert)
    assert roles(store)["new"] == expected
