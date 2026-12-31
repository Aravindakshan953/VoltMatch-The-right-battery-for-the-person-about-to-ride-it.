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
    localparam longint FULL_SCALE = (64'sd1 << BITS) - 64'sd1;

    logic [BITS-1:0]       dac;
    logic [$clog2(BITS):0] bit_idx;
    logic signed [15:0]    vin;

    logic [BITS-1:0]        trial;
    logic signed [63:0]     v_dac_mv_wide;
    logic signed [15:0]     v_dac_mv;
    logic [BITS-1:0]        next_dac;

    always_comb begin
        trial         = BITS'(1) << bit_idx;
        v_dac_mv_wide = ($signed({1'b0, dac}) * $signed(VREF_MV)) / FULL_SCALE;
        v_dac_mv      = v_dac_mv_wide[15:0];
        next_dac      = ($signed({1'b0, vin}) >= v_dac_mv) ? (dac | trial) : (dac & ~trial);
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            result  <= '0;
            done    <= 1'b0;
            busy    <= 1'b0;
            dac     <= '0;
            bit_idx <= '0;
            vin     <= '0;
        end else begin
            done <= 1'b0;

            if (start && !busy) begin
                busy    <= 1'b1;
                bit_idx <= BITS - 1;
                dac     <= BITS'(1) << (BITS - 1);
                vin     <= ain_mv;
            end else if (busy) begin
                dac <= next_dac;
                if (bit_idx == 0) begin
                    result <= next_dac;
                    done   <= 1'b1;
                    busy   <= 1'b0;
                end else begin
                    bit_idx <= bit_idx - 1'b1;
                end
            end
        end
    end
endmodule

module bms_coulomb_counter #(
    parameter int Q_W  = 32,
    parameter int I_W  = 16,
    parameter int DT_W = 16
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  en,
    input  logic                  clear,
    input  logic signed [I_W-1:0] i_mA,
    input  logic        [DT_W-1:0] dt_ms,
    output logic signed [Q_W-1:0] q_mAs,
    output logic                  overflow
);
    localparam longint signed Q_MAX = (64'sd1 <<< (Q_W - 1)) - 64'sd1;
    localparam longint signed Q_MIN = -(64'sd1 <<< (Q_W - 1));

    logic signed [63:0] delta_q;
    logic signed [63:0] q_sum;

    always_comb begin
        delta_q  = $signed(i_mA) * $signed({1'b0, dt_ms});
        q_sum    = $signed(q_mAs) + delta_q;
        overflow = (q_sum > Q_MAX) || (q_sum < Q_MIN);
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            q_mAs <= '0;
        end else if (clear) begin
            q_mAs <= '0;
        end else if (en) begin
            if (q_sum > Q_MAX)
                q_mAs <= Q_MAX[Q_W-1:0];
            else if (q_sum < Q_MIN)
                q_mAs <= Q_MIN[Q_W-1:0];
            else
                q_mAs <= q_sum[Q_W-1:0];
        end
    end
endmodule

module bms_ocv_rom #(
    parameter int ADDR_W = 8,
    parameter int DATA_W = 16
) (
    input  logic [ADDR_W-1:0] addr,
    output logic [DATA_W-1:0] ocv_mv
);
    localparam int LAST = 100;

    localparam logic [DATA_W-1:0] OCV_MV [0:LAST] = '{
        16'd2800, 16'd3100, 16'd3250, 16'd3380, 16'd3460, 16'd3520, 16'd3570, 16'd3610, 16'd3640, 16'd3670,
        16'd3700, 16'd3730, 16'd3750, 16'd3770, 16'd3790, 16'd3810, 16'd3830, 16'd3850, 16'd3870, 16'd3890,
        16'd3910, 16'd3930, 16'd3950, 16'd3970, 16'd3990, 16'd4010, 16'd4030, 16'd4050, 16'd4070, 16'd4090,
        16'd4110, 16'd4130, 16'd4150, 16'd4170, 16'd4190, 16'd4210, 16'd4230, 16'd4250, 16'd4270, 16'd4290,
        16'd4310, 16'd4330, 16'd4350, 16'd4370, 16'd4390, 16'd4410, 16'd4430, 16'd4450, 16'd4470, 16'd4490,
        16'd4510, 16'd4530, 16'd4550, 16'd4570, 16'd4590, 16'd4610, 16'd4630, 16'd4650, 16'd4670, 16'd4690,
        16'd4710, 16'd4730, 16'd4750, 16'd4770, 16'd4790, 16'd4810, 16'd4830, 16'd4850, 16'd4870, 16'd4890,
        16'd4910, 16'd4930, 16'd4950, 16'd4970, 16'd4990, 16'd5010, 16'd5030, 16'd5050, 16'd5070, 16'd5090,
        16'd5110, 16'd5130, 16'd5150, 16'd5170, 16'd5190, 16'd5210, 16'd5230, 16'd5250, 16'd5270, 16'd5290,
        16'd5310, 16'd5330, 16'd5350, 16'd5370, 16'd5390, 16'd5410, 16'd5430, 16'd5450, 16'd5470, 16'd5490,
        16'd5510
    };

    assign ocv_mv = OCV_MV[(addr > ADDR_W'(LAST)) ? ADDR_W'(LAST) : addr];
endmodule

module bms_soc_estimator #(
    parameter int CELL_Q_AH       = 60,
    parameter int REST_THRESH_MA  = 200,
    parameter int REST_CYCLES     = 8,
    parameter int CORRECTION_GAIN = 8
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               adc_done,
    input  logic        [11:0] adc_code,
    input  logic signed [15:0] i_mA,
    input  logic               dt_tick,
    output logic        [15:0] soc_permille,
    output logic               soc_valid,
    output logic               balancing_req
);
    typedef enum logic [2:0] {IDLE, SAMPLE, INTEGRATE, CORRECT, OUTPUT} state_t;

    localparam longint signed Q_FULL_MAS  = longint'(CELL_Q_AH) * 64'sd3600 * 64'sd1000;
    localparam logic   [15:0] DT_MS       = 16'd100;
    localparam int            SOC_FULL    = 1000;
    localparam logic   [15:0] OCV_MIN_MV  = 16'd2800;
    localparam logic   [15:0] OCV_SPAN_MV = 16'd2710;

    state_t state, state_n;
    logic [$clog2(REST_CYCLES+1)-1:0] rest_cnt;

    logic        cc_en;
    logic        cc_clear;
    logic        cc_overflow;
    logic signed [63:0] q_rem_mAs; // Remaining charge relative to SOC_FULL (0 => full, negative => discharged)

    bms_coulomb_counter #(.Q_W(64), .I_W(16), .DT_W(16)) cc0 (
        .clk     (clk),
        .rst_n   (rst_n),
        .en      (cc_en),
        .clear   (cc_clear),
        .i_mA    (i_mA),
        .dt_ms   (DT_MS),
        .q_mAs   (q_rem_mAs),
        .overflow(cc_overflow)
    );

    logic [7:0]  ocv_addr;
    logic [15:0] ocv_mv;

    bms_ocv_rom ocv_rom (
        .addr  (ocv_addr),
        .ocv_mv(ocv_mv)
    );

    logic signed [63:0] ocv_soc_wide;
    logic        [15:0] soc_ocv;
    logic               at_rest;
    logic signed [31:0] soc_cc_permille;
    logic signed [31:0] soc_err;
    logic signed [31:0] ocv_pull;
    logic signed [31:0] soc_corrected;

    always_comb begin
        ocv_addr     = adc_code[11:4];
        ocv_soc_wide = (ocv_mv <= OCV_MIN_MV) ? 64'sd0 :
                       (($signed({1'b0, ocv_mv}) - $signed({1'b0, OCV_MIN_MV})) * SOC_FULL) / OCV_SPAN_MV;
        soc_ocv      = (ocv_soc_wide > SOC_FULL) ? 16'(SOC_FULL) : 16'(ocv_soc_wide);

        at_rest = (i_mA > -REST_THRESH_MA) && (i_mA < REST_THRESH_MA);

        // q_rem_mAs <= 0 during discharge, so SOC_FULL + (q_rem_mAs * SOC_FULL) / Q_FULL_MAS
        soc_cc_permille = SOC_FULL + ((q_rem_mAs * SOC_FULL) / Q_FULL_MAS);
        if (soc_cc_permille < 0)
            soc_cc_permille = 0;
        else if (soc_cc_permille > SOC_FULL)
            soc_cc_permille = SOC_FULL;

        soc_err       = $signed({1'b0, soc_ocv}) - soc_cc_permille;
        ocv_pull      = soc_err >>> CORRECTION_GAIN;
        soc_corrected = soc_cc_permille + ocv_pull;
        if (soc_corrected < 0)
            soc_corrected = 0;
        else if (soc_corrected > SOC_FULL)
            soc_corrected = SOC_FULL;

        state_n = state;
        case (state)
            IDLE:      if (dt_tick)  state_n = SAMPLE;
            SAMPLE:    if (adc_done) state_n = INTEGRATE;
            INTEGRATE:               state_n = CORRECT;
            CORRECT:                 state_n = OUTPUT;
            OUTPUT:    if (dt_tick)  state_n = SAMPLE;
            default:                 state_n = IDLE;
        endcase

        cc_en    = (state == INTEGRATE);
        cc_clear = 1'b0;
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state         <= IDLE;
            rest_cnt      <= '0;
            soc_permille  <= 16'(SOC_FULL);
            soc_valid     <= 1'b0;
            balancing_req <= 1'b0;
        end else begin
            state         <= state_n;
            soc_valid     <= (state_n == OUTPUT);
            balancing_req <= (state_n == OUTPUT);

            if (state == CORRECT) begin
                if (!at_rest) begin
                    rest_cnt     <= '0;
                    soc_permille <= soc_cc_permille[15:0];
                end else if (rest_cnt < REST_CYCLES) begin
                    rest_cnt     <= rest_cnt + 1'b1;
                    soc_permille <= soc_cc_permille[15:0];
                end else begin
                    rest_cnt     <= '0;
                    soc_permille <= soc_corrected[15:0];
                end
            end
        end
    end
endmodule

module bms_balancer_fsm #(
    parameter int CELL_ID             = 0,
    parameter int SOC_THRESH_PERMILLE = 30,
    parameter int BALANCE_MAX_TIME_MS = 60000
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        balance_req,
    input  logic [15:0] soc_this,
    input  logic [15:0] soc_avg,
    input  logic        dt_tick,
    output logic        sw_on,
    output logic        balancing
);
    typedef enum logic [1:0] {IDLE, BAL, WAIT} state_t;

    state_t      state, state_n;
    logic [31:0] balance_timer;

    always_comb begin
        state_n = state;
        case (state)
            IDLE: if (balance_req && (soc_this > (soc_avg + SOC_THRESH_PERMILLE)))
                      state_n = BAL;
            BAL:  if (!balance_req || (soc_this <= soc_avg))
                      state_n = IDLE;
                  else if (balance_timer >= BALANCE_MAX_TIME_MS)
                      state_n = WAIT;
            WAIT: if (!balance_req || (soc_this <= (soc_avg + SOC_THRESH_PERMILLE)))
                      state_n = IDLE;
            default: state_n = IDLE;
        endcase
    end

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state         <= IDLE;
            sw_on         <= 1'b0;
            balancing     <= 1'b0;
            balance_timer <= '0;
        end else begin
            state     <= state_n;
            sw_on     <= (state_n == BAL);
            balancing <= (state_n == BAL);

            if (state_n == IDLE)
                balance_timer <= '0;
            else if ((state == BAL) && dt_tick)
                balance_timer <= balance_timer + 32'd100;
        end
    end
endmodule

module bms_top #(
    parameter int NCELLS    = 96,
    parameter int CELL_Q_AH = 60
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               host_start,
    input  logic signed [15:0] host_ain_mv,
    input  logic signed [15:0] host_i_mA,
    input  logic               host_dt_tick,
    input  logic        [15:0] host_soc_avg, // External/pack average SoC for multi-cell balancing
    output logic        [11:0] host_adc_code,
    output logic        [15:0] host_soc_permille,
    output logic               host_soc_valid,
    output logic [NCELLS-1:0]  host_bal_sw,
    output logic               host_any_balancing
);
    logic [11:0] adc_code;
    logic        adc_done;
    logic [15:0] soc_permille;
    logic        soc_valid;
    logic        balance_req;
    logic        bal_sw;
    logic        bal_active;

    bms_adc_sar #(.BITS(12), .VREF_MV(5000)) adc0 (
        .clk   (clk),
        .rst_n (rst_n),
        .start (host_start),
        .ain_mv(host_ain_mv),
        .result(adc_code),
        .done  (adc_done),
        .busy  ()
    );

    bms_soc_estimator #(
        .CELL_Q_AH      (CELL_Q_AH),
        .REST_THRESH_MA (200),
        .REST_CYCLES    (8),
        .CORRECTION_GAIN(8)
    ) soc0 (
        .clk          (clk),
        .rst_n        (rst_n),
        .adc_done     (adc_done),
        .adc_code     (adc_code),
        .i_mA         (host_i_mA),
        .dt_tick      (host_dt_tick),
        .soc_permille (soc_permille),
        .soc_valid    (soc_valid),
        .balancing_req(balance_req)
    );

    bms_balancer_fsm #(
        .CELL_ID            (0),
        .SOC_THRESH_PERMILLE(30),
        .BALANCE_MAX_TIME_MS(60000)
    ) bal0 (
        .clk        (clk),
        .rst_n      (rst_n),
        .balance_req(balance_req),
        .soc_this   (soc_permille),
        .soc_avg    (host_soc_avg),
        .dt_tick    (host_dt_tick),
        .sw_on      (bal_sw),
        .balancing  (bal_active)
    );

    assign host_adc_code      = adc_code;
    assign host_soc_permille  = soc_permille;
    assign host_soc_valid     = soc_valid;
    assign host_bal_sw        = {{(NCELLS-1){1'b0}}, bal_sw};
    assign host_any_balancing = bal_active;
endmodule
