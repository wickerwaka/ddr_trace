# DDR Trace

Record FPGA signals to DDR memory and convert to VCD for viewing in GTKWave.

## Files

- `ddr_trace.v` - Verilog module that writes signal changes to DDR memory
- `trace2vcd.py` - Converts trace data to VCD format
- `devmem_read.py` - Reads /dev/mem on Linux devices

## Quick Start

```bash
# Read trace from remote device and convert to VCD
python trace2vcd.py trace.vcd --cycle-bits 16 \
    --signals "reset, audio_state[2:0], dac_l[15:0]" \
    --ssh root@mister-dev

# Open in GTKWave
gtkwave trace.vcd
```

## trace2vcd.py

Converts 64-bit trace records to VCD format.

### From local file

```bash
python trace2vcd.py input.bin output.vcd --cycle-bits 16 --signals "sig1, sig2[7:0]"
```

### From remote device via SSH

```bash
python trace2vcd.py output.vcd --cycle-bits 16 --signals "sig1, sig2[7:0]" \
    --ssh user@host [--addr 0x30000000] [--records 0x1000000]
```

The `--addr` and `--records` arguments are optional. Defaults match `ddr_trace.v` defaults.

### Options

| Option | Description |
|--------|-------------|
| `--cycle-bits N` | Number of bits used for cycle counter |
| `--signals SPEC` | Comma-separated signal specification |
| `--timescale T` | Clock frequency (`48MHz`) or VCD timescale (`1ns`) |
| `--ssh HOST` | Read from /dev/mem on remote host instead of file |
| `--addr ADDR` | Memory address (default: 0x30000000) |
| `--records N` | Number of 8-byte records (default: 0x1000000) |

### Signal specification

Verilog-style signal names:
- `signal` - 1-bit
- `signal[7:0]` - 8-bit
- `signal[15:8]` - 8-bit (bits 15 down to 8)

Signals must match the order and widths connected to `ddr_trace.data`.

## devmem_read.py

Standalone script to read /dev/mem. Run on the target device.

```bash
./devmem_read.py [addr] [records] [output_file]

# Examples
./devmem_read.py > trace.bin
./devmem_read.py 0x30000000 0x1000000 trace.bin
```

Defaults: addr=0x30000000, records=0x1000000

## ddr_trace.v

Verilog module that records signal changes to DDR memory.

### Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| CYCLE_BITS | 8 | Bits for cycle counter |
| FIFO_BITS | 12 | FIFO depth (2^N entries) |
| ADDR | 0x30000000 | DDR base address |
| RECORDS | 0x1000000 | Max records to capture |

### Ports

| Port | Direction | Description |
|------|-----------|-------------|
| clk | input | Sample clock |
| data | input | Signals to trace (63-CYCLE_BITS:0) |
| trigger | input | High to record, low to stop |
| DDRAM_* | output/input | MiSTer DDRAM interface |

### Example usage

```verilog
wire [15:0] dac_left;
wire [15:0] dac_right;
wire [2:0]  audio_state;
wire        audio_clk;
wire        recording;

// Pack signals into data bus (MSB-first order)
// First signal in concatenation goes to highest bits
wire [34:0] trace_data = {audio_state, dac_left, dac_right};

ddr_trace #(
    .CYCLE_BITS(16),
    .ADDR(32'h3000_0000),
    .RECORDS(29'h100_0000)
) trace (
    .clk(audio_clk),
    .data(trace_data),
    .trigger(recording),

    .DDRAM_CLK(DDRAM_CLK),
    .DDRAM_BUSY(DDRAM_BUSY),
    .DDRAM_BURSTCNT(DDRAM_BURSTCNT),
    .DDRAM_ADDR(DDRAM_ADDR),
    .DDRAM_RD(DDRAM_RD),
    .DDRAM_DIN(DDRAM_DIN),
    .DDRAM_BE(DDRAM_BE),
    .DDRAM_WE(DDRAM_WE)
);
```

Then convert with matching signal specification:

```bash
python trace2vcd.py trace.vcd --cycle-bits 16 \
    --signals "audio_state[2:0], dac_left[15:0], dac_right[15:0]" \
    --timescale 48KHz --ssh root@mister-dev
```

## Record format

Each record is 64 bits:

```
[63 : 64-CYCLE_BITS] - Cycle count when change occurred
[63-CYCLE_BITS : 0]  - Signal data
```

Records are written when:
- Any signal changes
- Cycle counter wraps (maintains timing across long traces)

## Requirements

- Python 3.8+
- Remote device needs Python 3 and root access for /dev/mem
- SSH key authentication recommended
