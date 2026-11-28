#!/usr/bin/env python3
"""Rewrite the length-prefixed PROGRAM.004 name selector table.

The editable input uses the same line format as PROGRAM.5xx catalogs. The
first 64 records are character/name entries; selectors 64-227 are item and
equipment labels. The second catalog is optional for backwards compatibility.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROGRAM004_BASE = 0x00292000
NAME_TABLE_START = 0x002BA38F - PROGRAM004_BASE
NAME_TABLE_END = 0x002BAEB9 - PROGRAM004_BASE
NAME_RECORD_COUNT = 228
NAME_TRANSLATION_COUNT = 64
LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)
MARKER_RE = re.compile(r"<0x([0-9A-Fa-f]{1,3})>")
SPECIAL_MARKER_RE = re.compile(r"<END>")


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


def load_records(data: bytes) -> list[dict[str, int | bytes]]:
    records: list[dict[str, int | bytes]] = []
    cursor = NAME_TABLE_START
    for selector in range(NAME_RECORD_COUNT):
        if cursor >= NAME_TABLE_END:
            raise ValueError("PROGRAM.004 name table ended before 228 records")
        length = data[cursor]
        end = cursor + 1 + length
        if end > NAME_TABLE_END:
            raise ValueError(f"name record {selector} exceeds table boundary")
        records.append({
            "selector": selector,
            "file_offset": cursor,
            "length": length,
            "raw": bytes(data[cursor:end]),
        })
        cursor = end
    if cursor != NAME_TABLE_END:
        raise ValueError(
            f"name table record boundary is 0x{cursor:06X}, "
            f"expected 0x{NAME_TABLE_END:06X}"
        )
    return records


def encode_tokens(tokens: list[int]) -> bytes:
    bits = "".join(f"{token:010b}" for token in tokens)
    if not bits:
        raise ValueError("name translation cannot be empty")
    padded = bits + "0" * ((8 - len(bits) % 8) % 8)
    return bytes(int(padded[index:index + 8], 2)
                 for index in range(0, len(padded), 8))


def encode_text(text: str, glyphs: dict[str, int]) -> list[int]:
    tokens: list[int] = []
    position = 0
    marker_re = re.compile(r"<0x([0-9A-Fa-f]{1,3})>|<END>")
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
            if escaped == "\\n":
                tokens.append(0x00)
                index += 2
                continue
            if escaped == "\\t":
                tokens.append(0x09)
                index += 2
                continue
        direct = glyphs.get(char)
        if direct is not None:
            tokens.append(direct)
            index += 1
            continue
        normalized = unicodedata.normalize("NFD", char)
        if len(normalized) == 2 and normalized[1] in ("\u3099", "\u309A"):
            base = glyphs.get(normalized[0])
            if base is not None:
                tokens.extend((0x09A, base))
                index += 1
                continue
        raise ValueError(f"no glyph token for character {char!r}")
    return tokens


def rewrite_name_table(
        data: bytes | bytearray, translation: Path,
        items_translation: Path | None, glyphs: dict[str, int],
        metadata: Path | None = None) -> tuple[bytes, dict[str, int]]:
    """Apply both name catalogs using the original table's 10-bit packing."""
    mutable = bytearray(data)
    if len(mutable) < NAME_TABLE_END:
        raise ValueError("PROGRAM.004 is shorter than the name table")
    if metadata is not None and metadata.is_file():
        metadata_value = json.loads(metadata.read_text(encoding="utf-8"))
        if metadata_value.get("record_count", 0) < NAME_RECORD_COUNT:
            raise ValueError("name metadata does not contain all 228 records")
    records = load_records(mutable)
    translations = read_translations(translation, 0, NAME_TRANSLATION_COUNT)
    if items_translation is not None:
        translations.update(
            read_translations(items_translation, NAME_TRANSLATION_COUNT,
                              NAME_RECORD_COUNT)
        )

    rebuilt = bytearray()
    changed = 0
    for record in records:
        selector = int(record["selector"])
        raw = bytes(record["raw"])
        replacement = translations.get(selector)
        if replacement is None:
            rebuilt.extend(raw)
            continue
        file_offset, source_length, text = replacement
        if (file_offset != int(record["file_offset"]) or
                source_length != int(record["length"])):
            raise ValueError(
                f"selector {selector} does not match PROGRAM.004 "
                f"(text offset=0x{file_offset:05X}, len={source_length}; "
                f"actual offset=0x{int(record['file_offset']):05X}, "
                f"len={int(record['length'])})"
            )
        payload = encode_tokens(encode_text(text, glyphs))
        if len(payload) > 0xFF:
            raise ValueError(f"selector {selector} payload exceeds one-byte length")
        replacement_record = bytes([len(payload)]) + payload
        rebuilt.extend(replacement_record)
        if replacement_record != raw:
            changed += 1

    capacity = NAME_TABLE_END - NAME_TABLE_START
    if len(rebuilt) > capacity:
        raise ValueError(
            f"translated name table is {len(rebuilt)} bytes, capacity is {capacity}"
        )
    mutable[NAME_TABLE_START:NAME_TABLE_END] = rebuilt.ljust(capacity, b"\0")
    return bytes(mutable), {
        "records": len(records),
        "translated_records": len(translations),
        "changed_records": changed,
        "table_bytes": len(rebuilt),
        "capacity": capacity,
        "token_bits": 10,
    }


def read_translations(path: Path, selector_start: int,
                      selector_end: int) -> dict[int, tuple[int, int, str]]:
    result: dict[int, tuple[int, int, str]] = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE_RE.match(raw)
        if not match:
            raise ValueError(f"{path}:{line_number}: invalid name catalog line")
        selector = int(match.group(1), 10)
        if not selector_start <= selector < selector_end:
            raise ValueError(
                f"{path}:{line_number}: selector {selector} is outside "
                f"the expected range {selector_start}-{selector_end - 1}"
            )
        columns = raw.split("|", 2)
        if len(columns) == 3:
            translation_text = columns[2][1:] if columns[2].startswith(" ") else columns[2]
            result[selector] = (int(match.group(2), 16), int(match.group(3), 10),
                                translation_text)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program004", type=Path, required=True)
    parser.add_argument("--metadata", type=Path,
                        default=ROOT / "work/text/program004-names.json")
    parser.add_argument("--translation", type=Path, required=True)
    parser.add_argument(
        "--items-translation", type=Path,
        help="optional catalog for selectors 0064-0227",
    )
    parser.add_argument("--glyph-map", type=Path,
                        default=ROOT / "work/build/glyphs-with-cn.csv")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    glyphs = load_glyph_map(args.glyph_map)
    data, report = rewrite_name_table(
        args.program004.read_bytes(), args.translation,
        args.items_translation, glyphs, args.metadata,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(json.dumps({"output": str(args.output), **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
