"""Shared logical-token rendering for exported text catalogs."""
from __future__ import annotations

import csv
import unicodedata
from pathlib import Path


def load_map(path: Path) -> dict[int, str]:
    result: dict[int, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            token_text = (row.get("token") or "").strip()
            char = (row.get("char") or "").rstrip("\t")
            if not token_text or len(char) != 1:
                continue
            try:
                result[int(token_text, 0) & 0xFFFF] = char
            except ValueError:
                continue
    return result

def unknown(token: int) -> str:
    width = 4 if token > 0xFF else 2
    return f"<0x{token:0{width}X}>"

def decode(tokens: list[int], mapping: dict[int, str]) -> tuple[str, list[dict[str, object]]]:
    controls = {
        0x07: ("dialogue_start", ""),
        0x00: ("line_break", "\n"),
        0x20: ("space", " "),
        0x02: ("dialogue_end", "\n"),
    }
    output: list[str] = []
    records: list[dict[str, object]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == 0x9A and index + 1 < len(tokens):
            base_token = tokens[index + 1]
            base = mapping.get(base_token)
            if base is not None:
                char = unicodedata.normalize("NFC", base + "\u3099")
                if len(char) == 1:
                    output.append(char)
                    records.append({
                        "index": index,
                        "tokens": [token, base_token],
                        "char": char,
                        "kind": "dakuten_pair",
                    })
                    index += 2
                    continue
        control = controls.get(token)
        if control is not None:
            kind, char = control
            output.append(char)
            records.append({
                "index": index,
                "token": token,
                "char": char,
                "kind": kind,
            })
        else:
            char = mapping.get(token, unknown(token))
            output.append(char)
            records.append({
                "index": index,
                "token": token,
                "char": char,
                "kind": "glyph" if token in mapping else "unknown",
            })
        index += 1
    return "".join(output), records
