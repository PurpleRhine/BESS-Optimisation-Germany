"""Day-by-day backtest of perfect foresight and the forecast-driven strategy under identical conditions.

* Both strategies run on exactly the same delivery days: days with complete actual prices **and** a complete
  forecast. Every excluded day is listed with its reason.
* Both use the same ``BatteryConfig`` and solver settings, and every day starts and ends at the same SoC
  (``soc_initial_frac == soc_final_frac``). Consecutive days are therefore chained consistently (each day ends
  where the next one starts) and no free energy can appear at a day boundary.
* The forecast strategy is optimised on forecast prices; its schedule is then valued at realised prices.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .battery import BatteryConfig
from .data import delivery_day_table
from .forecast import ForecastTiming, weekly_naive_forecast
from .optimize import SolverSettings, evaluate_dispatch, optimize_day


@dataclass
class BacktestResult:
    daily: pd.DataFrame          # one row per evaluated delivery day
    excluded: pd.DataFrame       # days not evaluated, with reason
    intervals: pd.DataFrame      # actual and forecast price per interval (for forecast error metrics)


def _check_energy_neutral(battery: BatteryConfig) -> None:
    if abs(battery.soc_initial_frac - battery.soc_final_frac) > 1e-12:
        raise ValueError(
            "Release 1 requires soc_initial_frac == soc_final_frac: every delivery day is energy-neutral, so "
            "days chain consistently and daily values are additive. Different values would let a day borrow "
            "energy from the next one.")


def day_slices(grid: pd.DataFrame, tz: str) -> dict[dt.date, pd.DatetimeIndex]:
    """UTC interval index of every local delivery day (one pass over the grid)."""
    local_days = grid.index.tz_convert(tz).normalize().tz_localize(None).date
    positions = pd.Series(np.arange(len(grid))).groupby(local_days).indices
    return {day: grid.index[pos] for day, pos in positions.items()}


def run_backtest(grid: pd.DataFrame, battery: BatteryConfig, settings: SolverSettings, timing: ForecastTiming,
                 grid_minutes: int = 15, days: list[dt.date] | None = None,
                 first_day: dt.date | None = None) -> BacktestResult:
    """Evaluate both strategies on every eligible delivery day.

    ``days`` restricts the evaluation to given delivery days; ``first_day`` drops earlier days (the data before it
    only serve as forecast input).
    """
    _check_energy_neutral(battery)
    if abs(battery.dt_hours * 60 - grid_minutes) > 1e-9:
        raise ValueError(f"battery.dt_hours={battery.dt_hours} does not match the {grid_minutes}-minute grid")
    tz = timing.market_timezone
    completeness = delivery_day_table(grid, tz, grid_minutes)["complete"]
    slices = day_slices(grid, tz)
    candidate_days = sorted(slices) if days is None else sorted(days)
    if first_day is not None:
        candidate_days = [d for d in candidate_days if d >= first_day]

    rows, excluded, interval_frames = [], [], []
    for day in candidate_days:
        if not completeness.get(day, False):
            excluded.append({"delivery_day": day, "reason": "incomplete actual prices"})
            continue
        index = slices[day]
        forecast = weekly_naive_forecast(grid, day, timing, index)
        if forecast is None:
            excluded.append({"delivery_day": day, "reason": "forecast source day (D-7) incomplete or missing"})
            continue
        actual = grid.loc[index, "price_eur_mwh"].to_numpy()
        predicted = forecast["forecast_eur_mwh"].to_numpy()

        perfect = optimize_day(actual, battery, settings)
        planned = optimize_day(predicted, battery, settings)
        pf_value = evaluate_dispatch(actual, perfect.charge_mw, perfect.discharge_mw, battery)
        fc_value = evaluate_dispatch(actual, planned.charge_mw, planned.discharge_mw, battery)

        row = {"delivery_day": day, "intervals": len(index),
               "source_resolution_min": int(grid.loc[index, "source_resolution_min"].max()),
               "forecast_created_at_utc": forecast["created_at_utc"].iloc[0],
               "pf_method": perfect.method, "fc_method": planned.method,
               "simultaneous_intervals": perfect.simultaneous_intervals + planned.simultaneous_intervals,
               "actual_spread_eur_mwh": float(actual.max() - actual.min())}
        row.update({f"pf_{k}": v for k, v in pf_value.items()})
        row.update({f"fc_{k}": v for k, v in fc_value.items()})
        rows.append(row)
        interval_frames.append(pd.DataFrame({"delivery_day": day, "actual_eur_mwh": actual,
                                             "forecast_eur_mwh": predicted}, index=index))

    daily = pd.DataFrame(rows)
    if not daily.empty:
        daily = daily.set_index("delivery_day")
    intervals = pd.concat(interval_frames) if interval_frames else pd.DataFrame(
        columns=["delivery_day", "actual_eur_mwh", "forecast_eur_mwh"])
    return BacktestResult(daily=daily, excluded=pd.DataFrame(excluded, columns=["delivery_day", "reason"]),
                          intervals=intervals)


def example_day_dispatch(grid: pd.DataFrame, day: dt.date, battery: BatteryConfig, settings: SolverSettings,
                         timing: ForecastTiming) -> pd.DataFrame:
    """Interval-level schedules of both strategies for one day (for the example-day figure)."""
    index = day_slices(grid, timing.market_timezone)[day]
    forecast = weekly_naive_forecast(grid, day, timing, index)
    if forecast is None:
        raise ValueError(f"No forecast available for {day}")
    actual = grid.loc[index, "price_eur_mwh"].to_numpy()
    perfect = optimize_day(actual, battery, settings)
    planned = optimize_day(forecast["forecast_eur_mwh"].to_numpy(), battery, settings)
    frame = pd.DataFrame({
        "actual_eur_mwh": actual, "forecast_eur_mwh": forecast["forecast_eur_mwh"].to_numpy(),
        "pf_net_power_mw": perfect.discharge_mw - perfect.charge_mw, "pf_soc_mwh": perfect.soc_mwh[:-1],
        "fc_net_power_mw": planned.discharge_mw - planned.charge_mw, "fc_soc_mwh": planned.soc_mwh[:-1],
    }, index=index)
    frame.attrs["pf_soc_end_mwh"] = float(perfect.soc_mwh[-1])     # SoC after the last interval
    frame.attrs["fc_soc_end_mwh"] = float(planned.soc_mwh[-1])
    return frame


def assign_split(days: pd.Index, splits: dict) -> pd.Series:
    """Label each delivery day with its chronological split (train / validation / test / none)."""
    dates = pd.to_datetime(pd.Index(days))
    labels = np.full(len(dates), "none", dtype=object)
    for name, (start, end) in splits.items():
        mask = dates >= pd.Timestamp(start)
        if end is not None:
            mask &= dates <= pd.Timestamp(end)
        labels[mask] = name
    return pd.Series(labels, index=days, name="split")
