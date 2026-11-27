# Changelog

## 1.1 (2026-11)

Changes that make the results more realistic and easier to interpret. Headline numbers changed; the 1.0 values are
kept below for comparison.

Full years 2019-2025, 1 MW / 2 MWh: perfect foresight **53.7** (1.0: 49.0) and D-7 forecast strategy **42.4**
(1.0: 37.4) thousand EUR per MW and year, capture rate 79 % (1.0: 76 %). The best fair forecast (mean of the last
four same weekdays) captures 86 % in the test period.

* **Rolling SoC.** Each delivery day is planned over a two-day horizon (D and D+1) and only D is executed; the
  state of charge is carried across midnight. Release 1.0 forced every day to start and end at 50 %. Both strategies
  share the horizon and the starting SoC. `backtest.mode: daily_neutral` reproduces 1.0.
* **Forecast benchmarks.** Besides the D-7 baseline: previous day (`daily_naive`) and the mean of the last four
  same weekdays (`profile_4w`), compared on identical days and selected on the validation split only.
* **Resolution effect.** Results are split into the hourly-price and the 15-minute-price periods, and the 15-minute
  period is re-run with hourly means of the same prices to isolate the effect of 15-minute products.
* **Costs and break-even.** Margin per MWh discharged and traded (how much unmodelled cost a schedule could bear)
  and re-optimised runs with degradation costs up to 120 EUR/MWh.
* **More metrics.** Value gap per MW and day, days with negative net value, cycles, next to the capture rate.
* **Demo data.** Eight weeks of SMARD prices (CC BY 4.0) in `examples/`; `bess-arbitrage demo` runs the pipeline
  offline in seconds and is part of CI.
* **Fix found on the way.** The leakage check compared the *delivery* time of source prices with the forecast time.
  For the previous-day forecast this wrongly rejected prices that were already published. The check now uses the
  publication time, which is what determines what was known.

## 1.0 (2026-11-27, commit `4eddfa9`)

Daily energy-neutral backtest (SoC 50 % at every midnight), D-7 forecast, SMARD data cross-checked against ENTSO-E
on all 278,016 quarter-hours. Full years 2019-2025, 1 MW / 2 MWh: perfect foresight 49.0 and forecast strategy 37.4
thousand EUR per MW and year, capture rate 76 %.
