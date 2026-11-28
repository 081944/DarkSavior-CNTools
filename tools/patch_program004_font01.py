#!/usr/bin/env python3
"""Patch assigned 11x11, 1bpp font-01 glyphs in PROGRAM.004."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


BASE = 0x00292000
DESCRIPTOR_OFFSET = 0x15908
DESCRIPTOR_SIZE = 0x14
FONT_INDEX = 1
WIDTH = 11
HEIGHT = 11
# Calibrated to the original font-01 11-pixel cell baseline.
BASELINE_Y = 9
BPP = 1
FIRST_TOKEN = 0x021
ORIGINAL_LAST_TOKEN = 0x0FD
SKIPPED_TOKEN = 0x0FE
LAST_TOKEN = 0x13B
PROTECTED_RANGES = ((0x021, 0x02A), (0x099, 0x0C2))


def be16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], "big")


def be32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 4], "big")


def load_assignments(path: Path, last_token: int = LAST_TOKEN,
                     skip_above_last: bool = False) -> list[tuple[str, int]]:
    rows: list[tuple[str, int]] = []
    seen: set[int] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            char = (row.get("char") or "").rstrip("\t")
            token_text = (row.get("token") or "").strip()
            if not char and not token_text:
                continue
            if len(char) != 1:
                raise ValueError(f"font-01 assignment must contain one character: {char!r}")
            token = int(token_text, 0)
            if token > last_token and skip_above_last:
                continue
            if not FIRST_TOKEN <= token <= last_token:
                raise ValueError(
                    f"font-01 token 0x{token:03X} is outside "
                    f"0x{FIRST_TOKEN:03X}-0x{last_token:03X}"
                )
            if token == SKIPPED_TOKEN:
                raise ValueError("font-01 token 0x0FE is reserved as an extension gap")
            if any(start <= token <= end for start, end in PROTECTED_RANGES):
                raise ValueError(f"font-01 protected token cannot be reassigned: 0x{token:03X}")
            if token in seen:
                raise ValueError(f"duplicate font-01 assignment token: 0x{token:03X}")
            seen.add(token)
            rows.append((char, token))
    return rows


def build_extension_payload(source: Path, font_path: Path,
                            assignments: Path, font_size: int,
                            threshold: int, pixel_font: bool = True,
                            last_token: int = LAST_TOKEN
                            ) -> dict[str, object]:
    """Build a complete expanded font-01 bitmap and advance table."""
    if last_token <= ORIGINAL_LAST_TOKEN:
        raise ValueError("font-01 extension requires a token above 0x0FD")
    raw = source.read_bytes()
    descriptor = DESCRIPTOR_OFFSET + FONT_INDEX * DESCRIPTOR_SIZE
    width = be16(raw, descriptor)
    height = be16(raw, descriptor + 2)
    bpp = be16(raw, descriptor + 4)
    first = be16(raw, descriptor + 6)
    bitmap_start = be32(raw, descriptor + 8) - BASE
    bitmap_end = be32(raw, descriptor + 12) - BASE
    if (width, height, bpp, first) != (WIDTH, HEIGHT, BPP, FIRST_TOKEN):
        raise ValueError("unexpected PROGRAM.004 font-01 descriptor")
    old_count = ORIGINAL_LAST_TOKEN - FIRST_TOKEN + 1
    glyph_bits = width * height
    old_bitmap_bits = old_count * glyph_bits
    old_advance_start = bitmap_end
    old_advance_end = old_advance_start + old_count
    if not (0 <= bitmap_start < bitmap_end <= len(raw)):
        raise ValueError("font-01 bitmap range is outside PROGRAM.004")
    if old_advance_end > len(raw):
        raise ValueError("font-01 advance table is outside PROGRAM.004")
    source_count, remainder = divmod((bitmap_end - bitmap_start) * 8,
                                     glyph_bits)
    if source_count != old_count or remainder != 3:
        raise ValueError(
            f"unexpected font-01 bitmap coverage: {source_count} glyphs, "
            f"{remainder} trailing bits"
        )
    rows = load_assignments(assignments, last_token)
    extension_rows = [(char, token) for char, token in rows
                      if token > ORIGINAL_LAST_TOKEN]
    if not extension_rows:
        raise ValueError("font-01 extension payload has no extension glyphs")
    extension_count = max(token for _, token in extension_rows) - ORIGINAL_LAST_TOKEN
    new_count = last_token - FIRST_TOKEN + 1
    new_bitmap_bytes = (new_count * glyph_bits + 7) // 8
    bitmap_payload = bytearray(new_bitmap_bytes)
    for bit in range(old_bitmap_bits):
        source_bit = bitmap_start * 8 + bit
        if raw[source_bit // 8] & (0x80 >> (source_bit % 8)):
            bitmap_payload[bit // 8] |= 0x80 >> (bit % 8)
    rendered: list[dict[str, object]] = []
    forced_right_crop_glyphs = []
    for char, token in extension_rows:
        pixels, render_info = render_glyph(
            char, font_path, font_size, threshold, pixel_font,
            return_info=True,
        )
        set_bits(bitmap_payload, (token - FIRST_TOKEN) * glyph_bits, pixels)
        rendered.append({
            "char": char,
            "token": f"0x{token:03X}",
            "slot": token - FIRST_TOKEN,
            "set_bits": sum(pixels),
        })
        if render_info["crop_mode"] == "forced-right":
            forced_right_crop_glyphs.append({
                "char": char,
                "token": f"0x{token:03X}",
                "native_width": render_info["native_width"],
                "crop": "right",
            })
    advances = bytearray(raw[old_advance_start:old_advance_end]) \
        + bytearray([width]) * (new_count - old_count)
    for char, token in extension_rows:
        if is_new_chinese(char):
            advances[token - FIRST_TOKEN] = width
    if SKIPPED_TOKEN <= last_token:
        advances[SKIPPED_TOKEN - FIRST_TOKEN] = 0
    payload = bytes(bitmap_payload) + advances
    return {
        "payload": payload,
        "payload_hex": payload.hex(),
        "first_token": FIRST_TOKEN,
        "original_last_token": ORIGINAL_LAST_TOKEN,
        "last_token": last_token,
        "glyph_count": new_count,
        "original_glyph_count": old_count,
        "bitmap_bytes": new_bitmap_bytes,
        "advance_bytes": new_count,
        "skipped_tokens": [f"0x{SKIPPED_TOKEN:03X}"],
        "extension_count": extension_count,
        "patched_glyphs": rendered,
        "forced_right_crop_glyphs": forced_right_crop_glyphs,
        "source": str(source),
        "font": str(font_path),
        "assignments": str(assignments),
        "font_size": font_size,
        "threshold": threshold,
        "pixel_font": pixel_font,
        "bitmap_file_range": [bitmap_start, bitmap_end],
    }


def render_glyph(char: str, font_path: Path, font_size: int,
                 threshold: int, pixel_font: bool,
                 return_info: bool = False
                 ) -> list[int] | tuple[list[int], dict[str, object]]:
    font = ImageFont.truetype(str(font_path), font_size)
    if pixel_font:
        pixels, info = render_pixel_glyph(char, font, threshold)
        return (pixels, info) if return_info else pixels

    probe = Image.new("L", (128, 128), 0)
    draw = ImageDraw.Draw(probe)
    draw.text((0, 0), char, font=font, fill=255)
    bbox = draw.textbbox((0, 0), char, font=font)
    if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise ValueError(f"font has no drawable glyph for {char!r}")
    source = probe.crop(bbox)
    scale = min(WIDTH / source.width, HEIGHT / source.height, 1.0)
    if scale != 1.0:
        size = (max(1, round(source.width * scale)),
                max(1, round(source.height * scale)))
        source = source.resize(size, Image.Resampling.LANCZOS)
    target = Image.new("L", (WIDTH, HEIGHT), 0)
    target.paste(source, ((WIDTH - source.width) // 2,
                          (HEIGHT - source.height) // 2))
    pixels = [1 if value >= threshold else 0 for value in target.getdata()]
    if return_info:
        return pixels, {"native_width": source.width, "crop_mode": "scaled"}
    return pixels


def render_pixel_glyph(char: str, font: ImageFont.FreeTypeFont,
                       threshold: int
                       ) -> tuple[list[int], dict[str, object]]:
    """Render at native pixel size against the original font-01 baseline."""
    canvas_width = max(WIDTH + 4, int(round(font.getlength(char))) + 4)
    canvas = Image.new("L", (canvas_width, HEIGHT), 0)
    draw = ImageDraw.Draw(canvas)
    draw.text((0, BASELINE_Y), char, font=font, fill=255, anchor="ls")

    bbox = draw.textbbox((0, BASELINE_Y), char, font=font, anchor="ls")
    if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise ValueError(f"font has no drawable glyph for {char!r}")
    native_width = min(canvas_width, max(0, bbox[2] - bbox[0]))
    crop_mode = "none"
    if native_width > WIDTH:
        left_empty = not any(
            canvas.getpixel((0, y)) >= threshold for y in range(HEIGHT)
        )
        right_column = native_width - 1
        right_empty = not any(
            canvas.getpixel((right_column, y)) >= threshold
            for y in range(HEIGHT)
        )
        if left_empty:
            crop_left = 1
            crop_mode = "left-empty"
        elif right_empty:
            crop_left = 0
            crop_mode = "right-empty"
        else:
            # Both edges contain ink: keep the native origin and drop the
            # rightmost column to fit the game's fixed-width cell.
            crop_left = 0
            crop_mode = "forced-right"
        source = canvas.crop((crop_left, 0, crop_left + WIDTH, HEIGHT))
    else:
        source = canvas.crop((0, 0, WIDTH, HEIGHT))
    return ([1 if value >= threshold else 0 for value in source.getdata()], {
        "native_width": native_width,
        "crop_mode": crop_mode,
    })


def set_bits(data: bytearray, bit_start: int, values: list[int]) -> None:
    for index, value in enumerate(values):
        absolute = bit_start + index
        byte_offset = absolute // 8
        mask = 0x80 >> (absolute % 8)
        if value:
            data[byte_offset] |= mask
        else:
            data[byte_offset] &= ~mask


def is_new_chinese(char: str) -> bool:
    name = unicodedata.name(char, "")
    return (name.startswith("CJK UNIFIED IDEOGRAPH") or
            name.startswith("CJK COMPATIBILITY IDEOGRAPH"))


def patch(source: Path, output: Path, font_path: Path, assignments: Path,
          font_size: int, threshold: int, pixel_font: bool,
          last_token: int = LAST_TOKEN,
          external_extension: bool = False) -> dict[str, object]:
    raw = source.read_bytes()
    descriptor = DESCRIPTOR_OFFSET + FONT_INDEX * DESCRIPTOR_SIZE
    width = be16(raw, descriptor)
    height = be16(raw, descriptor + 2)
    bpp = be16(raw, descriptor + 4)
    first = be16(raw, descriptor + 6)
    bitmap_start = be32(raw, descriptor + 8) - BASE
    bitmap_end = be32(raw, descriptor + 12) - BASE
    if (width, height, bpp, first) != (WIDTH, HEIGHT, BPP, FIRST_TOKEN):
        raise ValueError(
            "PROGRAM.004 font descriptor is not the expected font-01 layout: "
            f"{width}x{height} {bpp}bpp first=0x{first:03X}"
        )
    if not 0 <= bitmap_start < bitmap_end <= len(raw):
        raise ValueError("font-01 bitmap range is outside PROGRAM.004")
    glyph_bits = width * height
    glyph_count, remainder = divmod((bitmap_end - bitmap_start) * 8, glyph_bits)
    if glyph_count != ORIGINAL_LAST_TOKEN - FIRST_TOKEN + 1 or remainder != 3:
        raise ValueError(
            f"unexpected font-01 bitmap coverage: {glyph_count} glyphs, "
            f"{remainder} trailing bits"
        )
    advance_start = bitmap_end
    advance_end = advance_start + glyph_count
    if advance_end > len(raw):
        raise ValueError("font-01 advance table is outside PROGRAM.004")

    font_last_token = ORIGINAL_LAST_TOKEN if external_extension else last_token
    rows = load_assignments(assignments, font_last_token,
                            skip_above_last=external_extension)
    result = bytearray(raw)
    reports = []
    forced_right_crop_glyphs = []
    for char, token in rows:
        pixels, render_info = render_glyph(
            char, font_path, font_size, threshold, pixel_font,
            return_info=True,
        )
        set_bits(result, bitmap_start * 8 + (token - FIRST_TOKEN) * glyph_bits, pixels)
        advance_offset = advance_start + (token - FIRST_TOKEN)
        old_advance = result[advance_offset]
        advance = width if is_new_chinese(char) else old_advance
        result[advance_offset] = advance
        reports.append({
            "char": char,
            "token": f"0x{token:03X}",
            "slot": token - FIRST_TOKEN,
            "set_bits": sum(pixels),
            "old_advance": old_advance,
            "advance": advance,
        })
        if render_info["crop_mode"] == "forced-right":
            forced_right_crop_glyphs.append({
                "char": char,
                "token": f"0x{token:03X}",
                "native_width": render_info["native_width"],
                "crop": "right",
            })

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result)
    return {
        "source": str(source),
        "output": str(output),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "output_sha256": hashlib.sha256(result).hexdigest(),
        "font": str(font_path),
        "assignments": str(assignments),
        "font_size": font_size,
        "threshold": threshold,
        "pixel_font": pixel_font,
        "font_index": FONT_INDEX,
        "first_token": f"0x{FIRST_TOKEN:03X}",
        "last_token": f"0x{last_token:03X}",
        "original_last_token": f"0x{ORIGINAL_LAST_TOKEN:03X}",
        "external_extension": external_extension,
        "extension_count": max(0, last_token - ORIGINAL_LAST_TOKEN),
        "glyph_count": glyph_count,
        "bitmap_file_range": [bitmap_start, bitmap_end],
        "patched_glyphs": reports,
        "forced_right_crop_glyphs": forced_right_crop_glyphs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--assignments", type=Path, required=True)
    parser.add_argument("--font-size", type=int, default=10)
    parser.add_argument("--threshold", type=int, default=128)
    parser.add_argument("--pixel-font", action="store_true")
    parser.add_argument("--last-token", type=lambda value: int(value, 0),
                        default=LAST_TOKEN)
    parser.add_argument("--external-extension", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.font_size < 1 or not 0 <= args.threshold <= 255:
        raise SystemExit("font-size must be positive and threshold must be 0..255")
    report = patch(args.source, args.output, args.font, args.assignments,
                   args.font_size, args.threshold, args.pixel_font,
                   args.last_token, args.external_extension)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
