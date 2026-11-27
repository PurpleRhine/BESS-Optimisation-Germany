"""Aggregation of daily backtest results.

Definitions (per group of delivery days, values in EUR per MW of battery power):

    pf_net, fc_net      sum of daily net values (gross market value - degradation cost)
    capture_rate        fc_net / pf_net, shown only if pf_net > min_pf_net_eur_per_mw; otherwise NaN with
                        ``capture_interpretable = False`` (a ratio with a tiny or negative denominator is meaningless)
    value_gap_per_day   (pf_net - fc_net) / days: always defined; the money left on the table per day
    negative_days       days on which a strategy's net value is below zero
    margin_per_mwh_discharged / _traded
                        net value / discharged energy (or charged + discharged energy): the largest additional
                        cost per MWh that the *same* schedule could bear before its net value turns negative
    capture rates are ratios of sums, not averages of daily ratios.
"""

from __future__ import annotations

import pandas as pd

from .forecast import forecast_error_metrics

VALUE_COLUMNS = ["gross_eur", "degradation_eur", "net_eur", "charged_mwh", "discharged_mwh", "cycles"]


def summarize(daily: pd.DataFrame, group: pd.Series, power_mw: float, min_pf_net: float) -> pd.DataFrame:
    """Sum daily values by ``group`` (e.g. year or split) and derive per-MW values and the capture rate."""
    columns = [f"{s}_{c}" for s in ("pf", "fc") for c in VALUE_COLUMNS]
    keys = group.reindex(daily.index)
    table = daily[columns].groupby(keys).sum()
    table.insert(0, "days", daily.groupby(keys).size())
    for strategy in ("pf", "fc"):
        for item in ("gross", "degradation", "net"):
            table[f"{strategy}_{item}_eur_per_mw"] = table[f"{strategy}_{item}_eur"] / power_mw
    table["capture_interpretable"] = table["pf_net_eur_per_mw"] > min_pf_net
    table["capture_rate"] = (table["fc_net_eur"] / table["pf_net_eur"]).where(table["capture_interpretable"])
    table["value_gap_eur_per_mw_per_day"] = (table["pf_net_eur_per_mw"] - table["fc_net_eur_per_mw"]) / table["days"]
    for strategy in ("pf", "fc"):
        table[f"{strategy}_cycles_per_day"] = table[f"{strategy}_cycles"] / table["days"]
        table[f"{strategy}_negative_days"] = (daily[f"{strategy}_net_eur"] < 0).groupby(keys).sum()
        table[f"{strategy}_margin_eur_per_mwh_discharged"] = table[f"{strategy}_net_eur"] / table[
            f"{strategy}_discharged_mwh"]
        table[f"{strategy}_margin_eur_per_mwh_traded"] = table[f"{strategy}_net_eur"] / (
            table[f"{strategy}_charged_mwh"] + table[f"{strategy}_discharged_mwh"])
    return table


def total_row(daily: pd.DataFrame, power_mw: float, min_pf_net: float, label: str = "all days") -> pd.DataFrame:
    return summarize(daily, pd.Series(label, index=daily.index), power_mw, min_pf_net)


def forecast_metrics_by(intervals: pd.DataFrame, labels: pd.Series) -> pd.DataFrame:
    """Forecast error metrics per label (labels indexed by delivery day)."""
    label = intervals["delivery_day"].map(labels)
    rows = {}
    for name, part in intervals.groupby(label):
        rows[name] = forecast_error_metrics(part["actual_eur_mwh"], part["forecast_eur_mwh"], part["delivery_day"])
    return pd.DataFrame(rows).T
