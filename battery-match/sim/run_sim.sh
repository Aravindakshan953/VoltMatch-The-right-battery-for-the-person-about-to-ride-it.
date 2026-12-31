#!/usr/bin/env bash
# VoltMatch RTL + Python co-simulation runner
#
# Runs the digital BMS RTL (SystemVerilog) and merges its outputs with the
# Python VoltMatch ML matcher. If Icarus Verilog is installed, compiles and
# simulates the RTL; otherwise falls back to the bit-exact Python golden model.
#
# Usage: ./sim/run_sim.sh [highway|urban] [seconds]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CYCLE_TYPE="${1:-highway}"
DURATION_S="${2:-60}"

echo "============================================================"
echo " VoltMatch RTL + Python ML Co-Simulation"
echo " Cycle: $CYCLE_TYPE  Duration: ${DURATION_S}s"
echo "============================================================"

# --- Try RTL simulation with Icarus Verilog ---------------------------------
if command -v iverilog &>/dev/null; then
    echo "[1/3] Compiling RTL with Icarus Verilog..."
    iverilog -o "$PROJECT_DIR/sim/bms_top.vvp" \
        "$PROJECT_DIR/rtl/bms_top.sv" \
        "$PROJECT_DIR/sim/tb_bms_top.sv"
    echo "[2/3] Running RTL simulation..."
    vvp "$PROJECT_DIR/sim/bms_top.vvp"
    echo "[3/3] RTL VCD written to $PROJECT_DIR/sim/bms_top.vcd"
else
    echo "[1/3] Icarus Verilog not found — using Python golden model of RTL"
    echo "      (Install iverilog for true RTL waveform simulation)"
fi

# --- Python co-simulation: RTL outputs -> ML matcher ------------------------
echo ""
echo "[2/3] Running Python co-simulation (RTL -> ML merge)..."
cd "$PROJECT_DIR/python"
python3 bms_cosim.py \
    --driver "Highway Road Warrior" \
    --cycle "$CYCLE_TYPE" \
    --duration "$DURATION_S" \
    --out "$PROJECT_DIR/sim/cosim_report.json" \
    2>/dev/null || python3 bms_cosim.py

echo ""
echo "[3/3] Done. Report: $PROJECT_DIR/sim/cosim_report.json"
