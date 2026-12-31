# ⚡ VoltMatch

### The right battery for the person about to ride it

Two drivers pull up at the Connaught Place swap station.

One has **40 km** of city errands ahead. The other has **360 km** of highway.
The best pack on the shelf has about **51 km** in it for the highway rider, and **109 km** for the city one.

A station that hands out "whatever's charged" treats these two the same. VoltMatch doesn't. It looks at the actual packs on the shelf, asks what each driver's day looks like, and then says yes, wait, go elsewhere, or no, **and tells you why.**

*Built for Hacksmart 2.0 by BatterySmart, with SystemVerilog and Python. The core has zero dependencies, and 15 tests.*

---

## Why it matters

A tired pack in the wrong hands can cut a long-haul driver's shift short. A weak pack on a heavy route ages the fleet faster. The datasheet can't tell you which pack is tired, so we measure it.

| At the swap bay | What VoltMatch does |
| :--- | :--- |
| "Which one do I give them?" | Ranks every **physical pack** by measured health (SoH), charge (SoC), cycle count and internal resistance, not factory specs. |
| "Will I make it back?" | A pack's projected range (`SoH × SoC`) must strictly exceed `daily_km × days_between_charge`. |
| "There's a queue behind me." | Plain arithmetic scoring, `O(N)` in the number of packs, decides in milliseconds. |
| "Why did it say no?" | Every answer comes with a plain-English reason and sub-scores for range, cost, longevity, performance, weight, climate and charging. |
| "You're out of good packs." | It has a next step: warn, charge, reroute, or say so honestly. |

---

## Five answers a driver can get

| | The answer, in human terms | Decision code | What happens next |
| :---: | :--- | :--- | :--- |
| 🟢 | "You're good. Take this one." | `ISSUE` | Hand over the pack |
| 🟡 | "You'll make it, but ride gently." | `ISSUE_WITH_WARNING` | Issue with advice on conservative riding |
| 🟠 | "Give us a few minutes." | `DEFER_AND_CHARGE` | Top up the best pack on site, then issue |
| 🔵 | "Not here, but another station has one." | `ROUTE_TO_OTHER_STATION` | Direct the driver there |
| 🔴 | "We can't safely cover that trip." | `NO_BATTERY` | Suggest a partial charge or shorter trip |

### And here's what it actually says

The two drivers from the top of the page:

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

## From a voltage reading to a "yes"

The hardware measures the pack. The software decides who should get it.

```mermaid
flowchart TD
    D["🛵 The driver<br/>distance, speed, climate, terrain, payload, budget"]
    subgraph RTL["🔬 The pack gets a check-up (rtl/bms_top.sv)"]
        A[12-bit SAR ADC] --> C[Coulomb counter] --> O[OCV ROM lookup]
        F["SoC estimator FSM<br/>(coulomb counting + OCV drift correction)"]
        B[Balancing FSM] --> F
    end
    subgraph PY["🧠 The station makes a call (battery_match/)"]
        P[BatteryPackInstance<br/>health of each pack] --> S["decide_swap()"]
        S --> T["8-year cost of ownership<br/>cost per km, pack life"]
    end
    RTL -- "measured SoC, SoH, R₀" --> P
    D --> S
```

The two halves agree with each other:

- `python/rtl_model.py` is **bit-exact** with `rtl/bms_top.sv`.
- `python/bms_cosim.py` runs drive cycles through the hardware model, extracts each pack's health, builds `BatteryPackInstance` objects and passes them to `decide_swap()`.

---

## Try it yourself

### Just Python (nothing to install)

```bash
cd battery-match

# See the whole story: matching, BMS sim, swap decisions, TCO
python3 demo.py

# Check our work (15 tests)
python3 -m unittest discover -s tests -q

# Play station attendant
python3 -m battery_match swap --station ST-A --driver 'Urban Commuter'
python3 -m battery_match match --drivers data/drivers.json --top 5
python3 -m battery_match bms --cell NMC --series 96 --parallel 2 --hours 2 --current 50
python3 -m battery_match tco --cell LFP --series 120 --parallel 1 --daily-km 40 --years 6
```

### With the silicon (RTL + Python)

Install the tools (Ubuntu / WSL2):

```bash
sudo apt update && sudo apt install iverilog gtkwave
```

Compile, simulate and look at the waveforms:

```bash
cd sim
iverilog -g2012 -o bms_top.vvp ../rtl/bms_top.sv tb_bms_top.sv
vvp bms_top.vvp
gtkwave bms_top.vcd
```

> **GTKWave tip:** expand `tb_bms_top` → `dut`, add `host_adc_code`, `host_soc_permille`, `host_soc_valid`, `host_any_balancing`, `host_i_mA` and `host_ain_mv`, then press `Z` to zoom to fit.

In a hurry? From the project root, one line runs the RTL sim and the co-sim report:

```bash
./sim/run_sim.sh highway 60
```

---

## See it running

The outputs, grouped by what kind of evidence they are.

### 1. Hardware structure: RTL schematic (Run the RTL Synthesis in AMD Vivado software to view best Schematic)

![Elaborated schematic of bms_top: SAR ADC, SoC estimator, balancer FSM and tick edge detector](images/rtl-schematic.png)

How `bms_top` is wired: the SAR ADC feeds the SoC estimator, which feeds the balancer. A small edge detector turns `host_dt_tick` into a one-clock pulse.

### 2. Hardware behaviour: simulation waveform (Do the same with AMD Vivado software)

![Waveform showing reset release and the first ADC start pulse over 1000 ns](images/rtl-waveform-reset.png)

Reset release and the first `host_start` pulse. This 1,000 ns window ends before the 12-bit conversion finishes, so the ADC code, SoC and valid flag still read zero.

### 3. Fleet planning: battery matching

![Demo output ranking battery packs for four driver profiles](images/demo-battery-matching.png)

Ranked packs for each driver profile, with score, range, pack price, total cost of ownership and the reason.

### 4. At the station: swap decisions

![Demo output showing BMS validation, TCO and three swap decisions](images/demo-swap-decisions.png)

A BMS check and cost summary, followed by `ISSUE`, `NO_BATTERY` and `DEFER_AND_CHARGE` decisions.

### 5. Command-line tools: BMS and cost reports

![Command-line output of a BMS simulation and a TCO breakdown](images/cli-bms-tco.png)

Output from the `bms` and `tco` commands.

---

## Command cheat sheet

| Command | What you'd use it for |
| :--- | :--- |
| `demo` | See everything end to end |
| `match` | Rank packs against driver profiles |
| `bms` | Run the cycle-accurate Python BMS simulation |
| `tco` | Break down 8-year total cost of ownership |
| `swap` | Pick a physical pack at a station |

<details>
<summary><b>All the <code>swap</code> flags</b></summary>

```text
--station ST-A              Station ID (ST-A, ST-B, ST-C)
--driver 'Urban Commuter'   Driver profile name
--min-soh 0.70              Minimum pack health threshold
--min-soc 0.25              Minimum charge threshold
--warning-margin 0.10       Buffer margin required for clean ISSUE
--charge-power-kw 7.0       Station charger rating (kW)
--out result.json           Export decision payload to JSON
```

</details>

<details>
<summary><b>What's in the repository</b></summary>

```text
battery-match/
├── README.md                  # You are here
├── demo.py / main.py          # Standalone end-to-end runner (no deps)
├── requirements.txt           # Optional: numpy, pandas, matplotlib, pyyaml
│
├── battery_match/             # Python ML & fleet decision engine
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
├── rtl/
│   └── bms_top.sv             # SAR ADC · Coulomb counter · OCV ROM · FSMs
│
├── python/                    # RTL ↔ Python bridge
│   ├── rtl_model.py           # Bit-exact golden model of the SystemVerilog
│   └── bms_cosim.py           # Co-sim: RTL telemetry → swap decision
│
├── sim/
│   ├── tb_bms_top.sv          # Testbench (Icarus / Verilator)
│   ├── run_sim.sh             # One-click RTL + Python co-sim
│   └── bms_top.vcd            # Generated waveform dump
│
├── data/
│   ├── cells.json             # LFP, NMC, NCA, LTO, Na-ion, Li-S
│   └── drivers.json           # Sample driver profiles
│
└── tests/                     # 15 unit tests (matcher, BMS, swap logic)
```

</details>

---

## Where we're headed

**Trusting the measurements more**
- [ ] Commercial BMS IC models: TI BQ769x0 / ADI LTC681x register maps (offset and gain error, open-wire detection)
- [ ] Active cell balancing: a switched-capacitor balancer inside `bms_balancer_fsm`

**Seeing further ahead**
- [ ] A year-8 SoH regressor that predicts degradation from simulated drive cycles
- [ ] OCPP integration, so real charging sessions size `days_between_charge`

**Helping the people at the station**
- [ ] A live Streamlit bay dashboard with real-time driver → pack recommendations
- [ ] Automated pack transfers to rebalance stations

---

<div align="center">

Built with ⚡ for **Hacksmart 2.0** by **BatterySmart**.<br>
*Batteries included (chemistries, not cells).*

</div>
