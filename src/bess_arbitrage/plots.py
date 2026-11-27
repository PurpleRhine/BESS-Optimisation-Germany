"""Result figures. Each figure states market zone, data source, period and units.

Colours (colour-blind checked as a pair): perfect foresight = blue, forecast strategy = orange; text and
reference lines in neutral greys. YTD values are hatched and labelled; they are never shown as full years.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

INK, INK_2, GRID, SURFACE = "#191919", "#666666", "#e6e6e6", "#ffffff"
PF_COLOR, FC_COLOR = "#257de0", "#f47230"
SEQUENTIAL = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
SOURCE_NAMES = {
    "smard": "Bundesnetzagentur | SMARD.de (CC BY 4.0)",
    "entsoe": "ENTSO-E Transparency Platform",
    "manual": "manually imported CSV (see run_metadata.json)",
}
DATA_SOURCE = SOURCE_NAMES["smard"]
SOURCE = f"Source: {DATA_SOURCE}, day-ahead prices DE-LU. Modelled values, not realised revenue."


def set_data_source(source_key: str) -> None:
    """Set the data source named in every figure footer (called by the CLI from config.yaml)."""
    global DATA_SOURCE, SOURCE
    DATA_SOURCE = SOURCE_NAMES.get(source_key, source_key)
    SOURCE = f"Source: {DATA_SOURCE}, day-ahead prices DE-LU. Modelled values, not realised revenue."

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE, "font.size": 9.5,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left", "axes.edgecolor": "#bbbbbb",
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "axes.axisbelow": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "xtick.color": INK_2, "ytick.color": INK_2, "text.color": INK,
    "axes.labelcolor": INK, "legend.frameon": False, "legend.fontsize": 8.5,
})


def save(fig: plt.Figure, path: Path, dpi: int = 200) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return path


def _footer(fig: plt.Figure, text: str) -> None:
    fig.text(0.0, -0.02, text, fontsize=7.5, color=INK_2, ha="left", va="top")


def plot_annual_values(annual: pd.DataFrame, battery_label: str, period: str) -> plt.Figure:
    """1. Net value per MW and year, perfect foresight vs forecast; YTD hatched."""
    fig, ax = plt.subplots(figsize=(10, 4.4))
    x = np.arange(len(annual))
    width = 0.38
    for offset, strategy, color, label in ((-width / 2, "pf", PF_COLOR, "Perfect foresight (upper bound)"),
                                           (width / 2, "fc", FC_COLOR, "Forecast strategy (D-7 baseline)")):
        values = annual[f"{strategy}_net_eur_per_mw"] / 1000
        hatches = ["//" if s != "full" else "" for s in annual["status"]]
        bars = ax.bar(x + offset, values, width * 0.92, color=color, label=label, edgecolor=SURFACE, linewidth=0.5)
        for bar, hatch in zip(bars, hatches):
            bar.set_hatch(hatch)
    labels = [f"{year}" if status == "full" else f"{year}\n{status.upper()} ({days} d)"
              for year, status, days in zip(annual.index, annual["status"], annual["days"])]
    ax.set_xticks(x, labels)
    ax.axhline(0, color=INK_2, linewidth=0.6)
    ax.set_ylabel("Net value, thousand EUR per MW")
    ax.set_title(f"Modelled day-ahead arbitrage value per year, {battery_label}, DE-LU")
    ax.legend(loc="upper left")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    _footer(fig, f"{SOURCE} Net = gross market value - degradation cost. Hatched = not a full year. Period: {period}.")
    return fig


def plot_capture_rate(annual: pd.DataFrame, overall: float, period: str) -> plt.Figure:
    """2. Capture rate per year where interpretable; n/a otherwise."""
    fig, ax = plt.subplots(figsize=(10, 3.8))
    x = np.arange(len(annual))
    rates = annual["capture_rate"] * 100
    colors = [FC_COLOR if s == "full" else "#f9c4a5" for s in annual["status"]]
    ax.bar(x, rates.fillna(0), 0.6, color=colors)
    for xi, rate in zip(x, rates):
        ax.text(xi, (0 if np.isnan(rate) else rate) + 1.5, "n/a" if np.isnan(rate) else f"{rate:.0f} %",
                ha="center", fontsize=8.5, color=INK)
    if np.isfinite(overall):
        ax.axhline(overall * 100, color=INK, linewidth=1.0, linestyle="--", label=f"All days: {overall:.0%}")
        ax.legend(loc="upper right")
    labels = [f"{y}" if s == "full" else f"{y}\n{s.upper()}" for y, s in zip(annual.index, annual["status"])]
    ax.set_xticks(x, labels)
    ax.set_ylim(0, max(100, np.nanmax(rates.to_numpy(), initial=0) + 10))
    ax.set_ylabel("Capture rate, %")
    ax.set_title("Share of the perfect-foresight value captured by the forecast strategy, DE-LU")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    _footer(fig, f"{SOURCE} Capture rate = forecast net / perfect-foresight net; n/a where the denominator is too "
                 f"small or negative. Light bars: not a full year. Period: {period}.")
    return fig


def plot_example_day(example: pd.DataFrame, day: str, tz: str, battery_label: str) -> plt.Figure:
    """3. One delivery day: prices, net power and SoC for both strategies (stacked panels, no dual axis)."""
    local = example.index.tz_convert(tz)
    fig, axes = plt.subplots(3, 1, figsize=(10, 7.4), sharex=True, gridspec_kw={"height_ratios": [1.1, 1, 1]})
    axes[0].step(local, example["actual_eur_mwh"], where="post", color=INK, label="Actual day-ahead price")
    axes[0].step(local, example["forecast_eur_mwh"], where="post", color=INK_2, linestyle="--",
                 label="Forecast (same interval, D-7)")
    axes[0].set_ylabel("EUR/MWh")
    axes[0].set_title(f"Example delivery day {day}, DE-LU, {battery_label}")
    width = (local[1] - local[0]) * 0.45 if len(local) > 1 else pd.Timedelta(minutes=7)
    axes[1].bar(local - width / 2, example["pf_net_power_mw"], width=width, color=PF_COLOR, label="Perfect foresight")
    axes[1].bar(local + width / 2, example["fc_net_power_mw"], width=width, color=FC_COLOR, label="Forecast strategy")
    axes[1].axhline(0, color=INK_2, linewidth=0.6)
    axes[1].set_ylabel("MW (+ discharge, - charge)")
    step = local[1] - local[0] if len(local) > 1 else pd.Timedelta(minutes=15)
    soc_times = local.append(pd.DatetimeIndex([local[-1] + step]))      # include the end-of-day state
    for column, color, label in (("pf", PF_COLOR, "Perfect foresight"), ("fc", FC_COLOR, "Forecast strategy")):
        soc = np.append(example[f"{column}_soc_mwh"].to_numpy(), example.attrs[f"{column}_soc_end_mwh"])
        axes[2].step(soc_times, soc, where="post", color=color, label=label)
    axes[2].set_ylabel("State of charge, MWh")
    axes[2].set_xlabel(f"Local time ({tz})")
    axes[2].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=local.tz))
    for ax in axes:
        ax.legend(loc="upper left", ncols=2)
    fig.tight_layout()
    _footer(fig, SOURCE + " Executed schedules; SoC from the start to the end of the delivery day.")
    return fig


def plot_price_profiles(grid: pd.DataFrame, tz: str, period: str) -> plt.Figure:
    """4. Descriptive average price profiles by hour of day (per year) and month x hour (all years)."""
    local = grid.index.tz_convert(tz)
    frame = pd.DataFrame({"price": grid["price_eur_mwh"].to_numpy(), "year": local.year, "month": local.month,
                          "hour": local.hour + local.minute / 60}, index=grid.index).dropna()
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.4), gridspec_kw={"width_ratios": [1.2, 1]})
    by_year = frame.groupby(["year", frame["hour"].floordiv(1)])["price"].mean().unstack(0)
    # One sequential ramp (light = early, dark = recent); years are ordered, not categorical.
    ramp = plt.get_cmap("Blues")(np.linspace(0.35, 0.95, len(by_year.columns)))
    for color, year in zip(ramp, by_year.columns):
        axes[0].plot(by_year.index, by_year[year], color=color, linewidth=1.4, label=str(year))
    axes[0].set_xlabel(f"Hour of day ({tz})")
    axes[0].set_ylabel("Mean price, EUR/MWh")
    axes[0].set_title("Mean day-ahead price by hour, per year")
    axes[0].legend(loc="upper left", ncols=2, fontsize=7.5)
    heat = frame.groupby(["month", frame["hour"].floordiv(1)])["price"].mean().unstack(1)
    image = axes[1].imshow(heat.values, aspect="auto", cmap="Blues", origin="upper")
    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    axes[1].set_yticks(range(len(heat.index)), [month_names[m - 1] for m in heat.index])
    axes[1].set_xticks(range(0, 24, 3), range(0, 24, 3))
    axes[1].set_xlabel(f"Hour of day ({tz})")
    axes[1].set_title("Mean price by month and hour, all years")
    axes[1].grid(False)
    fig.colorbar(image, ax=axes[1], fraction=0.04, pad=0.02).set_label("EUR/MWh")
    fig.tight_layout()
    _footer(fig, f"Source: {DATA_SOURCE}, day-ahead prices DE-LU. Descriptive averages only, "
                 f"no causal interpretation. Period: {period}.")
    return fig


def plot_sensitivity(table: pd.DataFrame, period: str) -> plt.Figure:
    """5. Mean net value per MW and full year by storage duration and degradation cost (both strategies)."""
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)
    degradations = sorted(table["degradation_eur_per_mwh"].unique())
    picks = np.linspace(2, len(SEQUENTIAL) - 1, len(degradations)).round().astype(int)
    shades = [SEQUENTIAL[i] for i in picks]
    for ax, strategy, title in ((axes[0], "pf", "Perfect foresight (upper bound)"),
                                (axes[1], "fc", "Forecast strategy (D-7 baseline)")):
        for shade, degradation in zip(shades, degradations):
            part = table[table["degradation_eur_per_mwh"] == degradation].sort_values("duration_h")
            ax.plot(part["duration_h"], part[f"{strategy}_net_eur_per_mw_per_year"] / 1000, marker="o", color=shade,
                    label=f"{degradation:g} EUR/MWh")
        ax.set_xticks(sorted(table["duration_h"].unique()))
        ax.set_xlabel("Storage duration, h (power fixed)")
        ax.set_title(title, fontsize=10)
    axes[0].set_ylabel("Mean net value, thousand EUR per MW and year")
    axes[0].legend(title="Degradation cost", loc="upper left")
    fig.suptitle("Sensitivity to storage duration and degradation cost, DE-LU", x=0.0, ha="left",
                 fontsize=12, fontweight="bold")
    fig.tight_layout()
    _footer(fig, f"{SOURCE} Mean over full calendar years only. Period: {period}.")
    return fig


def plot_capture_and_gap(annual: pd.DataFrame, overall: float, period: str) -> plt.Figure:
    """2. Capture rate (where interpretable) and the absolute value gap per MW and day, per year."""
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.0))
    x = np.arange(len(annual))
    labels = [f"{y}" if s == "full" else f"{y}\n{s.upper()}" for y, s in zip(annual.index, annual["status"])]
    colors = [FC_COLOR if s == "full" else "#f9c4a5" for s in annual["status"]]
    rates = annual["capture_rate"] * 100
    axes[0].bar(x, rates.fillna(0), 0.6, color=colors)
    for xi, rate in zip(x, rates):
        axes[0].text(xi, (0 if np.isnan(rate) else rate) + 1.5, "n/a" if np.isnan(rate) else f"{rate:.0f} %",
                     ha="center", fontsize=8, color=INK)
    if np.isfinite(overall):
        axes[0].axhline(overall * 100, color=INK, linewidth=1.0, linestyle="--", label=f"All days: {overall:.0%}")
        axes[0].legend(loc="lower right")
    axes[0].set_ylim(0, max(100, np.nanmax(rates.to_numpy(), initial=0) + 10))
    axes[0].set_ylabel("Capture rate, %")
    axes[0].set_title("Capture rate (forecast net / perfect-foresight net)", fontsize=10)
    gap = annual["value_gap_eur_per_mw_per_day"]
    axes[1].bar(x, gap, 0.6, color=colors)
    for xi, value in zip(x, gap):
        axes[1].text(xi, value + gap.max() * 0.02, f"{value:.0f}", ha="center", fontsize=8, color=INK)
    axes[1].set_ylabel("EUR per MW and day")
    axes[1].set_title("Value gap to perfect foresight", fontsize=10)
    for ax in axes:
        ax.set_xticks(x, labels)
        ax.grid(axis="x", visible=False)
    fig.suptitle("How much of the upper bound does the forecast strategy reach? DE-LU", x=0.0, ha="left",
                 fontsize=12, fontweight="bold")
    fig.tight_layout()
    _footer(fig, f"{SOURCE} n/a where the perfect-foresight value is too small or negative. Light bars: not a full "
                 f"year. Period: {period}.")
    return fig


def plot_drivers(forecasts: pd.DataFrame, resolution: pd.DataFrame, base_method: str) -> plt.Figure:
    """6. Left: forecast benchmarks on the test split. Right: native 15-minute vs hourly-mean prices."""
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.2))
    test = forecasts[forecasts["split"] == "test"].set_index("method")
    names = {"weekly_naive": "Same weekday\nlast week (D-7)", "daily_naive": "Previous day\n(D-1)",
             "profile_4w": "Mean of last 4\nsame weekdays"}
    x = np.arange(len(test))
    bars = axes[0].bar(x, test["fc_net_eur_per_mw_per_day"], 0.55,
                       color=[FC_COLOR if m == base_method else "#f9c4a5" for m in test.index])
    pf_level = float(test["pf_net_eur_per_mw_per_day"].iloc[0]) if len(test) else float("nan")
    axes[0].axhline(pf_level, color=PF_COLOR, linewidth=1.4, linestyle="--", label="Perfect foresight")
    for bar, rate in zip(bars, test["capture_rate"]):
        axes[0].text(bar.get_x() + bar.get_width() / 2, bar.get_height() * 1.01, f"{rate:.0%}", ha="center",
                     fontsize=8.5, color=INK)
    axes[0].set_xticks(x, [names.get(m, m) for m in test.index])
    axes[0].set_ylabel("Net value, EUR per MW and day")
    axes[0].set_title("Forecast benchmarks, test period (capture rate on top)", fontsize=10)
    axes[0].legend(loc="lower right")
    axes[0].grid(axis="x", visible=False)
    if len(resolution):
        x = np.arange(len(resolution))
        width = 0.36
        axes[1].bar(x - width / 2, resolution["pf_net_eur_per_mw_per_day"], width, color=PF_COLOR,
                    label="Perfect foresight")
        axes[1].bar(x + width / 2, resolution["fc_net_eur_per_mw_per_day"], width, color=FC_COLOR,
                    label="Forecast strategy")
        axes[1].set_xticks(x, [v.replace(" of the same prices", "\n(same days)") for v in resolution["variant"]])
        first, last = resolution["first_day"].iloc[0], resolution["last_day"].iloc[0]
        axes[1].set_title(f"15-minute products: same days {first} to {last}", fontsize=10)
        axes[1].set_ylabel("Net value, EUR per MW and day")
        axes[1].legend(loc="upper right")
        axes[1].grid(axis="x", visible=False)
    fig.suptitle("What drives the result: forecast quality and price resolution, DE-LU", x=0.0, ha="left",
                 fontsize=12, fontweight="bold")
    fig.tight_layout()
    _footer(fig, f"{SOURCE} Right: hourly means replace the quarter-hour prices on identical days, isolating the "
                 "effect of 15-minute products from market conditions.")
    return fig
