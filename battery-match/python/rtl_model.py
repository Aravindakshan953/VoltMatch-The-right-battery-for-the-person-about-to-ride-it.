from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

# Python mirror of the bms_*.sv blocks. Public names match the RTL.

SOC_FULL_PERMILLE = 1000
TICK_MS = 100                   # one sample period in milliseconds
RTL_CYCLES_PER_SAMPLE = 20      # SoC FSM clocks advanced per sample


def _clamp_permille(x: int) -> int:
    return min(max(x, 0), SOC_FULL_PERMILLE)


# --- SAR ADC (12-bit, 5 V reference) — bms_adc_sar.sv ------------------------

class SarAdc:
    BITS = 12
    VREF_MV = 5000
    FULL_SCALE = (1 << BITS) - 1

    def __init__(self) -> None:
        self.result = 0
        self.done = False
        self.busy = False
        self._bit_idx = 0
        self._dac = 0
        self._vin = 0

    def step(self, start: bool, ain_mv: int) -> tuple[int, bool, bool]:
        """One clock. Returns (result, done, busy)."""
        self.done = False
        if start and not self.busy:
            self._begin(ain_mv)
        elif self.busy:
            self._resolve_bit()
        return self.result, self.done, self.busy

    def _begin(self, ain_mv: int) -> None:
        self.busy = True
        self._vin = ain_mv
        self._bit_idx = self.BITS - 1
        self._dac = 1 << self._bit_idx

    def _resolve_bit(self) -> None:
        bit = 1 << self._bit_idx
        v_dac_mv = (self._dac * self.VREF_MV) // self.FULL_SCALE
        if self._vin >= v_dac_mv:
            self._dac |= bit
        else:
            self._dac &= ~bit

        if self._bit_idx == 0:
            self.result = self._dac
            self.done = True
            self.busy = False
        else:
            self._bit_idx -= 1


# --- OCV ROM (linear NMC) — bms_ocv_rom.sv -----------------------------------

class OcvRom:
    """256 entries spanning 2.80–5.51 V, mapped linearly to permille SoC."""
    MAX_ADDR = 255
    SPAN_MV = 2710

    def read(self, addr: int) -> int:
        addr = min(max(addr, 0), self.MAX_ADDR)
        span_mv = addr * self.SPAN_MV // self.MAX_ADDR
        return span_mv * SOC_FULL_PERMILLE // self.SPAN_MV


# --- Coulomb counter — bms_coulomb_counter.sv --------------------------------

class CoulombCounter:
    def __init__(self) -> None:
        self.q_mAs = 0
        self.overflow = False

    def step(self, en: bool, clear: bool, i_mA: int, dt_ms: int) -> int:
        if clear:
            self.q_mAs = 0
        elif en:
            q_next = self.q_mAs + i_mA * dt_ms
            if self._wrapped(q_next, i_mA):
                self.overflow = True
            self.q_mAs = q_next
        return self.q_mAs

    def _wrapped(self, q_next: int, i_mA: int) -> bool:
        sign_flipped = (q_next < 0) != (self.q_mAs < 0)
        return sign_flipped and (i_mA < 0) == (self.q_mAs < 0)


# --- SoC estimator FSM — bms_soc_estimator.sv --------------------------------

class SocState(IntEnum):
    IDLE = 0
    SAMPLE = 1
    INTEGRATE = 2
    CORRECT = 3
    OUTPUT = 4


class SocEstimator:
    def __init__(self, cell_q_ah: int = 60, rest_thresh_ma: int = 200,
                 rest_cycles: int = 8, correction_gain: int = 8) -> None:
        self.cell_q_ah = cell_q_ah
        self.rest_thresh_ma = rest_thresh_ma
        self.rest_cycles = rest_cycles
        self.correction_gain = correction_gain
        self.q_full = cell_q_ah * 3600 * 1000           # mA·ms at full charge

        self.state = SocState.IDLE
        self.rest_cnt = 0
        self.q_acc = 0
        self.soc_int = SOC_FULL_PERMILLE
        self.soc_permille = SOC_FULL_PERMILLE
        self.soc_valid = False
        self.balancing_req = False

        self.adc = SarAdc()
        self.ocv = OcvRom()
        self.counter = CoulombCounter()

    def step(self, dt_tick: bool, adc_code: int, i_mA: int) -> tuple[int, bool, bool]:
        """One clock. Returns (soc_permille, soc_valid, balancing_req)."""
        self.soc_valid = False
        self.balancing_req = False

        # ain is not wired to pack voltage (see notes below).
        _, adc_done, _ = self.adc.step(dt_tick, 0)
        self.state = self._next_state(dt_tick, adc_done)

        if self.state == SocState.INTEGRATE:
            self._integrate(i_mA)
        elif self.state == SocState.CORRECT:
            self._correct(adc_code, i_mA)
        elif self.state == SocState.OUTPUT:
            self.soc_valid = True
            self.balancing_req = True

        return self.soc_permille, self.soc_valid, self.balancing_req

    def _next_state(self, dt_tick: bool, adc_done: bool) -> SocState:
        s = self.state
        if s == SocState.IDLE and dt_tick:
            return SocState.SAMPLE
        if s == SocState.SAMPLE and adc_done:
            return SocState.INTEGRATE
        if s == SocState.INTEGRATE:
            return SocState.CORRECT
        if s == SocState.CORRECT:
            return SocState.OUTPUT
        if s == SocState.OUTPUT and dt_tick:
            return SocState.SAMPLE
        return s

    def _integrate(self, i_mA: int) -> None:
        self.q_acc = self.counter.step(True, False, i_mA, TICK_MS)
        self.soc_int = _clamp_permille(SOC_FULL_PERMILLE - self.q_acc // self.q_full)

    def _correct(self, adc_code: int, i_mA: int) -> None:
        if abs(i_mA) >= self.rest_thresh_ma:
            self.rest_cnt = 0
            self.soc_permille = self.soc_int
            return

        if self.rest_cnt < self.rest_cycles:
            self.rest_cnt += 1
            return

        soc_ocv = self.ocv.read(adc_code >> 4)
        corrected = self.soc_int + ((soc_ocv - self.soc_int) >> self.correction_gain)
        self.soc_permille = _clamp_permille(corrected)
        self.rest_cnt = 0


# --- Cell balancer FSM — bms_balancer_fsm.sv --------------------------------

class BalancerState(IntEnum):
    IDLE = 0
    BAL = 1
    WAIT = 2


class BalancerFsm:
    def __init__(self, cell_id: int = 0, soc_thresh_permille: int = 30,
                 max_time_ms: int = 60000) -> None:
        self.cell_id = cell_id
        self.soc_thresh_permille = soc_thresh_permille
        self.max_time_ms = max_time_ms
        self.state = BalancerState.IDLE
        self.sw_on = False
        self.balancing = False
        self.timer = 0

    def step(self, balance_req: bool, soc_this: int, soc_avg: int,
             dt_tick: bool) -> tuple[bool, bool]:
        """One clock. Returns (sw_on, balancing)."""
        self.state = self._next_state(balance_req, soc_this, soc_avg)
        self.sw_on = self.state == BalancerState.BAL
        self.balancing = self.sw_on

        if self.state == BalancerState.BAL:
            if dt_tick:
                self.timer += TICK_MS
        else:
            self.timer = 0

        return self.sw_on, self.balancing

    def _next_state(self, balance_req: bool, soc_this: int,
                    soc_avg: int) -> BalancerState:
        thresh = self.soc_thresh_permille
        s = self.state

        if s == BalancerState.IDLE:
            if balance_req and soc_this > soc_avg + thresh:
                return BalancerState.BAL
            return s

        if s == BalancerState.BAL:
            if not balance_req or soc_this <= soc_avg:
                return BalancerState.IDLE
            if self.timer >= self.max_time_ms:
                return BalancerState.WAIT
            return s

        if s == BalancerState.WAIT:
            if not balance_req or soc_this <= soc_avg + thresh:
                return BalancerState.IDLE
        return s


# --- Top-level model — bms_top.sv --------------------------------------------

@dataclass
class BmsSample:
    time_s: float
    adc_code: int
    soc_permille: int
    soc_valid: bool
    sw_on: bool
    balancing: bool
    i_mA: int
    vin_mv: int


class BmsTopModel:
    """Processes a sequence of (vin_mv, i_mA) samples, one per sample period."""

    def __init__(self, n_cells: int = 96, cell_q_ah: int = 60,
                 sample_period_s: float = 0.1) -> None:
        self.n_cells = n_cells
        self.sample_period_s = sample_period_s
        self.soc = SocEstimator(cell_q_ah=cell_q_ah)
        self.balancer = BalancerFsm(cell_id=0)
        self.time_s = 0.0
        self.trace: list[BmsSample] = []

    def step(self, vin_mv: int, i_mA: int) -> BmsSample:
        # Warm-up clocks advance SoC/ADC state. Their outputs are discarded,
        # and the OCV lookup code is forced to 0 during them.
        for _ in range(RTL_CYCLES_PER_SAMPLE):
            self.soc.step(dt_tick=True, adc_code=0, i_mA=i_mA)

        soc, soc_valid, bal_req = self.soc.step(
            dt_tick=True, adc_code=self.soc.adc.result, i_mA=i_mA)

        # soc_avg is the same value as soc_this, so the balancer never sees a spread.
        sw_on, balancing = self.balancer.step(
            balance_req=bal_req, soc_this=soc, soc_avg=soc, dt_tick=True)

        sample = BmsSample(
            time_s=self.time_s,
            adc_code=self.soc.adc.result,
            soc_permille=soc,
            soc_valid=soc_valid,
            sw_on=sw_on,
            balancing=balancing,
            i_mA=i_mA,
            vin_mv=vin_mv,
        )
        self.trace.append(sample)
        self.time_s += self.sample_period_s
        return sample

    def run(self, samples: list[tuple[int, int]]) -> list[BmsSample]:
        return [self.step(vin, i) for vin, i in samples]

    def final_soc(self) -> int:
        return self.trace[-1].soc_permille if self.trace else SOC_FULL_PERMILLE

    def balance_events(self) -> int:
        return sum(1 for s in self.trace if s.sw_on)
