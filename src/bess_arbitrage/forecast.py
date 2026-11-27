"""Causal day-ahead price forecasts.

Timing (Europe/Berlin): the day-ahead auction for delivery day D closes at 12:00 on D-1. The forecast for D is
created on D-1 at ``created_local_time`` (11:00 by default). Day-ahead prices for a delivery day X become known
on X-1 at roughly 12:45-13:00; this module uses ``publication_local_time`` (13:00, conservative) and refuses any
source price whose publication time is after the forecast creation time.

Release 1 baseline: price of the same local market interval on the same weekday one week earlier (D-7).
* Mapping by local wall-clock time, so 14:15 on D uses 14:15 on D-7, also across DST switches.
* Autumn switch (a wall-clock quarter-hour occurs twice): duplicated source quarter-hours are averaged; a
  duplicated target quarter-hour uses the same source value twice.
* Spring switch (02:00-02:59 does not exist on the source day): the last available earlier quarter-hour of the
  source day is carried forward.
* If the source day is incomplete, no forecast is produced and the day is excluded for every strategy.

Extension point: a trained model (e.g. gradient boosting) can implement the same interface as
``weekly_naive_forecast``. It must use only features published before ``created_at``, be trained on the train
split, chosen on the validation split, and evaluated walk-forward on the test split. Forecasts or fundamentals
(load, wind, solar) are only admissible with a documented historical vintage; without one, such an analysis is a
sensitivity, not a realistic historical forecast.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd


class LeakageError(RuntimeError):
    """Raised when a forecast would use information not available at its creation time."""


@dataclass(frozen=True)
class ForecastTiming:
    market_timezone: str = "Europe/Berlin"
    created_local_time: str = "11:00"
    publication_local_time: str = "13:00"

    @classmethod
    def from_config(cls, config: dict) -> ForecastTiming:
        return cls(config["market"]["market_timezone"], config["forecast"]["created_local_time"],
                   config["forecast"]["publication_local_time"])

    def _local(self, day: dt.date, clock: str) -> pd.Timestamp:
        hour, minute = (int(x) for x in clock.split(":"))
        return pd.Timestamp(day.year, day.month, day.day, hour, minute).tz_localize(self.market_timezone)

    def created_at(self, delivery_day: dt.date) -> pd.Timestamp:
        """UTC time at which the forecast for ``delivery_day`` is made (D-1 at created_local_time)."""
        return self._local(delivery_day - dt.timedelta(days=1), self.created_local_time).tz_convert("UTC")

    def published_at(self, delivery_day: dt.date) -> pd.Timestamp:
        """Conservative UTC time at which day-ahead prices for ``delivery_day`` are known (D-1)."""
        return self._local(delivery_day - dt.timedelta(days=1), self.publication_local_time).tz_convert("UTC")


def check_causality(target_day: dt.date, source_days: list[dt.date], timing: ForecastTiming) -> None:
    """Raise ``LeakageError`` if any source day was published after the forecast creation time."""
    created = timing.created_at(target_day)
    late = [d for d in source_days if timing.published_at(d) > created]
    if late:
        raise LeakageError(f"Forecast for {target_day} (created {created}) would use prices of {late}, "
                           "which are published later")


def _local_wall_clock(index: pd.DatetimeIndex, tz: str) -> pd.DatetimeIndex:
    return index.tz_convert(tz).tz_localize(None)


def weekly_naive_forecast(grid: pd.DataFrame, delivery_day: dt.date, timing: ForecastTiming,
                          target_index: pd.DatetimeIndex) -> pd.DataFrame | None:
    """Forecast for every interval of ``delivery_day`` from day D-7; ``None`` if D-7 is incomplete.

    Returns a frame indexed like ``target_index`` (UTC) with ``forecast_eur_mwh``, ``source_utc`` and
    ``created_at_utc``.
    """
    tz = timing.market_timezone
    source_day = delivery_day - dt.timedelta(days=7)
    check_causality(delivery_day, [source_day], timing)

    start = pd.Timestamp(source_day).tz_localize(tz).tz_convert("UTC")
    end = pd.Timestamp(source_day + dt.timedelta(days=1)).tz_localize(tz).tz_convert("UTC")
    source = grid.loc[(grid.index >= start) & (grid.index < end), "price_eur_mwh"]
    expected = int((end - start) / (grid.index[1] - grid.index[0])) if len(grid.index) > 1 else 0
    if len(source) != expected or source.isna().any() or expected == 0:
        return None

    wall = _local_wall_clock(source.index, tz)
    by_clock = pd.Series(source.to_numpy(), index=wall).groupby(level=0).mean()        # averages autumn duplicates
    utc_by_clock = pd.Series(source.index, index=wall).groupby(level=0).first()

    target_wall = _local_wall_clock(target_index, tz) - pd.Timedelta(days=7)
    values = by_clock.reindex(target_wall, method="ffill")                             # spring gap -> carry forward
    source_utc = utc_by_clock.reindex(target_wall, method="ffill")
    if values.isna().any():
        return None
    if (pd.DatetimeIndex(source_utc.to_numpy()) >= timing.created_at(delivery_day)).any():
        raise LeakageError(f"Forecast for {delivery_day} maps to a source interval after its creation time")
    return pd.DataFrame({"forecast_eur_mwh": values.to_numpy(),
                         "source_utc": pd.DatetimeIndex(source_utc.to_numpy()),
                         "created_at_utc": timing.created_at(delivery_day)}, index=target_index)


def forecast_error_metrics(actual: pd.Series, forecast: pd.Series, day: pd.Series) -> dict[str, float]:
    """Point and shape errors [EUR/MWh].

    mae, rmse, bias (forecast - actual), and spread_mae: mean absolute error of the daily max-min spread, which
    matters more for arbitrage than the price level.
    """
    error = forecast - actual
    daily = pd.DataFrame({"a": actual, "f": forecast, "day": day}).groupby("day").agg(
        a_max=("a", "max"), a_min=("a", "min"), f_max=("f", "max"), f_min=("f", "min"))
    spread_error = (daily["f_max"] - daily["f_min"]) - (daily["a_max"] - daily["a_min"])
    return {"mae": float(error.abs().mean()), "rmse": float(np.sqrt((error ** 2).mean())),
            "bias": float(error.mean()), "spread_mae": float(spread_error.abs().mean()), "intervals": int(len(error))}
