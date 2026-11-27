"""Optimisation tests on small, hand-checkable price vectors (SYNTHETIC prices)."""

from types import SimpleNamespace

import numpy as np
import pytest

import bess_arbitrage.optimize as optimize_module
from bess_arbitrage.battery import BatteryConfig
from bess_arbitrage.optimize import SolverError, SolverSettings, evaluate_dispatch, optimize_day, soc_trajectory


def hourly_battery(**kwargs) -> BatteryConfig:
    values = {"power_mw": 1.0, "energy_mwh": 1.0, "eta_charge": 1.0, "eta_discharge": 1.0, "soc_min_frac": 0.0,
              "soc_max_frac": 1.0, "soc_initial_frac": 0.0, "soc_final_frac": 0.0, "dt_hours": 1.0}
    values.update(kwargs)
    return BatteryConfig(**values)


def test_lossless_two_interval_example():
    # Buy 1 MWh at 10, sell it at 50: net 40 EUR; SoC 0 -> 1 -> 0.
    battery = hourly_battery()
    result = optimize_day(np.array([10.0, 50.0]), battery)
    assert result.charge_mw == pytest.approx([1.0, 0.0])
    assert result.discharge_mw == pytest.approx([0.0, 1.0])
    assert result.soc_mwh == pytest.approx([0.0, 1.0, 0.0])
    assert result.objective_eur == pytest.approx(40.0)


def test_losses_example_by_hand():
    # eta_c = eta_d = 0.9: charging 1 MWh stores 0.9 MWh; emptying it delivers 0.9 * 0.9 = 0.81 MWh.
    # Value = 0.81 * 50 - 1 * 10 = 30.5 EUR.
    battery = hourly_battery(eta_charge=0.9, eta_discharge=0.9)
    result = optimize_day(np.array([10.0, 50.0]), battery)
    assert result.charge_mw == pytest.approx([1.0, 0.0])
    assert result.discharge_mw == pytest.approx([0.0, 0.81])
    assert result.objective_eur == pytest.approx(30.5)
    value = evaluate_dispatch(np.array([10.0, 50.0]), result.charge_mw, result.discharge_mw, battery)
    assert value["gross_eur"] == pytest.approx(30.5)
    assert value["cycles"] == pytest.approx(0.81)


def test_degradation_cost_can_make_trading_unprofitable():
    battery = hourly_battery(degradation_eur_per_mwh=45.0)
    result = optimize_day(np.array([10.0, 50.0]), battery)  # 50 - 45 - 10 < 0 per MWh
    assert result.discharge_mw.sum() == pytest.approx(0.0)
    assert result.objective_eur == pytest.approx(0.0)


def test_soc_limits_energy_balance_and_end_state(battery):
    rng = np.random.default_rng(1)
    prices = 50 + 30 * np.sin(np.linspace(0, 4 * np.pi, 96)) + rng.normal(0, 10, 96)   # SYNTHETIC
    result = optimize_day(prices, battery)
    soc = result.soc_mwh
    assert soc.min() >= battery.soc_min_mwh - 1e-9
    assert soc.max() <= battery.soc_max_mwh + 1e-9
    assert soc[0] == pytest.approx(battery.soc_initial_mwh)
    assert soc[-1] == pytest.approx(battery.soc_final_mwh, abs=1e-6)
    expected = soc_trajectory(result.charge_mw, result.discharge_mw, battery)
    assert np.max(np.abs(expected - soc)) < 1e-9
    assert result.simultaneous_intervals == 0


def test_negative_prices_cannot_burn_energy_by_simultaneous_flows():
    # All prices negative: being paid to consume makes round-trip losses valuable. The LP relaxation charges
    # and discharges in the same interval (physically impossible); the MILP must not.
    battery = hourly_battery(energy_mwh=2.0, soc_initial_frac=0.5, soc_final_frac=0.5, eta_charge=0.9,
                             eta_discharge=0.9)
    prices = np.full(6, -50.0)
    approx = optimize_day(prices, battery, SolverSettings(formulation="lp_approx"))
    exact = optimize_day(prices, battery, SolverSettings(formulation="milp"))
    assert approx.simultaneous_intervals > 0
    assert not approx.is_physical
    assert exact.simultaneous_intervals == 0
    assert exact.is_physical
    assert approx.objective_eur >= exact.objective_eur - 1e-9
    # Energy neutrality: discharged = eta_c * eta_d * charged; value = 50 * (charged - discharged).
    charged, discharged = exact.charge_mw.sum(), exact.discharge_mw.sum()
    assert discharged == pytest.approx(0.81 * charged)
    value = evaluate_dispatch(prices, exact.charge_mw, exact.discharge_mw, battery)
    assert value["gross_eur"] == pytest.approx(50 * (charged - discharged))


def test_cycle_limit_caps_discharged_energy():
    battery = hourly_battery(energy_mwh=1.0, max_cycles_per_day=1.0)
    prices = np.array([0.0, 100.0, 0.0, 100.0, 0.0, 100.0])   # three profitable cycles without the limit
    result = optimize_day(prices, battery)
    assert result.discharge_mw.sum() * battery.dt_hours <= 1.0 + 1e-9
    unlimited = optimize_day(prices, hourly_battery(energy_mwh=1.0))
    assert unlimited.discharge_mw.sum() == pytest.approx(3.0)


def test_non_optimal_solver_status_stops(monkeypatch, battery):
    def fake_milp(*args, **kwargs):
        return SimpleNamespace(status=1, success=False, message="Time limit reached", x=None, fun=None)

    monkeypatch.setattr(optimize_module, "milp", fake_milp)
    with pytest.raises(SolverError):
        optimize_day(np.linspace(10, 90, 96), battery)


def test_non_finite_prices_are_rejected(battery):
    with pytest.raises(ValueError):
        optimize_day(np.array([1.0, np.nan, 3.0]), battery)
