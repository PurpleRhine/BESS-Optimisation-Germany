"""Backtest consistency tests on SYNTHETIC price grids."""

import dataclasses
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from bess_arbitrage.backtest import assign_split, run_backtest
from bess_arbitrage.metrics import summarize

from .conftest import synthetic_grid


def test_both_strategies_share_days_and_perfect_foresight_is_an_upper_bound(battery, settings, timing):
    grid = synthetic_grid("2024-05-01", 21)
    result = run_backtest(grid, battery, settings, timing)
    daily = result.daily
    assert len(daily) == 14                                   # first 7 days have no D-7 source
    assert set(result.excluded["reason"]) == {"forecast source day missing or incomplete (weekly_naive)"}
    assert (daily["pf_net_eur"] >= daily["fc_net_eur"] - 1e-6).all()
    assert (daily["simultaneous_intervals"] == 0).all()
    assert daily["forecast_created_at_utc"].notna().all()


def test_unequal_start_and_end_soc_is_rejected(battery, settings, timing):
    grid = synthetic_grid("2024-05-01", 10)
    unequal = dataclasses.replace(battery, soc_final_frac=0.6)
    with pytest.raises(ValueError):
        run_backtest(grid, unequal, settings, timing)


def test_interval_length_must_match_grid(battery, settings, timing):
    grid = synthetic_grid("2024-05-01", 10)
    with pytest.raises(ValueError):
        run_backtest(grid, dataclasses.replace(battery, dt_hours=1.0), settings, timing)


def test_capture_rate_hidden_when_denominator_not_positive():
    days = pd.Index([dt.date(2024, 1, 1), dt.date(2024, 1, 2)])
    zeros = {f"{s}_{c}": [0.0, 0.0] for s in ("pf", "fc")
             for c in ("gross_eur", "degradation_eur", "charged_mwh", "discharged_mwh", "cycles")}
    daily = pd.DataFrame({**zeros, "pf_net_eur": [-5.0, 2.0], "fc_net_eur": [-8.0, 1.0]}, index=days)
    table = summarize(daily, pd.Series("all", index=days), power_mw=1.0, min_pf_net=1.0)
    assert not table.loc["all", "capture_interpretable"]
    assert np.isnan(table.loc["all", "capture_rate"])
    assert table.loc["all", "value_gap_eur_per_mw_per_day"] == pytest.approx((-3.0 - -7.0) / 2)


def test_chronological_split_labels():
    days = pd.Index([dt.date(2022, 12, 31), dt.date(2023, 1, 1), dt.date(2025, 6, 1)])
    splits = {"train": ["2019-01-01", "2022-12-31"], "validation": ["2023-01-01", "2024-12-31"],
              "test": ["2025-01-01", None]}
    assert assign_split(days, splits).tolist() == ["train", "validation", "test"]


def test_rolling_mode_chains_soc_and_returns_to_target(battery, settings, timing):
    grid = synthetic_grid("2024-05-01", 21)
    result = run_backtest(grid, battery, settings, timing, mode="rolling", horizon_days=2)
    daily = result.daily
    for strategy in ("pf", "fc"):
        starts = daily[f"{strategy}_soc_start_mwh"].to_numpy()
        ends = daily[f"{strategy}_soc_end_mwh"].to_numpy()
        assert starts[0] == pytest.approx(battery.soc_initial_mwh)
        assert np.allclose(starts[1:], ends[:-1])                       # carried across midnight
        assert ends[-1] == pytest.approx(battery.soc_final_mwh, abs=1e-6)  # last day has a one-day horizon
    assert daily["horizon_days"].iloc[0] == 2 and daily["horizon_days"].iloc[-1] == 1
    assert (daily["simultaneous_intervals"] == 0).all()


def test_rolling_mode_resets_after_a_gap(battery, settings, timing):
    grid = synthetic_grid("2024-05-01", 24)
    gap_day = grid.index[(grid.index.tz_convert("Europe/Berlin").date == dt.date(2024, 5, 15))]
    grid.loc[gap_day[:4], "price_eur_mwh"] = np.nan                      # 15 May incomplete
    result = run_backtest(grid, battery, settings, timing, mode="rolling")
    daily = result.daily
    assert dt.date(2024, 5, 15) not in daily.index
    assert daily.loc[dt.date(2024, 5, 14), "horizon_days"] == 1          # plans back to target before the gap
    assert daily.loc[dt.date(2024, 5, 14), "pf_soc_end_mwh"] == pytest.approx(battery.soc_final_mwh, abs=1e-6)
    assert daily.loc[dt.date(2024, 5, 16), "chain_reset"]


def test_hourly_average_grid_replaces_quarter_hours_by_hourly_mean():
    from bess_arbitrage.backtest import hourly_average_grid

    grid = synthetic_grid("2025-10-01", 1)
    averaged = hourly_average_grid(grid, grid.index[0])
    first_hour = grid["price_eur_mwh"].iloc[:4].mean()
    assert averaged["price_eur_mwh"].iloc[:4].tolist() == pytest.approx([first_hour] * 4)
    assert (averaged["source_resolution_min"] == 60).all()
