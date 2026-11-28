#!/usr/bin/env python3
"""Rebuild the fixed-layout save/load font and strings in PROGRAM.506.

PROGRAM.506 is unrelated to the PROGRAM.004 codebook.  Its strings contain
big-endian u16 glyph IDs and its font is a fixed 16x16, 4bpp column-major
table.  The builder keeps the original string record sizes and reuses the
existing 221 glyph slots instead of moving the following module data.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


FONT_OFFSET = 0x227E4
FONT_COUNT = 221
FIRST_TOKEN = 0x021
LAST_TOKEN = 0x0FD
WIDTH_OFFSET = 0x29664
KERN_OFFSET = 0x29744
PALETTE_OFFSET = 0x297E4
PALETTE_BYTES = 12
STRINGS_OFFSET = 0x29800
SPACE_TOKEN = 0x020
STRING_END = 0xFFFF
STRING_TERMINATOR = 0x0000
BYTES_PER_GLYPH = 128
GLYPH_WIDTH = 16
GLYPH_HEIGHT = 16
WHITE_INDEX = 2
BLACK_INDEX = 7
MAX_BODY_SHADE_INDEX = 6

# WenQuanYi centers the full-width colon inside its 14px advance.  The
# original token is only 4px wide, which would clip both dots at runtime.
WIDTH_OVERRIDES = {
    "：": GLYPH_WIDTH,
}

# These slots are part of the module's public glyph vocabulary.  The first
# two ranges must keep their token IDs but are redrawn with the CN font. The
# slash and other Latin slots that do not fit the configured CN font's 16x16
# cell at the shared baseline are retained byte-for-byte. Circled-number slots
# are also retained because they are special UI symbols used by the Parallel
# labels.
REDRAW_FIXED_RANGES = ((0x021, 0x02A), (0x099, 0x0D1))
PRESERVE_RAW_RANGES = (
    (0x09A, 0x09A),  # /
    (0x0A7, 0x0A7),  # J
    (0x0B1, 0x0B1),  # T
    (0x0B7, 0x0B7),  # Z
    (0x0BE, 0x0BE),  # g
    (0x0C1, 0x0C1),  # j
    (0x0C7, 0x0C8),  # p/q
    (0x0D0, 0x0D0),  # y
    (0x0D2, 0x0D6),  # circled-number UI symbols
)

LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def in_ranges(value: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(start <= value <= end for start, end in ranges)


def token_text(token: int) -> str:
    return f"0x{token:03X}"


def parse_token(value: str) -> int:
    return int(value.strip(), 0)


def load_proofread_map(path: Path) -> tuple[dict[int, str], dict[int, int]]:
    token_to_char: dict[int, str] = {}
    token_to_width: dict[int, int] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not {"token", "char", "width"}.issubset(reader.fieldnames):
            raise ValueError("PROGRAM.506 proofread map must contain token, char, width")
        for row in reader:
            token_value = (row.get("token") or "").strip()
            char = (row.get("char") or "").rstrip("\t")
            if not token_value and not char:
                continue
            token = parse_token(token_value)
            if not FIRST_TOKEN <= token <= LAST_TOKEN:
                raise ValueError(f"proofread map token is outside 506 range: {token_text(token)}")
            if len(char) != 1:
                raise ValueError(f"proofread map token {token_text(token)} has invalid char {char!r}")
            if token in token_to_char:
                raise ValueError(f"duplicate proofread map token: {token_text(token)}")
            width = int(row["width"])
            if not 0 <= width <= GLYPH_WIDTH:
                raise ValueError(f"invalid width for {token_text(token)}: {width}")
            token_to_char[token] = char
            token_to_width[token] = width
    expected = set(range(FIRST_TOKEN, LAST_TOKEN + 1))
    if set(token_to_char) != expected:
        missing = sorted(expected - set(token_to_char))
        extra = sorted(set(token_to_char) - expected)
        raise ValueError(f"proofread map does not cover 0x021..0x0FD; missing={missing}, extra={extra}")
    return token_to_char, token_to_width


def read_u16(data: bytes | bytearray, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ValueError(f"u16 read outside PROGRAM.506 at 0x{offset:X}")
    return struct.unpack_from(">H", data, offset)[0]


def write_u16(data: bytearray, offset: int, value: int) -> None:
    if not 0 <= value <= 0xFFFF:
        raise ValueError(f"u16 value out of range: {value}")
    struct.pack_into(">H", data, offset, value)


def read_string_records(data: bytes) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    offset = STRINGS_OFFSET
    while True:
        length = read_u16(data, offset)
        if length == STRING_END:
            return records
        if length % 2 or length > 256:
            raise ValueError(f"invalid PROGRAM.506 string length at 0x{offset:X}: {length}")
        end = offset + 2 + length
        if end + 2 > len(data) or read_u16(data, end) != STRING_TERMINATOR:
            raise ValueError(f"PROGRAM.506 string at 0x{offset:X} lacks terminator")
        ids = [value[0] for value in struct.iter_unpack(">H", data[offset + 2:end])]
        if any(value != SPACE_TOKEN and not FIRST_TOKEN <= value <= LAST_TOKEN for value in ids):
            raise ValueError(f"invalid glyph ID in PROGRAM.506 string at 0x{offset:X}")
        records.append({
            "index": len(records),
            "offset": offset,
            "length": length,
            "capacity": length // 2,
            "ids": ids,
        })
        offset = end + 2


def decode_ids(ids: list[int], token_to_char: dict[int, str]) -> str:
    output: list[str] = []
    for token in ids:
        if token == SPACE_TOKEN:
            output.append(" ")
        else:
            try:
                output.append(token_to_char[token])
            except KeyError as error:
                raise ValueError(f"no proofread character for token {token_text(token)}") from error
    return "".join(output)


def parse_translation(path: Path) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE_RE.match(raw)
        if not match:
            raise ValueError(f"{path}:{line_number}: invalid PROGRAM.506 translation line")
        columns = match.group(4).split("|", 1)
        if len(columns) != 2:
            raise ValueError(f"{path}:{line_number}: translation must contain source and target text")
        selector = int(match.group(1))
        if selector in result:
            raise ValueError(f"{path}:{line_number}: duplicate selector {selector}")
        result[selector] = {
            "line": line_number,
            "offset": int(match.group(2), 16),
            "length": int(match.group(3)),
            "source": columns[0],
            "target": columns[1],
        }
    return result


def ordered_unique(value: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for char in value:
        if char not in seen:
            seen.add(char)
            result.append(char)
    return result


def assign_tokens(
        records: list[dict[str, Any]],
        translations: dict[int, dict[str, Any]],
        token_to_char: dict[int, str],
) -> tuple[dict[str, int], dict[int, str], dict[str, int]]:
    target_chars = ordered_unique("".join(
        str(translations[index]["target"])
        for index in sorted(translations)
    ))
    char_tokens: dict[str, int] = {" ": SPACE_TOKEN}
    effective = dict(token_to_char)

    # Prefer the mandated fixed token ranges, then the first original token
    # for existing characters outside those ranges.
    original_tokens: dict[str, list[int]] = {}
    for token in range(FIRST_TOKEN, LAST_TOKEN + 1):
        original_tokens.setdefault(token_to_char[token], []).append(token)
    for char in target_chars:
        candidates = original_tokens.get(char, [])
        if candidates:
            fixed = [token for token in candidates
                     if in_ranges(token, REDRAW_FIXED_RANGES + PRESERVE_RAW_RANGES)]
            char_tokens[char] = min(fixed or candidates)

    reserved_tokens = {
        token for token in range(FIRST_TOKEN, LAST_TOKEN + 1)
        if in_ranges(token, REDRAW_FIXED_RANGES + PRESERVE_RAW_RANGES)
    }
    reserved_tokens.update(char_tokens.values())
    available = [token for token in range(FIRST_TOKEN, LAST_TOKEN + 1)
                 if token not in reserved_tokens]
    assignments: dict[str, int] = {}
    for char in target_chars:
        if char in char_tokens:
            continue
        if not available:
            raise ValueError(
                f"PROGRAM.506 glyph slots exhausted while assigning {char!r}"
            )
        token = available.pop(0)
        char_tokens[char] = token
        effective[token] = char
        assignments[char] = token

    return char_tokens, effective, assignments


def render_glyph(char: str, font: ImageFont.FreeTypeFont,
                 baseline_y: int, threshold: int) -> bytes:
    canvas = Image.new("L", (GLYPH_WIDTH, GLYPH_HEIGHT), 0)
    draw = ImageDraw.Draw(canvas)
    bbox = draw.textbbox((0, baseline_y), char, font=font, anchor="ls")
    if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise ValueError(f"font has no drawable glyph for {char!r}")

    # Keep the requested origin. ImageDraw clips pixels outside the fixed
    # 16x16 canvas instead of translating the glyph into the cell.
    draw.text((0, baseline_y), char, font=font, fill=255, anchor="ls")
    pixels = list(canvas.getdata())
    coverage = [
        [pixels[y * GLYPH_WIDTH + x] for x in range(GLYPH_WIDTH)]
        for y in range(GLYPH_HEIGHT)
    ]
    ink = [
        [coverage[y][x] >= threshold for x in range(GLYPH_WIDTH)]
         for y in range(GLYPH_HEIGHT)
    ]

    # PROGRAM.506 uses palette indices 2..7 for white-to-black. Build a
    # black one-pixel outline around the font face.
    background = [[False] * GLYPH_WIDTH for _ in range(GLYPH_HEIGHT)]
    for y in range(GLYPH_HEIGHT):
        for x in range(GLYPH_WIDTH):
            if not ink[y][x]:
                continue
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < GLYPH_WIDTH and 0 <= ny < GLYPH_HEIGHT:
                        background[ny][nx] = True

    packed = bytearray(BYTES_PER_GLYPH)
    for x in range(GLYPH_WIDTH):
        for y in range(GLYPH_HEIGHT):
            alpha = pixels[y * GLYPH_WIDTH + x]
            if alpha >= threshold:
                # Full coverage is white (index 2); antialiased edge pixels
                # become progressively darker but remain above the black
                # outline so the face stays visually separate.
                value = WHITE_INDEX + round(
                    (255 - alpha) * (MAX_BODY_SHADE_INDEX - WHITE_INDEX) / 255
                )
            elif background[y][x]:
                value = BLACK_INDEX
            else:
                value = 0
            byte_offset = x * 8 + y // 2
            if y % 2 == 0:
                packed[byte_offset] = value << 4
            else:
                packed[byte_offset] |= value
    return bytes(packed)


def write_map(path: Path, effective: dict[int, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["token", "char"])
        for token in range(FIRST_TOKEN, LAST_TOKEN + 1):
            writer.writerow([token_text(token), effective[token]])


def write_assignments(path: Path, assignments: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["char", "token"])
        for char, token in assignments.items():
            writer.writerow([char, token_text(token)])


def rebuild(source: Path, output: Path, translation: Path, proofread_map: Path,
            font_path: Path, map_output: Path | None = None,
            assignments_output: Path | None = None, font_size: int = 16,
            threshold: int = 1, baseline_y: int = 14) -> dict[str, Any]:
    if font_size != 16:
        raise ValueError("PROGRAM.506 requires a 16px font")
    if not 0 <= threshold <= 255:
        raise ValueError("threshold must be between 0 and 255")
    if not source.is_file() or not translation.is_file() or not proofread_map.is_file() or not font_path.is_file():
        raise FileNotFoundError("PROGRAM.506 rebuild input is missing")

    original = source.read_bytes()
    token_to_char, token_to_width = load_proofread_map(proofread_map)
    records = read_string_records(original)
    translations = parse_translation(translation)
    if set(translations) != set(range(len(records))):
        raise ValueError(
            f"PROGRAM.506 translation selectors must be 0..{len(records) - 1}"
        )
    for record in records:
        item = translations[record["index"]]
        if item["offset"] != record["offset"] or item["length"] != record["length"]:
            raise ValueError(
                f"selector {record['index']:04d} metadata does not match source: "
                f"catalog=0x{item['offset']:X}/{item['length']}, "
                f"source=0x{record['offset']:X}/{record['length']}"
            )
        source_text = decode_ids(record["ids"], token_to_char)
        if item["source"] != source_text:
            raise ValueError(
                f"selector {record['index']:04d} source text does not match glyph map: "
                f"{item['source']!r} != {source_text!r}"
            )
        if any(char in "\r\n" for char in item["target"]):
            raise ValueError(f"selector {record['index']:04d} target contains a newline")

    char_tokens, effective_map, assignments = assign_tokens(
        records, translations, token_to_char
    )
    font = ImageFont.truetype(str(font_path), font_size)
    result = bytearray(original)
    rendered_tokens: set[int] = set()
    preserved_raw_tokens: list[int] = []

    redraw_tokens = {
        token for token in range(FIRST_TOKEN, LAST_TOKEN + 1)
        if in_ranges(token, REDRAW_FIXED_RANGES)
        and not in_ranges(token, PRESERVE_RAW_RANGES)
    }
    redraw_tokens.update(
        char_tokens[char] for char in char_tokens
        if char != " " and not in_ranges(
            char_tokens[char], PRESERVE_RAW_RANGES
        )
    )
    for token in sorted(redraw_tokens):
        char = effective_map[token]
        bitmap = render_glyph(char, font, baseline_y, threshold)
        start = FONT_OFFSET + (token - FIRST_TOKEN) * BYTES_PER_GLYPH
        result[start:start + BYTES_PER_GLYPH] = bitmap
        rendered_tokens.add(token)
    for start_token, end_token in PRESERVE_RAW_RANGES:
        preserved_raw_tokens.extend(range(start_token, end_token + 1))

    # Keep the original advances for existing/fixed tokens. New assignments
    # use a full 16-pixel cell so Chinese glyphs cannot be clipped horizontally.
    for char, token in assignments.items():
        result[WIDTH_OFFSET + token - FIRST_TOKEN] = GLYPH_WIDTH

    width_overrides: dict[str, dict[str, Any]] = {}
    for token, char in effective_map.items():
        width = WIDTH_OVERRIDES.get(char)
        if width is None:
            continue
        result[WIDTH_OFFSET + token - FIRST_TOKEN] = width
        width_overrides[char] = {
            "token": token_text(token),
            "width": width,
        }

    compiled_records: list[dict[str, Any]] = []
    for record in records:
        item = translations[record["index"]]
        target_ids: list[int] = []
        for char in item["target"]:
            try:
                target_ids.append(char_tokens[char])
            except KeyError as error:
                raise ValueError(
                    f"selector {record['index']:04d} has no token for {char!r}"
                ) from error
        if len(target_ids) > record["capacity"]:
            raise ValueError(
                f"selector {record['index']:04d} target has {len(target_ids)} glyphs, "
                f"capacity is {record['capacity']}"
            )
        padded = target_ids + [SPACE_TOKEN] * (record["capacity"] - len(target_ids))
        start = record["offset"] + 2
        for index, token in enumerate(padded):
            write_u16(result, start + index * 2, token)
        write_u16(result, start + record["length"], STRING_TERMINATOR)
        compiled_records.append({
            "selector": record["index"],
            "offset": record["offset"],
            "length": record["length"],
            "target_glyphs": len(target_ids),
            "padding_glyphs": len(padded) - len(target_ids),
            "changed": target_ids != record["ids"],
        })

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result)
    if map_output is not None:
        write_map(map_output, effective_map)
    if assignments_output is not None:
        write_assignments(assignments_output, assignments)
    return {
        "format": "dark-savior-program506-rebuild-v1",
        "source": str(source),
        "output": str(output),
        "source_sha256": sha256(original),
        "output_sha256": sha256(bytes(result)),
        "translation": str(translation),
        "proofread_map": str(proofread_map),
        "font": str(font_path),
        "font_size": font_size,
        "threshold": threshold,
        "baseline_y": baseline_y,
        "glyph_format": "16x16 4bpp column-major",
        "glyph_count": FONT_COUNT,
        "redraw_fixed_ranges": [
            [token_text(start), token_text(end)]
            for start, end in REDRAW_FIXED_RANGES
        ],
        "preserve_raw_ranges": [
            [token_text(start), token_text(end)]
            for start, end in PRESERVE_RAW_RANGES
        ],
        "rendered_token_count": len(rendered_tokens),
        "preserved_raw_tokens": [token_text(token) for token in preserved_raw_tokens],
        "new_assignments": {char: token_text(token) for char, token in assignments.items()},
        "new_assignment_count": len(assignments),
        "width_overrides": width_overrides,
        "compiled_records": compiled_records,
        "map_output": str(map_output) if map_output else None,
        "assignments_output": str(assignments_output) if assignments_output else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--translation", type=Path, required=True)
    parser.add_argument("--proofread-map", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--map-output", type=Path)
    parser.add_argument("--assignments-output", type=Path)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--threshold", type=int, default=1)
    parser.add_argument("--baseline-y", type=int, default=14)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = rebuild(
        args.source.resolve(), args.output.resolve(), args.translation.resolve(),
        args.proofread_map.resolve(), args.font.resolve(),
        args.map_output.resolve() if args.map_output else None,
        args.assignments_output.resolve() if args.assignments_output else None,
        args.font_size, args.threshold, args.baseline_y,
    )
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
