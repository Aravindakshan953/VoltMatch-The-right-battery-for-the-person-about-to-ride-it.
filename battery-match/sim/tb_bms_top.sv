`timescale 1ns/1ps

module tb_bms_top;
    parameter NCELLS    = 96;
    parameter CELL_Q_AH = 60;

    localparam int N_DISCHARGE = 40;
    localparam int N_REST      = 12;
    localparam int T_PULSE_NS  = 100;
    localparam int T_WAIT_NS   = 700;

    localparam logic signed [15:0] VIN_START_MV = 16'sd3700;
    localparam logic signed [15:0] VIN_STEP_MV  = 16'sd10;
    localparam logic signed [15:0] VIN_REST_MV  = 16'sd3650;
    localparam logic signed [15:0] DISCH_MA     = 16'sd100;

    logic                clk = 1'b0;
    logic                rst_n;
    logic                host_start;
    logic                host_dt_tick;
    logic signed [15:0]  host_ain_mv;
    logic signed [15:0]  host_i_mA;

    wire  [11:0]         host_adc_code;
    wire  [15:0]         host_soc_permille;
    wire                 host_soc_valid;
    wire                 host_any_balancing;

    bms_top #(.NCELLS(NCELLS), .CELL_Q_AH(CELL_Q_AH)) dut (
        .clk               (clk),
        .rst_n             (rst_n),
        .host_start        (host_start),
        .host_ain_mv       (host_ain_mv),
        .host_i_mA         (host_i_mA),
        .host_dt_tick      (host_dt_tick),
        .host_adc_code     (host_adc_code),
        .host_soc_permille (host_soc_permille),
        .host_soc_valid    (host_soc_valid),
        .host_bal_sw       (),
        .host_any_balancing(host_any_balancing)
    );

    always #50 clk = ~clk;

    initial begin
        $dumpfile("bms_top.vcd");
        $dumpvars(0, tb_bms_top);
    end

    task automatic run_sample(input logic signed [15:0] vin_mv,
                              input logic signed [15:0] i_mA);
        host_start   = 1'b1;
        host_ain_mv  = vin_mv;
        host_i_mA    = i_mA;
        host_dt_tick = 1'b1;
        #(T_PULSE_NS) host_dt_tick = 1'b0;
        #(T_PULSE_NS) host_start   = 1'b0;
        #(T_WAIT_NS);
    endtask

    initial begin
        rst_n        = 1'b0;
        host_start   = 1'b0;
        host_dt_tick = 1'b0;
        host_ain_mv  = VIN_START_MV;
        host_i_mA    = '0;

        #200 rst_n = 1'b1;
        #200;

        for (int k = 0; k < N_DISCHARGE; k++)
            run_sample(16'(VIN_START_MV - VIN_STEP_MV * k), DISCH_MA);

        for (int k = 0; k < N_REST; k++)
            run_sample(VIN_REST_MV, '0);

        #1000 $finish;
    end

    always @(posedge clk)
        if (host_soc_valid)
            $display("t=%0t soc=%0d permille adc=%0d i=%0d bal=%b",
                     $time, host_soc_permille, host_adc_code, host_i_mA, host_any_balancing);

endmodule

