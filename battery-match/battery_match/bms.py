"""Digital battery-management-system (BMS) simulator.

A discrete-time, cell-level pack simulator with a digital-BMS flavour:

* 12-bit SAR ADC quantization of pack voltage and current
* Coulomb-counting SoC tracker with OCV-based drift correction at rest
* First-order RC polarization network (equivalent-circuit model) per cell
* Passive cell balancing — a tiny digital FSM gate MOSFET bleed switches
* Lumped thermal model per cell (I²R + polarization heating, convection to ambient)
* Ageing hook: series resistance grows as SoH fades

Use it to validate a matcher recommendation under a real driver's duty cycle:
will the pack stay balanced, cool, and within limits?
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .cells import CellSpec, PackSpec
from .degradation import project_soh, resistance_factor


@dataclass(frozen=True)
class AdcSpec:
    """12-bit SAR ADC model for voltage/current sensing."""

    bits: int = 12
    v_ref_v: float = 5.0
    i_ref_a: float = 300.0
    sample_period_s: float = 0.1

    @property
    def v_lsb(self) -> float:
        return self.v_ref_v / (2 ** self.bits - 1)

    @property
    def i_lsb(self) -> float:
        return 2 * self.i_ref_a / (2 ** self.bits - 1)  # bipolar current

    def quantize_v(self, v: float) -> float:
        v = min(max(v, -self.v_ref_v), self.v_ref_v)
        return round(v / self.v_lsb) * self.v_lsb

    def quantize_i(self, i: float) -> float:
        i = min(max(i, -self.i_ref_a), self.i_ref_a)
        return round(i / self.i_lsb) * self.i_lsb


@dataclass(frozen=True)
class BalancingSpec:
    mode: str = "passive"            # passive | active | off
    threshold_soc: float = 0.03      # balance when max-min SoC > 3 %
    hysteresis_soc: float = 0.01
    r_bal_ohm: float = 40.0          # bleed resistor across each cell
    max_bal_current_a: float = 0.7
    efficiency: float = 0.90
    check_every_s: float = 1.0


@dataclass(frozen=True)
class ThermalSpec:
    resistance_kw: float = 1.0       # cell-to-ambient, K/W
    capacitance_jk: float = 900.0    # J/K per cell


@dataclass
class CellState:
    soc: float = 1.0
    v_pol_v: float = 0.0             # RC polarization voltage state [V]
    temperature_c: float = 25.0
    ah_throughput: float = 0.0       # cumulative Ah throughput


@dataclass
class BalancingEvent:
    time_s: float
    cell_index: int
    action: str                      # "on" / "off"
    current_a: float


class PackSim:
    def __init__(self, pack: PackSpec,
                 adc: Optional[AdcSpec] = None,
                 balancing: Optional[BalancingSpec] = None,
                 thermal: Optional[ThermalSpec] = None,
                 ambient_c: float = 25.0) -> None:
        self.pack = pack
        self.cell: CellSpec = pack.cell
        self.ns = pack.series          # series cells (balanced individually)
        self.np = pack.parallel        # parallel strings (identical cells)
        self.adc = adc or AdcSpec()
        self.balancing = balancing or BalancingSpec()
        self.thermal = thermal or ThermalSpec()
        self.ambient_c = ambient_c
        self.dt = self.adc.sample_period_s

        self.states = [CellState(soc=1.0, temperature_c=ambient_c)
                       for _ in range(self.ns)]
        self.r0_mohm = [self.cell.r0_mohm] * self.ns
        self.q_eff_ah = [self.cell.q_nom_ah] * self.ns

        self.time_s = 0.0
        self.events: List[BalancingEvent] = []
        self.bal_on = [False] * self.ns
        self._bal_next_check = 0.0

        # traces
        self.trace_time: List[float] = []
        self.trace_current: List[float] = []
        self.trace_soc_min: List[float] = []
        self.trace_soc_max: List[float] = []
        self.trace_temp_max: List[float] = []
        self.trace_bal_current: List[float] = []
        self.energy_out_wh = 0.0

    # ------------------------------------------------------------------ #
    def step(self, current_a: float) -> Dict:
        """Advance one sample period with a constant pack current (A, +discharge)."""
        dt = self.dt
        i_meas = self.adc.quantize_i(current_a)
        i_cell = i_meas / self.np

        # --- terminal voltage & polarization (per series cell) ------- #
        r1_ohm = self.cell.r1_mohm / 1000.0
        rc_tau = r1_ohm * self.cell.c1_f
        alpha = math.exp(-dt / rc_tau) if rc_tau > 0 else 0.0

        v_meas = []
        for idx in range(self.ns):
            st = self.states[idx]
            ocv = self.cell.ocv(st.soc)
            st.v_pol_v = (st.v_pol_v * alpha
                          + i_cell * r1_ohm * (1.0 - alpha))
            v_term = ocv - i_cell * (self.r0_mohm[idx] / 1000.0) - st.v_pol_v
            v_meas.append(v_term)

        v_meas_q = [self.adc.quantize_v(v) for v in v_meas]
        v_pack = sum(v_meas_q)

        # --- coulomb counting --------------------------------------- #
        for idx in range(self.ns):
            st = self.states[idx]
            dq_ah = i_cell * dt / 3600.0
            st.soc -= dq_ah / self.q_eff_ah[idx]
            st.ah_throughput += abs(dq_ah)
            st.soc = min(1.0, max(0.0, st.soc))

        # --- OCV-based drift correction at rest --------------------- #
        rest_threshold = 0.02 * self.cell.q_nom_ah  # A per cell
        if abs(i_cell) < rest_threshold:
            for idx in range(self.ns):
                st = self.states[idx]
                soc_ocv = self.cell.soc_from_ocv(v_meas_q[idx])
                st.soc = 0.88 * st.soc + 0.12 * soc_ocv
                st.soc = min(1.0, max(0.0, st.soc))

        # --- balancing FSM ------------------------------------------ #
        bal_current_total = 0.0
        self._bal_next_check -= dt
        if self._bal_next_check <= 0.0:
            self._bal_next_check = self.balancing.check_every_s
            socs = [st.soc for st in self.states]
            soc_mean = sum(socs) / self.ns
            soc_min, soc_max = min(socs), max(socs)
            spread = soc_max - soc_min
            for idx in range(self.ns):
                want_on = (spread > self.balancing.threshold_soc
                           and self.states[idx].soc > soc_mean
                           + self.balancing.hysteresis_soc)
                if want_on and not self.bal_on[idx]:
                    self.bal_on[idx] = True
                    self.events.append(BalancingEvent(self.time_s, idx, "on", 0.0))
                elif (not want_on) and self.bal_on[idx]:
                    self.bal_on[idx] = False
                    self.events.append(BalancingEvent(self.time_s, idx, "off", 0.0))

        for idx in range(self.ns):
            if self.bal_on[idx]:
                v_cell = self.cell.ocv(self.states[idx].soc)
                ib = min(v_cell / self.balancing.r_bal_ohm,
                         self.balancing.max_bal_current_a)
                # never bleed a cell below 0 SoC within this step
                ib = min(ib, max(0.0, self.states[idx].soc
                                 * self.q_eff_ah[idx] / dt * 3600.0 * 0.5))
                bal_current_total += ib
                self.states[idx].soc -= ib * dt / 3600.0 / self.q_eff_ah[idx]
                self.states[idx].soc = min(1.0, max(0.0, self.states[idx].soc))

        # --- thermal ------------------------------------------------ #
        for idx in range(self.ns):
            st = self.states[idx]
            p_heat = (i_cell ** 2) * (self.r0_mohm[idx] / 1000.0)
            p_heat += abs(i_cell) * abs(st.v_pol_v)   # polarization loss
            if self.bal_on[idx]:
                v_cell = self.cell.ocv(st.soc)
                p_heat += (v_cell ** 2) / self.balancing.r_bal_ohm
            dT = (p_heat - (st.temperature_c - self.ambient_c)
                  / self.thermal.resistance_kw) * dt / self.thermal.capacitance_jk
            st.temperature_c += dT

        # --- bookkeeping -------------------------------------------- #
        self.time_s += dt
        self.energy_out_wh += abs(i_meas) * v_pack * dt / 3600.0

        socs = [st.soc for st in self.states]
        temps = [st.temperature_c for st in self.states]
        self.trace_time.append(self.time_s)
        self.trace_current.append(i_meas)
        self.trace_soc_min.append(min(socs))
        self.trace_soc_max.append(max(socs))
        self.trace_temp_max.append(max(temps))
        self.trace_bal_current.append(bal_current_total)

        return {
            "time_s": self.time_s,
            "current_a": i_meas,
            "pack_voltage_v": v_pack,
            "soc_min": min(socs),
            "soc_max": max(socs),
            "soc_spread": max(socs) - min(socs),
            "temp_max_c": max(temps),
            "balancing_current_a": bal_current_total,
            "balancing_on": sum(self.bal_on),
        }

    # ------------------------------------------------------------------ #
    def run(self, profile: List[Tuple[float, float]]) -> Dict:
        """Run a duty cycle: profile = [(duration_s, current_a), ...]."""
        for duration_s, current_a in profile:
            steps = max(1, int(round(duration_s / self.dt)))
            for _ in range(steps):
                self.step(current_a)
        return self.summary()

    def summary(self) -> Dict:
        socs = [st.soc for st in self.states]
        temps = [st.temperature_c for st in self.states]
        return {
            "time_s": self.time_s,
            "soc_min": min(socs),
            "soc_max": max(socs),
            "spread_final": max(socs) - min(socs),
            "temp_max_c": max(temps),
            "balancing_events": len(self.events),
            "energy_out_wh": self.energy_out_wh,
            "avg_soc": sum(socs) / self.ns,
        }

    def cycles(self, profile: List[Tuple[float, float]], n_cycles: int,
               avg_temp_c: float = 25.0) -> List[Dict]:
        """Repeat a duty cycle n times, ageing the pack between cycles."""
        summaries: List[Dict] = []
        for cycle in range(n_cycles):
            self.run(profile)
            summary = self.summary()
            dod = max(0.02, 1.0 - summary["soc_min"])  # rough cycle DoD
            soh, cycle_wear, cal_wear = project_soh(
                [(dod, 1)], self.cell.cycle_life_at_80_dod,
                1.0 / 365.0, self.cell.calendar_life_years, avg_temp_c)
            factor = resistance_factor(soh)
            self.r0_mohm = [r * factor for r in self.r0_mohm]
            self.q_eff_ah = [self.cell.q_nom_ah * soh for _ in range(self.ns)]
            summaries.append({
                "cycle": cycle + 1, "soh": soh,
                "cycle_wear": cycle_wear, "calendar_wear": cal_wear,
                **summary,
            })
        return summaries