"""Backtest of perfect foresight and a forecast-driven strategy under identical conditions.

Two modes (``backtest.mode`` in config.yaml):

``rolling`` (default from release 1.1)
    Each delivery day D is planned over a horizon of ``horizon_days`` consecutive days (default 2: D and D+1);
    only the schedule for D is executed. The SoC is carried from day to day, so energy can be moved across
    midnight. The plan must return to ``soc_final`` at the end of the horizon, not at the end of every day.
    Perfect foresight plans with the realised prices of the whole horizon; the forecast strategy with forecasts
    for every horizon day, all made at the bid time of D (D-1, 11:00). Both start the first evaluated day at
    ``soc_initial`` and use the same horizon. A missing day breaks the chain: the day before it plans to
    ``soc_final`` at its own end, and the next evaluated day starts at ``soc_initial`` again, so no energy is
    created or lost at a gap.

``daily_neutral`` (release 1.0)
    Every day starts at ``soc_initial`` and ends at ``soc_final`` (equal), optimised on its own prices only.

In both modes the forecast schedule is valued at realised prices, both strategies use the same days, battery and
solver, and every excluded day is listed with its reason. In rolling mode the perfect-foresight value is an upper
bound for the same horizon, not a global optimum over all days, and on single days the forecast strategy can be
ahead (different SoC paths).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .battery import BatteryConfig
from .data import delivery_day_table
from .forecast import ForecastTiming, canonical_method, make_forecast
from .optimize import SolverSettings, evaluate_dispatch, optimize_day

MODES = ("rolling", "daily_neutral")


@dataclass
class BacktestResult:
    daily: pd.DataFrame          # one row per evaluated delivery day
    excluded: pd.DataFrame       # days not evaluated, with reason
    intervals: pd.DataFrame      # per interval: prices, forecast and executed schedules of both strategies


def day_slices(grid: pd.DataFrame, tz: str) -> dict[dt.date, pd.DatetimeIndex]:
    """UTC interval index of every local delivery day (one pass over the grid)."""
    local_days = grid.index.tz_convert(tz).normalize().tz_localize(None).date
    positions = pd.Series(np.arange(len(grid))).groupby(local_days).indices
    return {day: grid.index[pos] for day, pos in positions.items()}


def _check_inputs(battery: BatteryConfig, grid_minutes: int, mode: str, horizon_days: int) -> None:
    if mode not in MODES:
        raise ValueError(f"backtest mode must be one of {MODES}, got {mode!r}")
    if mode == "daily_neutral" and abs(battery.soc_initial_frac - battery.soc_final_frac) > 1e-12:
        raise ValueError("daily_neutral mode requires soc_initial_frac == soc_final_frac (energy-neutral days)")
    if horizon_days < 1:
        raise ValueError("horizon_days must be >= 1")
    if abs(battery.dt_hours * 60 - grid_minutes) > 1e-9:
        raise ValueError(f"battery.dt_hours={battery.dt_hours} does not match the {grid_minutes}-minute grid")


def run_backtest(grid: pd.DataFrame, battery: BatteryConfig, settings: SolverSettings, timing: ForecastTiming,
                 grid_minutes: int = 15, days: list[dt.date] | None = None, first_day: dt.date | None = None,
                 mode: str = "daily_neutral", horizon_days: int = 2,
                 forecast_method: str = "weekly_naive") -> BacktestResult:
    """Evaluate perfect foresight and the forecast strategy day by day (see module docstring).

    ``days`` restricts the evaluation to given delivery days; ``first_day`` drops earlier days (the data before it
    only serve as forecast input). In rolling mode a horizon only extends into days that are themselves evaluated.
    """
    _check_inputs(battery, grid_minutes, mode, horizon_days)
    method = canonical_method(forecast_method)
    horizon = horizon_days if mode == "rolling" else 1
    tz = timing.market_timezone
    completeness = delivery_day_table(grid, tz, grid_minutes)["complete"]
    slices = day_slices(grid, tz)
    candidates = sorted(slices) if days is None else sorted(d for d in days if d in slices)
    if first_day is not None:
        candidates = [d for d in candidates if d >= first_day]

    # Forecast of each candidate day made at its own bid time (needed to decide which days are evaluable).
    own_forecasts, excluded = {}, []
    for day in candidates:
        if not completeness.get(day, False):
            excluded.append({"delivery_day": day, "reason": "incomplete actual prices"})
            continue
        forecast = make_forecast(grid, day, timing, slices[day], method)
        if forecast is None:
            excluded.append({"delivery_day": day, "reason": f"forecast source day missing or incomplete ({method})"})
            continue
        own_forecasts[day] = forecast
    evaluable = sorted(own_forecasts)
    evaluable_set = set(evaluable)

    soc = {"pf": battery.soc_initial_mwh, "fc": battery.soc_initial_mwh}
    previous: dt.date | None = None
    rows, interval_frames = [], []
    for day in evaluable:
        chain_reset = mode == "rolling" and previous is not None and day - previous != dt.timedelta(days=1)
        if mode == "daily_neutral" or chain_reset or previous is None:
            soc = {"pf": battery.soc_initial_mwh, "fc": battery.soc_initial_mwh}
        horizon_days_used = [day]
        for k in range(1, horizon):
            nxt = day + dt.timedelta(days=k)
            if nxt not in evaluable_set:
                break
            horizon_days_used.append(nxt)
        lengths = [len(slices[d]) for d in horizon_days_used]
        actual = np.concatenate([grid.loc[slices[d], "price_eur_mwh"].to_numpy() for d in horizon_days_used])
        bid_time = timing.created_at(day)
        forecast_parts = [own_forecasts[day]["forecast_eur_mwh"].to_numpy()]
        for nxt in horizon_days_used[1:]:
            ahead = make_forecast(grid, nxt, timing, slices[nxt], method, created_at=bid_time)
            if ahead is None:                 # cannot happen for evaluable days with these methods; keep it safe
                horizon_days_used = horizon_days_used[: len(forecast_parts)]
                lengths = lengths[: len(forecast_parts)]
                actual = actual[: sum(lengths)]
                break
            forecast_parts.append(ahead["forecast_eur_mwh"].to_numpy())
        predicted = np.concatenate(forecast_parts)

        n = lengths[0]
        actual_day = actual[:n]
        row = {"delivery_day": day, "intervals": n, "horizon_days": len(horizon_days_used),
               "chain_reset": bool(chain_reset),
               "source_resolution_min": int(grid.loc[slices[day], "source_resolution_min"].max()),
               "forecast_created_at_utc": bid_time, "actual_spread_eur_mwh": float(actual_day.max() - actual_day.min())}
        schedules = {}
        for strategy, prices in (("pf", actual), ("fc", predicted)):
            plan = optimize_day(prices, battery, settings, soc_start_mwh=soc[strategy],
                                soc_end_mwh=battery.soc_final_mwh, day_lengths=lengths)
            charge, discharge = plan.charge_mw[:n], plan.discharge_mw[:n]
            value = evaluate_dispatch(actual_day, charge, discharge, battery)
            row.update({f"{strategy}_{k}": v for k, v in value.items()})
            row.update({f"{strategy}_method": plan.method, f"{strategy}_soc_start_mwh": soc[strategy],
                        f"{strategy}_soc_end_mwh": float(plan.soc_mwh[n]),
                        f"{strategy}_simultaneous": plan.simultaneous_intervals})
            schedules[strategy] = (charge, discharge, plan.soc_mwh[:n])
            soc[strategy] = float(plan.soc_mwh[n])
        rows.append(row)
        interval_frames.append(pd.DataFrame({
            "delivery_day": day, "actual_eur_mwh": actual_day, "forecast_eur_mwh": predicted[:n],
            "pf_net_power_mw": schedules["pf"][1] - schedules["pf"][0], "pf_soc_mwh": schedules["pf"][2],
            "fc_net_power_mw": schedules["fc"][1] - schedules["fc"][0], "fc_soc_mwh": schedules["fc"][2],
        }, index=slices[day]))
        previous = day

    daily = pd.DataFrame(rows)
    if not daily.empty:
        daily = daily.set_index("delivery_day")
        daily["simultaneous_intervals"] = daily["pf_simultaneous"] + daily["fc_simultaneous"]
    intervals = pd.concat(interval_frames) if interval_frames else pd.DataFrame(
        columns=["delivery_day", "actual_eur_mwh", "forecast_eur_mwh"])
    return BacktestResult(daily=daily, excluded=pd.DataFrame(excluded, columns=["delivery_day", "reason"]),
                          intervals=intervals)


def example_day_dispatch(result: BacktestResult, day: dt.date) -> pd.DataFrame:
    """Executed schedules of both strategies on one evaluated day (for the example-day figure)."""
    frame = result.intervals[result.intervals["delivery_day"] == day].drop(columns="delivery_day").copy()
    if frame.empty:
        raise ValueError(f"{day} was not evaluated")
    frame.attrs["pf_soc_end_mwh"] = float(result.daily.loc[day, "pf_soc_end_mwh"])
    frame.attrs["fc_soc_end_mwh"] = float(result.daily.loc[day, "fc_soc_end_mwh"])
    return frame


def hourly_average_grid(grid: pd.DataFrame, from_utc: pd.Timestamp) -> pd.DataFrame:
    """Counterfactual: from ``from_utc`` on, replace each quarter-hour price by the mean of its hour.

    Used to isolate the effect of 15-minute products: the same days are evaluated once with native quarter-hour
    prices and once as if the market had still cleared hourly (hourly mean of the quarter-hour prices).
    """
    out = grid.copy()
    mask = out.index >= from_utc
    hours = out.index[mask].floor("h")
    out.loc[mask, "price_eur_mwh"] = out.loc[mask, "price_eur_mwh"].groupby(hours).transform("mean").to_numpy()
    out.loc[mask, "source_resolution_min"] = 60
    return out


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


def assign_resolution_period(daily: pd.DataFrame) -> pd.Series:
    """'hourly prices' or '15-minute prices' per evaluated day, from the source resolution of the data."""
    labels = np.where(daily["source_resolution_min"] <= 15, "15-minute prices", "hourly prices")
    return pd.Series(labels, index=daily.index, name="resolution_period")
