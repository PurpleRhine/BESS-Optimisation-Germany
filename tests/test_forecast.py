"""Forecast causality tests on SYNTHETIC price grids."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from bess_arbitrage.backtest import day_slices
from bess_arbitrage.forecast import LeakageError, check_causality, weekly_naive_forecast

from .conftest import TZ, synthetic_grid


def test_forecast_equals_same_interval_one_week_earlier(timing):
    grid = synthetic_grid("2024-05-01", 15)
    day = dt.date(2024, 5, 10)
    index = day_slices(grid, TZ)[day]
    forecast = weekly_naive_forecast(grid, day, timing, index)
    expected = grid.loc[day_slices(grid, TZ)[dt.date(2024, 5, 3)], "price_eur_mwh"].to_numpy()
    assert forecast["forecast_eur_mwh"].to_numpy() == pytest.approx(expected)


def test_forecast_uses_only_values_known_at_creation(timing):
    grid = synthetic_grid("2024-05-01", 15)
    day = dt.date(2024, 5, 10)
    forecast = weekly_naive_forecast(grid, day, timing, day_slices(grid, TZ)[day])
    created = forecast["created_at_utc"].iloc[0]
    assert created == pd.Timestamp("2024-05-09 11:00").tz_localize(TZ).tz_convert("UTC")
    assert (pd.DatetimeIndex(forecast["source_utc"]) < created).all()
    # Changing prices after the creation time must not change the forecast.
    tampered = grid.copy()
    tampered.loc[tampered.index >= created, "price_eur_mwh"] = 9999.0
    again = weekly_naive_forecast(tampered, day, timing, day_slices(grid, TZ)[day])
    assert again["forecast_eur_mwh"].to_numpy() == pytest.approx(forecast["forecast_eur_mwh"].to_numpy())


def test_causality_check_rejects_unpublished_days(timing):
    day = dt.date(2024, 5, 10)
    check_causality(day, [dt.date(2024, 5, 9)], timing)        # published 8 May 13:00 < 9 May 11:00
    with pytest.raises(LeakageError):
        check_causality(day, [day], timing)                     # published 9 May 13:00 > 9 May 11:00


def test_forecast_across_spring_dst_switch_has_no_gaps(timing):
    grid = synthetic_grid("2024-03-25", 14)       # contains 31 March 2024 (23-hour day)
    day = dt.date(2024, 4, 7)                     # source day 31 March lacks 02:00-02:59 local
    index = day_slices(grid, TZ)[day]
    forecast = weekly_naive_forecast(grid, day, timing, index)
    assert len(forecast) == 96
    assert not forecast["forecast_eur_mwh"].isna().any()


def test_incomplete_source_day_gives_no_forecast(timing):
    grid = synthetic_grid("2024-05-01", 15)
    source = day_slices(grid, TZ)[dt.date(2024, 5, 3)]
    grid.loc[source[10], "price_eur_mwh"] = np.nan
    day = dt.date(2024, 5, 10)
    assert weekly_naive_forecast(grid, day, timing, day_slices(grid, TZ)[day]) is None


def test_latest_known_day_and_daily_naive_for_the_second_horizon_day(timing):
    from bess_arbitrage.forecast import make_forecast, source_days

    created = timing.created_at(dt.date(2024, 5, 10))                 # 9 May, 11:00
    assert timing.latest_known_day(created) == dt.date(2024, 5, 9)    # 9 May was published on 8 May, 13:00
    assert source_days("daily_naive", dt.date(2024, 5, 11), timing, created) == [dt.date(2024, 5, 9)]
    assert source_days("weekly_naive", dt.date(2024, 5, 11), timing, created) == [dt.date(2024, 5, 4)]
    assert len(source_days("profile_4w", dt.date(2024, 5, 10), timing, created)) == 4
    grid = synthetic_grid("2024-04-01", 45)
    index = day_slices(grid, TZ)[dt.date(2024, 5, 11)]
    ahead = make_forecast(grid, dt.date(2024, 5, 11), timing, index, "profile_4w", created_at=created)
    assert (pd.DatetimeIndex(ahead["source_utc"]) < created).all()
    # D-1 prices are known before the bid although part of D-1 is delivered after it: publication time counts.
    daily = make_forecast(grid, dt.date(2024, 5, 10), timing, day_slices(grid, TZ)[dt.date(2024, 5, 10)],
                          "daily_naive")
    assert (daily["source_published_at_utc"] <= daily["created_at_utc"]).all()
    assert (pd.DatetimeIndex(daily["source_utc"]) > created).any()
