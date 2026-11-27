# BESS Optimisation Germany: day-ahead arbitrage of a battery in DE-LU

![CI](https://github.com/PurpleRhine/BESS-Optimisation-Germany/actions/workflows/ci.yml/badge.svg) ![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey)

How much value would a 1 MW / 2 MWh battery have earned from day-ahead arbitrage in the German-Luxembourg bidding
zone, and which share of a perfect-foresight benchmark can a strictly causal price forecast capture under the same
technical assumptions?

> **Simulation, not realised revenue.** All values are modelled from historical day-ahead prices under the
> assumptions in [`config.yaml`](config.yaml). They are not the turnover of a real installation and not an
> investment case. **Perfect foresight is an upper bound** that no trader can reach. Grid fees, trading fees,
> balancing costs and capital costs are not modelled ([limitations](docs/limitations.md)).

## Key results

Base case: 1 MW / 2 MWh, round-trip efficiency 90.25 %, degradation cost 10 EUR per MWh discharged, one optimisation
per delivery day with the SoC at 50 % at the start and end of every day. Full calendar years 2019-2025 (2,557
delivery days). Prices: SMARD.de, retrieved 2026-11-26.

* **Upper bound.** With perfect foresight the battery would have earned a mean net value of **49.0 thousand EUR per
  MW and year**. Annual values range from 8.4 thousand (2019) to 104.6 thousand (2022), driven by the price spreads
  of each year.
* **Forecast strategy.** Bidding with the naive forecast (same quarter-hour one week earlier) yields
  **37.4 thousand EUR per MW and year**, i.e. a **capture rate of 76 %** of the upper bound. The capture rate rises from
  36 % (2019) to 81 % (2025). In low-spread years the degradation cost consumes a large part of the small
  arbitrage margin, and forecast errors weigh more.
* **Sensitivities.** Storage duration matters most: at 1 MW, a 4-hour battery reaches 77.9 thousand EUR per MW and year
  (perfect foresight), against 26.7 thousand for 1 hour. Degradation cost (0 to 20 EUR/MWh) moves the 2-hour value
  from 60.1 to 40.7 thousand; round-trip efficiency (85 % to 92 %) from 43.1 to 51.0 thousand.

![Annual net value](results/figures/01_annual_net_value.png)

All results come from one run at commit `93bc8f8` with no modified source files (`bess-arbitrage crosscheck`,
`backtest`, `sensitivity`). Configuration, data checksums and software versions are in
[`results/tables/run_metadata.json`](results/tables/run_metadata.json).

## How to reproduce

Python 3.11 or newer. No registration or token is needed for the default data source.

```bash
pip install -e ".[dev]"
```

```bash
bess-arbitrage all
```

This runs `download` (SMARD), `build-data` (validated UTC price grid), `crosscheck` (comparison with
Energy-Charts), `backtest` (base case, tables and figures 1-4) and `sensitivity` (table and figure 5). The download
takes a few minutes (about 415 weekly files); the base backtest and the sensitivity runs take about 40 seconds and
10 minutes respectively on a standard cloud machine. Single steps:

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

To use ENTSO-E instead of SMARD, set `data.source: entsoe` in `config.yaml` and provide `ENTSOE_API_TOKEN` in a
local, git-ignored `.env` file (see [data sources](docs/data_sources.md)).

## Data

| | |
|---|---|
| Source | Bundesnetzagentur, SMARD.de, "Marktpreis Deutschland/Luxemburg" (day-ahead), licence CC BY 4.0 |
| Period | delivery days 2019-01-01 to 2026-11-27 (one extra week from 2018-12-24 feeds the first forecasts) |
| Frequency | hourly until 2025-09-30, 15 minutes from 2025-10-01; detected from the data, common 15-minute grid internally |
| Time | internal UTC axis; delivery days and charts in Europe/Berlin |
| Validation | 2,896 delivery days in the window, all with the expected 92/96/100 quarter-hours except 2026-11-21 (published by neither SMARD nor ENTSO-E at retrieval, excluded for both strategies) |
| Cross-check ENTSO-E | identical to the ENTSO-E Transparency Platform (A44, sequence 1) on every one of 278,016 quarter-hours from 2018-12-24 to 2026-11-28: maximum difference 0.00 EUR/MWh, no interval present in only one source ([summary](results/tables/entsoe_smard_crosscheck_summary.json)) |
| Cross-check Energy-Charts | identical on 14 sample days incl. all DST switches and the 15-minute transition: 624 prices, maximum difference 0.00 EUR/MWh ([table](results/tables/source_crosscheck.csv)) |
| Alternative | ENTSO-E Transparency Platform (API token; `data.source: entsoe`) or a manual CSV, see [data sources](docs/data_sources.md) |

The ENTSO-E comparison was run with `bess-arbitrage crosscheck-entsoe` on a local machine holding the API token
(code at commit `1436b40`, data retrieved 2026-11-27). ENTSO-E files contain a second 15-minute price series
(classification sequence 2) that is not the day-ahead coupling price; the loader therefore selects sequence 1
explicitly ([details](docs/data_sources.md#several-price-series-per-file)).

Hourly prices are copied to their four quarter-hours. This keeps one time axis but creates no intra-hour
information, so values before and after October 2025 are not fully comparable. 2026 is year-to-date (330 delivery
days) and is never shown as a full year. Raw files are stored unchanged in `data/raw/` and are not committed.

## Model and revenue definition

Linear daily optimisation per delivery day with binary charge/discharge modes, solved with HiGHS via SciPy. Full
equations and units are in [methodology](docs/methodology.md).

| Parameter (base case) | Value |
|---|---|
| Power / energy | 1 MW / 2 MWh |
| Efficiency | 95 % charging, 95 % discharging (round trip 90.25 %) |
| SoC limits | 5-95 % of nameplate energy |
| SoC at start and end of every day | 50 % (energy-neutral days, no free energy at midnight) |
| Degradation cost | 10 EUR per MWh discharged (assumption) |
| Cycle limit | none (1 cycle per day as a sensitivity) |

* gross market value = sum of price x (discharge - charge) x interval length
* degradation cost = degradation rate x discharged energy
* net value = gross - degradation, reported per MW

Simultaneous charging and discharging is excluded by binary modes. The LP relaxation is solved first and accepted only
if it has no simultaneous flows, in which case it is provably optimal for the MILP. In the base run this held on
2,872 of 2,887 days. On the remaining 15 days the MILP was solved. A non-optimal solver status stops the run.

## Forecast timing and leakage protection

| Step | Rule |
|---|---|
| Forecast | price of the same local market interval, same weekday, one week earlier (D-7) |
| Created | D-1, 11:00 Europe/Berlin (before the 12:00 gate closure); stored with every forecast |
| Allowed inputs | only prices published before the creation time (day X is assumed known on X-1 at 13:00) |
| Check | `LeakageError` if any source would be published later; source time stamps are stored |
| Evaluation | schedule optimised on the forecast, valued at realised prices |
| Splits | chronological: train 2019-2022, validation 2023-2024, test 2025 onward; no shuffling |

Both strategies use the same 2,887 delivery days, battery, solver and SoC boundary. On every one of these days the
perfect-foresight value is at least the forecast value, as it must be.

## Results, sensitivities and uncertainty

**By chronological split** (net value in thousand EUR per MW, summed over the period):

| Split | Days | Perfect foresight | Forecast | Capture rate | Value gap, EUR/MW/day |
|---|---|---|---|---|---|
| Train 2019-2022 | 1,461 | 160.8 | 115.9 | 72 % | 30.8 |
| Validation 2023-2024 | 731 | 110.2 | 87.6 | 79 % | 31.0 |
| Test 2025-2026 YTD | 695 | 159.2 | 128.6 | 81 % | 44.0 |
| All days | 2,887 | 430.3 | 332.1 | 77 % | 34.0 |

![Capture rate](results/figures/02_capture_rate.png)

**Forecast errors** of the D-7 baseline (EUR/MWh): MAE 33.2 in validation and 39.1 in test. The error of the daily
max-min spread is 44.1 in validation and 69.8 in test. The spread error grows with more volatile prices and the
15-minute products. It matters more for arbitrage than the level error ([table](results/tables/forecast_metrics.csv)).

![Example day](results/figures/03_example_day.png)

*Median test-period day (2026-02-26). The D-7 forecast misses the midday solar dip, so the forecast strategy does not
charge at the cheapest hours.*

**Sensitivities** (mean net value, thousand EUR per MW and full year 2019-2025; [table](results/tables/sensitivity_summary.csv)):

| Variant | Perfect foresight | Forecast | Capture rate |
|---|---|---|---|
| Base: 2 h, RTE 90.25 %, 10 EUR/MWh, no cycle limit | 49.0 | 37.4 | 76 % |
| Duration 1 h / 4 h | 26.7 / 77.9 | 19.9 / 59.6 | 75 % / 76 % |
| Degradation 0 / 20 EUR/MWh | 60.1 / 40.7 | 48.1 / 29.0 | 80 % / 71 % |
| Round-trip efficiency 85 % / 92 % | 43.1 / 51.0 | 31.4 / 39.5 | 73 % / 77 % |
| Cycle limit 1 per day | 42.1 | 31.0 | 74 % |

![Sensitivity](results/figures/05_sensitivity_duration_degradation.png)

**Uncertainty.** The results are deterministic for the given data and assumptions; they carry no statistical
confidence interval. The main uncertainties are the assumptions themselves (degradation cost, efficiency, the
day-boundary convention), the price-taker assumption and the choice of years. The year-to-year range (8.4 to 104.6
thousand EUR per MW) is far wider than any parameter sensitivity, so a single mean value should not be read as a
typical year.

![Price profiles](results/figures/04_price_profiles.png)

*Descriptive mean prices by hour and month. No causal interpretation.*

## Limitations and what is not modelled

Price-taker assumption, execution at clearing prices, day-ahead only (no intraday, FCR or aFRR), no grid fees, taxes,
trading or balancing costs, constant efficiencies and a linear degradation proxy. Details:
[limitations](docs/limitations.md). Intraday and FCR are planned for a later release. They will be modelled jointly
with shared battery capacity and the respective market rules, and will not be added on top of day-ahead values.

## Repository structure

```
bess-optimisation-germany/
├── config.yaml                 all assumptions (data source, battery, solver, timing, splits, sensitivities)
├── src/bess_arbitrage/
│   ├── data.py                 SMARD and ENTSO-E download, CSV import, validation, UTC grid, cross-check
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

The code is under the MIT licence ([LICENSE](LICENSE)). The licence does not cover market data: SMARD data are
published by the Bundesnetzagentur under CC BY 4.0, and ENTSO-E data are subject to the ENTSO-E Transparency Platform
terms. Raw data are not redistributed here.
