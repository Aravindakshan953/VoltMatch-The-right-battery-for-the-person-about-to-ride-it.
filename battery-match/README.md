<div align="center">

# ⚡ VoltMatch
### *Right Battery. Right Driver. Right Now.*

**Hacksmart 2.0 · BatterySmart** &nbsp;|&nbsp; Digital VLSI (SystemVerilog) × Python ML

![SystemVerilog](https://img.shields.io/badge/RTL-SystemVerilog-blue?style=flat-square&logo=verilog)
![Python](https://img.shields.io/badge/ML%20%26%20CLI-Python%203-yellow?style=flat-square&logo=python)
![Tests](https://img.shields.io/badge/Tests-15%20Passing-brightgreen?style=flat-square)
![Dependencies](https://img.shields.io/badge/Core%20Deps-Zero-orange?style=flat-square)

```text
 __      __   _ _   __  __       _       _     
 \ \    / /  | | | |  \/  |     | |     | |    
  \ \  / /__ | | |_| \  / | __ _| |_ ___| |__  
   \ \/ / _ \| | __| |\/| |/ _` | __/ __| '_ \ 
    \  / (_) | | |_| |  | | (_| | || (__| | | |
     \/ \___/|_|\__|_|  |_|\__,_|\__\___|_| |_|
```

**Stop matching batteries by datasheet range alone.**  
VoltMatch decides *which physical pack* a swap station should hand to a driver—using real, measured health (**SoC, SoH, and internal resistance**) from a synthesizable digital BMS frontend, scored against each driver's exact duty cycle.

> *Handing a tired pack to a long-haul driver cuts their shift short. Pushing a weak pack on a heavy route ages the fleet faster.*  
> **Every swap is a real-time decision. VoltMatch makes it fast, silicon-backed, and explainable.**

</div>

---

## 🎯 From Silicon to Swap Bay: The Challenge Solved

| The Problem | How VoltMatch Solves It |
| :--- | :--- |
| **Blind pack allocation** | `decide_swap()` ranks every *physical pack* at the station using live measured **SoH, cycle count, internal resistance, and SoC**—never stale factory specs. |
| **Range anxiety & mid-shift strands** | Hard range gate: projected km (`SoH × SoC`) must strictly clear `daily_km × days_between_charge`. |
| **Swap-bay bottlenecks** | Pure arithmetic scoring running in **$O(N)$** (where $N$ = packs at station)—decisions in milliseconds. |
| **Black-box rejections** | Every decision ships with a plain-English reason string + sub-scores across range, cost, longevity, performance, weight, climate, and charging. |
| **Out-of-stock edge cases** | Five explicit, actionable states: `ISSUE` · `ISSUE_WITH_WARNING` · `DEFER_AND_CHARGE` · `ROUTE_TO_OTHER_STATION` · `NO_BATTERY`. |

---

## 🏗️ Architecture: Where RTL Meets Python ML

VoltMatch closes the loop between **hardware physics** and **fleet software**. A bit-exact golden model bridges our synthesizable SystemVerilog BMS directly into the Python decision engine:

```text
 ┌───────────────────────────────────────────────────────────────────┐
 │                         DRIVER REQUEST                            │
 │   daily_km · speed · climate · terrain · payload · budget         │
 └───────────────────────────────────────────────────────────────────┘
                                  │
                                  ▼
 ┌───────────────────────────────────────────────────────────────────┐
 │             DIGITAL VLSI FRONT-END  (rtl/bms_top.sv)              │
 │  ┌─────────────┐     ┌─────────────────┐     ┌─────────────────┐  │
 │  │   12-bit    │────▶│    Coulomb      │────▶│    OCV ROM      │  │
 │  │   SAR ADC   │     │    Counter      │     │     Lookup      │  │
 │  └─────────────┘     └─────────────────┘     └─────────────────┘  │
 │                                 │                                 │
 │  ┌─────────────────────────────────────────────────────────────┐  │
 │  │           SoC Estimator FSM  ◄────  Balancing FSM           │  │
 │  │         (coulomb counting + OCV drift correction)           │  │
 │  └─────────────────────────────────────────────────────────────┘  │
 └───────────────────────────────────────────────────────────────────┘
                                  │  measured SoC / SoH / R₀
                                  ▼
 ┌───────────────────────────────────────────────────────────────────┐
 │                 PYTHON ML LAYER  (battery_match/)                 │
 │              BatteryPackInstance (per-pack health)                │
 │                                │                                  │
 │                                ▼                                  │
 │   decide_swap() → ISSUE / DEFER_AND_CHARGE / ROUTE / NO_BATTERY   │
 │                                │                                  │
 │                                ▼                                  │
 │          8-Year TCO · cost-per-km · pack life projection          │
 └───────────────────────────────────────────────────────────────────┘
```

* `python/rtl_model.py` is **bit-exact** with `rtl/bms_top.sv`.
* `python/bms_cosim.py` runs real drive cycles through the hardware model, extracts per-pack health, builds `BatteryPackInstance` objects, and feeds them straight into `decide_swap()`.

---

## 🚀 Quick Start

### Option A: Pure Python (Zero Dependencies)

```bash
cd battery-match

# 1. Full end-to-end demo (matching + BMS sim + swap decisions + TCO)
python3 demo.py

# 2. Run the unit test suite (15 tests)
python3 -m unittest discover -s tests -q

# 3. Try the CLI
python3 -m battery_match swap --station ST-A --driver 'Urban Commuter'
python3 -m battery_match match --drivers data/drivers.json --top 5
python3 -m battery_match bms --cell NMC --series 96 --parallel 2 --hours 2 --current 50
python3 -m battery_match tco --cell LFP --series 120 --parallel 1 --daily-km 40 --years 6
```

### Option B: RTL + Python Co-Simulation (VLSI × ML)

**1. Install tools (Ubuntu / WSL2):**
```bash
sudo apt update && sudo apt install iverilog gtkwave
```

**2. Compile & simulate:**
```bash
cd sim
iverilog -g2012 -o bms_top.vvp ../rtl/bms_top.sv tb_bms_top.sv
vvp bms_top.vvp
```

**3. Inspect the waveforms:**
```bash
gtkwave bms_top.vcd
```
> **Pro tip in GTKWave:** Expand `tb_bms_top` → `dut`, probe `host_adc_code`, `host_soc_permille`, `host_soc_valid`, `host_any_balancing`, `host_i_mA`, and `host_ain_mv`, then hit `Z` for Zoom Fit.

**Or run the one-liner (RTL sim + Python co-sim report):**
```bash
./sim/run_sim.sh highway 60
```

---

## 🎛️ The Five Swap Decisions

When a driver rolls up to a station, `decide_swap()` returns one of five clear outcomes:

| Decision | What It Means | Action Taken |
| :--- | :--- | :--- |
| 🟢 `ISSUE` | Pack clears trip range with comfortable margin | Hand the pack to the driver |
| 🟡 `ISSUE_WITH_WARNING` | Pack clears the trip, but margin is tight | Issue pack + advise conservative riding |
| 🟠 `DEFER_AND_CHARGE` | Best pack on-site just needs a top-up | Hold driver, charge for $X$ min, then issue |
| 🔵 `ROUTE_TO_OTHER_STATION` | This bay is dry, but a nearby station has a match | Direct driver to alternate station |
| 🔴 `NO_BATTERY` | No pack in the network can safely cover the route | Suggest partial charge or shorter trip |

### Sample Terminal Output

```text
⚡ Swap decision — Urban Commuter at ST-A (Connaught Place)
======================================================================
 Decision:  ISSUE
 Reason:    Issue STA-003 (LFP, SoH 90%, SoC 100%): projects 109 km
            vs 40 km needed (69 km margin). Score 0.75.
 Selected:  STA-003 — LFP — SoH 90% — SoC 100% — 1200 cycles
 Alternate stations: ST-B, ST-C

⚡ Swap decision — Highway Road Warrior at ST-A (Connaught Place)
======================================================================
 Decision:  NO_BATTERY
 Reason:    No battery can cover 360 km. Best available: STA-003 (51 km).
            Suggest partial charge or shorter trip.
 Trip need: 360 km  |  projected: 51 km  |  margin: -309 km
 Charge:    ≈895 min at 7.0 kW
 Score:     0.433
```

---

## 📋 CLI Cheat Sheet

| Command | Purpose |
| :--- | :--- |
| `demo` | Full end-to-end showcase |
| `match` | Rank battery packs against driver profiles |
| `bms` | Cycle-accurate Python BMS simulation |
| `tco` | 8-year Total Cost of Ownership breakdown |
| `swap` | Station-level physical pack allocation |

**`swap` flags:**
```text
--station ST-A              Station ID (ST-A, ST-B, ST-C)
--driver 'Urban Commuter'   Driver profile name
--min-soh 0.70              Minimum pack health threshold
--min-soc 0.25              Minimum charge threshold
--warning-margin 0.10       Buffer margin required for clean ISSUE
--charge-power-kw 7.0       Station charger rating (kW)
--out result.json           Export decision payload to JSON
```

---

## 📁 Repository Map

```text
battery-match/
├── README.md                  # You are here
├── demo.py / main.py          # Standalone end-to-end runner (no deps)
├── requirements.txt           # Optional: numpy, pandas, matplotlib, pyyaml
│
├── battery_match/             # Python ML & Fleet Decision Engine
│   ├── cells.py               # Cell catalog, OCV curves, ECM parameters
│   ├── driver.py              # Driver duty-cycle profiles & Wh/km estimator
│   ├── matcher.py             # Weighted multi-criteria scoring engine
│   ├── bms.py                 # Cycle-accurate Python BMS simulator
│   ├── degradation.py         # Cycle & calendar ageing → SoH projection
│   ├── tco.py                 # 8-year TCO calculator
│   ├── inventory.py           # Live per-pack health (SoH, cycles, R₀, SoC)
│   ├── swap_decision.py       # decide_swap() state machine
│   └── cli.py                 # CLI interface
│
├── rtl/                       # Digital VLSI (SystemVerilog)
│   └── bms_top.sv             # SAR ADC · Coulomb Counter · OCV ROM · FSMs
│
├── python/                    # RTL ↔ Python Bridge
│   ├── rtl_model.py           # Bit-exact golden model of SystemVerilog blocks
│   └── bms_cosim.py           # Co-sim runner: RTL telemetry → swap decision
│
├── sim/                       # Verification & Waveforms
│   ├── tb_bms_top.sv          # Verilog testbench (Icarus / Verilator)
│   ├── run_sim.sh             # One-click RTL + Python co-sim script
│   └── bms_top.vcd            # Generated waveform dump
│
├── data/
│   ├── cells.json             # Supported: LFP, NMC, NCA, LTO, Na-ion, Li-S
│   └── drivers.json           # Sample driver profiles
│
└── tests/                     # 15 unit tests (matcher, BMS, swap logic)
```

---

## 🗺️ What's Next (Roadmap)

- [ ] **Commercial BMS IC models** — TI BQ769x0 / ADI LTC681x register maps (offset/gain error, open-wire detect)
- [ ] **Active cell balancing** — Switched-capacitor balancer inside `bms_balancer_fsm`
- [ ] **Year-8 SoH ML regressor** — Predict pack degradation curves from simulated drive cycles
- [ ] **OCPP integration** — Real charging-session telemetry to dynamically size `days_between_charge`
- [ ] **Live bay dashboard** — Streamlit UI for real-time *"driver → pack"* recommendations
- [ ] **Fleet rebalancing** — Automated pack-transfer logistics across station networks

---

<div align="center">

Built with ⚡ for **Hacksmart 2.0** by **BatterySmart**.  
*Batteries included (chemistries, not cells).*

</div>