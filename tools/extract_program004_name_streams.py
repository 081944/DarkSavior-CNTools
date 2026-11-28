#!/usr/bin/env python3
"""Extract the length-prefixed selector table used by the name-control path.

The runtime helper receives the table base at 0x002BA38C.  The first three
bytes are a small table prefix; records then start at 0x002BA38F and have the
form ``length`` followed by ``length`` bytes containing 10-bit logical tokens.
The selector is an ordinal, so the runtime walks the preceding length bytes
to find the selected record.  This tool mirrors that walk and keeps both the
record boundary and decoded token stream visible for runtime verification.
"""
from __future__ import annotations

import argparse
import csv
import json
import unicodedata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROGRAM004_BASE = 0x00292000
NAME_BASE = 0x002BA38C
NAME_PREFIX_SIZE = 3
# The final length-prefixed record ends at 0x002BAEB9.  The 11 bytes that
# follow are the name-table terminator/padding before the dialogue codebook.
NAME_TABLE_END = 0x002BAEB9
TOKEN_BITS = 10
NAME_SELECTOR_END = 64


def load_map(path: Path) -> dict[int, str]:
    result: dict[int, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                token = int((row.get("token") or "").strip(), 0)
            except ValueError:
                continue
            char = (row.get("char") or "").rstrip("\t")
            if len(char) == 1:
                result[token & 0xFFFF] = char
    return result


def read_tokens(data: bytes, start: int, count: int) -> list[int]:
    bits = "".join(f"{value:08b}" for value in data[start:])
    return [int(bits[index:index + TOKEN_BITS], 2)
            for index in range(0, min(len(bits), count * TOKEN_BITS), TOKEN_BITS)
            if len(bits[index:index + TOKEN_BITS]) == TOKEN_BITS]


def render(tokens: list[int], mapping: dict[int, str]) -> str:
    output: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == 0x9A and index + 1 < len(tokens):
            base = mapping.get(tokens[index + 1])
            if base:
                combined = unicodedata.normalize("NFC", base + "\u3099")
                if len(combined) == 1:
                    output.append(combined)
                    index += 2
                    continue
        if token == 0x00:
            output.append("\n")
        elif token == 0x20:
            output.append(" ")
        elif token == 0x02:
            output.append("<END>")
        elif token == 0x07:
            output.append("<START>")
        elif token == 0x9A:
            output.append("<DAKUTEN>")
        else:
            output.append(mapping.get(token, f"<0x{token:03X}>"))
        index += 1
    return "".join(output)


def write_text_catalog(path: Path, records: list[dict[str, object]], title: str) -> None:
    lines = [
        f"# {title}",
        "# [selector] @0xFILE_OFFSET len=N | text (use \\n for token 0x00)",
        "# The JSON output retains the corresponding runtime offset and token stream.",
    ]
    for item in records:
        selector = item.get("selector")
        selector_text = (f"{int(selector):04d}"
                         if selector is not None else "????")
        text = str(item["text"]).replace("\r", "\\r").replace("\n", "\\n")
        lines.append(
            f"[{selector_text}] @0x{int(item['file_offset'], 16):05X} "
            f"len={item['length']} | {text}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def extract_record(data: bytes, offset: int, count: int | None,
                   mapping: dict[int, str], selector: int | None = None) -> dict[str, object]:
    file_offset = offset - PROGRAM004_BASE
    if file_offset < 0 or file_offset >= len(data):
        raise ValueError(f"name offset 0x{offset:08X} is outside PROGRAM.004")
    length = data[file_offset]
    payload_start = file_offset + 1
    payload_end = payload_start + length
    if payload_end > len(data):
        raise ValueError(
            f"name record at 0x{offset:08X} exceeds PROGRAM.004 "
            f"(length={length})"
        )
    # Ten bits form one logical token.  The runtime derives this from the
    # length byte, but callers may override it while validating a partial
    # runtime trace.
    derived_count = (length * 8) // TOKEN_BITS
    requested = derived_count if count is None else count
    payload = data[payload_start:payload_end]
    tokens = read_tokens(payload, 0, requested)
    return {
        "runtime_offset": f"0x{offset:08X}",
        "file_offset": f"0x{file_offset:06X}",
        "selector": selector,
        "length": length,
        "length_hex": f"0x{length:02X}",
        "payload_hex": payload.hex().upper(),
        "payload_runtime": f"0x{offset + 1:08X}",
        "token_count_requested": requested,
        "token_count_derived": derived_count,
        "tokens": tokens,
        "tokens_hex": " ".join(f"0x{token:03X}" for token in tokens),
        "text": render(tokens, mapping),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program004", type=Path, required=True)
    parser.add_argument(
        "--offset", type=lambda value: int(value, 0), action="append",
        help="explicit record start address(es), including the length byte",
    )
    parser.add_argument(
        "--offset-start", type=lambda value: int(value, 0),
        default=NAME_BASE + NAME_PREFIX_SIZE,
    )
    parser.add_argument("--offset-end", type=lambda value: int(value, 0),
                        default=NAME_TABLE_END)
    parser.add_argument("--max-records", type=int,
                        help="limit sequential records (useful for name-only output)")
    parser.add_argument("--token-count", type=int,
                        help="override the length-derived token count")
    parser.add_argument("--proofread-map", type=Path,
                        default=ROOT / "work/fonts/proofread/font-00/glyphs.csv")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--text-output", type=Path,
                        help="optional UTF-8 selector/text listing")
    parser.add_argument("--names-text-output", type=Path,
                        help="optional UTF-8 listing for selectors 0000-0063")
    parser.add_argument("--items-text-output", type=Path,
                        help="optional UTF-8 listing for selectors 0064-0226")
    args = parser.parse_args()

    if not args.proofread_map.is_file():
        parser.error(f"--proofread-map not found: {args.proofread_map}")

    data = args.program004.read_bytes()
    mapping = load_map(args.proofread_map)
    if args.offset:
        records = [extract_record(data, offset, args.token_count, mapping)
                   for offset in args.offset]
    else:
        end = min(args.offset_end, PROGRAM004_BASE + len(data))
        cursor = args.offset_start
        records = []
        selector = 0
        while cursor < end:
            item = extract_record(data, cursor, args.token_count, mapping, selector)
            records.append(item)
            selector += 1
            cursor += 1 + int(item["length"])
            if args.max_records is not None and len(records) >= args.max_records:
                break
        if cursor > end:
            raise ValueError(
                f"name record table crossed requested end 0x{end:08X} "
                f"at 0x{cursor:08X}"
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "program004": str(args.program004),
        "name_base": f"0x{NAME_BASE:08X}",
        "prefix_size": NAME_PREFIX_SIZE,
        "record_start": f"0x{args.offset_start:08X}",
        "table_end": f"0x{args.offset_end:08X}",
        "token_bits": TOKEN_BITS,
        "record_count": len(records),
        "records": records,
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    if args.text_output:
        write_text_catalog(args.text_output, records,
                           "PROGRAM.004 name/control selector table")
    if args.names_text_output:
        write_text_catalog(
            args.names_text_output,
            [item for item in records
             if item.get("selector") is None or int(item["selector"]) < NAME_SELECTOR_END],
            "PROGRAM.004 character/name selector table",
        )
    if args.items_text_output:
        write_text_catalog(
            args.items_text_output,
            [item for item in records
             if item.get("selector") is not None
             and NAME_SELECTOR_END <= int(item["selector"]) < 227],
            "PROGRAM.004 item/equipment selector table",
        )
    result = {"records": len(records), "output": str(args.output)}
    if args.text_output:
        result["text_output"] = str(args.text_output)
    if args.names_text_output:
        result["names_text_output"] = str(args.names_text_output)
    if args.items_text_output:
        result["items_text_output"] = str(args.items_text_output)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
