import math

import pytest

from bess_arbitrage.battery import BatteryConfig


@pytest.mark.parametrize("kwargs", [
    {"power_mw": 0}, {"energy_mwh": -1}, {"eta_charge": 1.2}, {"eta_discharge": 0},
    {"soc_min_frac": 0.6, "soc_max_frac": 0.5}, {"soc_initial_frac": 0.99}, {"soc_final_frac": 0.0},
    {"degradation_eur_per_mwh": -1}, {"max_cycles_per_day": 0}, {"dt_hours": 0},
])
def test_invalid_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        BatteryConfig(**kwargs)


def test_derived_quantities():
    battery = BatteryConfig(power_mw=1, energy_mwh=2, soc_min_frac=0.1, soc_max_frac=0.9, soc_initial_frac=0.5,
                            soc_final_frac=0.5, eta_charge=0.9, eta_discharge=0.95)
    assert battery.soc_min_mwh == pytest.approx(0.2)
    assert battery.soc_max_mwh == pytest.approx(1.8)
    assert battery.round_trip_efficiency == pytest.approx(0.855)
    assert battery.duration_h == pytest.approx(2.0)


def test_duration_and_efficiency_variants():
    battery = BatteryConfig()
    assert battery.with_duration(4).energy_mwh == pytest.approx(4.0)
    assert battery.with_duration(4).power_mw == battery.power_mw
    variant = battery.with_round_trip_efficiency(0.88)
    assert variant.eta_charge == pytest.approx(math.sqrt(0.88))
    assert variant.round_trip_efficiency == pytest.approx(0.88)


def test_from_config_rejects_unknown_keys():
    with pytest.raises(ValueError):
        BatteryConfig.from_config({"battery": {"power_mw": 1, "colour": "red"}})
