# BESS Optimisation Germany: day-ahead arbitrage of a battery in DE-LU

How much gross value would a 1 MW / 2 MWh battery have earned from day-ahead arbitrage in the German-Luxembourg
bidding zone, and which share of a perfect-foresight benchmark can a strictly causal price forecast capture
under the same technical assumptions?

> **Simulation, not realised revenue.** All values are modelled from historical day-ahead prices under the
> assumptions in [`config.yaml`](config.yaml). They are not the turnover of a real installation and not an
> investment case. **Perfect foresight is an upper bound** that no trader can reach; costs such as grid fees,
> trading fees, balancing and capital are not modelled ([limitations](docs/limitations.md)).

## Key results

**Not yet computed.** The ENTSO-E price data have not been downloaded in this repository yet (an API token is
required, see below). No revenue, capture rate or chart is reported until a reproducible run with real data
exists. After a run, the results are in `results/tables/` and `results/figures/`, together with
`results/tables/run_metadata.json` (configuration, data checksums, software versions, git commit).

<!-- After the first real run: add 2-3 key results here, each with data vintage and configuration. -->

## How to reproduce

Python 3.11 or newer.

```bash
pip install -e ".[dev]"
```

```bash
cp .env.example .env
```

Edit `.env` and set `ENTSOE_API_TOKEN` (see [data sources](docs/data_sources.md) for how to get a token). Then:

```bash
bess-arbitrage all
```

This runs `download` (ENTSO-E), `build-data` (validated UTC price grid), `backtest` (base case, tables and
figures 1-4) and `sensitivity` (sensitivity table and figure 5). The steps can also be run one at a time:

```bash
bess-arbitrage backtest
```

**Without a token:** put a CSV with DE-LU day-ahead prices into `data/raw/manual/` (format in
[data sources](docs/data_sources.md)), then run:

```bash
bess-arbitrage build-data
```

```bash
bess-arbitrage backtest
```

Unit tests and linting:

```bash
pytest
```

```bash
ruff check .
```

## Data

| | |
|---|---|
| Source | ENTSO-E Transparency Platform, Day-ahead Prices [12.1.D] (`A44`), area DE-LU (`10Y1001A1001A82H`) |
| Period | delivery days from 2019-01-01 (one extra week from 2018-12-24 feeds the first forecasts) |
| Frequency | hourly until autumn 2025, then 15 minutes; detected from the data, common 15-minute grid internally |
| Time | internal UTC axis; delivery days and charts in Europe/Berlin |
| Token | environment variable `ENTSOE_API_TOKEN` or a local, git-ignored `.env` |
| Raw data | stored unchanged in `data/raw/` with checksums; not committed |

Hourly prices are copied to their four quarter-hours. This keeps one time axis but creates no intra-hour
information. The current year is marked YTD and is never shown as a full year.

## Model and revenue definition

Linear daily optimisation per delivery day with binary charge/discharge modes (HiGHS via SciPy). Full equations
and units are in [methodology](docs/methodology.md).

| Parameter (base case) | Value |
|---|---|
| Power / energy | 1 MW / 2 MWh |
| Efficiency | 95 % charging, 95 % discharging (round trip 90.25 %) |
| SoC limits | 5-95 % of nameplate energy |
| SoC at start and end of every day | 50 % (energy-neutral days, no free energy at midnight) |
| Degradation cost | 10 EUR per MWh discharged (assumption) |
| Cycle limit | none (optional) |

* gross market value = sum of price x (discharge - charge) x interval length
* degradation cost = degradation rate x discharged energy
* net value = gross - degradation, reported per MW

Simultaneous charging and discharging is excluded by binary modes. The LP relaxation is solved first and accepted
only if it has no simultaneous flows, in which case it is provably optimal for the MILP. Non-optimal solver
status stops the run; no revenue is reported for such a day.

## Forecast timing and leakage protection

| Step | Rule |
|---|---|
| Forecast | price of the same local market interval, same weekday, one week earlier (D-7) |
| Created | D-1, 11:00 Europe/Berlin (before the 12:00 gate closure); stored with every forecast |
| Allowed inputs | only prices published before the creation time (day X is assumed known on X-1 at 13:00) |
| Check | `LeakageError` if any source would be published later; source time stamps are stored |
| Evaluation | schedule optimised on the forecast, valued at realised prices |
| Splits | chronological: train 2019-2022, validation 2023-2024, test 2025 onward; no shuffling |

Both strategies use the same delivery days, battery, solver and SoC boundary. Days without complete actual or
forecast prices are excluded for both and listed in `results/tables/excluded_days.csv`.

## Results, sensitivities and uncertainty

**Not yet computed.** A run produces:

| Output | Content |
|---|---|
| `results/figures/01_annual_net_value.png` | net value per MW and year, perfect foresight vs forecast; YTD hatched |
| `results/figures/02_capture_rate.png` | capture rate per year where interpretable |
| `results/figures/03_example_day.png` | prices, charge/discharge power and SoC on a median test-period day |
| `results/figures/04_price_profiles.png` | descriptive mean price profiles by hour and month |
| `results/figures/05_sensitivity_duration_degradation.png` | net value by storage duration and degradation cost |
| `results/tables/annual_summary.csv`, `split_summary.csv` | gross, degradation, net per MW; capture rate; value gap |
| `results/tables/forecast_metrics.csv` | MAE, RMSE, bias, daily-spread error by split and year |
| `results/tables/sensitivity_summary.csv` | duration, efficiency, degradation, cycle limit |

The capture rate is shown only where the perfect-foresight net value is clearly positive. The value gap per MW and
day is always reported.

## Limitations and what is not modelled

Price-taker assumption, execution at clearing prices, day-ahead only (no intraday, FCR or aFRR), no grid fees,
taxes, trading or balancing costs, constant efficiencies and a linear degradation proxy. Details:
[limitations](docs/limitations.md). Intraday and FCR are planned for a later release, but only with one joint
model of shared battery capacity and the respective market rules. They will not be added on top of
day-ahead values.

## Repository structure

```
bess-optimisation-germany/
├── config.yaml                 all assumptions (battery, solver, timing, splits, sensitivities)
├── src/bess_arbitrage/
│   ├── data.py                 ENTSO-E download, CSV import, validation, UTC grid
│   ├── battery.py              validated BatteryConfig
│   ├── optimize.py             daily LP/MILP (HiGHS), solver checks, schedule valuation
│   ├── forecast.py             D-7 baseline with creation time stamps and leakage check
│   ├── backtest.py             perfect foresight vs forecast on identical days
│   ├── metrics.py              per-MW values, capture rate, value gap, forecast errors
│   ├── plots.py                the five result figures
│   └── cli.py                  command-line entry point (bess-arbitrage)
├── tests/                      unit tests on synthetic data
├── notebooks/                  optional walkthrough
├── docs/                       methodology, data sources, limitations
└── results/                    figures and compact tables from the latest run
```

The code is under the MIT licence ([LICENSE](LICENSE)). The licence does not cover market data: ENTSO-E data are
subject to the ENTSO-E Transparency Platform terms and are not redistributed here.
