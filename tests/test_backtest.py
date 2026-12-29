import pandas as pd
import pytest

from elforecast.backtest import against_operator
from elforecast.config import ZONES


def test_the_operator_comparison_uses_only_hours_where_its_forecast_exists():
    rows = pd.DataFrame(
        {
            "zone": ["SE1", "SE1", "SE1", "SE2", "SE3", "SE4"],
            "y": [100.0, 100.0, 100.0, 200.0, 300.0, 400.0],
            "q_mid": [90.0, 110.0, 150.0, 190.0, 290.0, 390.0],
            "operator": [80.0, 120.0, None, 180.0, 280.0, 380.0],
        }
    )
    result = against_operator(rows)
    assert set(result["zones"]) == set(ZONES)
    # The third SE1 hour has no operator forecast, so the model's miss of 50 is left out.
    assert result["zones"]["SE1"] == {"hours": 2, "mae": 10.0, "mae_operator": 20.0, "skill": 0.5}
    assert result["all"]["hours"] == 5 and result["all"]["skill"] == pytest.approx(0.5)
