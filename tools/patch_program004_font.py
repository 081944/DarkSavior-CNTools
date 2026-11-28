#!/usr/bin/env python3
"""Patch selected 11x13 dialogue glyphs embedded in PROGRAM.004.

The dialogue font is a contiguous 1bpp bit stream. Each glyph occupies 143
bits, so this tool patches individual bit ranges and leaves the codebook and
all other program bytes unchanged.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


BASE = 0x00292000
DESCRIPTOR_OFFSET = 0x15908
DESCRIPTOR_SIZE = 0x14
FONT_INDEX = 0
WIDTH = 11
HEIGHT = 13
# The original font-00 glyphs occupy rows relative to a baseline near the
# bottom of the 13-pixel cell. Keep this origin fixed for every glyph.
BASELINE_Y = 11
BPP = 1
FIRST_TOKEN = 0x021
LAST_TOKEN = 0x7FF
TERMINATOR = 0x30A
TOKEN_MAX = 0x7FF


def be16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def be32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def load_assignments(path: Path, last_token: int = LAST_TOKEN,
                     skip_above_last: bool = False) -> list[tuple[str, int]]:
    rows: list[tuple[str, int]] = []
    seen_tokens: set[int] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "char" not in reader.fieldnames or "token" not in reader.fieldnames:
            raise ValueError("glyph map must have char and token columns")
        for row in reader:
            char = (row.get("char") or "").rstrip("\t")
            token_text = (row.get("token") or "").strip()
            if not char and not token_text:
                continue
            if len(char) != 1:
                raise ValueError(f"glyph map character must be one codepoint: {char!r}")
            try:
                token = int(token_text, 0)
            except ValueError as error:
                raise ValueError(f"invalid glyph token: {token_text!r}") from error
            if token == TERMINATOR:
                raise ValueError("0x30A is the selector terminator, not a glyph token")
            if token > last_token and skip_above_last:
                continue
            if not FIRST_TOKEN <= token <= last_token:
                raise ValueError(
                    f"glyph token 0x{token:03X} is outside the dialogue font range "
                    f"0x{FIRST_TOKEN:03X}-0x{last_token:03X}"
                )
            if token in seen_tokens:
                raise ValueError(f"duplicate glyph token: 0x{token:03X}")
            seen_tokens.add(token)
            rows.append((char, token))
    if not rows:
        raise ValueError("glyph map has no assignments")
    return rows


def render_glyph(char: str, font_path: Path, font_size: int,
                 threshold: int, pixel_font: bool = False,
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
    left = (WIDTH - source.width) // 2
    top = (HEIGHT - source.height) // 2
    target.paste(source, (left, top))
    pixels = [1 if value >= threshold else 0 for value in target.getdata()]
    if return_info:
        return pixels, {"native_width": source.width, "crop_mode": "scaled"}
    return pixels


def render_pixel_glyph(char: str, font: ImageFont.FreeTypeFont,
                       threshold: int
                       ) -> tuple[list[int], dict[str, object]]:
    """Render at the font's native pixel size against the original baseline."""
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


def build_extension_payload(source: Path, font_path: Path,
                            assignments: Path, font_size: int,
                            threshold: int, pixel_font: bool = False,
                            last_token: int = LAST_TOKEN
                            ) -> dict[str, object]:
    """Render the extension payload staged in PROGRAM.004 overflow space.

    The original bitmap remains in PROGRAM.004. The returned payload keeps the
    original bitmap's seven trailing bits, the physical terminator slot, and
    then the extension glyphs and their advances. This avoids requiring a
    contiguous full 0x021..last-token font inside the module image.
    """
    raw = source.read_bytes()
    descriptor = DESCRIPTOR_OFFSET + FONT_INDEX * DESCRIPTOR_SIZE
    width = be16(raw, descriptor)
    height = be16(raw, descriptor + 2)
    bpp = be16(raw, descriptor + 4)
    first = be16(raw, descriptor + 6)
    bitmap_start = be32(raw, descriptor + 8) - BASE
    bitmap_end = be32(raw, descriptor + 12) - BASE
    if (width, height, bpp, first) != (WIDTH, HEIGHT, BPP, FIRST_TOKEN):
        raise ValueError("unexpected PROGRAM.004 dialogue font descriptor")
    glyph_bits = width * height
    old_glyph_count = TERMINATOR - FIRST_TOKEN
    old_bitmap_bits = old_glyph_count * glyph_bits
    old_bitmap_bytes = (old_bitmap_bits + 7) // 8
    old_bitmap_copy_bytes = old_bitmap_bytes - 1
    if bitmap_start < 0 or bitmap_end > len(raw):
        raise ValueError("dialogue font bitmap range is outside PROGRAM.004")
    rows = load_assignments(assignments, last_token)
    extension_rows = [(char, token) for char, token in rows
                      if token >= TERMINATOR + 1]
    if not extension_rows:
        raise ValueError("extension font payload has no extension glyphs")
    extension_last = max(token for _, token in extension_rows)
    extension_count = extension_last - TERMINATOR
    extension_bitmap_bits = (
        old_bitmap_bits - old_bitmap_copy_bytes * 8
        + glyph_bits + extension_count * glyph_bits
    )
    extension_bitmap_bytes = (extension_bitmap_bits + 7) // 8
    bitmap_payload = bytearray(extension_bitmap_bytes)
    for bit in range(old_bitmap_bits - old_bitmap_copy_bytes * 8):
        source_bit = bitmap_start * 8 + old_bitmap_copy_bytes * 8 + bit
        if raw[source_bit // 8] & (0x80 >> (source_bit % 8)):
            bitmap_payload[bit // 8] |= 0x80 >> (bit % 8)
    extension_advances = bytearray([WIDTH]) * extension_count
    patched_glyphs = []
    forced_right_crop_glyphs = []
    for char, token in extension_rows:
        pixels, render_info = render_glyph(
            char, font_path, font_size, threshold, pixel_font,
            return_info=True,
        )
        set_bits(bitmap_payload,
                 (old_bitmap_bits - old_bitmap_copy_bytes * 8)
                 + glyph_bits + (token - (TERMINATOR + 1)) * glyph_bits,
                 pixels)
        advance = width if is_new_chinese(char) else WIDTH
        extension_advances[token - (TERMINATOR + 1)] = advance
        patched_glyphs.append({
            "char": char,
            "token": f"0x{token:03X}",
            "slot": token - FIRST_TOKEN,
            "set_bits": sum(pixels),
            "advance": advance,
        })
        if render_info["crop_mode"] == "forced-right":
            forced_right_crop_glyphs.append({
                "char": char,
                "token": f"0x{token:03X}",
                "native_width": render_info["native_width"],
                "crop": "right",
            })
    payload = bytes(bitmap_payload) + bytes([0]) + bytes(extension_advances)
    return {
        "payload": payload,
        "payload_hex": payload.hex(),
        "extension_last_token": extension_last,
        "extension_count": extension_count,
        "extension_bitmap_bytes": extension_bitmap_bytes,
        "extension_advance_bytes": extension_count + 1,
        "patched_glyphs": patched_glyphs,
        "forced_right_crop_glyphs": forced_right_crop_glyphs,
        "source": str(source),
        "font": str(font_path),
        "assignments": str(assignments),
        "font_size": font_size,
        "threshold": threshold,
        "pixel_font": pixel_font,
        "bitmap_file_range": [bitmap_start, bitmap_end],
    }


def patch(source: Path, output: Path, font_path: Path, assignments: Path,
          font_size: int, threshold: int,
          pixel_font: bool = False,
          last_token: int = LAST_TOKEN,
          external_extension: bool = False) -> dict[str, object]:
    if not FIRST_TOKEN <= last_token <= TOKEN_MAX or last_token == TERMINATOR:
        raise ValueError(
            f"last token must be in 0x{FIRST_TOKEN:03X}-0x{TOKEN_MAX:03X}"
        )
    raw = source.read_bytes()
    descriptor = DESCRIPTOR_OFFSET + FONT_INDEX * DESCRIPTOR_SIZE
    width = be16(raw, descriptor)
    height = be16(raw, descriptor + 2)
    bpp = be16(raw, descriptor + 4)
    first = be16(raw, descriptor + 6)
    bitmap_runtime = be32(raw, descriptor + 8)
    bitmap_end_runtime = be32(raw, descriptor + 12)
    if (width, height, bpp, first) != (WIDTH, HEIGHT, BPP, FIRST_TOKEN):
        raise ValueError(
            "PROGRAM.004 font descriptor is not the expected dialogue font: "
            f"{width}x{height} {bpp}bpp first=0x{first:03X}"
        )
    bitmap_start = bitmap_runtime - BASE
    bitmap_end = bitmap_end_runtime - BASE
    if not 0 <= bitmap_start < bitmap_end <= len(raw):
        raise ValueError("dialogue font bitmap range is outside PROGRAM.004")
    glyph_bits = width * height
    glyph_count = ((bitmap_end - bitmap_start) * 8) // glyph_bits
    font_last_token = TERMINATOR - 1 if external_extension else last_token
    if first + glyph_count - 1 < font_last_token:
        raise ValueError(
            "dialogue font bitmap does not contain requested last token "
            f"0x{font_last_token:03X}; it ends at 0x{first + glyph_count - 1:03X}"
        )
    advance_start = bitmap_end
    advance_end = advance_start + glyph_count
    if advance_end > len(raw):
        raise ValueError("dialogue font advance table is outside PROGRAM.004")

    rows = load_assignments(
        assignments,
        TERMINATOR - 1 if external_extension else last_token,
        skip_above_last=external_extension,
    )
    result = bytearray(raw)
    reports = []
    forced_right_crop_glyphs = []
    for char, token in rows:
        index = token - first
        pixels, render_info = render_glyph(
            char, font_path, font_size, threshold, pixel_font,
            return_info=True,
        )
        bit_start = bitmap_start * 8 + index * glyph_bits
        set_bits(result, bit_start, pixels)
        advance_offset = advance_start + index
        old_advance = result[advance_offset]
        advance = width if is_new_chinese(char) else old_advance
        result[advance_offset] = advance
        reports.append({"char": char, "token": f"0x{token:03X}",
                        "slot": index, "set_bits": sum(pixels),
                        "old_advance": old_advance, "advance": advance})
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
        "font_size": font_size,
        "threshold": threshold,
        "pixel_font": pixel_font,
        "first_token": first,
        "last_token": last_token,
        "external_extension": external_extension,
        "glyph_count": glyph_count,
        "bitmap_file_range": [bitmap_start, bitmap_end],
        "patched_glyphs": reports,
        "forced_right_crop_glyphs": forced_right_crop_glyphs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True,
                        help="TTF/TTC/OTF used to rasterize the glyphs")
    parser.add_argument("--map", type=Path, required=True,
                        help="CSV with char,token columns")
    parser.add_argument("--font-size", type=int, default=13)
    parser.add_argument("--threshold", type=int, default=96)
    parser.add_argument("--pixel-font", action="store_true",
                        help="preserve a binary pixel font with nearest-neighbor fitting")
    parser.add_argument("--last-token", type=lambda value: int(value, 0),
                        default=LAST_TOKEN,
                        help="upper token bound; default is 0x3FF")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.font_size < 1 or not 0 <= args.threshold <= 255:
        raise SystemExit("font-size must be positive and threshold must be 0..255")
    report = patch(args.source, args.output, args.font, args.map,
                   args.font_size, args.threshold, args.pixel_font,
                   args.last_token)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
