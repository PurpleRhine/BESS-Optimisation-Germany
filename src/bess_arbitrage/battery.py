"""Battery parameters with validation.

Units: power in MW, energy in MWh, time in hours, prices in EUR/MWh, degradation cost in EUR per MWh discharged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any


@dataclass(frozen=True)
class BatteryConfig:
    """Technical and economic parameters of one battery.

    Attributes:
        power_mw: maximum charge and discharge power at the grid connection [MW].
        energy_mwh: nameplate energy content [MWh].
        eta_charge: charging efficiency [-]; energy stored = eta_charge * energy drawn from the grid.
        eta_discharge: discharging efficiency [-]; energy delivered = eta_discharge * energy taken from storage.
        soc_min_frac, soc_max_frac: SoC limits as a share of ``energy_mwh`` [-].
        soc_initial_frac, soc_final_frac: SoC at the start and required at the end of each delivery day [-].
        degradation_eur_per_mwh: cost per MWh discharged to the grid [EUR/MWh].
        max_cycles_per_day: optional limit on equivalent full cycles per day [-]; one cycle = ``energy_mwh``
            discharged to the grid. ``None`` disables the limit.
        dt_hours: length of one interval [h].
    """

    power_mw: float = 1.0
    energy_mwh: float = 2.0
    eta_charge: float = 0.95
    eta_discharge: float = 0.95
    soc_min_frac: float = 0.05
    soc_max_frac: float = 0.95
    soc_initial_frac: float = 0.5
    soc_final_frac: float = 0.5
    degradation_eur_per_mwh: float = 0.0
    max_cycles_per_day: float | None = None
    dt_hours: float = 0.25

    def __post_init__(self) -> None:
        checks = [
            (self.power_mw > 0, "power_mw must be > 0"),
            (self.energy_mwh > 0, "energy_mwh must be > 0"),
            (0 < self.eta_charge <= 1, "eta_charge must be in (0, 1]"),
            (0 < self.eta_discharge <= 1, "eta_discharge must be in (0, 1]"),
            (0 <= self.soc_min_frac < self.soc_max_frac <= 1, "need 0 <= soc_min_frac < soc_max_frac <= 1"),
            (self.soc_min_frac <= self.soc_initial_frac <= self.soc_max_frac,
             "soc_initial_frac must lie within [soc_min_frac, soc_max_frac]"),
            (self.soc_min_frac <= self.soc_final_frac <= self.soc_max_frac,
             "soc_final_frac must lie within [soc_min_frac, soc_max_frac]"),
            (self.degradation_eur_per_mwh >= 0, "degradation_eur_per_mwh must be >= 0"),
            (self.max_cycles_per_day is None or self.max_cycles_per_day > 0, "max_cycles_per_day must be > 0 or None"),
            (self.dt_hours > 0, "dt_hours must be > 0"),
        ]
        for ok, message in checks:
            if not ok:
                raise ValueError(f"Invalid BatteryConfig: {message} (got {self})")

    @property
    def soc_min_mwh(self) -> float:
        return self.soc_min_frac * self.energy_mwh

    @property
    def soc_max_mwh(self) -> float:
        return self.soc_max_frac * self.energy_mwh

    @property
    def soc_initial_mwh(self) -> float:
        return self.soc_initial_frac * self.energy_mwh

    @property
    def soc_final_mwh(self) -> float:
        return self.soc_final_frac * self.energy_mwh

    @property
    def round_trip_efficiency(self) -> float:
        return self.eta_charge * self.eta_discharge

    @property
    def duration_h(self) -> float:
        return self.energy_mwh / self.power_mw

    @classmethod
    def from_config(cls, config: dict[str, Any], **overrides: Any) -> BatteryConfig:
        """Build from the ``battery`` section of config.yaml; keyword overrides win."""
        values = {**config["battery"], **overrides}
        unknown = set(values) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Unknown battery parameters in config: {sorted(unknown)}")
        return cls(**values)

    def with_duration(self, duration_h: float) -> BatteryConfig:
        """Same power and SoC fractions, energy = power x duration."""
        return replace(self, energy_mwh=self.power_mw * duration_h)

    def with_round_trip_efficiency(self, rte: float) -> BatteryConfig:
        """Split a round-trip efficiency evenly: eta_charge = eta_discharge = sqrt(rte)."""
        if not 0 < rte <= 1:
            raise ValueError(f"round-trip efficiency must be in (0, 1], got {rte}")
        eta = math.sqrt(rte)
        return replace(self, eta_charge=eta, eta_discharge=eta)
