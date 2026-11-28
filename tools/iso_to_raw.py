#!/usr/bin/env python3
"""Wrap ISO sectors as MODE1/2352 without rebuilding its filesystem."""
from __future__ import annotations

import argparse
import struct
from pathlib import Path


def _tables():
    edc, forward, backward = [], [], [0] * 256
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ (0xD8018001 if c & 1 else 0)
        edc.append(c)
        j = (i << 1) ^ (0x11D if i & 0x80 else 0)
        forward.append(j)
        backward[i ^ j] = i
    return edc, forward, backward


EDC, FORWARD, BACKWARD = _tables()


def _parity(sector: bytearray, major_count: int, minor_count: int,
            major_mult: int, minor_inc: int, output: int) -> None:
    size = major_count * minor_count
    for major in range(major_count):
        index = (major >> 1) * major_mult + (major & 1)
        a = b = 0
        for _ in range(minor_count):
            value = sector[12 + index]
            index = (index + minor_inc) % size
            a = FORWARD[a ^ value]
            b ^= value
        a = BACKWARD[FORWARD[a] ^ b]
        sector[output + major] = a
        sector[output + major + major_count] = a ^ b


def encode_sector(payload: bytes, lba: int) -> bytes:
    if len(payload) != 2048 or lba < 0:
        raise ValueError("MODE1 needs 2048 bytes and a nonnegative LBA")
    fad = lba + 150
    minute, second, frame = fad // 4500, fad // 75 % 60, fad % 75
    if minute > 99:
        raise ValueError("sector exceeds CD MSF range")
    bcd = lambda value: (value // 10 << 4) | value % 10
    sector = bytearray(2352)
    sector[:16] = b'\x00' + b'\xff' * 10 + b'\x00' + bytes((bcd(minute), bcd(second), bcd(frame), 1))
    sector[16:2064] = payload
    crc = 0
    for value in sector[:2064]:
        crc = (crc >> 8) ^ EDC[(crc ^ value) & 255]
    struct.pack_into('<I', sector, 2064, crc)
    _parity(sector, 86, 24, 2, 86, 2076)
    _parity(sector, 52, 43, 86, 88, 2248)
    return bytes(sector)


def convert(source: Path, destination: Path) -> int:
    if source.resolve() == destination.resolve():
        raise ValueError("source and destination must differ")
    if source.stat().st_size % 2048:
        raise ValueError("ISO size is not a whole number of sectors")
    count = 0
    with source.open('rb') as src, destination.open('wb') as dst:
        while payload := src.read(2048):
            dst.write(encode_sector(payload, count))
            count += 1
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(f'Converted {convert(args.source, args.output)} sectors without filesystem changes: {args.output}')
