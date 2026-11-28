"""Confirmed script-word references; does not emulate scene control flow."""
from __future__ import annotations

import struct
from typing import Any


def parse_raw_references(data: bytes, start: int, end: int) -> list[dict[str, Any]]:
    """Return ordinary script words, skipping confirmed command parameters.

    Command ``0x18`` has one parameter word.  Commands ``0x02`` and ``0x03``
    have a tested condition index and a relative skip word.  Other command types are
    one-word records; their runtime effects are intentionally left untouched.
    """
    end = min(len(data), end) & ~1
    if start < 0 or start >= end:
        raise ValueError("PROGRAM.507 range is empty or outside the file")
    refs: list[dict[str, Any]] = []
    # The first argument of conditional commands is also observed as a
    # selector at runtime (the first captured sentence uses 0x2002/0x408E).
    # Keep it as a candidate event instead of pretending the branch is always
    # taken.
    offset = start & ~1
    while offset < end:
        word = struct.unpack_from(">H", data, offset)[0]
        if (word & 0x3000) == 0x2000:
            command = word & 0xFF
            extra_words = {0x18: 1, 0x02: 2, 0x03: 2}.get(command, 0)
            if command in (0x02, 0x03) and offset + 2 < end:
                argument = struct.unpack_from(">H", data, offset + 2)[0]
                refs.append({
                    "offset": offset + 2,
                    "offset_hex": f"0x{offset + 2:04X}",
                    "word": argument,
                    "word_hex": f"0x{argument:04X}",
                    "flags": (argument >> 12) & 0xF,
                    "key": argument & 0xFF,
                    "key_hex": f"0x{argument & 0xFF:02X}",
                    "role": "conditional_arg0",
                    "parent_offset_hex": f"0x{offset:04X}",
                    "command_hex": f"0x{command:02X}",
                })
            offset += 2 * (1 + extra_words)
            continue
        if word & 0x3000:
            offset += 2
            continue
        refs.append({
            "offset": offset,
            "offset_hex": f"0x{offset:04X}",
            "word": word,
            "word_hex": f"0x{word:04X}",
            "flags": (word >> 12) & 0xF,
            "key": word & 0xFF,
            "key_hex": f"0x{word & 0xFF:02X}",
            "role": "raw",
        })
        offset += 2
    return refs
