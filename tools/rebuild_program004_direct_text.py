#!/usr/bin/env python3
"""Write PROGRAM.004 fixed-address font-00 strings."""
from __future__ import annotations

import re
import csv
from pathlib import Path

ENTRIES = (
    ("yes", 0x28EB0, 6, "はい", (0x0044, 0x002C)),
    ("no", 0x28EB6, 8, "いいえ", (0x002C, 0x002C, 0x002E)),
    ("opening_quote", 0x28EBE, 6, "「", (0x00A2,)),
)
ROW_RE = re.compile(r"^\[([a-z_]+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$")


def load_glyph_map(path: Path) -> dict[str, int]:
    glyphs = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            char = (row.get("char") or "").rstrip("\t")
            token = (row.get("token") or "").strip()
            if len(char) == 1 and token:
                glyphs.setdefault(char, int(token, 0))
    return glyphs


def read_rows(path: Path) -> dict[str, tuple[int, int, str, str | None]]:
    rows = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = ROW_RE.match(line)
        if not match:
            raise ValueError(f"{path}:{number}: invalid direct-text row")
        columns = line.split("|", 2)
        rows[match.group(1)] = (
            int(match.group(2), 16), int(match.group(3)), columns[1].lstrip(),
            columns[2].lstrip() if len(columns) == 3 else None,
        )
    if rows.keys() != {item[0] for item in ENTRIES}:
        raise ValueError(f"{path}: expected the three direct-text rows")
    return rows


def rewrite(data: bytes, source: bytes, catalog: Path, translation: Path,
            glyphs: dict[str, int]) -> tuple[bytes, dict[str, object]]:
    if source[0x28EAF] != 9:
        raise ValueError("expected the overlapping selector-227 length byte 09")
    sources, targets = read_rows(catalog), read_rows(translation)
    output, report = bytearray(data), []
    for key, offset, capacity, text, source_codes in ENTRIES:
        expected = (offset, capacity, text)
        if sources[key][:3] != expected or targets[key][:3] != expected:
            raise ValueError(f"source/offset mismatch for direct text {key}")
        target = targets[key][3]
        if not target or (sources[key][3] and sources[key][3] != target):
            raise ValueError(f"missing or mismatched translation for {key}")
        source_bytes = b"".join(code.to_bytes(2, "big") for code in source_codes)
        source_used = len(source_bytes) + 2
        if (source[offset:offset + len(source_bytes)] != source_bytes or
                source[offset + len(source_bytes):offset + source_used] != b"\xFF\xFF"):
            raise ValueError(f"unexpected source text at 0x{offset:05X}")
        encoded = bytearray()
        codes = []
        for char in target:
            code = glyphs.get(char)
            if code is None or not 0 <= code < 0xFFFF:
                raise ValueError(f"missing font-00 token for {char!r}")
            codes.append(code)
            encoded.extend(code.to_bytes(2, "big"))
        encoded.extend(b"\xFF\xFF")
        if len(encoded) > capacity:
            raise ValueError(f"{key} translation exceeds its {capacity}-byte slot")
        output[offset:offset + capacity] = encoded + b"\xFF" * (capacity - len(encoded))
        check = []
        cursor = offset
        while cursor + 1 < offset + capacity:
            code = int.from_bytes(output[cursor:cursor + 2], "big")
            if code == 0xFFFF:
                break
            check.append(code)
            cursor += 2
        if check != codes or output[cursor:cursor + 2] != b"\xFF\xFF":
            raise ValueError(f"font-00 direct-text verification failed for {key}")
        report.append({"key": key, "offset": f"0x{offset:05X}", "text": target,
                       "tokens": [f"0x{code:03X}" for code in codes]})
    return bytes(output), {"strings": report}
