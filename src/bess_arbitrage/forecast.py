"""Causal day-ahead price forecasts.

Timing (Europe/Berlin): the day-ahead auction for delivery day D closes at 12:00 on D-1. Every forecast used for
the bid on D is created on D-1 at ``created_local_time`` (11:00 by default). This also holds for the forecast of
D+1 used in the rolling two-day horizon: it is made at the same moment as the bid for D. Day-ahead prices of a
delivery day X are known on X-1 at ``publication_local_time`` (13:00, conservative). Any source day published
after the creation time raises ``LeakageError``.

Forecast methods (all map by local wall-clock time, so 14:15 uses 14:15 of the source day, also across DST):

``weekly_naive``  same weekday one week back: the most recent day target-7k (k >= 1) already published.
                  For D this is D-7, for D+1 it is D-6.
``daily_naive``   the most recent published day (D-1 for both D and D+1).
``profile_4w``    mean of the four most recent published same-weekday days (D-7 ... D-28 for D).

DST details: duplicated autumn quarter-hours of a source day are averaged; source days without 02:00-02:59
(spring) carry the last earlier value forward. If any required source day is incomplete, no forecast is made and
the day is excluded for every strategy.

Not included on purpose: models using load, wind or solar forecasts. They would need the historical vintages of
those forecasts as they were available before gate closure; without them such a model is a sensitivity, not a
realistic historical forecast.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

METHODS = ("weekly_naive", "daily_naive", "profile_4w")
ALIASES = {"same_weekday_previous_week": "weekly_naive"}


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
        """UTC time at which the bid (and every forecast behind it) for ``delivery_day`` is made: D-1, 11:00."""
        return self._local(delivery_day - dt.timedelta(days=1), self.created_local_time).tz_convert("UTC")

    def published_at(self, delivery_day: dt.date) -> pd.Timestamp:
        """Conservative UTC time at which day-ahead prices for ``delivery_day`` are known (D-1, 13:00)."""
        return self._local(delivery_day - dt.timedelta(days=1), self.publication_local_time).tz_convert("UTC")

    def latest_known_day(self, created_at: pd.Timestamp) -> dt.date:
        """Most recent delivery day whose prices are published at ``created_at``."""
        day = (created_at.tz_convert(self.market_timezone) + pd.Timedelta(days=1)).date()
        while self.published_at(day) > created_at:
            day -= dt.timedelta(days=1)
        return day


def canonical_method(method: str) -> str:
    method = ALIASES.get(method, method)
    if method not in METHODS:
        raise ValueError(f"Unknown forecast method {method!r}; choose from {METHODS}")
    return method


def check_causality(target_day: dt.date, source_days: list[dt.date], timing: ForecastTiming,
                    created_at: pd.Timestamp | None = None) -> None:
    """Raise ``LeakageError`` if any source day was published after the forecast creation time."""
    created = timing.created_at(target_day) if created_at is None else created_at
    late = [d for d in source_days if timing.published_at(d) > created]
    if late:
        raise LeakageError(f"Forecast for {target_day} (created {created}) would use prices of {late}, "
                           "which are published later")


def source_days(method: str, target_day: dt.date, timing: ForecastTiming, created_at: pd.Timestamp) -> list[dt.date]:
    """Delivery days whose prices feed the forecast of ``target_day`` made at ``created_at``."""
    method = canonical_method(method)
    latest = timing.latest_known_day(created_at)
    if method == "daily_naive":
        return [latest]
    same_weekday = [target_day - dt.timedelta(days=7 * k) for k in range(1, 8)]
    known = [d for d in same_weekday if d <= latest]
    return known[:1] if method == "weekly_naive" else known[:4]


def _day_by_wall_clock(grid: pd.DataFrame, day: dt.date, tz: str) -> tuple[pd.Series, pd.Series] | None:
    """Prices of one complete source day indexed by local wall-clock time, plus the UTC time of each value."""
    start = pd.Timestamp(day).tz_localize(tz).tz_convert("UTC")
    end = pd.Timestamp(day + dt.timedelta(days=1)).tz_localize(tz).tz_convert("UTC")
    source = grid.loc[(grid.index >= start) & (grid.index < end), "price_eur_mwh"]
    step = grid.index[1] - grid.index[0] if len(grid.index) > 1 else None
    expected = int((end - start) / step) if step is not None else 0
    if expected == 0 or len(source) != expected or source.isna().any():
        return None
    wall = source.index.tz_convert(tz).tz_localize(None)
    by_clock = pd.Series(source.to_numpy(), index=wall).groupby(level=0).mean()          # autumn duplicates
    utc_by_clock = pd.Series(source.index, index=wall).groupby(level=0).first()
    return by_clock, utc_by_clock


def make_forecast(grid: pd.DataFrame, target_day: dt.date, timing: ForecastTiming, target_index: pd.DatetimeIndex,
                  method: str = "weekly_naive", created_at: pd.Timestamp | None = None) -> pd.DataFrame | None:
    """Forecast for every interval of ``target_day``; ``None`` if a source day is incomplete or missing.

    ``created_at`` defaults to the bid time of ``target_day``; for the second day of a rolling horizon pass the
    bid time of the first day. Returns ``forecast_eur_mwh``, ``source_utc`` (latest source interval used),
    ``source_published_at_utc`` (when the newest source prices became known) and ``created_at_utc``.
    """
    tz = timing.market_timezone
    created = timing.created_at(target_day) if created_at is None else created_at
    days = source_days(method, target_day, timing, created)
    check_causality(target_day, days, timing, created)
    if not days:
        return None
    target_wall = target_index.tz_convert(tz).tz_localize(None)
    values, sources = [], []
    for day in days:
        loaded = _day_by_wall_clock(grid, day, tz)
        if loaded is None:
            return None
        by_clock, utc_by_clock = loaded
        shifted = target_wall - pd.Timedelta(days=(target_day - day).days)
        values.append(by_clock.reindex(shifted, method="ffill").to_numpy())               # spring gap
        sources.append(pd.DatetimeIndex(utc_by_clock.reindex(shifted, method="ffill").to_numpy()))
    forecast = np.mean(values, axis=0)
    if np.isnan(forecast).any():
        return None
    latest_source = sources[0]
    for other in sources[1:]:
        latest_source = latest_source.where(latest_source >= other, other)
    # What matters is when a price was *known* (its auction result was published), not when it is delivered:
    # the previous day's prices are known at 11:00 on D-1 although part of that day is delivered later.
    published = max(timing.published_at(d) for d in days)
    if published > created:
        raise LeakageError(f"Forecast for {target_day} uses prices published at {published}, after {created}")
    return pd.DataFrame({"forecast_eur_mwh": forecast, "source_utc": latest_source,
                         "source_published_at_utc": published, "created_at_utc": created}, index=target_index)


def weekly_naive_forecast(grid: pd.DataFrame, delivery_day: dt.date, timing: ForecastTiming,
                          target_index: pd.DatetimeIndex) -> pd.DataFrame | None:
    """Release-1 baseline (kept for compatibility): same interval, same weekday one week earlier."""
    return make_forecast(grid, delivery_day, timing, target_index, "weekly_naive")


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
