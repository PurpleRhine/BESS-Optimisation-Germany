"""Shared fixtures. ALL DATA IN THIS FILE ARE SYNTHETIC and exist only for unit tests.

They are never used for figures, tables or any statement about historical results.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from bess_arbitrage.battery import BatteryConfig
from bess_arbitrage.forecast import ForecastTiming
from bess_arbitrage.optimize import SolverSettings

TZ = "Europe/Berlin"


def synthetic_grid(first_day: str, days: int, seed: int = 0) -> pd.DataFrame:
    """SYNTHETIC 15-minute price grid: daily sine shape plus noise, on the true UTC axis of local days."""
    start = pd.Timestamp(first_day).tz_localize(TZ).tz_convert("UTC")
    end = (pd.Timestamp(first_day) + pd.Timedelta(days=days)).tz_localize(TZ).tz_convert("UTC")
    index = pd.date_range(start, end, freq="15min", inclusive="left", tz="UTC", name="start_utc")
    local_hour = index.tz_convert(TZ).hour + index.tz_convert(TZ).minute / 60
    rng = np.random.default_rng(seed)
    prices = 60 + 40 * np.sin((local_hour - 6) / 24 * 2 * np.pi) + rng.normal(0, 8, len(index))
    return pd.DataFrame({"price_eur_mwh": prices, "source_resolution_min": 15}, index=index)


@pytest.fixture
def battery() -> BatteryConfig:
    return BatteryConfig(power_mw=1.0, energy_mwh=2.0, eta_charge=0.95, eta_discharge=0.95, soc_min_frac=0.05,
                         soc_max_frac=0.95, soc_initial_frac=0.5, soc_final_frac=0.5,
                         degradation_eur_per_mwh=5.0, dt_hours=0.25)


@pytest.fixture
def settings() -> SolverSettings:
    return SolverSettings()


@pytest.fixture
def timing() -> ForecastTiming:
    return ForecastTiming(TZ, "11:00", "13:00")


@pytest.fixture
def base_config() -> dict:
    return {
        "market": {"market_timezone": TZ, "eic_code": "10Y1001A1001A82H"},
        "data": {"grid_minutes": 15, "price_warning_range_eur_mwh": [-500, 5000], "min_year_coverage": 0.995},
    }
