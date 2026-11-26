# Methodology

Release 1 simulates a battery that trades only in the DE-LU day-ahead auction. It compares a non-tradable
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
| Day boundary | $s_0 = s_{\text{init}} E$, $s_n = s_{\text{final}} E$, with $s_{\text{init}} = s_{\text{final}}$ | MWh |
| Cycle limit (optional) | $\sum_t d_t \Delta t \le N_{\text{cyc}} E$ | MWh |

**Revenue definitions** (`optimize.evaluate_dispatch`):

* gross market value = $\sum_t p_t (d_t - c_t) \Delta t$
* degradation cost = $k \sum_t d_t \Delta t$: only energy actually delivered to the grid is charged.
* net value = gross - degradation. All three are reported separately; results are normalised per MW of power.

**Equivalent full cycles** = discharged energy / nameplate energy = $\sum_t d_t \Delta t / E$.

### Day boundary convention

Every delivery day starts at $s_{\text{init}}$ and must end at $s_{\text{final}} = s_{\text{init}}$
(default 50 %). Days are therefore energy-neutral: a day cannot sell energy that was not bought on the same day,
and the end state of one day is exactly the start state of the next. Daily values are additive and both
strategies face the same boundary. A free daily reset of the SoC cannot occur. The cost is a small loss of
flexibility across midnight (energy cannot be carried from a cheap night into the next morning), which applies
equally to both strategies. The code rejects configurations with $s_{\text{init}} \ne s_{\text{final}}$.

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

**A. Perfect foresight (upper bound).** Each day is optimised with the realised day-ahead prices of that day.
This information is not available when bids are submitted. The result is an upper bound, not a tradable strategy.

**B. Forecast-driven.** Each day is optimised with forecast prices. The resulting schedule is then valued at the
realised prices. Both strategies use the same days, battery, solver and SoC boundary.

The release-1 forecast is the price of the same local market interval on the same weekday one week earlier
(D-7). Timing in Europe/Berlin:

| Event | Time |
|---|---|
| Forecast created (`created_local_time`) | D-1, 11:00 |
| Day-ahead gate closure | D-1, 12:00 |
| Prices of delivery day X known (`publication_local_time`, conservative) | X-1, 13:00 |

`forecast.check_causality` raises `LeakageError` if a source day is published after the forecast is created. Every
forecast stores its creation time and the UTC timestamps of its source intervals. DST handling: the forecast maps
by local wall-clock time. Duplicated autumn quarter-hours are averaged in the source; in spring the missing
02:00-02:59 source quarter-hours are filled with the last earlier value. If the D-7 day is incomplete, the day is
excluded for both strategies.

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

The duration x degradation grid is reported as the mean net value per MW and full year. Partial years are excluded.

## 6. Computational effort (expected, not measured)

One full run evaluates about 2,900 delivery days x 2 strategies for the base case and for each of about 18
sensitivity variants, i.e. roughly 100,000 daily problems. With the LP-first approach most days need one LP with
about 300 variables. The run time has not been measured in this repository yet. `bess-arbitrage sensitivity --years 2023 2024`
restricts the sensitivity runs for quick checks.
