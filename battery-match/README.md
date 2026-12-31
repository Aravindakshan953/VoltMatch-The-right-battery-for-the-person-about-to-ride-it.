# ⚡ VoltMatch — Right Battery. Right Driver. Right Now.

**Hacksmart 2.0 · batterysmart** · Digital VLSI × Python ML

```
   ____  _             _         _____                      _
  / __ \| |           (_)       / ____|                    | |
 | |  | | | __ _  ___  _ _ __  | |     ___  _ __  ___  _ __| |
 | |  | | |/ _` |/ _ \| | '_ \ | |    / _ \| '_ \/ _ \| '__| |
 | |__| | | (_| | (_) | | | | || |___| (_) | |_) | (_) | |  |_|
  \___\_\_|\__,_|\___/|_|_| |_| \_____\___/| .__/ \___/|_|  (_)
                                           | |
                                           |_|
```

Stop picking batteries by range alone. VoltMatch decides **which physical pack a swap station should issue** — using real measured health (SoC, SoH, internal resistance) from a synthesizable digital BMS frontend, scored against each driver's unique duty cycle.

> A weak battery to a long-distance driver cuts the shift short. Poor usage wears packs faster.  
> Every swap is a decision. VoltMatch makes it quick, reliable, and explainable.

---

## 🎯 The Challenge, Solved

| Requirement | How VoltMatch Delivers |
|---|---|
| **Decide which battery at each swap** | `decide_swap()` ranks every pack physically present at the station using measured SoH, cycle count, resistance, and SoC — not generic datasheet numbers |
| **Get the driver through the trip** | Hard range filter: projected km (SoH × SoC) must cover `daily_km × days_between_charge` |
| **Don't slow the swap** | Pure arithmetic scoring — O(packs at station), milliseconds per decision |
| **Show why this battery** | Full reason string + per-criterion subscores (range, cost, longevity, performance, weight, climate, charging) |
| **No suitable battery available?** | Five explicit decisions: `ISSUE` · `ISSUE_WITH_WARNING` · `DEFER_AND_CHARGE` · `ROUTE_TO_OTHER_STATION` · `NO_BATTERY` |

---

## 🏗️ Architecture: RTL ↔ Python ML Merge

```
┌─────────────────────────────────────────────────────────────────┐
│                    DRIVER REQUEST                               │
│  daily_km · speed · climate · terrain · payload · budget        │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│              DIGITAL VLSI FRONT-END  (rtl/bms_top.sv)           │
│  ┌─────────┐  ┌──────────────┐  ┌─────────────┐               │
│  │ 12-bit  │──▶│ Coulomb    │──▶│  OCV ROM    │               │
│  │  SAR ADC│   │  Counter   │   │  Lookup     │               │
│  └─────────┘   └──────────────┘   └─────────────┘               │
│                              │                                    │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │         SoC Estimator FSM  ◄──────  Balancing FSM        │    │
│  │   coulomb counting + OCV drift correction               │    │
│  └─────────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
                              │  measured SoC / SoH / R0
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│              PYTHON ML LAYER  (battery_match/)                  │
│  BatteryPackInstance (per-pack health)                          │
│         │                                                       │
│         ▼                                                       │
│  decide_swap() → ISSUE / DEFER_AND_CHARGE / ROUTE / NO_BATTERY  │
│         │                                                       │
│         ▼                                                       │
│     TCO over 8 years · cost-per-km · pack life projection       │
└─────────────────────────────────────────────────────────────────┘
```

The RTL golden model (`python/rtl_model.py`) is **bit-exact** with the Verilog. `python/bms_cosim.py` runs the model on a drive cycle, extracts real per-pack health, builds `BatteryPackInstance` objects, and feeds them into the matcher. Hardware measurements directly drive the software decision.

---

## 📁 Project Layout

```
battery-match/
├── README.md                      # you are here
├── requirements.txt               # optional: numpy, pandas, matplotlib, pyyaml
├── demo.py                        # standalone end-to-end demo (no deps)
├── main.py                        # `python3 main.py` → demo
│
├── battery_match/                 # ─── Python ML layer ───
│   ├── __init__.py
│   ├── __main__.py
│   ├── cells.py                   # cell/pack catalog + OCV curves + ECM parameters
│   ├── driver.py                  # driver profiles + Wh/km duty-cycle estimator
│   ├── matcher.py                 # weighted multi-criteria matching engine
│   ├── bms.py                     # cycle-accurate Python BMS simulator
│   ├── degradation.py             # cycle/calendar ageing → SOH projection
│   ├── tco.py                     # total cost of ownership (8-year horizon)
│   ├── inventory.py               # per-pack health: SoH, cycles, resistance, SoC
│   ├── swap_decision.py           # decide_swap() → ISSUE / DEFER / ROUTE / NO_BATTERY
│   └── cli.py                     # CLI: match | bms | tco | swap | demo
│
├── data/
│   ├── cells.json                 # extendable cell catalog
│   └── drivers.json               # sample driver profiles
│
├── tests/
│   ├── test_matcher.py            # matcher unit tests
│   ├── test_bms.py                # BMS simulator unit tests
│   └── test_swap.py               # swap-decision + inventory tests (15 total)
│
├── rtl/                           # ─── Digital VLSI (SystemVerilog) ───
│   └── bms_top.sv                 # SAR ADC · Coulomb counter · OCV ROM
│                                    SoC estimator FSM · Balancing FSM · Top controller
│
├── python/                        # ─── RTL ↔ Python ML merge ───
│   ├── rtl_model.py               # bit-exact Python golden model of RTL blocks
│   └── bms_cosim.py               # co-sim: RTL measurements → swap decision report
│
└── sim/                           # ─── Verilog simulation ───
    ├── tb_bms_top.sv              # Verilog testbench (Icarus/Verilator)
    ├── run_sim.sh                 # RTL sim + Python co-simulation runner
    └── bms_top.vcd                # waveform dump (after running vvp)
```

---

## 🚀 Quick Start

### Option A: Pure Python (zero installation)

```bash
cd /home/aravindakshan/battery-match

# Full demo: match + BMS sim + swap decisions + TCO
python3 demo.py

# Run all unit tests (15 tests, all pass)
python3 -m unittest discover -s tests -q

# CLI entry point
python3 -m battery_match demo

# Match drivers to ranked packs
python3 -m battery_match match --drivers data/drivers.json --top 5

# Simulate BMS behavior on a pack
python3 -m battery_match bms --cell NMC --series 96 --parallel 2 --hours 2 --current 50

# 8-year total cost of ownership
python3 -m battery_match tco --cell LFP --series 120 --parallel 1 --daily-km 40 --years 6

# Swap decision at a station (the core challenge)
python3 -m battery_match swap --station ST-A --driver 'Urban Commuter'
```

### Option B: RTL + Python Co-Simulation (VLSI + ML merge)

**Install Verilog tools (WSL2 / Ubuntu):**
```bash
sudo apt update
sudo apt install iverilog gtkwave
```

**Compile & simulate:**
```bash
cd /home/aravindakshan/battery-match/sim
iverilog -g2012 -o bms_top.vvp ../rtl/bms_top.sv tb_bms_top.sv
vvp bms_top.vvp
```

**View the waveform:**
```bash
gtkwave bms_top.vcd
```

**In GTKWave**, expand `tb_bms_top` → `dut` and probe:
- `host_adc_code` — 12-bit SAR ADC output
- `host_soc_permille` — estimated SoC (0–1000)
- `host_soc_valid` — SoC valid flag
- `host_any_balancing` — balancing active flag
- `host_i_mA` / `host_ain_mv` — input current & voltage

Press `z` for Zoom Fit.

**One-liner (sim + Python merge):**
```bash
./sim/run_sim.sh highway 60
```

---

## 📋 CLI Reference

| Command | Purpose |
|---|---|
| `demo` | Full end-to-end demo |
| `match` | Match drivers to ranked battery packs |
| `bms` | Cycle-accurate BMS simulation |
| `tco` | Total cost of ownership |
| `swap` | Decide which battery to issue at a swap station |

### `swap` options

```
--station ST-A              Station id (ST-A, ST-B, ST-C)
--driver 'Urban Commuter'   Driver profile name
--min-soh 0.70              Minimum pack health to consider
--min-soc 0.25              Minimum pack charge to consider
--warning-margin 0.10       Extra range margin for plain ISSUE
--charge-power-kw 7.0       Station charger power (kW)
--out result.json           Write result to JSON
```

**Swap decisions explained:**

| Decision | Meaning | What happens next |
|---|---|---|
| `ISSUE` | Pack covers trip with margin | Hand the pack to the driver |
| `ISSUE_WITH_WARNING` | Pack barely covers trip | Issue + advise conservative driving |
| `DEFER_AND_CHARGE` | Best pack needs charging first | Charge X minutes, then issue |
| `ROUTE_TO_OTHER_STATION` | Nearby station has a fit | Send driver to alternate station |
| `NO_BATTERY` | Nothing in network fits | Suggest partial charge or shorter trip |

---

## 📊 Example Output

```
⚡  Swap decision — Highway Road Warrior at ST-A (Connaught Place)
======================================================================
 Decision:  NO_BATTERY
 Reason:    No battery can cover 360 km. Best available: STA-003 (51 km).
            Suggest partial charge or shorter trip.
 Trip need: 360 km  |  projected: 51 km  |  margin: -309 km
 Charge:    ≈895 min at 7.0 kW
 Score:     0.433

⚡  Swap decision — Urban Commuter at ST-A (Connaught Place)
======================================================================
 Decision:  ISSUE
 Reason:    Issue STA-003 (LFP, SoH 90%, SoC 100%): projects 109 km
            vs 40 km needed (69 km margin). Score 0.75.
 Selected:  STA-003 — LFP — SoH 90% — SoC 100% — 1200 cycles
 Alternate stations: ST-B, ST-C
```

---

## 🧠 Why This Matters

- **Drivers** get a pack that actually completes their shift — fewer interrupted trips, more earnings
- **Station partners** make decisions in milliseconds, not minutes — faster throughput per swap bay
- **Operations teams** get per-pack health visibility and network-wide routing logic — better utilization of every battery cell

---

## 🛠️ Hackathon Extension Ideas

1. **Real BMS IC models** — TI BQ769x0 / ADI LTC681x register maps (offset/gain error, open-wire detection)
2. **Active balancing** — switched-capacitor balancer in RTL `bms_balancer_fsm`
3. **ML layer** — regressor on simulated drive cycles to predict year-8 SOH
4. **OCPP integration** — real charging-session data to size `days_between_charge` per driver
5. **Dashboard** — Streamlit UI for live "driver → battery" recommendations at the swap bay
6. **Multi-station network** — pack transfer logistics between stations

---

## 📜 Data Formats

**`data/drivers.json`** — `DriverProfile` fields:
`name`, `daily_km`, `avg_speed_kmh`, `highway_fraction`, `climate`, `terrain`, `charging_access`, `budget_usd`, `payload_kg`, `min_range_km`, `priority`, `years_ownership`

**`data/cells.json`** — optional cell catalog override. Supported chemistries: LFP, NMC, NCA, LTO, Na-ion, Li-S.

---

Built with ⚡ for **Hacksmart 2.0** by **batterysmart**.  
Batteries included (chemistries, not cells).