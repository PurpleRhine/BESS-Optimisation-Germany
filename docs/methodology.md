# Methodology

Release 1.1 simulates a battery that trades only in the DE-LU day-ahead auction. It compares a non-tradable
perfect-foresight upper bound with a strictly causal forecast-driven strategy under identical technical
assumptions. All values are modelled, not realised revenue.

## 1. Units and notation

| Symbol | Meaning | Unit |
|---|---|---|
| $t$ | market interval of one delivery day ($t = 0, \dots, n-1$; $n$ = 92, 96 or 100 quarter-hours) | - |
| $\Delta t$ | interval length (`dt_hours`, 0.25 h) | h |
| $p_t$ | day-ahead price | EUR/MWh |
| $c_t, d_t$ | charging and discharging power at the grid connection | MW |
| $s_t$ | energy in storage at the start of interval $t$ ($s_n$ = end of day) | MWh |
| $P$ | power limit (`power_mw`) | MW |
| $E$ | nameplate energy (`energy_mwh`) | MWh |
| $\eta_c, \eta_d$ | charging and discharging efficiency | - |
| $k$ | degradation cost per MWh discharged | EUR/MWh |
| $u_t$ | operating mode: 1 = may charge, 0 = may discharge (binary) | - |

## 2. Daily optimisation model

$$
\max \sum_t p_t (d_t - c_t)\,\Delta t \;-\; k \sum_t d_t\,\Delta t \qquad \text{[EUR]}
$$

subject to

| Constraint | Equation | Unit |
|---|---|---|
| Energy balance | $s_{t+1} = s_t + \eta_c c_t \Delta t - d_t \Delta t / \eta_d$ | MWh |
| Power | $0 \le c_t \le P$, $0 \le d_t \le P$ | MW |
| No simultaneous charge and discharge | $c_t \le P u_t$, $d_t \le P (1 - u_t)$, $u_t \in \{0, 1\}$ | MW |
| SoC limits | $s_{\min} E \le s_t \le s_{\max} E$ | MWh |
| Horizon boundary | $s_0$ = SoC carried from the previous day (rolling) or $s_{\text{init}} E$; $s_H = s_{\text{final}} E$ at the end of the planning horizon | MWh |
| Cycle limit (optional, per delivery day) | $\sum_{t \in \text{day}} d_t \Delta t \le N_{\text{cyc}} E$ | MWh |

**Revenue definitions** (`optimize.evaluate_dispatch`):

* gross market value = $\sum_t p_t (d_t - c_t) \Delta t$
* degradation cost = $k \sum_t d_t \Delta t$: only energy actually delivered to the grid is charged.
* net value = gross - degradation. All three are reported separately; results are normalised per MW of power.

**Equivalent full cycles** = discharged energy / nameplate energy = $\sum_t d_t \Delta t / E$.

### Day boundary: rolling horizon (default) and the release-1.0 convention

**Rolling (default, `backtest.mode: rolling`).** For each delivery day D the battery plans over D and D+1
(`horizon_days: 2`) and executes only D. The SoC at the end of D is the start of D+1, so energy can be bought in a
cheap night and sold the next morning. The plan must return to $s_{\text{final}}$ (50 %) only at the end of the
horizon, so a day never ends with a battery emptied for its own benefit. The perfect-foresight plan knows the
realised prices of D and D+1. The forecast plan uses forecasts for both days, all made at the bid time of D (D-1,
11:00). Both start the first evaluated day at $s_{\text{init}}$ and follow their own SoC path.

Consequences:

* Perfect foresight is the upper bound *for this horizon*, not a global optimum over all days. On single days the
  forecast strategy can be ahead because the two SoC paths differ; over any longer period perfect foresight
  remains ahead in every result reported here.
* Daily values are no longer energy-neutral. Over a whole run the inventory starts and ends at 50 %, so totals
  contain no free energy. Year and split sums can shift the value of at most one battery content (under 2 MWh)
  across their boundaries.
* A missing delivery day breaks the chain: the day before it has a one-day horizon and ends at
  $s_{\text{final}}$, and the next evaluated day starts at $s_{\text{init}}$ (= $s_{\text{final}}$). No energy is
  created or lost at a gap.

**Daily energy-neutral (release 1.0, `backtest.mode: daily_neutral`).** Every day starts and ends at 50 % and
is optimised on its own prices. It is kept for comparison (`results/tables/mode_comparison.csv`).

### Why binaries, and how they are kept cheap

With negative prices, simultaneous charging and discharging would let a linear model "burn" energy through
efficiency losses while being paid to consume. That is physically impossible for a single converter. The binary
mode variable rules it out.

Solving a MILP with 96 binaries for each of several thousand days and sensitivity runs is expensive. The model
therefore first solves the LP relaxation (no $u_t$). If that solution has no interval with both
$c_t > 10^{-6}$ and $d_t > 10^{-6}$ MW, it is feasible for the MILP and, being optimal for a relaxation, also
optimal for the MILP. Only otherwise is the MILP solved with HiGHS branch and bound. Each daily result records
which path was used (`pf_method`, `fc_method` in the daily results). The MILP fallback is expected mainly on days
with negative prices, where simultaneous flows would pay; how often it occurs is recorded in
`results/tables/run_metadata.json` after a run.

`formulation: lp_approx` skips the MILP and returns the relaxation. It is reported as an approximation and counts
simultaneous intervals; it must not be read as a physical schedule.

### Solver checks

A day is only reported if HiGHS returns status 0 (optimal). Any other status (time limit, infeasible, numerical
trouble) raises `SolverError` and stops the run; no partial or apparent revenue is written. After solving, the
SoC is recomputed from the power schedule with the energy balance and checked against the limits and the end
condition (tolerance $10^{-6}$ MWh).

## 3. Strategies

**A. Perfect foresight (upper bound).** Each planning horizon is optimised with the realised day-ahead prices.
This information is not available when bids are submitted. The result is an upper bound, not a tradable strategy.

**B. Forecast-driven.** Each horizon is optimised with forecast prices. The executed schedule is then valued at
realised prices. Both strategies use the same days, battery, solver, horizon and starting SoC.

**Timing** (Europe/Berlin):

| Event | Time |
|---|---|
| Forecasts for D and D+1 created (`created_local_time`) | D-1, 11:00 |
| Day-ahead gate closure for D | D-1, 12:00 |
| Prices of delivery day X known (`publication_local_time`, conservative) | X-1, 13:00 |

**Forecast methods** (`forecast.compare_methods`), all mapped by local wall-clock time:

| Method | Source days for D (for D+1) | Idea |
|---|---|---|
| `weekly_naive` (base) | D-7 (D-6) | weekly pattern of demand and solar |
| `daily_naive` | D-1 (D-1) | most recent information |
| `profile_4w` | mean of D-7, D-14, D-21, D-28 (D-6 ... D-27) | smoother weekly profile |

The method with the highest capture rate on the validation split is marked; the test split is reported for all
methods on identical days. A gradient-boosting model with load, wind or solar forecasts was deliberately not added:
it would need historical vintages of those forecasts as available before gate closure. Without them it would be a
sensitivity, not a realistic historical forecast.

**Leakage protection.** What counts is when a price was *known*, not when it is delivered. `check_causality` raises
`LeakageError` if any source day was published after the creation time. Each forecast stores its creation time,
the publication time of its newest source prices and the source intervals. (D-1 prices are known at 11:00 on D-1
although part of D-1 is delivered later; a check on delivery times would wrongly reject them.) DST: duplicated
autumn quarter-hours are averaged, missing spring quarter-hours are carried forward. If a source day is
incomplete, the day is excluded for every strategy.

## 4. Evaluation design

* **Chronological splits** by local delivery day: train 2019-2022, validation 2023-2024, test 2025 onward
  (`config.yaml`). The naive baseline has no parameters, so the train and validation splits are reported for
  stability only. Any trained model must be fitted on train, chosen on validation and evaluated once on test,
  walk-forward.
* **Capture rate** = forecast net value / perfect-foresight net value, computed from sums over a period, not as an
  average of daily ratios. It is shown only where the perfect-foresight net value exceeds
  `min_pf_net_eur_per_mw`. The always-defined companion metric is the **value gap per MW and day**.
* **Forecast errors**: MAE, RMSE, bias, and the MAE of the daily max-min spread. The spread error matters more for
  arbitrage than the level error.
* **Negative days and margins**: the number of days with negative net value, and the net value per MWh discharged
  or traded. The margin is the largest additional cost per MWh the same schedule could bear before its net value
  turns negative (an analytic break-even, without re-optimisation).
* **Re-optimised break-even**: degradation cost raised step by step (up to 120 EUR/MWh), re-optimising every
  schedule (`degradation_breakeven` rows in `sensitivity_summary.csv`). Re-optimisation makes the battery trade less
  as costs rise, so the value approaches zero instead of turning sharply negative.
* **Resolution periods**: results are reported separately for days with hourly prices and with 15-minute prices
  (`resolution_period_summary.csv`). To isolate the effect of 15-minute products from market conditions, the
  15-minute period is evaluated twice on identical days: with native prices and with the hourly mean of the same
  prices (`resolution_counterfactual.csv`).
* **Years**: a calendar year counts as full if complete days cover at least `min_year_coverage` of it. The last,
  unfinished year is labelled YTD and is drawn hatched. It is never compared with full years as if it were one.

## 5. Sensitivities

All variants use the same price data, days, forecast and conventions:

| Dimension | Values | Implementation |
|---|---|---|
| Storage duration | 1, 2, 4 h | energy = power x duration; SoC fractions unchanged |
| Round-trip efficiency | 85 %, 88 %, 90.25 %, 92 % | $\eta_c = \eta_d = \sqrt{\text{RTE}}$ |
| Degradation cost | 0, 5, 10, 20 EUR/MWh | discharged energy only |
| Cycle limit | none, 1 cycle/day | equivalent full cycles as defined above |
| Degradation (break-even) | 40, 60, 80, 120 EUR/MWh at 2 h | re-optimised |

The duration x degradation grid is reported as the mean net value per MW and full year. Partial years are excluded.

## 6. Computational effort

Measured on a standard cloud machine: the base rolling backtest (about 2,900 days, two strategies, two-day
horizons) takes about one minute. The comparison runs and the 25 sensitivity and break-even variants take
correspondingly longer (see `results/tables/run_metadata.json` for the run). The LP relaxation was exact on all but
a few dozen days per run; the MILP fallback is needed mainly around negative prices.
`bess-arbitrage sensitivity --years 2023 2024` restricts the sensitivity runs for quick checks.
