#!/usr/bin/env python3
"""Extract the bounded packed-font tables described by PROGRAM.004.

The executable contains several font descriptors at file offset 0x15908. The
first two have a bitmap start and an exact byte boundary in the next pointer,
so their complete packed glyph ranges can be exported without debugger data.
The third descriptor has no confirmed end pointer and is reported only.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw


BASE = 0x00292000
DESCRIPTORS = 0x15908
DESCRIPTOR_SIZE = 0x14
PROOFREAD_DIR = Path(__file__).resolve().parents[1] / "work/fonts/proofread"
ROOT = Path(__file__).resolve().parents[1]


def be16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def be32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def load_map(path: Path | None) -> dict[int, str]:
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("character map must be a JSON object")
    result: dict[int, str] = {}
    for key, value in raw.items():
        if not isinstance(value, str) or len(value) != 1:
            raise ValueError(f"invalid character map entry: {key!r}: {value!r}")
        result[int(str(key), 0)] = value
    return result


def read_descriptors(data: bytes) -> list[dict[str, int]]:
    rows = []
    for index in range(3):
        offset = DESCRIPTORS + index * DESCRIPTOR_SIZE
        rows.append(
            {
                "index": index,
                "file_offset": offset,
                "width": be16(data, offset),
                "height": be16(data, offset + 2),
                "bpp": be16(data, offset + 4),
                "first_code": be16(data, offset + 6),
                "bitmap_runtime": be32(data, offset + 8),
                "aux1": be32(data, offset + 12),
                "aux2": be32(data, offset + 16),
            }
        )
    return rows


def packed_pixels(data: bytes, file_start: int, bit_offset: int,
                  count: int, bpp: int) -> list[int]:
    total_bits = count * bpp
    absolute = file_start * 8 + bit_offset
    byte_start = absolute // 8
    shift = absolute % 8
    byte_count = (shift + total_bits + 7) // 8
    raw = data[byte_start : byte_start + byte_count]
    bits: list[int] = []
    for byte in raw:
        bits.extend((byte >> bit) & 1 for bit in range(7, -1, -1))
    bits = bits[shift : shift + total_bits]
    pixels = []
    for offset in range(0, len(bits), bpp):
        value = 0
        for bit in bits[offset : offset + bpp]:
            value = (value << 1) | bit
        pixels.append(value)
    return pixels


def render_sheet(glyphs: list[list[int]], descriptor: dict[str, int],
                 output: Path, scale: int) -> None:
    width = descriptor["width"]
    height = descriptor["height"]
    bpp = descriptor["bpp"]
    columns = 16
    cell_width = width * scale + 7 * scale
    cell_height = (height + 4) * scale + 8 * scale
    rows = max(1, (len(glyphs) + columns - 1) // columns)
    image = Image.new("RGB", (columns * cell_width, rows * cell_height), "white")
    draw = ImageDraw.Draw(image)
    maximum = (1 << bpp) - 1
    for index, pixels in enumerate(glyphs):
        x = (index % columns) * cell_width
        y = (index // columns) * cell_height
        token = descriptor["first_code"] + index
        draw.text((x + 2 * scale, y), f"{token:03X}", fill="black")
        glyph = Image.new("RGB", (width, height), "white")
        glyph.putdata([
            (shade, shade, shade)
            for value in pixels
            for shade in [255 - value * 255 // maximum]
        ])
        glyph = glyph.resize((width * scale, height * scale), Image.Resampling.NEAREST)
        image.paste(glyph, (x + 2 * scale, y + 4 * scale))
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)


def extract_descriptor(data: bytes, descriptor: dict[str, int],
                       mapping: dict[int, str], output: Path, scale: int) -> dict[str, object]:
    runtime = descriptor["bitmap_runtime"]
    file_start = runtime - BASE
    end_runtime = descriptor["aux1"]
    glyph_bits = descriptor["width"] * descriptor["height"] * descriptor["bpp"]
    result: dict[str, object] = {"descriptor": descriptor, "status": "unbounded"}
    if end_runtime <= runtime:
        return result
    file_end = end_runtime - BASE
    if file_start < 0 or file_end > len(data) or file_end <= file_start:
        result["status"] = "invalid-boundary"
        return result
    total_bits = (file_end - file_start) * 8
    count, remainder = divmod(total_bits, glyph_bits)
    if count <= 0:
        result["status"] = "empty"
        return result

    glyphs: list[list[int]] = []
    records: list[dict[str, object]] = []
    for index in range(count):
        pixels = packed_pixels(data, file_start, index * glyph_bits, glyph_bits // descriptor["bpp"], descriptor["bpp"])
        glyphs.append(pixels)
        token = descriptor["first_code"] + index
        absolute_bit = file_start * 8 + index * glyph_bits
        records.append({
            "slot": index,
            "token": token,
            "char": mapping.get(token, ""),
            "file_offset": absolute_bit // 8,
            "runtime_address": BASE + absolute_bit // 8,
            "bit_offset": absolute_bit % 8,
            "pixels": pixels,
        })

    font_dir = output / f"font-{descriptor['index']:02d}"
    font_dir.mkdir(parents=True, exist_ok=True)
    render_sheet(glyphs, descriptor, font_dir / "glyph-sheet.png", scale)
    with (font_dir / "glyphs.csv").open("w", encoding="utf-8", newline="") as handle:
        fields = ["slot", "token", "char", "file_offset", "runtime_address", "bit_offset"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for record in records:
            row = {field: record[field] for field in fields}
            row["token"] = f"0x{int(record['token']):03X}"
            writer.writerow(row)
    (font_dir / "glyphs.json").write_text(
        json.dumps({"descriptor": descriptor, "records": records}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result.update({
        "status": "extracted",
        "file_start": file_start,
        "file_end": file_end,
        "glyph_count": count,
        "last_token": descriptor["first_code"] + count - 1,
        "padding_bits": remainder,
        "output": str(font_dir),
    })
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
                        default=ROOT / "work/extracted/original/D_SAVIOR/PROGRAM.004")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--map", type=Path)
    parser.add_argument("--scale", type=int, default=4)
    args = parser.parse_args()
    if args.scale < 1:
        raise SystemExit("--scale must be positive")
    output_path = args.output.resolve()
    proofread_path = PROOFREAD_DIR.resolve()
    if output_path == proofread_path or proofread_path in output_path.parents:
        raise SystemExit(
            "refusing to write generated font data into work/fonts/proofread; "
            "that directory is a manually proofread read-only reference"
        )
    data = args.source.read_bytes()
    mapping = load_map(args.map)
    if output_path.exists() and (not output_path.is_dir() or any(output_path.iterdir())):
        raise SystemExit(f"output must be new or empty: {output_path}")
    args.output.mkdir(parents=True, exist_ok=True)
    descriptors = read_descriptors(data)
    results = [extract_descriptor(data, descriptor, mapping, args.output, args.scale)
               for descriptor in descriptors]
    (args.output / "manifest.json").write_text(
        json.dumps({"source": str(args.source), "base": BASE,
                    "descriptor_offset": DESCRIPTORS, "fonts": results},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
