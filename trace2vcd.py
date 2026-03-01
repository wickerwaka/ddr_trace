#!/usr/bin/env python3
"""
Trace to VCD Converter

Decodes 64-bit signal trace records from binary memory dumps and converts
them to VCD (Value Change Dump) format for viewing in GTKWave.
"""

import argparse
import re
import struct
import sys
from dataclasses import dataclass
from typing import Iterator, Optional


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
        elif cycle <= self.last_cycle:
            # Wrap detected
            self.absolute_time += self.max_cycle - self.last_cycle + cycle + 1
        else:
            self.absolute_time += cycle - self.last_cycle

        self.last_cycle = cycle
        return self.absolute_time


class VCDWriter:
    """Writes VCD (Value Change Dump) format files."""

    def __init__(self, file_path: str, timescale: str = "1ns"):
        self.file_path = file_path
        self.timescale = timescale
        self.file = None
        self.signal_ids: dict[str, str] = {}

    def __enter__(self):
        self.file = open(self.file_path, 'w')
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.file:
            self.file.close()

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
        self.file.write("$date\n")
        self.file.write("   Generated by trace2vcd\n")
        self.file.write("$end\n")
        self.file.write("$version\n")
        self.file.write("   trace2vcd 1.0\n")
        self.file.write("$end\n")
        self.file.write(f"$timescale {self.timescale} $end\n")
        self.file.write("$comment\n")
        self.file.write("   Converted from binary trace dump\n")
        self.file.write("$end\n")

    def write_definitions(self, signals: list[Signal]):
        """Write signal definitions."""
        self.file.write("$scope module trace $end\n")

        for i, signal in enumerate(signals):
            sig_id = self._generate_id(i)
            self.signal_ids[signal.name] = sig_id
            self.file.write(f"$var wire {signal.width} {sig_id} {signal.name} $end\n")

        self.file.write("$upscope $end\n")
        self.file.write("$enddefinitions $end\n")

    def write_initial_values(self, values: dict[str, int], signals: list[Signal]):
        """Write initial values in $dumpvars block."""
        self.file.write("$dumpvars\n")
        for signal in signals:
            self._write_value(signal, values[signal.name])
        self.file.write("$end\n")

    def write_value_change(self, time: int, signal: Signal, value: int):
        """Write a single value change."""
        self.file.write(f"#{time}\n")
        self._write_value(signal, value)

    def write_time(self, time: int):
        """Write a time marker."""
        self.file.write(f"#{time}\n")

    def write_values(self, signals: list[Signal], values: dict[str, int]):
        """Write all signal values at current time."""
        for signal in signals:
            self._write_value(signal, values[signal.name])

    def _write_value(self, signal: Signal, value: int):
        """Write a value for a signal."""
        sig_id = self.signal_ids[signal.name]
        if signal.width == 1:
            self.file.write(f"{value}{sig_id}\n")
        else:
            binary = format(value, f'0{signal.width}b')
            self.file.write(f"b{binary} {sig_id}\n")


def main():
    parser = argparse.ArgumentParser(
        description="Convert binary trace dumps to VCD format for GTKWave"
    )
    parser.add_argument("input", help="Input binary trace file")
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

    args = parser.parse_args()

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

    # Process records
    tracker = CycleTracker(args.cycle_bits)
    record_count = 0
    prev_values: dict[str, int] = {}

    try:
        with VCDWriter(args.output, timescale) as writer:
            writer.write_header()
            writer.write_definitions(signals)

            for record in read_records(args.input):
                cycle, values = decode_record(record, args.cycle_bits, signals)
                abs_time = tracker.update(cycle)

                if record_count == 0:
                    # Write initial values
                    writer.file.write(f"#{abs_time}\n")
                    writer.write_initial_values(values, signals)
                else:
                    # Write only changed values
                    changed = [s for s in signals if values[s.name] != prev_values.get(s.name)]
                    if changed:
                        writer.write_time(abs_time)
                        for signal in changed:
                            writer._write_value(signal, values[signal.name])

                prev_values = values.copy()
                record_count += 1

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
