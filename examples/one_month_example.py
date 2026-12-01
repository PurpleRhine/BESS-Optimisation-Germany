"""Example: run the base case for one month and compare perfect foresight with the D-7 forecast.

All logic lives in src/bess_arbitrage/; this script only calls it. It needs the processed price grid, so run
`bess-arbitrage download` and `bess-arbitrage build-data` first (see docs/data_sources.md).

Usage, from the repository root:
    python examples/one_month_example.py
"""

import datetime as dt
from pathlib import Path

import pandas as pd
import yaml

from bess_arbitrage.backtest import run_backtest
from bess_arbitrage.battery import BatteryConfig
from bess_arbitrage.data import load_processed_prices
from bess_arbitrage.forecast import ForecastTiming
from bess_arbitrage.metrics import total_row
from bess_arbitrage.optimize import SolverSettings

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    config = yaml.safe_load((ROOT / "config.yaml").read_text())
    grid = load_processed_prices(config, ROOT)
    print("Last rows of the price grid:")
    print(grid.tail(), "\n")

    # One month of the base case. Both strategies run on identical days: perfect foresight (upper bound) and
    # the D-7 forecast, valued at realised prices.
    battery = BatteryConfig.from_config(config)
    settings = SolverSettings.from_config(config)
    timing = ForecastTiming.from_config(config)
    days = [dt.date(2024, 6, 1) + dt.timedelta(days=i) for i in range(30)]
    result = run_backtest(grid, battery, settings, timing, days=days)
    columns = ["pf_gross_eur", "pf_net_eur", "fc_gross_eur", "fc_net_eur", "pf_cycles", "fc_cycles"]
    with pd.option_context("display.width", 160):
        print("Daily values, June 2024:")
        print(result.daily[columns].describe(), "\n")

        # Capture rate for the month: ratio of sums, shown only if the perfect-foresight net value is positive.
        print("Totals for the month:")
        print(total_row(result.daily, battery.power_mw, config["metrics"]["min_pf_net_eur_per_mw"]).T)


if __name__ == "__main__":
    main()
