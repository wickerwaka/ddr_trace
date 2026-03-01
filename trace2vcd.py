#!/usr/bin/env python3
"""
Trace to VCD Converter

Decodes 64-bit signal trace records from binary memory dumps and converts
them to VCD (Value Change Dump) format for viewing in GTKWave.
"""

import argparse
import os
import re
import struct
import subprocess
import sys
from dataclasses import dataclass
from io import StringIO
from typing import BinaryIO, Iterator, Optional, Union


def parse_timescale(spec: str) -> str:
    """
    Parse a timescale specification and return VCD-compatible timescale.

    Accepts:
    - Frequency: "48MHz", "44.1KHz", "1Hz" (case-insensitive)
    - VCD format: "1ns", "10ps", etc. (passed through)

    Returns VCD timescale string (e.g., "1ns", "10us")
    """
    spec = spec.strip()

    # Check for frequency specification (Hz, KHz, MHz)
    freq_pattern = re.compile(r'^([\d.]+)\s*(hz|khz|mhz)$', re.IGNORECASE)
    match = freq_pattern.match(spec)

    if match:
        value = float(match.group(1))
        unit = match.group(2).lower()

        # Convert to Hz
        if unit == 'mhz':
            freq_hz = value * 1_000_000
        elif unit == 'khz':
            freq_hz = value * 1_000
        else:
            freq_hz = value

        # Calculate period in seconds
        period_s = 1.0 / freq_hz

        # VCD units from largest to smallest
        units = [
            ('s', 1),
            ('ms', 1e-3),
            ('us', 1e-6),
            ('ns', 1e-9),
            ('ps', 1e-12),
            ('fs', 1e-15),
        ]

        # Find the best unit that gives a value >= 1
        for unit_name, unit_seconds in units:
            period_in_unit = period_s / unit_seconds
            if period_in_unit >= 1:
                # Round to reasonable precision
                rounded = round(period_in_unit)
                if rounded > 0:
                    return f"{rounded}{unit_name}"

        # Fallback to femtoseconds
        return f"{round(period_s / 1e-15)}fs"

    # Check for VCD format (pass through)
    vcd_pattern = re.compile(r'^(\d+)\s*(s|ms|us|ns|ps|fs)$', re.IGNORECASE)
    if vcd_pattern.match(spec):
        return spec

    raise ValueError(
        f"Invalid timescale: {spec}. "
        f"Use frequency (e.g., '48MHz', '44.1KHz') or VCD format (e.g., '1ns')"
    )


@dataclass
class Signal:
    """Represents a signal specification."""
    name: str
    width: int
    msb: int
    lsb: int


def parse_signals(spec_string: str) -> list[Signal]:
    """
    Parse Verilog-style signal specifications.

    Input: "reset, mute, audio_state[2:0], dac_l, sd_sat[14:0], al[15:0]"
    Output: List of Signal objects with name, width, msb, lsb
    """
    signals = []
    pattern = re.compile(r'(\w+)(?:\[(\d+):(\d+)\])?')

    for spec in spec_string.split(','):
        spec = spec.strip()
        if not spec:
            continue

        match = pattern.fullmatch(spec)
        if not match:
            raise ValueError(f"Invalid signal specification: {spec}")

        name = match.group(1)
        if match.group(2) is not None:
            msb = int(match.group(2))
            lsb = int(match.group(3))
            width = msb - lsb + 1
        else:
            # 1-bit signal
            width = 1
            msb = 0
            lsb = 0

        signals.append(Signal(name=name, width=width, msb=msb, lsb=lsb))

    return signals


def read_records(file_path: str) -> Iterator[int]:
    """Read 64-bit little-endian records from a binary file."""
    with open(file_path, 'rb') as f:
        while chunk := f.read(8):
            if len(chunk) < 8:
                break
            yield struct.unpack('<Q', chunk)[0]


def read_records_fast(file_path: str, chunk_size: int = 65536) -> Iterator[int]:
    """Read 64-bit little-endian records in batches for better performance."""
    unpacker = struct.iter_unpack('<Q', b'')
    with open(file_path, 'rb') as f:
        while chunk := f.read(chunk_size):
            # Truncate to multiple of 8 bytes
            valid_len = (len(chunk) // 8) * 8
            if valid_len > 0:
                yield from struct.iter_unpack('<Q', chunk[:valid_len])


def read_remote_devmem(ssh_host: str, addr: int, size: int) -> subprocess.Popen:
    """Execute mmap read on remote device via SSH, return subprocess with stdout stream."""
    # Inline script to run on remote device (use double quotes for strings inside)
    remote_script = (
        'import mmap,sys,os;'
        'addr,size=int(sys.argv[1],16),int(sys.argv[2]);'
        'ps=os.sysconf("SC_PAGE_SIZE");'
        'aa=addr&~(ps-1);'
        'off=addr-aa;'
        'f=open("/dev/mem","rb");'
        'm=mmap.mmap(f.fileno(),size+off,access=mmap.ACCESS_READ,offset=aa);'
        'sys.stdout.buffer.write(m[off:off+size]);'
        'm.close();f.close()'
    )
    # Build full remote command with proper quoting
    remote_cmd = f"python3 -c '{remote_script}' {hex(addr)} {size}"
    cmd = ['ssh', ssh_host, remote_cmd]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return proc


@dataclass
class SignalExtractor:
    """Pre-computed extraction parameters for a signal."""
    name: str
    width: int
    shift: int
    mask: int
    sig_id: str = ""
    format_str: str = ""


def build_extractors(signals: list[Signal]) -> list[SignalExtractor]:
    """Build pre-computed extractors for all signals."""
    extractors = []
    bit_pos = 0
    # Process in reverse order (LSB to MSB) to compute shifts
    for signal in reversed(signals):
        mask = (1 << signal.width) - 1
        extractors.append(SignalExtractor(
            name=signal.name,
            width=signal.width,
            shift=bit_pos,
            mask=mask,
        ))
        bit_pos += signal.width
    # Reverse back to original order
    extractors.reverse()
    return extractors


def decode_record(record: int, cycle_bits: int, signals: list[Signal]) -> tuple[int, dict[str, int]]:
    """
    Decode a 64-bit record into cycle count and signal values.

    Signals are packed MSB-first (first signal at highest bit positions),
    so we extract from LSB working backwards through the signal list.
    """
    cycle = record >> (64 - cycle_bits)

    # Extract signals - MSB-first order (first signal at highest bits)
    # Start from bit 0 (LSB) and work backwards through signal list
    values = {}
    bit_pos = 0
    for signal in reversed(signals):
        mask = (1 << signal.width) - 1
        values[signal.name] = (record >> bit_pos) & mask
        bit_pos += signal.width

    return cycle, values


class CycleTracker:
    """Tracks absolute time handling cycle count wrap-around."""

    def __init__(self, cycle_bits: int):
        self.max_cycle = (1 << cycle_bits) - 1
        self.absolute_time = 0
        self.last_cycle = 0
        self.first_update = True

    def update(self, cycle: int) -> int:
        """Update with new cycle count and return absolute time."""
        if self.first_update:
            self.last_cycle = cycle
            self.absolute_time = cycle
            self.first_update = False
        elif cycle > self.last_cycle:
            self.absolute_time += cycle - self.last_cycle
            self.last_cycle = cycle
        else:
            # Wrap detected: cycle <= last_cycle means we wrapped around
            # (same cycle value = full wrap of max_cycle + 1)
            self.absolute_time += self.max_cycle - self.last_cycle + cycle + 1
            self.last_cycle = cycle

        return self.absolute_time


class VCDWriter:
    """Writes VCD (Value Change Dump) format files."""

    def __init__(self, file_path: str, timescale: str = "1ns"):
        self.file_path = file_path
        self.timescale = timescale
        self.file = None
        self.signal_ids: dict[str, str] = {}
        self._buffer: list[str] = []
        self._buffer_size = 0
        self._flush_threshold = 1024 * 1024  # 1MB

    def __enter__(self):
        self.file = open(self.file_path, 'w')
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._buffer:
            self.file.write(''.join(self._buffer))
        if self.file:
            self.file.close()

    def _write(self, s: str):
        """Buffered write."""
        self._buffer.append(s)
        self._buffer_size += len(s)
        if self._buffer_size >= self._flush_threshold:
            self.file.write(''.join(self._buffer))
            self._buffer.clear()
            self._buffer_size = 0

    def _generate_id(self, index: int) -> str:
        """Generate a VCD identifier from an index (printable ASCII starting at '!')."""
        # Use printable ASCII characters starting at '!' (33)
        # Support multi-character IDs for many signals
        result = []
        while True:
            result.append(chr(33 + (index % 94)))
            index //= 94
            if index == 0:
                break
        return ''.join(reversed(result))

    def write_header(self):
        """Write VCD header."""
        self._write("$date\n")
        self._write("   Generated by trace2vcd\n")
        self._write("$end\n")
        self._write("$version\n")
        self._write("   trace2vcd 1.0\n")
        self._write("$end\n")
        self._write(f"$timescale {self.timescale} $end\n")
        self._write("$comment\n")
        self._write("   Converted from binary trace dump\n")
        self._write("$end\n")

    def write_definitions(self, signals: list[Signal], extractors: list[SignalExtractor]):
        """Write signal definitions and populate extractor IDs."""
        self._write("$scope module trace $end\n")

        for i, (signal, extractor) in enumerate(zip(signals, extractors)):
            sig_id = self._generate_id(i)
            self.signal_ids[signal.name] = sig_id
            extractor.sig_id = sig_id
            extractor.format_str = f'0{signal.width}b'
            self._write(f"$var wire {signal.width} {sig_id} {signal.name} $end\n")

        self._write("$upscope $end\n")
        self._write("$enddefinitions $end\n")

    def write_initial_values(self, values: dict[str, int], signals: list[Signal]):
        """Write initial values in $dumpvars block."""
        self._write("$dumpvars\n")
        for signal in signals:
            self._write_value(signal, values[signal.name])
        self._write("$end\n")

    def write_value_change(self, time: int, signal: Signal, value: int):
        """Write a single value change."""
        self._write(f"#{time}\n")
        self._write_value(signal, value)

    def write_time(self, time: int):
        """Write a time marker."""
        self._write(f"#{time}\n")

    def write_values(self, signals: list[Signal], values: dict[str, int]):
        """Write all signal values at current time."""
        for signal in signals:
            self._write_value(signal, values[signal.name])

    def _write_value(self, signal: Signal, value: int):
        """Write a value for a signal."""
        sig_id = self.signal_ids[signal.name]
        if signal.width == 1:
            self._write(f"{value}{sig_id}\n")
        else:
            binary = format(value, f'0{signal.width}b')
            self._write(f"b{binary} {sig_id}\n")


def process_fast(input_source: Union[str, BinaryIO], output_path: str, cycle_bits: int,
                  signals: list[Signal], extractors: list[SignalExtractor],
                  timescale: str) -> int:
    """Process trace data with optimized streaming.

    Args:
        input_source: Either a file path string or a binary stream (e.g., subprocess stdout)
        output_path: Path to write VCD output
        cycle_bits: Number of bits for cycle count
        signals: List of Signal specifications
        extractors: Pre-computed signal extractors
        timescale: VCD timescale string

    Returns:
        Number of records processed
    """
    num_signals = len(extractors)

    # Build lookup tables
    ext_data = []
    for i, ext in enumerate(extractors):
        sig_id = chr(33 + i) if i < 94 else chr(33 + i // 94) + chr(33 + i % 94)
        if ext.width == 1:
            table = (f"0{sig_id}\n", f"1{sig_id}\n")
        elif ext.width <= 16:
            fmt = f'0{ext.width}b'
            table = tuple(f"b{format(v, fmt)} {sig_id}\n" for v in range(1 << ext.width))
        else:
            table = None
        ext_data.append((ext.shift, ext.mask, table, f'0{ext.width}b', sig_id))

    # Header
    header = (
        "$date\n   Generated by trace2vcd\n$end\n"
        "$version\n   trace2vcd 1.0\n$end\n"
        f"$timescale {timescale} $end\n"
        "$comment\n   Converted from binary trace dump\n$end\n"
        "$scope module trace $end\n"
    )
    for i, signal in enumerate(signals):
        header += f"$var wire {signal.width} {ext_data[i][4]} {signal.name} $end\n"
    header += "$upscope $end\n$enddefinitions $end\n"

    cycle_shift = 64 - cycle_bits
    max_cycle = (1 << cycle_bits) - 1

    record_count = 0

    # Handle both file path and stream inputs
    if isinstance(input_source, str):
        fin = open(input_source, 'rb')
        owns_fin = True
    else:
        fin = input_source
        owns_fin = False

    try:
        with open(output_path, 'w', buffering=16*1024*1024) as f:
            f.write(header)

            absolute_time = 0
            last_cycle = 0
            prev_vals = [0] * num_signals
            first_record = True
            buf = StringIO()
            write = buf.write

            while chunk := fin.read(65536):
                valid_len = (len(chunk) // 8) * 8
                if valid_len == 0:
                    break

                for (record,) in struct.iter_unpack('<Q', chunk[:valid_len]):
                    cycle = record >> cycle_shift

                    if first_record:
                        last_cycle = cycle
                        absolute_time = cycle
                        first_record = False
                    elif cycle > last_cycle:
                        absolute_time += cycle - last_cycle
                        last_cycle = cycle
                    else:
                        # Wrap: cycle <= last_cycle means wrapped around
                        absolute_time += max_cycle - last_cycle + cycle + 1
                        last_cycle = cycle

                    if record_count == 0:
                        write(f"#{absolute_time}\n$dumpvars\n")
                        for j, (sh, mk, tbl, fmt, sid) in enumerate(ext_data):
                            v = (record >> sh) & mk
                            prev_vals[j] = v
                            write(tbl[v] if tbl else f"b{format(v, fmt)} {sid}\n")
                        write("$end\n")
                    else:
                        changed = False
                        for j, (sh, mk, tbl, fmt, sid) in enumerate(ext_data):
                            v = (record >> sh) & mk
                            if v != prev_vals[j]:
                                prev_vals[j] = v
                                if not changed:
                                    write(f"#{absolute_time}\n")
                                    changed = True
                                write(tbl[v] if tbl else f"b{format(v, fmt)} {sid}\n")

                    record_count += 1

                # Flush buffer after each chunk
                f.write(buf.getvalue())
                buf = StringIO()
                write = buf.write
    finally:
        if owns_fin:
            fin.close()

    return record_count


def main():
    parser = argparse.ArgumentParser(
        description="Convert binary trace dumps to VCD format for GTKWave"
    )
    parser.add_argument(
        "input",
        nargs='?',
        help="Input binary trace file (not used with --ssh)"
    )
    parser.add_argument("output", help="Output VCD file")
    parser.add_argument(
        "--cycle-bits",
        type=int,
        required=True,
        help="Number of bits for cycle count (e.g., 16)"
    )
    parser.add_argument(
        "--signals",
        required=True,
        help='Comma-separated Verilog signal specification (e.g., "reset, mute, audio_state[2:0]")'
    )
    parser.add_argument(
        "--timescale",
        default="1ns",
        help="Clock frequency (e.g., '48MHz', '44.1KHz', '1Hz') or VCD timescale (e.g., '1ns')"
    )
    parser.add_argument(
        "--ssh",
        metavar="HOST",
        help="SSH target (user@host or host). Reads from /dev/mem instead of file."
    )
    parser.add_argument(
        "--addr",
        help="Physical memory address (hex, e.g., 0x80000000). Required with --ssh."
    )
    parser.add_argument(
        "--size",
        help="Number of bytes to read (decimal or hex, e.g., 134217728 or 0x8000000). Required with --ssh."
    )

    args = parser.parse_args()

    # Validate SSH mode arguments
    if args.ssh:
        if not args.addr:
            print("Error: --addr is required when using --ssh", file=sys.stderr)
            sys.exit(1)
        if not args.size:
            print("Error: --size is required when using --ssh", file=sys.stderr)
            sys.exit(1)
        try:
            addr = int(args.addr, 16) if args.addr.startswith('0x') else int(args.addr)
        except ValueError:
            print(f"Error: Invalid address: {args.addr}", file=sys.stderr)
            sys.exit(1)
        try:
            size = int(args.size, 16) if args.size.startswith('0x') else int(args.size)
        except ValueError:
            print(f"Error: Invalid size: {args.size}", file=sys.stderr)
            sys.exit(1)
    else:
        if not args.input:
            print("Error: input file is required when not using --ssh", file=sys.stderr)
            sys.exit(1)

    # Parse signals
    try:
        signals = parse_signals(args.signals)
    except ValueError as e:
        print(f"Error parsing signals: {e}", file=sys.stderr)
        sys.exit(1)

    # Parse timescale
    try:
        timescale = parse_timescale(args.timescale)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Calculate total signal bits and validate
    total_signal_bits = sum(s.width for s in signals)
    padding_bits = 64 - args.cycle_bits - total_signal_bits
    if padding_bits < 0:
        print(
            f"Error: cycle_bits ({args.cycle_bits}) + signal_bits ({total_signal_bits}) "
            f"exceeds 64 bits",
            file=sys.stderr
        )
        sys.exit(1)

    print(f"Cycle bits: {args.cycle_bits}")
    print(f"Signal bits: {total_signal_bits}")
    print(f"Padding bits: {padding_bits}")
    print(f"Signals: {[s.name for s in signals]}")
    print(f"Timescale: {timescale}")

    # Build pre-computed extractors
    extractors = build_extractors(signals)

    try:
        if args.ssh:
            print(f"Connecting to {args.ssh}...")
            print(f"Reading {size} bytes from address {args.addr}")
            proc = read_remote_devmem(args.ssh, addr, size)
            try:
                record_count = process_fast(
                    proc.stdout, args.output, args.cycle_bits,
                    signals, extractors, timescale
                )
            finally:
                proc.stdout.close()
                proc.wait()
                if proc.returncode != 0:
                    stderr = proc.stderr.read().decode('utf-8', errors='replace')
                    print(f"SSH command failed: {stderr}", file=sys.stderr)
                    sys.exit(1)
        else:
            record_count = process_fast(
                args.input, args.output, args.cycle_bits,
                signals, extractors, timescale
            )

        print(f"Processed {record_count} records")
        print(f"Output written to: {args.output}")

    except FileNotFoundError:
        print(f"Error: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)
    except IOError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
