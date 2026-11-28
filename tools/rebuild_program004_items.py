#!/usr/bin/env python3
"""Rewrite only the PROGRAM.004 item/equipment selector records."""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

import font_routing


PROGRAM004_BASE = 0x00292000
TABLE_START = 0x002BA38F - PROGRAM004_BASE
TABLE_END = 0x002BAEB9 - PROGRAM004_BASE
RECORD_COUNT = 228
ITEM_START = 64
ITEM_END = 228
BYTE_PRESERVED_SELECTORS = frozenset({227})
LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)


def load_glyph_map(path: Path) -> dict[str, int]:
    result: dict[str, int] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            char = (row.get("char") or "").rstrip("\t")
            token_text = (row.get("token") or "").strip()
            if len(char) != 1 or not token_text:
                continue
            token = int(token_text, 0)
            if 0 <= token <= 0x3FF:
                result.setdefault(char, token)
    return result


def load_records(data: bytes, require_exact_end: bool = False
                 ) -> list[dict[str, int | bytes]]:
    if len(data) < TABLE_END:
        raise ValueError("PROGRAM.004 is shorter than the item table")
    records: list[dict[str, int | bytes]] = []
    cursor = TABLE_START
    for selector in range(RECORD_COUNT):
        if cursor >= TABLE_END:
            raise ValueError(f"item table ended before selector {selector}")
        length = data[cursor]
        end = cursor + 1 + length
        if end > TABLE_END:
            raise ValueError(f"selector {selector} exceeds item table boundary")
        records.append({
            "selector": selector,
            "file_offset": cursor,
            "length": length,
            "raw": bytes(data[cursor:end]),
        })
        cursor = end
    if require_exact_end and cursor != TABLE_END:
        raise ValueError(
            f"item table record boundary is 0x{cursor:06X}, "
            f"expected 0x{TABLE_END:06X}"
        )
    return records


def encode_tokens(tokens: list[int]) -> bytes:
    if not tokens:
        raise ValueError("item translation cannot be empty")
    bits = "".join(f"{token:010b}" for token in tokens)
    padded = bits + "0" * ((8 - len(bits) % 8) % 8)
    return bytes(int(padded[index:index + 8], 2)
                 for index in range(0, len(padded), 8))


def encode_text(text: str, glyphs: dict[str, int]) -> list[int]:
    tokens: list[int] = []
    marker_re = re.compile(r"<0x([0-9A-Fa-f]{1,3})>|<END>")
    position = 0
    for match in marker_re.finditer(text):
        tokens.extend(encode_text(text[position:match.start()], glyphs))
        token = 0x02 if match.group(0) == "<END>" else int(match.group(1), 16)
        if token > 0x3FF:
            raise ValueError(f"token marker outside 10-bit range: {match.group(0)}")
        tokens.append(token)
        position = match.end()

    plain = text[position:]
    index = 0
    while index < len(plain):
        char = plain[index]
        if char == " ":
            tokens.append(0x20)
            index += 1
            continue
        if char == "\\" and index + 1 < len(plain):
            escaped = plain[index:index + 2]
            if escaped == r"\n":
                tokens.append(0x00)
                index += 2
                continue
            if escaped == r"\t":
                tokens.append(0x09)
                index += 2
                continue
        token = glyphs.get(char)
        if token is None:
            raise ValueError(f"no font-01 glyph token for character {char!r}")
        if not 0 <= token <= 0x3FF:
            raise ValueError(f"font-01 glyph token is outside 10-bit range: 0x{token:X}")
        tokens.append(token)
        index += 1
    return tokens


def read_translations(path: Path) -> dict[int, tuple[int, int, str, str]]:
    result: dict[int, tuple[int, int, str, str]] = {}
    for line_number, raw in enumerate(
            path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE_RE.match(raw)
        if not match:
            raise ValueError(f"{path}:{line_number}: invalid item catalog line")
        selector = int(match.group(1), 10)
        if not ITEM_START <= selector < ITEM_END:
            raise ValueError(
                f"{path}:{line_number}: selector {selector} is outside "
                f"the expected range {ITEM_START}-{ITEM_END - 1}"
            )
        columns = raw.split("|", 2)
        if len(columns) != 3:
            continue
        source = columns[1][1:] if columns[1].startswith(" ") else columns[1]
        target = columns[2][1:] if columns[2].startswith(" ") else columns[2]
        result[selector] = (
            int(match.group(2), 16), int(match.group(3), 10), source, target
        )
    return result


def rewrite_item_table(
        data: bytes | bytearray, source_data: bytes, translation: Path,
        glyphs: dict[str, int], metadata: Path | None = None,
        font00_glyphs: dict[str, int] | None = None,
        shared_glyphs: dict[str, int] | None = None
        ) -> tuple[bytes, dict[str, int]]:
    mutable = bytearray(data)
    current_records = load_records(mutable)
    original_records = load_records(source_data, require_exact_end=True)
    if metadata is not None and metadata.is_file():
        metadata_value = json.loads(metadata.read_text(encoding="utf-8"))
        if metadata_value.get("record_count", 0) < RECORD_COUNT:
            raise ValueError("item metadata does not contain all 228 records")

    translations = read_translations(translation)
    rebuilt = bytearray()
    changed = 0
    translated = 0
    font00_records = 0
    shared_records = 0
    for record in current_records:
        selector = int(record["selector"])
        raw = bytes(record["raw"])
        replacement = translations.get(selector)
        if replacement is None:
            rebuilt.extend(raw)
            continue

        file_offset, source_length, source_text, target_text = replacement
        original = original_records[selector]
        if (file_offset != int(original["file_offset"]) or
                source_length != int(original["length"])):
            raise ValueError(
                f"selector {selector} does not match original PROGRAM.004 "
                f"(text offset=0x{file_offset:05X}, len={source_length}; "
                f"actual offset=0x{int(original['file_offset']):05X}, "
                f"len={int(original['length'])})"
            )
        if selector in BYTE_PRESERVED_SELECTORS:
            # Editable catalogs can spell the same control stream with an
            # explicit token marker. The byte-preserved record still always
            # comes from the original table.
            rebuilt.extend(bytes(original["raw"]))
            continue
        if target_text == source_text:
            rebuilt.extend(raw)
            continue
        record_glyphs = glyphs
        if (shared_glyphs is not None and
                font_routing.selector_uses_shared_font(translation, selector)):
            record_glyphs = shared_glyphs
            shared_records += 1
        elif (font00_glyphs is not None and
                font_routing.selector_uses_font00(translation, selector)):
            record_glyphs = font00_glyphs
            font00_records += 1
        payload = encode_tokens(encode_text(target_text, record_glyphs))
        if len(payload) > 0xFF:
            raise ValueError(f"selector {selector} payload exceeds one-byte length")
        replacement_record = bytes([len(payload)]) + payload
        rebuilt.extend(replacement_record)
        translated += 1
        if replacement_record != raw:
            changed += 1

    capacity = TABLE_END - TABLE_START
    if len(rebuilt) > capacity:
        raise ValueError(
            f"translated item table is {len(rebuilt)} bytes, capacity is {capacity}"
        )
    mutable[TABLE_START:TABLE_END] = rebuilt.ljust(capacity, b"\0")
    return bytes(mutable), {
        "records": RECORD_COUNT,
        "translated_records": translated,
        "changed_records": changed,
        "table_bytes": len(rebuilt),
        "capacity": capacity,
        "token_bits": 10,
        "font": "font-01",
        "font00_selectors": sorted(
            selector for selector in range(ITEM_START, ITEM_END)
            if font_routing.selector_uses_font00(translation, selector)
        ),
        "font00_translated_records": font00_records,
        "shared_selectors": sorted(
            selector for selector in range(ITEM_START, ITEM_END)
            if font_routing.selector_uses_shared_font(translation, selector)
        ),
        "shared_translated_records": shared_records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program004", type=Path, required=True)
    parser.add_argument("--source-program004", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--translation", type=Path, required=True)
    parser.add_argument("--glyph-map", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    source_path = args.source_program004 or args.program004
    glyphs = load_glyph_map(args.glyph_map)
    data, report = rewrite_item_table(
        args.program004.read_bytes(), source_path.read_bytes(),
        args.translation, glyphs, args.metadata,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(json.dumps({"output": str(args.output), **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
