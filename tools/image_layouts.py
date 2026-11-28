"""Validated tile layouts and descriptor checks used by the image exporter."""
from __future__ import annotations

import struct

TILE_BYTES_4BPP = 32
TILE_BYTES_8BPP = 64
MAX_TILES = 0x80000
KNOWN_BASES = (0x06000000, 0x06010000, 0x06030000, 0x00200000, 0x00260000)


def span(data: bytes, offset: int, size: int, label: str) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ValueError(f"{label} outside source: 0x{offset:X}+0x{size:X}")
    return data[offset:offset + size]

def render_4bpp_column_major(decoded: bytes, width_tiles: int,
                             height_tiles: int) -> bytes:
    expected = width_tiles * height_tiles * TILE_BYTES_4BPP
    if len(decoded) != expected:
        raise ValueError(
            f"4bpp stream has {len(decoded)} bytes; expected {expected}")
    width = width_tiles * 8
    height = height_tiles * 8
    pixels = bytearray(width * height)
    for column in range(width_tiles):
        for row in range(height_tiles):
            tile = column * height_tiles + row
            raw = decoded[tile * TILE_BYTES_4BPP:(tile + 1) * TILE_BYTES_4BPP]
            for y in range(8):
                target = (row * 8 + y) * width + column * 8
                pixels[target:target + 8] = bytes(
                    value for byte in raw[y * 4:(y + 1) * 4]
                    for value in (byte >> 4, byte & 0x0F)
                )
    return bytes(pixels)

def render_8bpp_map(decoded: bytes, map_entries: list[int], width_tiles: int,
                    height_tiles: int) -> bytes:
    pixels = bytearray(width_tiles * height_tiles * 64)
    for index, character in enumerate(map_entries):
        if character & 1:
            raise ValueError("8bpp character number is not 32-byte aligned")
        start = character * 32
        raw = span(decoded, start, TILE_BYTES_8BPP, "8bpp character")
        x = (index % width_tiles) * 8
        y = (index // width_tiles) * 8
        for row in range(8):
            target = (y + row) * width_tiles * 8 + x
            pixels[target:target + 8] = raw[row * 8:(row + 1) * 8]
    return bytes(pixels)

def render_4bpp_map(decoded: bytes, map_entries: list[int], width_tiles: int,
                    height_tiles: int) -> bytes:
    pixels = bytearray(width_tiles * height_tiles * 64)
    for index, character in enumerate(map_entries):
        start = (character & 0x0FFF) * 32
        raw = span(decoded, start, TILE_BYTES_4BPP, "4bpp character")
        bank = (character >> 12) * 16
        x = (index % width_tiles) * 8
        y = (index // width_tiles) * 8
        for row in range(8):
            target = (y + row) * width_tiles * 8 + x
            pixels[target:target + 8] = bytes(
                bank + value for byte in raw[row * 4:(row + 1) * 4]
                for value in (byte >> 4, byte & 0x0F)
            )
    return bytes(pixels)


def mode_valid(decoded: bytes, names: bytes, colors: int, bpp: int) -> bool:
    if not decoded or len(decoded) > MAX_TILES or len(decoded) % 32:
        return False
    if bpp == 8:
        # 8bpp pages may use a partial palette.  The descriptor's color
        # count is the actual upper bound, not a promise of 256 entries.
        if colors <= 0 or len(decoded) % 64:
            return False
        for (entry,) in struct.iter_unpack(">H", names):
            if entry & 1 or entry * 32 + 64 > len(decoded):
                return False
        return max(decoded) < colors
    if colors < 16:
        return False
    for (entry,) in struct.iter_unpack(">H", names):
        if (entry & 0xFFF) * 32 + 32 > len(decoded):
            return False
        if ((entry >> 12) + 1) * 16 > colors:
            return False
    return True

def bases_for(data: bytes, pointers: tuple[int, int, int]) -> list[int]:
    values = set(KNOWN_BASES)
    minimum = min(pointers)
    values.add(minimum & ~0xFFFF)
    values.add(minimum & ~0xFFF)
    return sorted(value for value in values if value >= 0)
