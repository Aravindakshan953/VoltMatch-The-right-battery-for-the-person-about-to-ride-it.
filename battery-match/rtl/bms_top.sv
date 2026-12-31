module bms_adc_sar #(
    parameter int BITS    = 12,
    parameter int VREF_MV = 5000
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               start,
    input  logic signed [15:0] ain_mv,
    output logic [BITS-1:0]    result,
    output logic               done,
    output logic               busy
);
    localparam int FULL_SCALE = (1 << BITS) - 1;

    logic [BITS-1:0]       dac, trial, kept;
    logic [$clog2(BITS):0] bit_idx;
    logic signed [15:0]    vin;
    int                    v_dac_mv;

    always_comb begin
        trial    = BITS'(1) << bit_idx;
        v_dac_mv = (int'(dac) * VREF_MV) / FULL_SCALE;
        // Signed compare, so negative inputs read as code 0
        kept     = (int'(vin) >= v_dac_mv) ? dac : (dac & ~trial);
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            result <= '0; done <= 1'b0; busy <= 1'b0;
            dac <= '0; bit_idx <= '0; vin <= '0;
        end else begin
            done <= 1'b0;
            if (start && !busy) begin
                busy    <= 1'b1;
                bit_idx <= BITS - 1;
                dac     <= BITS'(1) << (BITS - 1);
                vin     <= ain_mv;
            end else if (busy) begin
                if (bit_idx == 0) begin
                    result <= kept;
                    done   <= 1'b1;
                    busy   <= 1'b0;
                end else begin
                    dac     <= kept | (trial >> 1);   // arm the next trial bit
                    bit_idx <= bit_idx - 1'b1;
                end
            end
        end
    end
endmodule

// Remaining charge in uAs (mA x ms), clamped to 0..Q_MAX
module bms_coulomb_counter #(
    parameter longint Q_MAX = 64'sd216000000000
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               en,
    input  logic               load,
    input  logic signed [63:0] load_val,
    input  logic signed [31:0] i_mA,      // positive = charging
    input  logic        [15:0] dt_ms,
    input  logic signed [63:0] adjust,    // drift correction, applied with en
    output logic signed [63:0] q_uAs
);
    logic signed [63:0] q_sum;

    always_comb
        q_sum = q_uAs + longint'(i_mA) * longint'(dt_ms) + adjust;

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n)    q_uAs <= '0;
        else if (load) q_uAs <= load_val;
        else if (en)   q_uAs <= (q_sum > Q_MAX) ? Q_MAX : (q_sum < 0) ? 64'sd0 : q_sum;
    end
endmodule

// Cell voltage -> SoC (permille), linear interpolation.
// PLACEHOLDER NMC curve: replace with measured data for your cell.
module bms_ocv_soc (
    input  logic [15:0] mv,
    output logic [15:0] soc_permille
);
    // OCV lookup table: mV at each 10 % SoC step (0..100)
    logic [15:0] ocv_table [0:10];

    initial begin
        ocv_table[ 0] = 16'd3000;
        ocv_table[ 1] = 16'd3450;
        ocv_table[ 2] = 16'd3550;
        ocv_table[ 3] = 16'd3620;
        ocv_table[ 4] = 16'd3680;
        ocv_table[ 5] = 16'd3740;
        ocv_table[ 6] = 16'd3820;
        ocv_table[ 7] = 16'd3900;
        ocv_table[ 8] = 16'd3990;
        ocv_table[ 9] = 16'd4080;
        ocv_table[10] = 16'd4200;
    end

    int i;
    int lo, hi, soc;

    always @* begin
        if (int'(mv) >= ocv_table[10]) begin
            soc = 1000;
        end else begin
            soc = 0;
            for (i = 0; i < 10; i = i + 1) begin
                lo = int'(ocv_table[i]);
                hi = int'(ocv_table[i + 1]);
                if (int'(mv) >= lo && int'(mv) < hi)
                    soc = i * 100 + ((int'(mv) - lo) * 100) / (hi - lo);
            end
        end
        soc_permille = 16'(soc);
    end
endmodule

module bms_soc_estimator #(
    parameter int CELL_Q_AH       = 60,
    parameter int VREF_MV         = 5000,
    parameter int REST_THRESH_MA  = 200,
    parameter int REST_TICKS      = 8,   // real cells need minutes to relax
    parameter int CORRECTION_GAIN = 8    // pull 1/256 of the error per tick
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               adc_done,
    input  logic        [11:0] adc_code,
    input  logic signed [31:0] i_mA,
    input  logic               tick,      // one-clock pulse per 100 ms
    output logic        [15:0] soc_permille,
    output logic               soc_valid
);
    localparam longint Q_FULL = longint'(CELL_Q_AH) * 64'sd3600 * 64'sd1000000;

    logic [15:0]        cell_mv, soc_ocv;
    logic signed [63:0] q, q_ocv, adjust;
    logic               at_rest, seed;
    int                 rest_cnt;

    bms_ocv_soc ocv0 (.mv(cell_mv), .soc_permille(soc_ocv));

    always_comb begin
        cell_mv = 16'((int'(adc_code) * VREF_MV) / 4095);
        q_ocv   = (longint'(soc_ocv) * Q_FULL) / 1000;
        at_rest = (i_mA > -REST_THRESH_MA) && (i_mA < REST_THRESH_MA);
        // Starting SoC comes from the first resting voltage, not an assumed 100 %
        seed    = adc_done && at_rest && !soc_valid;
        adjust  = (at_rest && rest_cnt >= REST_TICKS) ? ((q_ocv - q) >>> CORRECTION_GAIN) : 64'sd0;
        soc_permille = 16'((q * 1000 + Q_FULL / 2) / Q_FULL);
    end

    bms_coulomb_counter #(.Q_MAX(Q_FULL)) cc0 (
        .clk(clk), .rst_n(rst_n),
        .en(tick && soc_valid), .load(seed), .load_val(q_ocv),
        .i_mA(i_mA), .dt_ms(16'd100), .adjust(adjust), .q_uAs(q)
    );

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            soc_valid <= 1'b0;
            rest_cnt  <= 0;
        end else begin
            if (seed) soc_valid <= 1'b1;
            if (!at_rest)                        rest_cnt <= 0;
            else if (tick && rest_cnt < REST_TICKS) rest_cnt <= rest_cnt + 1;
        end
    end
endmodule

module bms_balancer_fsm #(
    parameter int SOC_THRESH_PERMILLE = 30,
    parameter int BALANCE_MAX_TIME_MS = 60000
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        balance_req,
    input  logic [15:0] soc_this,
    input  logic [15:0] soc_avg,
    input  logic        tick,
    output logic        sw_on,
    output logic        balancing
);
    typedef enum logic [1:0] {IDLE, BAL, COOL} state_t;
    state_t state, state_n;
    int     timer_ms;

    always_comb begin
        state_n = state;
        case (state)
            IDLE: if (balance_req && (int'(soc_this) > int'(soc_avg) + SOC_THRESH_PERMILLE))
                      state_n = BAL;
            BAL:  if (!balance_req || (soc_this <= soc_avg))  state_n = IDLE;
                  else if (timer_ms >= BALANCE_MAX_TIME_MS)   state_n = COOL;
            COOL: if (!balance_req || timer_ms >= BALANCE_MAX_TIME_MS) state_n = IDLE;
            default: state_n = IDLE;
        endcase
        sw_on     = (state == BAL);
        balancing = (state == BAL);
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state <= IDLE;
            timer_ms <= 0;
        end else begin
            state <= state_n;
            if (state_n != state) timer_ms <= 0;
            else if (tick)        timer_ms <= timer_ms + 100;
        end
    end
endmodule

// Only cell 0 is measured and balanced; NCELLS sizes the switch bus.
module bms_top #(
    parameter int NCELLS    = 96,
    parameter int CELL_Q_AH = 60
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               host_start,
    input  logic signed [15:0] host_ain_mv,
    input  logic signed [31:0] host_i_mA,       // widened: 16 bits stops at 32.7 A
    input  logic               host_dt_tick,
    input  logic        [15:0] host_soc_avg,
    output logic        [11:0] host_adc_code,
    output logic        [15:0] host_soc_permille,
    output logic               host_soc_valid,
    output logic               host_adc_done,
    output logic [NCELLS-1:0]  host_bal_sw,
    output logic               host_any_balancing
);
    logic adc_done, bal_sw, tick_q, tick;

    // Count each tick once, even if the host holds it high
    always_ff @(posedge clk or negedge rst_n)
        if (!rst_n) tick_q <= 1'b0;
        else        tick_q <= host_dt_tick;
    assign tick = host_dt_tick && !tick_q;

    bms_adc_sar #(.BITS(12), .VREF_MV(5000)) adc0 (
        .clk(clk), .rst_n(rst_n), .start(host_start), .ain_mv(host_ain_mv),
        .result(host_adc_code), .done(adc_done), .busy()
    );

    bms_soc_estimator #(.CELL_Q_AH(CELL_Q_AH)) soc0 (
        .clk(clk), .rst_n(rst_n), .adc_done(adc_done), .adc_code(host_adc_code),
        .i_mA(host_i_mA), .tick(tick),
        .soc_permille(host_soc_permille), .soc_valid(host_soc_valid)
    );

    bms_balancer_fsm bal0 (
        .clk(clk), .rst_n(rst_n), .balance_req(host_soc_valid),
        .soc_this(host_soc_permille), .soc_avg(host_soc_avg), .tick(tick),
        .sw_on(bal_sw), .balancing(host_any_balancing)
    );

    assign host_adc_done  = adc_done;
    assign host_bal_sw    = NCELLS'(bal_sw);
endmodule
