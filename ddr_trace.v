module ddr_trace #(
    parameter CYCLE_BITS = 8,
    parameter FIFO_BITS = 12,
    parameter [31:0] ADDR = 32'h3000_0000,
    parameter [28:0] RECORDS = 'h1000000
)(
    input                   clk,
    input [63-CYCLE_BITS:0] data,

    input                   trigger,

	output            DDRAM_CLK,
	input             DDRAM_BUSY,
	output      [7:0] DDRAM_BURSTCNT,
	output reg [28:0] DDRAM_ADDR,
	output            DDRAM_RD,
	output reg [63:0] DDRAM_DIN,
	output      [7:0] DDRAM_BE,
	output reg        DDRAM_WE
);

    assign DDRAM_RD = 0;
    assign DDRAM_BE = 8'hff;
    assign DDRAM_BURSTCNT = 8'h01;
    assign DDRAM_CLK = clk;

    reg [CYCLE_BITS-1:0] cycle_cnt = 0;
    reg [63:0] fifo[FIFO_BITS-1:0];

    reg [63-CYCLE_BITS:0] prev_data;
    reg [28:0] offset_read = 0;
    reg [28:0] offset = 0;

    always @(posedge clk) begin
        if (trigger) begin
            if (offset < RECORDS) begin
                cycle_cnt <= cycle_cnt + 1;
                if (cycle_cnt == 0 || (prev_data != data)) begin
                    fifo[offset[FIFO_BITS-1:0]] <= { cycle_cnt, data };
                    prev_data <= data;
                    offset <= offset + 1;
                end
            end
        end else begin
            // Reset once data has been flushed
            if (offset == offset_read) begin
                cycle_cnt <= 0;
                prev_data <= 0;
                offset <= 0;
                offset_read <= 0;
            end
        end

        if(~DDRAM_BUSY) begin
            DDRAM_WE <= 0;
            if (offset != offset_read) begin
                DDRAM_ADDR <= ADDR[31:3] + offset_read;
                DDRAM_DIN <= fifo[offset_read[FIFO_BITS-1:0]];
                DDRAM_WE <= 1;
                offset_read <= offset_read + 1;
            end
        end
    end
endmodule

