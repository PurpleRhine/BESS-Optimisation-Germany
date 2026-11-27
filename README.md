# BESS Optimisation Germany: day-ahead arbitrage of a battery in DE-LU

![CI](https://github.com/PurpleRhine/BESS-Optimisation-Germany/actions/workflows/ci.yml/badge.svg) ![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey)

How much value would a 1 MW / 2 MWh battery have earned from day-ahead arbitrage in the German-Luxembourg bidding
zone, and which share of a perfect-foresight benchmark can a strictly causal price forecast capture under the same
technical assumptions?

> **Historical simulation, not realised revenue.** Values are modelled from published day-ahead prices under the
> assumptions in [`config.yaml`](config.yaml). **Perfect foresight is an upper bound** that no trader can reach.
> **Costs are incomplete:** degradation is modelled, but grid fees, trading and balancing costs and capital costs
> are not ([limitations](docs/limitations.md)).

![Annual net value](results/figures/01_annual_net_value.png)

## Key findings

Full calendar years 2019-2025, 1 MW / 2 MWh, round-trip efficiency 90.25 %, degradation cost 10 EUR per MWh
discharged, state of charge carried across days (two-day rolling horizon).

1. **Upper bound and baseline.** With perfect foresight the battery would have earned a mean net value of
   **53.7 thousand EUR per MW and year**: 10.4 thousand in 2019, 115.7 thousand in 2022. A forecast that repeats
   last week's prices reaches **42.4 thousand (79 %)**.
2. **Forecast shape beats forecast accuracy.** The mean of the last four same weekdays, selected on the validation
   years, captures **86 %** of the upper bound in the test period (2025-2026), against 82 % for last week's
   prices. The previous-day forecast has the smallest price error (MAE 29.8 vs 39.1 EUR/MWh) but the lowest value
   (80 %). For arbitrage, the timing of cheap and expensive hours matters more than the price level.
3. **15-minute products add value, but market conditions add more.** On the same 422 days since the switch to
   15-minute prices (2025-10-01), native quarter-hour prices give **12 % more** perfect-foresight value than their
   hourly means, and 6 % more for the forecast strategy. This explains about a quarter of the jump in value
   between the hourly and the 15-minute period. The rest is market conditions (the 2026 crisis).

| Full years 2019-2025, per MW and year | Perfect foresight | Forecast (last week) |
|---|---|---|
| Gross market value | 62.9 thousand EUR | 51.5 thousand EUR |
| Degradation cost (modelled, 10 EUR/MWh) | 9.1 thousand EUR | 9.1 thousand EUR |
| **Net value** | **53.7 thousand EUR** | **42.4 thousand EUR** |
| Grid fees, trading and balancing costs, capital | not modelled | not modelled |

## How to reproduce

Python 3.11 or newer. No registration or token is needed.

```bash
pip install -e ".[dev]"
```

Offline demo on eight bundled weeks of real SMARD prices. It takes a few seconds; the outputs go to
`results/demo/` and are not used for any result above.

```bash
bess-arbitrage demo
```

The full run covers download (about 415 weekly files), validation, cross-check, backtest, comparisons and
sensitivities. On a standard cloud machine the backtest takes about one minute, the comparisons about five and the
sensitivities about 23 minutes.

```bash
bess-arbitrage all
```

Tests and linting run in CI on every push:

```bash
pytest
```

```bash
ruff check .
```

The results in this README come from commit `f08a7c6` with unmodified source files. Configuration, data checksums
and software versions are in [`results/tables/run_metadata.json`](results/tables/run_metadata.json). Changes since
release 1.0 are listed in the [changelog](CHANGELOG.md).

## Data

| | |
|---|---|
| Source | Bundesnetzagentur, SMARD.de, "Marktpreis Deutschland/Luxemburg" (day-ahead), licence CC BY 4.0 |
| Period | 2,887 evaluated delivery days, 2019-01-01 to 2026-11-27 (data from 2018-12-24 feed the first forecasts) |
| Resolution | hourly until 2025-09-30, 15 minutes from 2025-10-01 (detected from the data); common 15-minute UTC grid |
| Validation | all 2,897 delivery days in the data window have the expected 92/96/100 quarter-hours, except 2026-11-21 (published by neither SMARD nor ENTSO-E at retrieval; excluded together with 2026-11-28, whose forecast needs it) |
| Cross-check ENTSO-E | identical on all 278,016 quarter-hours from 2018-12-24 to 2026-11-28, maximum difference 0.00 EUR/MWh ([summary](results/tables/entsoe_smard_crosscheck_summary.json)) |
| Cross-check Energy-Charts | identical on 14 sample days incl. all DST switches ([table](results/tables/source_crosscheck.csv)) |

ENTSO-E files contain a second 15-minute price series that is not the day-ahead coupling price. The loader selects
the correct series explicitly. A rule like "prefer the finest resolution" would have silently picked the wrong one
for 2018-2025 ([details](docs/data_sources.md#several-price-series-per-file)). Hourly prices before October 2025 are
copied to their four quarter-hours, which adds no intra-hour information. Raw data are stored unchanged in
`data/raw/` and are not committed. 2026 is year-to-date and never shown as a full year.

## Model and revenue definition

One linear optimisation per delivery day with binary charge/discharge modes (HiGHS via SciPy). Equations and units:
[methodology](docs/methodology.md).

| Parameter (base case) | Value |
|---|---|
| Power / energy | 1 MW / 2 MWh |
| Efficiency | 95 % charging, 95 % discharging (round trip 90.25 %) |
| SoC limits | 5-95 % of nameplate energy |
| Planning | rolling horizon: plan D and D+1, execute D; SoC carried across midnight; back to 50 % at the horizon end |
| Degradation cost | 10 EUR per MWh discharged (assumption) |

* gross market value = sum of price x (discharge - charge) x interval length
* net value = gross - degradation cost, reported per MW

Simultaneous charging and discharging is excluded. The LP relaxation is solved first and accepted only if it has no
simultaneous flows, which makes it provably optimal for the MILP; this held on 2,861 of 2,887 days, and the MILP
solved the rest. A non-optimal solver status stops the run. Release 1.0 forced the SoC back to 50 % at every
midnight. The rolling horizon raises the full-year values by 10 % (perfect foresight) and 13 % (forecast)
([table](results/tables/mode_comparison.csv)).

## Forecasts and leakage protection

| Step | Rule |
|---|---|
| Bid time | D-1, 11:00 Europe/Berlin (gate closure 12:00); forecasts for D and D+1 are made at this time |
| Inputs | only prices published before the bid time (day X is known on X-1 at 13:00) |
| Methods | last week (D-7, base), previous day (D-1), mean of the last four same weekdays |
| Check | `LeakageError` if any input was published after the bid time; publication times are stored |
| Evaluation | schedule optimised on the forecast, valued at realised prices |
| Splits | chronological: train 2019-2022, validation 2023-2024, test 2025-2026; methods chosen on validation only |

Both strategies use the same days, battery, horizon and starting SoC. No model uses load, wind or solar forecasts,
because their historical vintages at bid time are not available ([methodology](docs/methodology.md#3-strategies)).

## Results

**Forecast benchmarks** (identical 2,866 days; net value in EUR per MW and day;
[table](results/tables/forecast_comparison.csv)):

| Forecast | Validation capture | Test capture | Test net value | Test MAE, EUR/MWh | Days with a loss, all years |
|---|---|---|---|---|---|
| Last week (D-7), base | 82 % | 82 % | 200 | 39.1 | 329 |
| Previous day (D-1) | 76 % | 80 % | 195 | 29.8 | 478 |
| **Mean of last 4 same weekdays** (selected) | **86 %** | **86 %** | **209** | 33.4 | 221 |
| Perfect foresight | | | 242 | | |

![Forecasts and resolution](results/figures/06_forecasts_and_resolution.png)

**Capture rate and value gap** (base forecast): the forecast strategy reaches 51 % of the upper bound in 2019 and
83 % in 2025. In absolute terms it leaves 13 to 64 EUR per MW and day on the table, 33 on average. It loses money
on 338 of 2,887 days, more than half of them in the low-spread years 2019-2020.

![Capture rate](results/figures/02_capture_rate.png)

**By period** (base forecast, [table](results/tables/split_summary.csv)):

| Period | Days | Perfect foresight | Forecast | Capture | Value gap, EUR/MW/day |
|---|---|---|---|---|---|
| Train 2019-2022 | 1,461 | 180.0 thousand EUR/MW | 135.6 | 75 % | 30.4 |
| Validation 2023-2024 | 731 | 119.8 | 97.8 | 82 % | 30.1 |
| Test 2025-2026 YTD | 695 | 168.3 | 138.7 | 82 % | 42.7 |

**Hourly vs 15-minute prices** ([period table](results/tables/resolution_period_summary.csv),
[counterfactual](results/tables/resolution_counterfactual.csv)): the perfect-foresight value was 147 EUR per MW and
day in the hourly period and 253 EUR in the 15-minute period. On the 15-minute days, replacing quarter-hour prices
with hourly means lowers it to 227 EUR. About 27 of the 106 EUR difference therefore come from the finer resolution.

![Example day](results/figures/03_example_day.png)

*Median test-period day (2025-08-07). Executed schedules of both strategies; the state of charge carries over from
the previous day.*

**Sensitivities** (mean net value, thousand EUR per MW and full year; [table](results/tables/sensitivity_summary.csv)):

| Variant | Perfect foresight | Forecast (D-7) | Capture |
|---|---|---|---|
| Base: 2 h, RTE 90.25 %, 10 EUR/MWh | 53.7 | 42.4 | 79 % |
| Duration 1 h / 4 h | 29.3 / 88.3 | 22.5 / 70.0 | 77 % / 79 % |
| Degradation 0 / 20 EUR/MWh | 64.2 / 45.6 | 52.3 / 33.8 | 82 % / 74 % |
| Round-trip efficiency 85 % / 92 % | 48.1 / 55.6 | 36.5 / 44.4 | 76 % / 80 % |
| Cycle limit 1 per day | 46.8 | 35.2 | 75 % |

![Sensitivity](results/figures/05_sensitivity_duration_degradation.png)

**Break-even for unmodelled costs.** Over all days, the forecast schedule earns 50 EUR net per MWh discharged, or
24 EUR per MWh charged or discharged; perfect foresight earns 63 EUR per MWh discharged. Any additional cost above
these margins, applied to the same schedules, would make them unprofitable. If the battery re-optimises for higher
degradation costs, it trades less instead: at 120 EUR/MWh the forecast strategy still nets 0.9 thousand EUR per MW
and year, at 0.2 cycles per day.

**Uncertainty.** The results are deterministic for the given data and assumptions and carry no statistical
confidence interval. The year-to-year range (10 to 116 thousand EUR per MW) is far wider than any parameter
sensitivity, so a mean value should not be read as a typical year.

![Price profiles](results/figures/04_price_profiles.png)

*Descriptive mean prices by hour and month. No causal interpretation.*

## Limitations

The model treats the battery as a price taker whose bids do not move prices, and assumes execution at clearing
prices. It covers day-ahead only (no intraday, FCR or aFRR) with a two-day planning horizon. Efficiencies are
constant and degradation is a linear proxy. Grid fees, taxes, trading costs and balancing costs are not modelled.
Intraday and FCR will come only with a joint model of shared power and energy across products and their market
rules; they will not be added on top of day-ahead values. Details: [limitations](docs/limitations.md).

## Repository structure

```
bess-optimisation-germany/
├── config.yaml / config.demo.yaml   assumptions for the full run and the offline demo
├── src/bess_arbitrage/
│   ├── data.py                 SMARD and ENTSO-E download, CSV import, validation, UTC grid, cross-checks
│   ├── battery.py              validated BatteryConfig
│   ├── optimize.py             LP/MILP (HiGHS), solver checks, schedule valuation
│   ├── forecast.py             forecasts with bid-time stamps and leakage check
│   ├── backtest.py             rolling and daily backtests, resolution counterfactual
│   ├── metrics.py              per-MW values, capture rate, value gap, margins, forecast errors
│   ├── plots.py                the six result figures
│   └── cli.py                  command-line entry point (bess-arbitrage)
├── examples/smard_sample/      eight weeks of SMARD prices for the demo (CC BY 4.0)
├── tests/                      unit tests on synthetic data
├── docs/                       methodology, data sources, limitations
└── results/                    figures and compact tables of the latest full run
```

Code: MIT licence ([LICENSE](LICENSE)). Data: SMARD (Bundesnetzagentur) under CC BY 4.0; ENTSO-E data under the
ENTSO-E Transparency Platform terms and not redistributed.
