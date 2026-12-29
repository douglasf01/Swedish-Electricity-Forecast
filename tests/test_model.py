from datetime import date

import numpy as np
import pandas as pd
import pytest

from elforecast import model as model_module
from elforecast.features import build_frame, load_inputs
from elforecast.metrics import pinball, score
from elforecast.model import QuantileModel, conformal_offset, feature_ranges


@pytest.fixture
def frames(store):
    inputs = load_inputs(store, "2024-01-01T00:00:00Z")
    return {
        target: build_frame(inputs, target, date(2024, 4, 1), date(2024, 8, 10))
        for target in ("price", "consumption")
    }


def test_conformal_offset_widens_a_narrow_interval_and_narrows_a_wide_one():
    y = np.linspace(0, 1, 1001)
    zeros = np.zeros_like(y)
    # The interval [0.4, 0.6] must grow by 0.35 on each side to hold 90 % of a uniform outcome.
    assert conformal_offset(zeros + 0.4, zeros + 0.6, y) == pytest.approx(0.35, abs=0.005)
    assert conformal_offset(zeros - 1, zeros + 2, y) == pytest.approx(-1.05, abs=0.005)


def test_pinball_loss():
    assert pinball(np.array([10.0]), np.array([8.0]), 0.95)[0] == pytest.approx(1.9)
    assert pinball(np.array([10.0]), np.array([12.0]), 0.95)[0] == pytest.approx(0.1)


@pytest.mark.parametrize("target", ["price", "consumption"])
def test_fit_beats_naive_and_covers_on_later_days(frames, target, monkeypatch):
    monkeypatch.setattr(model_module, "ROUNDS", 200)
    frame = frames[target]
    train, test = (
        frame[frame["target_date"] <= "2024-07-20"],
        frame[frame["target_date"] > "2024-07-20"],
    )
    model = QuantileModel(target).fit(train)
    prediction = model.predict(test)
    assert (prediction["q_low"] <= prediction["q_mid"]).all()
    assert (prediction["q_mid"] <= prediction["q_high"]).all()
    result = score(pd.concat([test[["y", "naive"]], prediction], axis=1))
    assert result["skill"] > 0.1
    assert 0.75 <= result["covered"] <= 0.99
    assert model.meta["trained_through"] == "2024-07-20"


def test_saved_model_predicts_the_same(frames, tmp_path):
    frame = frames["price"]
    model = QuantileModel("price").fit(frame[frame["target_date"] <= "2024-07-20"])
    model.save(tmp_path / "m")
    loaded = QuantileModel.load(tmp_path / "m")
    test = frame[frame["target_date"] > "2024-08-01"]
    pd.testing.assert_frame_equal(model.predict(test), loaded.predict(test), atol=1e-9)
    assert loaded.meta == model.meta


def test_feature_ranges_skip_the_calendar(frames):
    ranges = feature_ranges(frames["consumption"], ["hour", "temp", "c_week_mean"])
    assert set(ranges) == {"temp", "c_week_mean"}
    low, high = ranges["c_week_mean"]["SE3"]
    assert 7000 < low < high < 11000
