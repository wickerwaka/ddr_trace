#!/usr/bin/env python3
"""
Read physical memory from /dev/mem and write to file or stdout.

Usage:
    devmem_read.py [addr] [records] [output_file]

Arguments:
    addr        Physical memory address (decimal or hex). Default: 0x30000000
    records     Number of 8-byte records to read (decimal or hex). Default: 0x1000000
    output_file Optional output file (default: stdout)

Examples:
    devmem_read.py                              # Read defaults to stdout
    devmem_read.py 0x30000000 0x1000000 trace.bin
    devmem_read.py 0x30000000 1024 > trace.bin
"""

import mmap
import os
import sys

RECORD_SIZE = 8
DEFAULT_ADDR = 0x30000000
DEFAULT_RECORDS = 0x1000000


def parse_int(s: str) -> int:
    """Parse integer from decimal or hex string."""
    s = s.strip()
    if s.startswith('0x') or s.startswith('0X'):
        return int(s, 16)
    return int(s)


def read_devmem(addr: int, records: int, output_file=None):
    """Read from /dev/mem and write to file or stdout."""
    size = records * RECORD_SIZE
    page_size = os.sysconf("SC_PAGE_SIZE")
    aligned_addr = addr & ~(page_size - 1)
    offset = addr - aligned_addr

    with open("/dev/mem", "rb") as f:
        with mmap.mmap(f.fileno(), size + offset, access=mmap.ACCESS_READ, offset=aligned_addr) as m:
            data = m[offset:offset + size]

    if output_file:
        with open(output_file, "wb") as f:
            f.write(data)
    else:
        sys.stdout.buffer.write(data)


def main():
    addr = parse_int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_ADDR
    records = parse_int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_RECORDS
    output_file = sys.argv[3] if len(sys.argv) > 3 else None

    read_devmem(addr, records, output_file)


if __name__ == "__main__":
    main()
