"""Daily dispatch optimisation of one battery against a price vector (HiGHS via SciPy).

Model for one delivery day with n intervals of length dt [h]:

    decision variables     charge_t, discharge_t  [MW]   grid-side power, t = 0..n-1
                           soc_t                  [MWh]  energy in storage at the start of interval t, t = 0..n
                           mode_t in {0, 1}       [-]    1 = charging allowed, 0 = discharging allowed (MILP only)

    energy balance         soc_{t+1} = soc_t + eta_c * charge_t * dt - discharge_t * dt / eta_d
    power limits           0 <= charge_t <= P_max,  0 <= discharge_t <= P_max
    no simultaneity        charge_t <= P_max * mode_t,  discharge_t <= P_max * (1 - mode_t)          (MILP)
    SoC limits             soc_min <= soc_t <= soc_max
    day boundary           soc_0 = soc_initial,  soc_n = soc_final
    optional cycle limit   sum_t discharge_t * dt <= max_cycles * E_nominal

    objective (maximise)   sum_t price_t * (discharge_t - charge_t) * dt  -  c_deg * sum_t discharge_t * dt   [EUR]

Exactness without paying for binaries on every day: the problem without ``mode_t`` (an LP) is a relaxation of the
MILP. If its optimal solution has no interval with simultaneous charging and discharging, it is feasible for the
MILP and therefore also MILP-optimal. Only otherwise is the MILP solved. The ``lp_approx`` formulation returns the LP
solution unchanged and reports how many intervals are simultaneous; it is an approximation, not a physical schedule.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import sparse

from .battery import BatteryConfig

try:  # SciPy >= 1.9 ships the HiGHS solvers behind scipy.optimize.milp
    from scipy.optimize import Bounds, LinearConstraint, milp
except ImportError as error:  # pragma: no cover - depends on the local installation
    raise ImportError(
        "HiGHS is required via scipy.optimize.milp (SciPy >= 1.9). Install it with:\n"
        "    pip install 'scipy>=1.11'\n"
        "or, for the standalone HiGHS interface, pip install highspy."
    ) from error

FORMULATIONS = ("milp", "lp_approx")
SOC_TOLERANCE_MWH = 1e-6


class SolverError(RuntimeError):
    """Raised when a daily problem is not solved to proven optimality; no result may be reported."""


@dataclass(frozen=True)
class SolverSettings:
    formulation: str = "milp"
    time_limit_s: float = 60.0
    mip_rel_gap: float = 0.0
    simultaneous_tolerance_mw: float = 1e-6

    def __post_init__(self) -> None:
        if self.formulation not in FORMULATIONS:
            raise ValueError(f"formulation must be one of {FORMULATIONS}, got {self.formulation!r}")

    @classmethod
    def from_config(cls, config: dict) -> SolverSettings:
        return cls(**config["solver"])


@dataclass(frozen=True)
class DispatchResult:
    """Optimal schedule for one day. Arrays have one entry per interval; ``soc_mwh`` has n + 1 entries."""

    charge_mw: np.ndarray
    discharge_mw: np.ndarray
    soc_mwh: np.ndarray
    objective_eur: float          # value of the objective on the prices the schedule was optimised for
    method: str                   # "lp_relaxation_exact", "milp" or "lp_approx"
    simultaneous_intervals: int   # > 0 only possible for lp_approx

    @property
    def is_physical(self) -> bool:
        return self.simultaneous_intervals == 0


def _variable_layout(n: int, with_modes: bool) -> dict[str, slice]:
    layout = {"charge": slice(0, n), "discharge": slice(n, 2 * n), "soc": slice(2 * n, 3 * n + 1)}
    if with_modes:
        layout["mode"] = slice(3 * n + 1, 4 * n + 1)
    return layout


def _solve(prices: np.ndarray, battery: BatteryConfig, settings: SolverSettings, with_modes: bool,
           soc_start: float, soc_end: float, day_lengths: list[int]):
    n = len(prices)
    dt, p_max = battery.dt_hours, battery.power_mw
    layout = _variable_layout(n, with_modes)
    n_vars = 4 * n + 1 if with_modes else 3 * n + 1

    # Objective (minimise the negative value): charging costs price*dt, discharging earns (price - c_deg)*dt.
    cost = np.zeros(n_vars)
    cost[layout["charge"]] = prices * dt
    cost[layout["discharge"]] = -(prices - battery.degradation_eur_per_mwh) * dt

    lower = np.zeros(n_vars)
    upper = np.full(n_vars, np.inf)
    upper[layout["charge"]] = p_max
    upper[layout["discharge"]] = p_max
    soc_idx = np.arange(layout["soc"].start, layout["soc"].stop)
    lower[soc_idx], upper[soc_idx] = battery.soc_min_mwh, battery.soc_max_mwh
    lower[soc_idx[0]] = upper[soc_idx[0]] = soc_start
    lower[soc_idx[-1]] = upper[soc_idx[-1]] = soc_end
    if with_modes:
        upper[layout["mode"]] = 1.0

    rows = np.arange(n)
    charge_idx = np.arange(layout["charge"].start, layout["charge"].stop)
    discharge_idx = np.arange(layout["discharge"].start, layout["discharge"].stop)
    # Energy balance: soc_{t+1} - soc_t - eta_c*dt*charge_t + dt/eta_d*discharge_t = 0   [MWh]
    balance = sparse.coo_matrix(
        (np.concatenate([np.ones(n), -np.ones(n), np.full(n, -battery.eta_charge * dt),
                         np.full(n, dt / battery.eta_discharge)]),
         (np.tile(rows, 4), np.concatenate([soc_idx[1:], soc_idx[:-1], charge_idx, discharge_idx]))),
        shape=(n, n_vars))
    constraints = [LinearConstraint(balance.tocsr(), 0.0, 0.0)]

    if with_modes:
        mode_idx = np.arange(layout["mode"].start, layout["mode"].stop)
        # charge_t - P*mode_t <= 0  and  discharge_t + P*mode_t <= P   [MW]
        link_charge = sparse.coo_matrix((np.concatenate([np.ones(n), np.full(n, -p_max)]),
                                         (np.tile(rows, 2), np.concatenate([charge_idx, mode_idx]))),
                                        shape=(n, n_vars))
        link_discharge = sparse.coo_matrix((np.concatenate([np.ones(n), np.full(n, p_max)]),
                                            (np.tile(rows, 2), np.concatenate([discharge_idx, mode_idx]))),
                                           shape=(n, n_vars))
        constraints.append(LinearConstraint(link_charge.tocsr(), -np.inf, 0.0))
        constraints.append(LinearConstraint(link_discharge.tocsr(), -np.inf, p_max))

    if battery.max_cycles_per_day is not None:
        # Equivalent full cycles per delivery day: dt * sum(discharge over the day) <= N * E   [MWh]
        cycle_rows = np.zeros((len(day_lengths), n_vars))
        boundaries = np.concatenate([[0], np.cumsum(day_lengths)])
        for row, (first, last) in enumerate(zip(boundaries[:-1], boundaries[1:])):
            cycle_rows[row, discharge_idx[first:last]] = dt
        constraints.append(LinearConstraint(cycle_rows, -np.inf, battery.max_cycles_per_day * battery.energy_mwh))

    integrality = np.zeros(n_vars)
    if with_modes:
        integrality[layout["mode"]] = 1
    options = {"time_limit": settings.time_limit_s, "disp": False}
    if with_modes:
        options["mip_rel_gap"] = settings.mip_rel_gap
    result = milp(cost, integrality=integrality, bounds=Bounds(lower, upper), constraints=constraints,
                  options=options)
    if result.status != 0 or not result.success or result.x is None:
        kind = "MILP" if with_modes else "LP"
        raise SolverError(f"{kind} not solved to optimality (status {result.status}: {result.message}). "
                          "No result is reported for this day.")
    x = result.x
    return x[layout["charge"]], x[layout["discharge"]], x[layout["soc"]], -float(result.fun)


def _count_simultaneous(charge: np.ndarray, discharge: np.ndarray, tolerance: float) -> int:
    return int(np.sum((charge > tolerance) & (discharge > tolerance)))


def _clean_and_verify(charge: np.ndarray, discharge: np.ndarray, battery: BatteryConfig, soc_start: float,
                      soc_end: float) -> np.ndarray:
    """Remove solver noise, recompute the SoC from the energy balance and check every physical limit."""
    tol = SOC_TOLERANCE_MWH
    if charge.min() < -tol or discharge.min() < -tol or max(charge.max(), discharge.max()) > battery.power_mw + tol:
        raise SolverError("Solver returned power outside [0, P_max]")
    charge = np.clip(charge, 0.0, battery.power_mw)
    discharge = np.clip(discharge, 0.0, battery.power_mw)
    soc = soc_trajectory(charge, discharge, battery, soc_start)
    if soc.min() < battery.soc_min_mwh - tol or soc.max() > battery.soc_max_mwh + tol:
        raise SolverError(f"SoC leaves [{battery.soc_min_mwh}, {battery.soc_max_mwh}] MWh "
                          f"(range {soc.min():.6f} to {soc.max():.6f})")
    if abs(soc[-1] - soc_end) > tol:
        raise SolverError(f"End SoC {soc[-1]:.6f} MWh differs from the required {soc_end} MWh")
    return soc


def soc_trajectory(charge_mw: np.ndarray, discharge_mw: np.ndarray, battery: BatteryConfig,
                   soc_start_mwh: float | None = None) -> np.ndarray:
    """SoC [MWh] at the start of each interval plus the end state, from the energy balance."""
    dt = battery.dt_hours
    start = battery.soc_initial_mwh if soc_start_mwh is None else soc_start_mwh
    delta = battery.eta_charge * charge_mw * dt - discharge_mw * dt / battery.eta_discharge
    return start + np.concatenate([[0.0], np.cumsum(delta)])


def optimize_day(prices_eur_mwh: np.ndarray, battery: BatteryConfig, settings: SolverSettings | None = None,
                 soc_start_mwh: float | None = None, soc_end_mwh: float | None = None,
                 day_lengths: list[int] | None = None) -> DispatchResult:
    """Optimal schedule for a price vector [EUR/MWh] (actual or forecast).

    By default one delivery day from ``soc_initial`` to ``soc_final``. For a rolling multi-day horizon pass the
    concatenated prices, the current SoC as ``soc_start_mwh``, the SoC required at the end of the horizon as
    ``soc_end_mwh`` and the number of intervals per delivery day in ``day_lengths`` (used by the cycle limit).
    """
    settings = settings or SolverSettings()
    prices = np.asarray(prices_eur_mwh, dtype=float)
    if prices.ndim != 1 or len(prices) == 0:
        raise ValueError("prices must be a non-empty 1-D array")
    if not np.all(np.isfinite(prices)):
        raise ValueError("prices contain NaN or infinite values; the day cannot be optimised")
    soc_start = battery.soc_initial_mwh if soc_start_mwh is None else float(soc_start_mwh)
    soc_end = battery.soc_final_mwh if soc_end_mwh is None else float(soc_end_mwh)
    for label, value in (("start", soc_start), ("end", soc_end)):
        if not battery.soc_min_mwh - SOC_TOLERANCE_MWH <= value <= battery.soc_max_mwh + SOC_TOLERANCE_MWH:
            raise ValueError(f"SoC {label} {value} MWh outside [{battery.soc_min_mwh}, {battery.soc_max_mwh}]")
    soc_start = float(np.clip(soc_start, battery.soc_min_mwh, battery.soc_max_mwh))
    day_lengths = [len(prices)] if day_lengths is None else list(day_lengths)
    if sum(day_lengths) != len(prices):
        raise ValueError("day_lengths must add up to the number of prices")
    bounds = (soc_start, soc_end, day_lengths)

    charge, discharge, _, objective = _solve(prices, battery, settings, False, *bounds)
    simultaneous = _count_simultaneous(charge, discharge, settings.simultaneous_tolerance_mw)
    method = "lp_relaxation_exact"
    if settings.formulation == "lp_approx":
        method = "lp_approx"
    elif simultaneous > 0:
        charge, discharge, _, objective = _solve(prices, battery, settings, True, *bounds)
        simultaneous = _count_simultaneous(charge, discharge, settings.simultaneous_tolerance_mw)
        method = "milp"
        if simultaneous:
            raise SolverError("MILP solution still contains simultaneous charging and discharging")

    soc = _clean_and_verify(charge, discharge, battery, soc_start, soc_end)
    return DispatchResult(charge_mw=np.clip(charge, 0.0, battery.power_mw),
                          discharge_mw=np.clip(discharge, 0.0, battery.power_mw), soc_mwh=soc,
                          objective_eur=objective, method=method, simultaneous_intervals=simultaneous)


def evaluate_dispatch(prices_eur_mwh: np.ndarray, charge_mw: np.ndarray, discharge_mw: np.ndarray,
                      battery: BatteryConfig) -> dict[str, float]:
    """Value of a fixed schedule at given (realised) prices.

    gross_eur        = sum price_t * (discharge_t - charge_t) * dt
    degradation_eur  = c_deg * sum discharge_t * dt
    net_eur          = gross_eur - degradation_eur
    cycles           = sum discharge_t * dt / energy_mwh   (equivalent full cycles)
    """
    prices = np.asarray(prices_eur_mwh, dtype=float)
    dt = battery.dt_hours
    discharged = float(np.sum(discharge_mw) * dt)
    charged = float(np.sum(charge_mw) * dt)
    gross = float(np.sum(prices * (discharge_mw - charge_mw)) * dt)
    degradation = battery.degradation_eur_per_mwh * discharged
    return {"gross_eur": gross, "degradation_eur": degradation, "net_eur": gross - degradation,
            "charged_mwh": charged, "discharged_mwh": discharged, "cycles": discharged / battery.energy_mwh}
