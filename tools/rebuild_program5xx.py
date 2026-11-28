#!/usr/bin/env python3
"""Extract, compile, verify, and rebuild Dark Savior PROGRAM.5xx record tables.

The logical values are ten-bit tokens, while PROGRAM.004 supplies their
variable-length state tree. This module never assumes that a token is encoded
as ten bits. It keeps PROGRAM.5xx headers and unknown regions untouched, and
rewrites the verified length-prefixed record area. For PROGRAM.507/.508/.509/
.517 this includes every verified length-prefixed record through the file's
record boundary; absolute pointers and the file boundary pointer are relocated
when encoded records change size.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import re
import struct
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

PROGRAM004_BASE = 0x00292000
PROGRAM004_TABLE = 0x002BAEC4
PROGRAM5_BASE = 0x002C0000
PROGRAM507_VM_BASE = 0x0AB2
PROGRAM507_DIALOGUE_START = 0x0D60
PROGRAM507_DICTIONARY_START = 0x1F7C
RECORD_LAYOUTS = {
    # The pointer fields and final-byte behavior are file-specific. These
    # layouts were verified against each original resource with the same
    # PROGRAM.004 variable-length decoder.
    "PROGRAM.507": {"pointer_offset": 0x30, "trailing_boundary_byte": True},
    "PROGRAM.508": {"pointer_offset": 0x34, "trailing_boundary_byte": True},
    "PROGRAM.509": {"pointer_offset": 0x34, "trailing_boundary_byte": True},
    "PROGRAM.517": {"pointer_offset": 0x34, "trailing_boundary_byte": False},
}
RESOURCE_IDS = {
    "PROGRAM.507": 0x01000000,
    "PROGRAM.508": 0x02000000,
    "PROGRAM.509": 0x03000000,
    "PROGRAM.517": 0x04000000,
}
RECORD_LAYOUTS_BY_RESOURCE_ID = {
    RESOURCE_IDS[name]: layout for name, layout in RECORD_LAYOUTS.items()
}
# The fields in the resource header are the only verified absolute-pointer
# fields before the selector/record area.  The bytes between the header and
# that area contain VM code and packed tables; scanning arbitrary 32-bit
# windows there turns adjacent 16-bit instructions such as ``0x002C 0x2F04``
# into false pointers.
RESOURCE_HEADER_POINTER_OFFSETS = frozenset({0x2C, 0x30, 0x34, 0x38})
STATE_COUNT = 0x30B
EXTENDED_STATE_COUNT = 0x400
TERMINATOR = 0x30A
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NAME_TRANSLATION = REPO_ROOT / "work" / "translation" / "program004-names.txt"
CONTROL_TOKENS = {0x00, 0x02, 0x07, 0x20, 0x9A}
# These runtime controls consume one following token as a parameter. Keep each
# pair together when exporting and compiling translated text; treating one as
# a standalone marker makes the next glyph get consumed as its parameter.
PARAMETERIZED_TOKENS = frozenset({0x03, 0x09})
# 0x10 is a standalone runtime replacement control. In the exchange strings,
# the following 0x00 is an ordinary newline from the original script.
# 0x9A is the Japanese dakuten/voicing marker. It is meaningful when the
# following token is a Japanese kana, but it is optional after translating to
# Chinese. The remaining controls affect layout or dialogue flow and must be
# preserved when preserve_controls is enabled.
FLOW_CONTROL_TOKENS = CONTROL_TOKENS - {0x9A}
GLYPH_FIRST = 0x021
GLYPH_LAST = 0x309
EXTENDED_GLYPH_FIRST = TERMINATOR + 1
EXTENDED_GLYPH_LAST = 0x3FF
TOKEN_MARKER_RE = re.compile(r"<0[xX]([0-9A-Fa-f]{1,4})>")
NAME_MARKER_RE = re.compile(
    r"<NAME:0[xX]([0-9A-Fa-f]{1,2}):([^<>\r\n]*)>"
)
EDITABLE_MARKER_RE = re.compile(
    r"<NAME:0[xX][0-9A-Fa-f]{1,2}:[^<>\r\n]*>|"
    r"<0[xX][0-9A-Fa-f]{1,4}>"
)
AUTO_GLYPH_RE = re.compile(
    r"[\u2000-\u206f\u2e80-\u2eff\u3000-\u303f\u3400-\u9fff"
    r"\ufe30-\ufe4f\uff00-\uffef]"
)
CANDIDATE_LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)


def load_token_decoder() -> Any:
    path = Path(__file__).with_name("dialogue_tokens.py")
    spec = importlib.util.spec_from_file_location("dialogue_tokens", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_reference_parser() -> Any:
    path = Path(__file__).resolve().parent / "program_script_references.py"
    spec = importlib.util.spec_from_file_location("program507_references", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Program004Image:
    def __init__(self, data: bytes, base: int = PROGRAM004_BASE):
        self.data = data
        self.base = base

    def offset(self, address: int, size: int = 1) -> int:
        offset = address - self.base
        if offset < 0 or offset + size > len(self.data):
            raise ValueError(
                f"PROGRAM.004 address 0x{address:08X} is outside "
                f"0x{self.base:08X}-0x{self.base + len(self.data):08X}"
            )
        return offset

    def u8(self, address: int) -> int:
        return self.data[self.offset(address)]

    def s16(self, address: int) -> int:
        return struct.unpack_from(">h", self.data, self.offset(address, 2))[0]


class Resource:
    def __init__(self, data: bytes, base: int = PROGRAM5_BASE,
                 record_count: int | None = None,
                 record_end: int | None = None,
                 trailing_boundary_byte: bool = False):
        self.data = data
        self.base = base
        if len(data) < 0x0C:
            raise ValueError("PROGRAM.5xx resource is too small")
        self.resource_id = struct.unpack_from(">I", data, 0)[0]
        self.selector_address = struct.unpack_from(">I", data, 4)[0]
        self.selector_offset = self.selector_address - base
        if not 0 <= self.selector_offset < len(data):
            raise ValueError(
                f"selector address 0x{self.selector_address:08X} is outside resource"
            )
        self.table_header_size = struct.unpack_from(">H", data, self.selector_offset)[0]
        self.data_start = self.selector_offset + self.table_header_size
        if self.table_header_size < 2 or self.data_start >= len(data):
            raise ValueError("invalid selector table header size")
        self.entries: list[dict[str, Any]] = []
        cursor = self.data_start
        if record_end is not None:
            if not self.data_start < record_end <= len(data):
                raise ValueError(
                    f"invalid extended record range 0x{self.data_start:X}-"
                    f"0x{record_end:X}"
                )
            key = 0
            while cursor < record_end:
                if trailing_boundary_byte and cursor == record_end - 1:
                    break
                length_limit = record_end
                if cursor >= length_limit:
                    break
                length = data[cursor]
                payload_start = cursor + 1
                payload_end = payload_start + length
                if payload_end > length_limit:
                    raise ValueError(
                        f"record 0x{key:03X} crosses record boundary"
                    )
                self.entries.append({
                    "key": key,
                    "length_offset": cursor,
                    "payload_offset": payload_start,
                    "payload_end": payload_end,
                    "length": length,
                    "payload": data[payload_start:payload_end],
                })
                cursor = payload_end
                key += 1
            if trailing_boundary_byte:
                if cursor != record_end - 1:
                    raise ValueError(
                        f"records end at 0x{cursor:04X}; expected "
                        f"boundary byte at 0x{record_end - 1:04X}"
                    )
                self.boundary_byte_at_end = data[cursor]
            elif cursor != record_end:
                raise ValueError(
                    f"records end at 0x{cursor:04X}; expected "
                    f"0x{record_end:04X}"
                )
            self.record_count = len(self.entries)
        else:
            if record_count is None or record_count < 1:
                raise ValueError(
                    "a complete record boundary or an explicit record_count is required"
                )
            self.record_count = record_count
            for key in range(record_count):
                if cursor >= len(data):
                    raise ValueError(f"selector 0x{key:02X} has no length byte")
                length = data[cursor]
                payload_start = cursor + 1
                payload_end = payload_start + length
                if payload_end > len(data):
                    raise ValueError(f"selector 0x{key:02X} exceeds resource")
                self.entries.append({
                    "key": key,
                    "length_offset": cursor,
                    "payload_offset": payload_start,
                    "payload_end": payload_end,
                    "length": length,
                    "payload": data[payload_start:payload_end],
                })
                cursor = payload_end
        self.record_end = record_end
        if not hasattr(self, "boundary_byte_at_end"):
            self.boundary_byte_at_end = None
        self.data_end = cursor
        self.tail_size = len(data) - cursor

    def header_words(self) -> list[int]:
        return [struct.unpack_from(">I", self.data, offset)[0]
                for offset in range(0, min(0x40, len(self.data)), 4)]


def resource_layout(path: Path | str) -> dict[str, Any] | None:
    """Return the verified complete-record layout for a PROGRAM.5xx path."""
    return RECORD_LAYOUTS.get(Path(path).name.upper())


def resource_for_path(path: Path | str, data: bytes) -> Resource:
    """Parse every verified length-prefixed record for a known resource."""
    layout = resource_layout(path)
    if layout is None:
        raise ValueError(
            f"unsupported PROGRAM.5xx resource layout: {Path(path).name}"
        )
    pointer_offset = int(layout["pointer_offset"])
    if pointer_offset + 4 > len(data):
        raise ValueError(f"{Path(path).name} is missing record boundary pointer")
    record_end = _u32(data, pointer_offset) - PROGRAM5_BASE
    return Resource(
        data,
        record_count=None,
        record_end=record_end,
        trailing_boundary_byte=bool(layout["trailing_boundary_byte"]),
    )

def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _put_u32(data: bytearray, offset: int, value: int) -> None:
    struct.pack_into(">I", data, offset, value)


def _selector_offset_map(resource: Resource, payloads: list[bytes]
                         ) -> list[dict[str, int]]:
    if len(payloads) != len(resource.entries):
        raise ValueError("selector payload count does not match resource")
    cursor = resource.data_start
    mapping: list[dict[str, int]] = []
    for item, payload in zip(resource.entries, payloads):
        mapping.append({
            "old_start": int(item["length_offset"]),
            "old_end": int(item["payload_end"]),
            "new_start": cursor,
            "new_end": cursor + 1 + len(payload),
        })
        cursor += 1 + len(payload)
    return mapping


def _map_selector_offset(offset: int, mapping: list[dict[str, int]]) -> int | None:
    for item in mapping:
        if item["old_start"] <= offset < item["old_end"]:
            return item["new_start"] + (offset - item["old_start"])
    return None


def rebuild_selector_header(resource: Resource, payloads: list[bytes],
                            preserve_offsets: bool) -> bytes:
    """Rebuild the selector bank offsets after changing record lengths.

    The selector header is an array of offsets, one entry per 256-record bank;
    the first value is the header size and also the first record offset.  It is
    not safe to copy this header unchanged when records are packed at their new
    lengths, because the runtime uses these offsets before walking a bank.
    """
    if len(payloads) != len(resource.entries):
        raise ValueError("selector payload count does not match resource")
    header = bytearray(resource.data[resource.selector_offset:resource.data_start])
    if len(header) < 2:
        raise ValueError("selector header is too small")
    header_size = struct.unpack_from(">H", header, 0)[0]
    if header_size != len(header) or header_size < 2 or header_size % 2:
        raise ValueError(
            f"selector header size is invalid: {header_size} (actual {len(header)})"
        )
    bank_count = header_size // 2
    expected_banks = (len(resource.entries) + 0xFF) // 0x100
    if bank_count != expected_banks:
        raise ValueError(
            f"selector header has {bank_count} banks, expected {expected_banks}"
        )
    record_sizes = [
        1 + (item["length"] if preserve_offsets else len(payload))
        for item, payload in zip(resource.entries, payloads)
    ]
    cursor = header_size
    for bank in range(bank_count):
        if cursor > 0xFFFF:
            raise ValueError(
                f"selector bank {bank} offset does not fit in u16: 0x{cursor:X}"
            )
        struct.pack_into(">H", header, bank * 2, cursor)
        start = bank * 0x100
        end = min(start + 0x100, len(record_sizes))
        cursor += sum(record_sizes[start:end])
    return bytes(header)


def _trim_zero_tail(candidate: bytearray, target_size: int = 0x10000
                    ) -> tuple[bytearray, dict[str, Any]]:
    """Trim a grown resource back to the original 64 KiB only when safe."""
    original_size = len(candidate)
    report: dict[str, Any] = {
        "target_size": target_size,
        "original_size": original_size,
        "trimmed": False,
    }
    if original_size <= target_size:
        report["reason"] = "file_not_larger_than_target"
        return candidate, report

    removed = candidate[target_size:]
    first_nonzero = next((index for index, value in
                          enumerate(removed, start=target_size)
                          if value != 0), None)
    if first_nonzero is not None:
        report["reason"] = "nonzero_data_outside_target"
        report["first_nonzero_offset"] = f"0x{first_nonzero:04X}"
        return candidate, report

    clipped = bytes(candidate[:target_size])
    try:
        resource_id = _u32(clipped, 0)
        layout = RECORD_LAYOUTS_BY_RESOURCE_ID[resource_id]
        selector_offset = _u32(clipped, 4) - PROGRAM5_BASE
        table_header_size = struct.unpack_from(">H", clipped, selector_offset)[0]
        data_start = selector_offset + table_header_size
        record_end = (_u32(clipped, int(layout["pointer_offset"]))
                      - PROGRAM5_BASE)
        if not data_start < record_end <= target_size:
            raise ValueError("complete record table leaves target")
        for field in (0x2C, 0x30, 0x38):
            value = _u32(clipped, field)
            if not PROGRAM5_BASE <= value <= PROGRAM5_BASE + target_size:
                raise ValueError(f"header pointer +0x{field:02X} leaves target")
        directory = _u32(clipped, 0x38) - PROGRAM5_BASE
        if directory + 0x0C > target_size:
            raise ValueError("directory header leaves target")
        resource_end = _u32(clipped, directory + 0x08) - PROGRAM5_BASE
        if not 0 <= resource_end <= target_size:
            raise ValueError("directory resource end leaves target")
        graphic_start = _u32(clipped, 0x30) - PROGRAM5_BASE
        if not data_start <= record_end <= graphic_start <= directory <= resource_end:
            raise ValueError("post-selector layout leaves target")
        for field in range(0, target_size - 3):
            value = _u32(clipped, field)
            if PROGRAM5_BASE + target_size < value <= PROGRAM5_BASE + original_size:
                raise ValueError(
                    f"pointer at 0x{field:04X} targets removed data"
                )
    except (ValueError, struct.error) as error:
        report["reason"] = "referenced_data_outside_target"
        report["detail"] = str(error)
        return candidate, report

    report["trimmed"] = True
    report["trimmed_bytes"] = original_size - target_size
    report["new_size"] = target_size
    return bytearray(clipped), report


def relocate_resource_bytes(source_data: bytes, payloads: list[bytes],
                            allow_grow: bool = False,
                            record_layout: dict[str, Any] | None = None
                            ) -> tuple[bytes, dict[str, Any]]:
    """Repack selectors and relocate all detected in-module absolute pointers.

    The complete verified record block is the only authored region. Everything
    after it is copied byte-for-byte and moved as one unit. Pointer fields are
    scanned at byte alignment because a one-byte delta can move a directory to
    an odd offset. Any pointer-like value is reported, so a build artifact
    contains an auditable record of every relocation rather than hiding it.
    """
    if record_layout is None:
        raise ValueError("record_layout is required for complete-table relocation")
    source = Resource(
        source_data,
        record_count=None,
        record_end=_u32(source_data, int(record_layout["pointer_offset"]))
        - PROGRAM5_BASE,
        trailing_boundary_byte=bool(record_layout["trailing_boundary_byte"]),
    )
    old_block_end = (source.record_end
                     if source.record_end is not None else source.data_end)
    block = bytearray()
    for payload in payloads:
        if len(payload) > 0xFF:
            raise ValueError("selector payload exceeds the one-byte length field")
        block.extend((len(payload),))
        block.extend(payload)
    if source.boundary_byte_at_end is not None:
        block.append(source.boundary_byte_at_end)
    old_block_size = old_block_end - source.data_start
    delta = len(block) - old_block_size
    mapping = _selector_offset_map(source, payloads)
    header = rebuild_selector_header(source, payloads, preserve_offsets=False)
    candidate = bytearray(
        source_data[:source.selector_offset] + header + bytes(block)
        + source_data[old_block_end:]
    )
    if len(candidate) > len(source_data) and not allow_grow:
        extra = candidate[len(source_data):]
        if any(extra):
            raise ValueError(
                f"relocated resource needs {len(extra)} extra bytes; "
                "enable selector_relocation.allow_grow to permit file growth"
            )
        candidate = candidate[:len(source_data)]
    elif len(candidate) < len(source_data):
        candidate.extend(b"\0" * (len(source_data) - len(candidate)))

    old_size = len(source_data)
    patches: list[dict[str, Any]] = []
    for field in range(0, old_size - 3):
        if source.data_start <= field < old_block_end:
            continue
        if field < source.data_start and field not in RESOURCE_HEADER_POINTER_OFFSETS:
            continue
        value = _u32(source_data, field)
        if not PROGRAM5_BASE <= value <= PROGRAM5_BASE + old_size:
            continue
        old_target = value - PROGRAM5_BASE
        selector_target = _map_selector_offset(old_target, mapping)
        if selector_target is not None:
            new_target = selector_target
            reason = "selector-entry"
        elif (old_target == old_block_end - 1 and
              source.boundary_byte_at_end is not None):
            new_target = source.data_start + len(block) - 1
            reason = "record-boundary-byte"
        elif old_target >= old_block_end:
            new_target = old_target + delta
            reason = "moved-record-tail"
        else:
            continue
        new_field = field if field < old_block_end else field + delta
        if not 0 <= new_field or new_field + 4 > len(candidate):
            raise ValueError(f"pointer field moved outside output: 0x{field:X}")
        if new_target < 0 or new_target > len(candidate):
            raise ValueError(f"pointer target moved outside output: 0x{old_target:X}")
        if new_target != old_target or new_field != field:
            _put_u32(candidate, new_field, PROGRAM5_BASE + new_target)
            patches.append({
                "old_field": f"0x{field:04X}",
                "new_field": f"0x{new_field:04X}",
                "old_target": f"0x{old_target:04X}",
                "new_target": f"0x{new_target:04X}",
                "reason": reason,
            })
    untrimmed_size = len(candidate)
    candidate, trim_report = _trim_zero_tail(candidate)
    report = {
        "format": "dark-savior-program5xx-relocation-v2",
        "old_file_size": len(source_data),
        "new_file_size": len(candidate),
        "untrimmed_file_size": untrimmed_size,
        "tail_trim": trim_report,
        "selector_old_start": f"0x{source.data_start:04X}",
        "selector_old_end": f"0x{old_block_end:04X}",
        "selector_new_end": f"0x{source.data_start + len(block):04X}",
        "selector_old_bytes": old_block_size,
        "selector_new_bytes": len(block),
        "delta": delta,
        "pointer_patch_count": len(patches),
        "pointer_patches": patches,
        "record_count": len(source.entries),
        "old_record_end": f"0x{old_block_end:04X}",
        "new_record_end": f"0x{source.data_start + len(block):04X}",
        "boundary_byte_preserved": source.boundary_byte_at_end,
    }
    return bytes(candidate), report


def pack_selector_block(resource: Resource, payloads: list[bytes],
                        preserve_offsets: bool = True) -> bytes:
    """Serialize selector payloads without moving script-referenced entries.

    Game scripts store absolute pointers into the selector area.  A shorter
    replacement must therefore occupy the original slot and be padded after
    its terminator; growing beyond the slot is rejected until pointer
    relocation is implemented.
    """
    if len(payloads) != len(resource.entries):
        raise ValueError("selector payload count does not match resource")
    parts: list[bytes] = []
    for item, payload in zip(resource.entries, payloads):
        slot_length = item["length"] if preserve_offsets else len(payload)
        if len(payload) > slot_length:
            raise ValueError(
                f"selector 0x{item['key']:02X} encoded payload is "
                f"{len(payload)} bytes, but its fixed slot is {slot_length} bytes; "
                "pointer relocation is not supported"
            )
        parts.append(bytes([slot_length]) + payload +
                    bytes(slot_length - len(payload)))
    if resource.record_end is not None and resource.boundary_byte_at_end is not None:
        parts.append(bytes([resource.boundary_byte_at_end]))
    return b"".join(parts)


class Codebook:
    def __init__(self, program004: bytes,
                 base: int = PROGRAM004_BASE,
                 table: int = PROGRAM004_TABLE,
                 state_count: int = STATE_COUNT,
                 value_bits: int | None = None):
        self.image = Program004Image(program004, base)
        self.table = table
        self.state_count = state_count
        # Extended codebooks keep the original variable-length tree shape but
        # widen each leaf value so tokens above 0x3FF survive the bit reader.
        # The legacy 0x30B-state image remains a 10-bit codebook.
        self.value_bits = (11 if state_count >= EXTENDED_STATE_COUNT else 10
                           ) if value_bits is None else int(value_bits)
        if self.value_bits not in (10, 11):
            raise ValueError("Codebook value_bits must be 10 or 11")
        self.by_state: dict[int, dict[int, str]] = {}
        self.by_bits: dict[int, dict[tuple[int, int], int]] = {}
        self.stats: list[dict[str, Any]] = []
        self._derive()

    @staticmethod
    def _value_from_index(image: Program004Image, tree_start: int, index: int,
                          value_bits: int = 10) -> int:
        scaled = index * value_bits
        remainder = scaled & 7
        quotient_source = scaled + 7 if scaled < 0 else scaled
        quotient = quotient_source >> 3
        pointer = tree_start + quotient
        if scaled < 0 and remainder:
            pointer -= 1
        mask = 0x80 >> remainder
        result = 0
        for _ in range(value_bits):
            result = (result << 1) | int(bool(image.u8(pointer) & mask))
            mask >>= 1
            if mask == 0:
                pointer += 1
                mask = 0x80
        return result

    def _derive_state(self, state: int) -> dict[int, dict[str, Any]]:
        tree_offset = self.image.s16(self.table + 2 * state)
        if tree_offset == 0:
            return {}
        tree_start = self.table + tree_offset
        result: dict[int, dict[str, Any]] = {}
        # The tree is a preorder bit stream. An input 1 consumes its matching
        # nested tree and decreases the walk depth; input 0 advances normally.
        stack: list[tuple[int, int, str]] = [(0, 0, "")]
        visited = 0
        while stack:
            tree_bit_offset, depth, code = stack.pop()
            visited += 1
            if visited > 1_000_000:
                raise ValueError(f"state 0x{state:03X} tree traversal is too large")
            if len(code) > 64:
                raise ValueError(f"state 0x{state:03X} codeword is too long")
            tree_byte = self.image.u8(tree_start + tree_bit_offset // 8)
            tree_bit = (tree_byte >> (7 - tree_bit_offset % 8)) & 1
            next_offset = tree_bit_offset + 1
            if tree_bit:
                index = depth - 1
                token = self._value_from_index(
                    self.image, tree_start, index, self.value_bits
                )
                item = {
                    "bits": code,
                    "length": len(code),
                    "index": index,
                    "tree_bits": next_offset,
                }
                if token in result:
                    result[token].setdefault("alternatives", []).append(item)
                else:
                    result[token] = item
                continue
            # Input bit 0 follows the next outer tree bit.
            stack.append((next_offset, depth, code + "0"))
            # Input bit 1 performs the deterministic nested walk.
            nested_value = 1
            nested_depth = depth
            nested_offset = next_offset
            while nested_value > 0:
                nested_byte = self.image.u8(tree_start + nested_offset // 8)
                nested_bit = (nested_byte >> (7 - nested_offset % 8)) & 1
                nested_offset += 1
                if nested_bit:
                    nested_value -= 1
                    nested_depth -= 1
                else:
                    nested_value += 1
            stack.append((nested_offset, nested_depth, code + "1"))
        return result

    def _derive(self) -> None:
        for state in range(self.state_count):
            book = self._derive_state(state)
            self.by_state[state] = {token: item["bits"]
                                    for token, item in book.items()}
            self.by_bits[state] = {
                (len(item["bits"]), int(item["bits"] or "0", 2)): token
                for token, item in book.items()
            }
            lengths = [len(bits) for bits in self.by_state[state].values()]
            self.stats.append({
                "state": state,
                "tree_offset": self.image.s16(self.table + 2 * state),
                "token_count": len(book),
                "length_min": min(lengths, default=None),
                "length_max": max(lengths, default=None),
                "duplicate_count": sum(len(item.get("alternatives", []))
                                        for item in book.values()),
            })

    def code(self, state: int, token: int) -> str:
        try:
            return self.by_state[state][token]
        except KeyError as exc:
            count = len(self.by_state.get(state, {}))
            raise ValueError(
                f"no PROGRAM.004 codeword for state=0x{state:03X}, "
                f"token=0x{token:03X} (state has {count} legal outputs)"
            ) from exc

    def decode(self, payload: bytes, max_tokens: int = 4096) -> dict[str, Any]:
        bit_count = len(payload) * 8
        bit_position = 0
        state = TERMINATOR
        tokens: list[int] = []
        calls: list[dict[str, Any]] = []
        for index in range(max_tokens):
            matched: tuple[int, int] | None = None
            for (length, value), token in sorted(self.by_bits[state].items()):
                if bit_position + length > bit_count:
                    continue
                current = 0
                for bit_index in range(length):
                    absolute = bit_position + bit_index
                    current = (current << 1) | ((payload[absolute // 8] >>
                                                  (7 - absolute % 8)) & 1)
                if current == value:
                    matched = (length, token)
                    break
            if matched is None:
                raise ValueError(
                    f"cannot decode payload at bit {bit_position}, "
                    f"state=0x{state:03X}"
                )
            length, token = matched
            before = bit_position
            bit_position += length
            calls.append({
                "call": index,
                "state": state,
                "token": token,
                "bits": format(matched[1], f"0{length}b") if length else "",
                "bit_offset": before,
                "bit_length": length,
            })
            if token == TERMINATOR:
                return {
                    "tokens": tokens,
                    "consumed_bits": bit_position,
                    "calls": calls,
                    "padding_bits": bit_count - bit_position,
                }
            tokens.append(token)
            state = token
        raise ValueError("selector payload has no terminator within max_tokens")

    def encode(self, tokens: Iterable[int]) -> dict[str, Any]:
        state = TERMINATOR
        bits: list[str] = []
        calls: list[dict[str, Any]] = []
        for index, token in enumerate([*tokens, TERMINATOR]):
            code = self.code(state, token)
            bits.append(code)
            calls.append({
                "call": index,
                "state": state,
                "token": token,
                "bits": code,
                "bit_offset": sum(len(item) for item in bits[:-1]),
                "bit_length": len(code),
            })
            state = token
        bit_string = "".join(bits)
        padding = (-len(bit_string)) % 8
        packed = bytearray()
        for offset in range(0, len(bit_string), 8):
            chunk = bit_string[offset:offset + 8].ljust(8, "0")
            packed.append(int(chunk, 2))
        return {
            "payload": bytes(packed),
            "consumed_bits": len(bit_string),
            "padding_bits": padding,
            "calls": calls,
        }


def normalize_tokens(value: Any) -> list[int]:
    if not isinstance(value, list):
        raise ValueError("translation_tokens must be a list")
    result: list[int] = []
    for item in value:
        if isinstance(item, int):
            token = item
        elif isinstance(item, str):
            token = int(item, 0)
        else:
            raise ValueError(f"invalid token value: {item!r}")
        if not 0 <= token <= 0x7FF:
            raise ValueError(f"token outside 11-bit range: 0x{token:X}")
        result.append(token)
    return result


def unescape_candidate_text(value: str) -> str:
    """Decode the line-oriented text format used by the translation drafts."""
    return (value.replace("\\r", "\r")
            .replace("\\n", "\n")
            .replace("\\t", "\t"))


def legacy_parameterized_text(value: str) -> str:
    """Accept old candidates where parameter 0x00 was rendered as a newline."""
    for token in PARAMETERIZED_TOKENS:
        value = value.replace(
            f"<0x{token:02X}><0x00>", f"<0x{token:02X}>\n"
        )
    return value


def load_name_translation(path: Path | None = None) -> dict[int, str]:
    """Load translated PROGRAM.004 names keyed by their 0x06 parameter.

    The runtime name control is 0x06, parameter while the name table is
    zero-based, so parameter N refers to table selector N - 1. The returned
    map contains only the first 64 name records.
    """
    path = DEFAULT_NAME_TRANSLATION if path is None else path
    if not path.is_file():
        return {}
    result: dict[int, str] = {}
    for line_number, raw in enumerate(
            path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = CANDIDATE_LINE_RE.match(line)
        if not match:
            raise ValueError(
                f"{path}:{line_number}: invalid PROGRAM.004 name line"
            )
        selector = int(match.group(1), 10)
        if not 0 <= selector < 64:
            continue
        fields = line.split("|", 2)
        if len(fields) < 3:
            continue
        translated = fields[2].lstrip()
        if not translated:
            continue
        if any(char in translated for char in "<>\r\n"):
            raise ValueError(
                f"{path}:{line_number}: translated name contains a marker "
                "delimiter"
            )
        result[selector + 1] = translated
    return result


def load_text_candidate(path: Path, catalog: dict[str, Any],
                        ignore_unknown: bool = False) -> dict[int, str]:
    """Load a Venus Braves-style text candidate.

    A source-only line is reference material and keeps the original token
    stream. A second ``|`` column is the editable translation. The source
    column is checked against the catalog so stale candidates fail loudly.
    """
    catalog_entries = {
        int(item["key"]): item for item in catalog.get("entries", [])
    }
    result: dict[int, str] = {}
    seen: set[int] = set()
    for line_number, raw in enumerate(
            path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = CANDIDATE_LINE_RE.match(line)
        if not match:
            raise ValueError(
                f"{path}:{line_number}: invalid candidate line; expected "
                "[0000] @0xOFF len=N | text"
            )
        key = int(match.group(1), 10)
        offset = int(match.group(2), 16)
        length = int(match.group(3), 10)
        if key not in catalog_entries:
            if ignore_unknown:
                continue
            raise ValueError(f"{path}:{line_number}: unknown selector 0x{key:02X}")
        if key in seen:
            raise ValueError(f"{path}:{line_number}: duplicate selector 0x{key:02X}")
        seen.add(key)
        item = catalog_entries[key]
        expected_offset = item.get("payload_offset")
        if expected_offset is not None and offset != int(expected_offset):
            raise ValueError(
                f"{path}:{line_number}: selector 0x{key:02X} offset changed "
                f"(candidate=0x{offset:X}, source=0x{int(expected_offset):X})"
            )
        if length != int(item["source_length"]):
            raise ValueError(
                f"{path}:{line_number}: selector 0x{key:02X} length changed "
                f"(candidate={length}, source={item['source_length']})"
            )
        fields = match.group(4).split("|")
        source_field = fields[0]
        # The documented ``source | translation`` form uses one padding
        # space before the separator. Do not let that formatting space make
        # an otherwise unchanged source column fail validation.
        if len(fields) >= 2 and source_field.endswith(" "):
            source_field = source_field[:-1]
        source_text = unescape_candidate_text(source_field)
        expected_text = str(item.get("editable_text", ""))
        accepted_source_texts = {
            expected_text,
            legacy_parameterized_text(expected_text),
        }
        if source_text not in accepted_source_texts:
            raise ValueError(
                f"{path}:{line_number}: selector 0x{key:02X} source text does "
                "not match the catalog; re-export the candidate"
            )
        if len(fields) < 2:
            continue
        translation = fields[-1]
        if translation.startswith(" "):
            translation = translation[1:]
        translation = unescape_candidate_text(translation)
        if translation != expected_text:
            result[key] = translation
    return result


def load_glyph_map(path: Path) -> dict[int, str]:
    """Load the project's token -> character CSV, including proofread maps."""
    decoder = load_token_decoder()
    return decoder.load_map(path)


def dakuten_char(base: str) -> str | None:
    """Return the NFC kana formed by prefixing ``base`` with dakuten."""
    if len(base) != 1:
        return None
    composed = unicodedata.normalize("NFC", base + "\u3099")
    if len(composed) != 1 or composed == base:
        return None
    # The modifier is a kana feature in this format. Avoid composing an
    # unrelated Unicode character if a future glyph map contains one.
    name = unicodedata.name(base, "")
    if "HIRAGANA" not in name and "KATAKANA" not in name:
        return None
    return composed


def editable_text(tokens: list[int], glyph_map: dict[int, str],
                  last_token: int = GLYPH_LAST,
                  name_map: dict[int, str] | None = None) -> str:
    """Render tokens with explicit markers for values that must be preserved."""
    output: list[str] = []
    reverse = reverse_glyph_map(glyph_map, last_token)
    name_map = load_name_translation() if name_map is None else name_map
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (token == 0x06 and index + 1 < len(tokens)
                and tokens[index + 1] in name_map):
            parameter = tokens[index + 1]
            output.append(
                f"<NAME:0x{parameter:02X}:{name_map[parameter]}>"
            )
            index += 2
            continue
        if (token in PARAMETERIZED_TOKENS and
                (index == 0 or tokens[index - 1] not in (0x06, 0x13))):
            if index + 1 >= len(tokens):
                raise ValueError(
                    f"parameterized token 0x{token:02X} has no parameter"
                )
            output.append(f"<0x{token:02X}><0x{tokens[index + 1]:02X}>")
            index += 2
            continue
        if token == 0x9A and index + 1 < len(tokens):
            base_token = tokens[index + 1]
            base = glyph_map.get(base_token)
            if (base is not None and len(reverse.get(base, [])) == 1):
                composed = dakuten_char(base)
                if composed is not None:
                    output.append(composed)
                    index += 2
                    continue
        if token == 0x00:
            output.append("\n")
        elif token == 0x20:
            output.append(" ")
        elif token < GLYPH_FIRST or token == 0x9A:
            output.append(f"<0x{token:02X}>")
        else:
            char = glyph_map.get(token)
            if char is None or len(reverse.get(char, [])) != 1:
                output.append(f"<0x{token:03X}>")
            else:
                output.append(char)
        index += 1
    return "".join(output)


def preserve_parameterized_tokens(original: list[int], translated: list[int],
                                  key: int) -> list[int]:
    """Keep runtime control parameters when translation text omits them.

    The editable format historically rendered parameterized controls followed
    by parameter 0x00 as ``<control>\n``. Translators can naturally remove
    that apparent line break, but the game still requires the parameter.
    ``0x10`` is a standalone replacement control; unlike 0x03 and 0x09, it
    must not inherit an adjacent original 0x00 when a translation removes the
    source line break.
    Explicit parameter changes are rejected instead of silently changing
    runtime behavior.
    """
    def positions(tokens: list[int]) -> list[int]:
        # 0x03 is also a parameter of the 0x06 name control and the 0x13
        # display control. It is not a standalone runtime control there.
        return [
            index for index, token in enumerate(tokens)
            if token in PARAMETERIZED_TOKENS
            and (index == 0 or tokens[index - 1] not in (0x06, 0x13))
        ]

    original_pairs = []
    for index in positions(original):
        token = original[index]
        if token in PARAMETERIZED_TOKENS:
            if index + 1 >= len(original):
                raise ValueError(
                    f"selector 0x{key:02X}: parameterized token "
                    f"0x{token:02X} has no original parameter"
                )
            original_pairs.append((token, original[index + 1]))

    translated_positions = positions(translated)
    if len(translated_positions) != len(original_pairs):
        raise ValueError(
            f"selector 0x{key:02X}: parameterized token count changed; "
            f"original={len(original_pairs)}, translation={len(translated_positions)}"
        )

    result = list(translated)
    shift = 0
    for (token, parameter), translated_index in zip(
            original_pairs, translated_positions):
        index = translated_index + shift
        if result[index] != token:
            raise ValueError(
                f"selector 0x{key:02X}: parameterized token order changed; "
                f"expected 0x{token:02X}, got 0x{result[index]:02X}"
            )
        next_token = result[index + 1] if index + 1 < len(result) else None
        if next_token == parameter:
            continue
        # 0x00 and 0x20 are layout tokens in ordinary text, not valid 0x09
        # parameters. A low explicit token other than the original parameter
        # is likely an intentional but unsafe edit, so fail loudly.
        if next_token is not None and next_token < GLYPH_FIRST:
            if next_token != 0x20:
                raise ValueError(
                    f"selector 0x{key:02X}: token 0x{token:02X} parameter changed; "
                    f"expected 0x{parameter:02X}, got 0x{next_token:02X}"
                )
        result.insert(index + 1, parameter)
        shift += 1
    return result


def reverse_glyph_map(glyph_map: dict[int, str],
                      last_token: int = GLYPH_LAST) -> dict[str, list[int]]:
    reverse: dict[str, list[int]] = {}
    for token, char in glyph_map.items():
        if (GLYPH_FIRST <= token <= last_token and token != TERMINATOR
                and len(char) == 1):
            reverse.setdefault(char, []).append(token)
    for tokens in reverse.values():
        tokens.sort()
    return reverse


def parse_editable_text(text: str, glyph_map: dict[int, str], key: int,
                       last_token: int = GLYPH_LAST,
                       name_map: dict[int, str] | None = None) -> list[int]:
    """Convert a template string into logical tokens.

    Newlines and spaces represent the corresponding layout tokens. Values
    which are not glyphs must use the explicit ``<0xNN>`` form emitted by
    :func:`editable_text`.
    """
    reverse = reverse_glyph_map(glyph_map, last_token)
    name_map = load_name_translation() if name_map is None else name_map
    tokens: list[int] = []
    position = 0
    for match in EDITABLE_MARKER_RE.finditer(text):
        _append_text_chars(text[position:match.start()], reverse, tokens, key,
                           position)
        name_match = NAME_MARKER_RE.fullmatch(match.group(0))
        if name_match is not None:
            parameter = int(name_match.group(1), 16)
            label = name_match.group(2)
            expected = name_map.get(parameter)
            if expected is None:
                raise ValueError(
                    f"selector 0x{key:02X}: unknown name marker "
                    f"{match.group(0)}"
                )
            if label != expected:
                raise ValueError(
                    f"selector 0x{key:02X}: name marker {match.group(0)} "
                    f"does not match translated name {expected!r}"
                )
            tokens.extend((0x06, parameter))
            position = match.end()
            continue
        token_match = TOKEN_MARKER_RE.fullmatch(match.group(0))
        if token_match is None:
            raise ValueError(
                f"selector 0x{key:02X}: invalid editable marker "
                f"{match.group(0)}"
            )
        token = int(token_match.group(1), 16)
        if token > 0x7FF:
            raise ValueError(
                f"selector 0x{key:02X}: token marker {match.group(0)} "
                "is outside the 11-bit range"
            )
        if token == TERMINATOR:
            raise ValueError(
                f"selector 0x{key:02X}: {match.group(0)} is the implicit "
                "terminator and must not appear in translation text"
            )
        tokens.append(token)
        position = match.end()
    _append_text_chars(text[position:], reverse, tokens, key, position)
    return tokens


def _append_text_chars(chunk: str, reverse: dict[str, list[int]],
                       tokens: list[int], key: int, base_position: int) -> None:
    index = 0
    while index < len(chunk):
        char = chunk[index]
        if char in "\r\n":
            if char == "\r" and index + 1 < len(chunk) and chunk[index + 1] == "\n":
                index += 1
            tokens.append(0x00)
            index += 1
            continue
        if char == " ":
            tokens.append(0x20)
            index += 1
            continue
        decomposed = unicodedata.normalize("NFD", char)
        if len(decomposed) == 2 and decomposed[1] == "\u3099":
            base_char = decomposed[0]
            candidates = reverse.get(base_char)
            if candidates and dakuten_char(base_char) == char:
                tokens.extend((0x9A, candidates[0]))
                index += 1
                continue
        candidates = reverse.get(char)
        if not candidates:
            raise ValueError(
                f"selector 0x{key:02X}: character {char!r} at text offset "
                f"{base_position + index} has no glyph/token mapping"
            )
        # A few source glyph tables contain duplicate visual characters. The
        # lowest token is deterministic; explicit token markers remain
        # available when a particular slot is required.
        tokens.append(candidates[0])
        index += 1


def protected_sequence(tokens: list[int]) -> list[int]:
    result: list[int] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in FLOW_CONTROL_TOKENS:
            result.append(token)
        elif token == 0x06:
            result.append(token)
            if index + 1 < len(tokens):
                result.append(tokens[index + 1])
                index += 1
        index += 1
    return result


def translation_entries(value: Any) -> dict[int, str]:
    """Accept both the compact key->text file and an entries-list file."""
    raw = value.get("entries", value) if isinstance(value, dict) else value
    result: dict[int, str] = {}
    if isinstance(raw, dict):
        for key, item in raw.items():
            if isinstance(item, dict):
                item = item.get("translation_text", item.get("text"))
            if not isinstance(item, str):
                raise ValueError(f"translation for {key!r} must be text")
            result[int(str(key), 0)] = item
        return result
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or "key" not in item:
                raise ValueError("translation entries must contain key and text")
            text = item.get("translation_text", item.get("text"))
            if not isinstance(text, str):
                raise ValueError(f"translation for {item['key']!r} must be text")
            result[int(str(item["key"]), 0)] = text
        return result
    raise ValueError("translation file must contain an entries object or list")


def compile_catalog(catalog: dict[str, Any], translations: dict[int, str],
                    glyph_map: dict[int, str], program004: bytes,
                    preserve_controls: bool,
                    state_count: int = STATE_COUNT,
                    name_map: dict[int, str] | None = None,
                    value_bits: int | None = None) -> dict[str, Any]:
    codec = Codebook(program004, state_count=state_count, value_bits=value_bits)
    last_token = EXTENDED_GLYPH_LAST if state_count == EXTENDED_STATE_COUNT else GLYPH_LAST
    name_map = load_name_translation() if name_map is None else name_map
    result = json.loads(json.dumps(catalog, ensure_ascii=False))
    compiled: list[dict[str, Any]] = []
    encoded_total = 0
    for entry in result.get("entries", []):
        key = int(entry["key"])
        original = normalize_tokens(entry.get("original_tokens", []))
        if key in translations:
            text = translations[key]
            tokens = parse_editable_text(
                text, glyph_map, key, last_token, name_map
            )
            tokens = preserve_parameterized_tokens(original, tokens, key)
        else:
            # Keep untouched entries byte-for-byte logical-token identical.
            # Reverse mapping is not injective for every source glyph table.
            text = editable_text(original, glyph_map, last_token, name_map)
            tokens = original
        if preserve_controls and protected_sequence(original) != protected_sequence(tokens):
            raise ValueError(
                f"selector 0x{key:02X}: protected controls changed; "
                f"original={protected_sequence(original)!r}, "
                f"translation={protected_sequence(tokens)!r}"
            )
        try:
            encoded = ({"payload": b"", "consumed_bits": 0, "padding_bits": 0}
                       if not tokens and int(entry.get("source_length", 0)) == 0
                       else codec.encode(tokens))
        except ValueError as error:
            raise ValueError(f"selector 0x{key:02X}: {error}") from error
        if len(encoded["payload"]) > 0xFF:
            raise ValueError(
                f"selector 0x{key:02X}: encoded payload is "
                f"{len(encoded['payload'])} bytes; length prefix only supports 255 bytes"
            )
        encoded_total += 1 + len(encoded["payload"])
        entry["translation_text"] = text
        entry["translation_tokens"] = tokens
        entry["translation_consumed_bits"] = encoded["consumed_bits"]
        entry["translation_padding_bits"] = encoded["padding_bits"]
        compiled.append({
            "key": key,
            "text_length": len(text),
            "token_count": len(tokens),
            "encoded_length": len(encoded["payload"]),
            "changed": tokens != original,
        })
    capacity = int(result.get("selector_region_size", 0))
    if capacity and encoded_total > capacity:
        raise ValueError(
            f"compiled selector block is {encoded_total} bytes, but the catalog "
            f"capacity is {capacity} bytes"
        )
    result["translation"] = {
        "format": "dark-savior-program5xx-translation-v1",
        "preserve_controls": preserve_controls,
        "encoded_selector_bytes": encoded_total,
        "selector_capacity": capacity,
        "compiled_entries": compiled,
    }
    return result


def load_assignment_map(path: Path | None,
                        last_token: int = GLYPH_LAST) -> dict[int, str]:
    """Load char->token assignments used by the automatic text builder."""
    result: dict[int, str] = {}
    if path is None or not path.exists():
        return result
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "char" not in reader.fieldnames or "token" not in reader.fieldnames:
            raise ValueError("assignment map must have char and token columns")
        for row in reader:
            char = (row.get("char") or "").rstrip("\t")
            token_text = (row.get("token") or "").strip()
            if not char and not token_text:
                continue
            if len(char) != 1:
                raise ValueError(f"assignment character must be one codepoint: {char!r}")
            token = int(token_text, 0)
            if (not GLYPH_FIRST <= token <= last_token or
                    token == TERMINATOR):
                raise ValueError(f"assignment token outside font range: 0x{token:03X}")
            if token in result:
                raise ValueError(f"duplicate assignment token: 0x{token:03X}")
            result[token] = char
    return result


def _editable_atoms(text: str, name_map: dict[int, str] | None = None
                    ) -> Iterable[tuple[str, int | str]]:
    name_map = load_name_translation() if name_map is None else name_map
    position = 0
    for match in EDITABLE_MARKER_RE.finditer(text):
        yield from _text_atoms(text[position:match.start()])
        name_match = NAME_MARKER_RE.fullmatch(match.group(0))
        if name_match is not None:
            parameter = int(name_match.group(1), 16)
            label = name_match.group(2)
            expected = name_map.get(parameter)
            if expected is None or label != expected:
                raise ValueError(
                    f"invalid name marker {match.group(0)}"
                )
            yield ("token", 0x06)
            yield ("token", parameter)
            position = match.end()
            continue
        token_match = TOKEN_MARKER_RE.fullmatch(match.group(0))
        if token_match is None:
            raise ValueError(f"invalid editable marker {match.group(0)}")
        token = int(token_match.group(1), 16)
        if token > 0x3FF:
            raise ValueError(f"token marker {match.group(0)} is outside the 10-bit range")
        if token == TERMINATOR:
            raise ValueError("the implicit terminator must not appear in translation text")
        yield ("token", token)
        position = match.end()
    yield from _text_atoms(text[position:])


def _text_atoms(text: str) -> Iterable[tuple[str, int | str]]:
    index = 0
    while index < len(text):
        char = text[index]
        if char in "\r\n":
            if char == "\r" and index + 1 < len(text) and text[index + 1] == "\n":
                index += 1
            yield ("token", 0x00)
        elif char == " ":
            yield ("token", 0x20)
        else:
            yield ("char", char)
        index += 1


def load_assignment_lists(path: Path | None) -> dict[str, list[int]]:
    result: dict[str, list[int]] = {}
    for token, char in load_assignment_map(path).items():
        result.setdefault(char, []).append(token)
    for tokens in result.values():
        tokens.sort()
    return result


def _auto_text_tokens(text: str, key: int, codec: Codebook,
                      glyph_map: dict[int, str],
                      char_tokens: dict[str, list[int]],
                      available: set[int],
                      greedy: bool = False,
                      last_token: int = GLYPH_LAST,
                      allow_extension_tokens: bool = False,
                      name_map: dict[int, str] | None = None) -> list[int]:
    reverse = reverse_glyph_map(glyph_map, last_token)
    atoms = list(_editable_atoms(text, name_map))
    failure: tuple[str, int, str] | None = None
    missing = object()

    def add_mapping(char: str, token: int) -> object:
        old_char = glyph_map.get(token, missing)
        if old_char is not missing:
            old_tokens = reverse.get(str(old_char), [])
            if token in old_tokens:
                old_tokens.remove(token)
                if not old_tokens:
                    reverse.pop(str(old_char), None)
        glyph_map[token] = char
        reverse.setdefault(char, []).append(token)
        reverse[char].sort()
        char_tokens.setdefault(char, []).append(token)
        available.remove(token)
        return old_char

    def remove_mapping(char: str, token: int, old_char: object) -> None:
        tokens_for_char = reverse[char]
        tokens_for_char.remove(token)
        if not tokens_for_char:
            reverse.pop(char, None)
        assigned = char_tokens[char]
        assigned.remove(token)
        if not assigned:
            char_tokens.pop(char, None)
        if old_char is missing:
            glyph_map.pop(token, None)
        else:
            old_value = str(old_char)
            glyph_map[token] = old_value
            reverse.setdefault(old_value, []).append(token)
            reverse[old_value].sort()
        available.add(token)

    def search(index: int, state: int, result: list[int]) -> bool:
        nonlocal failure
        state_tokens = codec.by_state.get(state, {})
        if index == len(atoms):
            if (TERMINATOR in state_tokens or
                    allow_extension_tokens):
                return True
            failure = ("<terminator>", state, "terminator")
            return False
        kind, value = atoms[index]
        if kind == "token":
            token = int(value)
            if (token not in state_tokens and
                    not allow_extension_tokens):
                # A preceding glyph may have been assigned to a reusable
                # token whose suffix cannot reach this control. Treat that
                # path as a backtracking failure so the caller can try an
                # alternate extension token before reporting an error.
                failure = (f"<0x{token:03X}>", state, "token")
                return False
            result.append(token)
            if search(index + 1, token, result):
                return True
            result.pop()
            return False

        char = str(value)
        candidates = sorted(set(reverse.get(char, [])))
        state_tokens = (codec.by_state[state]
                        if 0 <= state < codec.state_count else {})
        legal = [token for token in candidates if token in state_tokens]
        new_candidates = False
        if (not legal and allow_extension_tokens and
                state >= codec.state_count):
            # The allocation prepass has no serialized continuation table.
            # Existing glyph-map candidates are valid here; the final pass
            # records this exact edge in the compact extension tree.
            legal = candidates
        if allow_extension_tokens and state < codec.state_count:
            # A previously assigned extension token can be attached to more
            # than one original state in the final transition tree. Reuse it
            # instead of treating every original predecessor as a new glyph
            # allocation.
            existing_extension = [
                token for token in candidates
                if token >= EXTENDED_GLYPH_FIRST
            ]
            legal = list(dict.fromkeys([*legal, *existing_extension]))
        if allow_extension_tokens and available:
            # Keep mapped candidates first, but allow the search to fall back
            # to a fresh extension glyph when the chosen suffix has no legal
            # terminator in the original state tree. Every unused extension
            # token has the same legality during this prepass: once selected,
            # the state is outside the original codebook. Trying hundreds of
            # equivalent token values creates an exponential search tree, so
            # keep one deterministic representative and let the allocator
            # consume another value only when a later character needs it.
            extension_legal = [min(available)]
            if extension_legal:
                legal = list(dict.fromkeys([*legal, *extension_legal]))
                new_candidates = True
        if not legal and AUTO_GLYPH_RE.fullmatch(char):
            legal = sorted(token for token in available
                           if token in codec.by_state.get(state, {}))
            if (not legal and allow_extension_tokens and
                    (state < 0x30B or state >= codec.state_count)):
                # Allocation prepass: the final extension builder will add
                # this state->token leaf before the real encoding pass.
                legal = [min(available)] if available else []
            new_candidates = True
        if not legal:
            failure = (char, state, "character")
            return False

        if greedy:
            token = legal[0]
            added = False
            old_char: object = missing
            if new_candidates and token in available:
                old_char = add_mapping(char, token)
                added = True
            result.append(token)
            if search(index + 1, token, result):
                return True
            result.pop()
            if added:
                remove_mapping(char, token, old_char)
            return False

        for token in legal:
            added = False
            old_char: object = missing
            if new_candidates and token in available:
                old_char = add_mapping(char, token)
                added = True
            result.append(token)
            if search(index + 1, token, result):
                return True
            result.pop()
            if added:
                remove_mapping(char, token, old_char)
        return False

    result: list[int] = []
    if not search(0, TERMINATOR, result):
        if failure is None:
            raise ValueError(f"selector 0x{key:02X}: cannot find a legal glyph path")
        char, state, reason = failure
        if reason == "terminator":
            raise ValueError(
                f"selector 0x{key:02X}: no legal implicit terminator after "
                f"state=0x{state:03X}; choose a different final glyph token"
            )
        if AUTO_GLYPH_RE.fullmatch(char):
            raise ValueError(
                f"selector 0x{key:02X}: no unused glyph token is legal "
                f"after state=0x{state:03X} for character {char!r}"
            )
        raise ValueError(
            f"selector 0x{key:02X}: character {char!r} has no legal "
            f"glyph token after state=0x{state:03X}"
        )
    return result


def compile_catalog_auto(catalog: dict[str, Any], translations: dict[int, str],
                         glyph_map: dict[int, str], program004: bytes,
                         preserve_controls: bool,
                         available: set[int],
                         state_count: int = STATE_COUNT,
                         greedy: bool = False,
                         last_token: int = GLYPH_LAST,
                         allow_extension_tokens: bool = False,
                         allocation_only: bool = False,
                         name_map: dict[int, str] | None = None,
                         value_bits: int | None = None
                         ) -> tuple[dict[str, Any], dict[str, list[int]]]:
    """Compile text candidates while allocating safe glyph slots on demand."""
    codec = Codebook(program004, state_count=state_count, value_bits=value_bits)
    result = json.loads(json.dumps(catalog, ensure_ascii=False))
    name_map = load_name_translation() if name_map is None else name_map
    assignments: dict[str, list[int]] = {}
    encoded_total = 0
    compiled: list[dict[str, Any]] = []
    for entry in result.get("entries", []):
        key = int(entry["key"])
        original = normalize_tokens(entry.get("original_tokens", []))
        if key in translations:
            text = translations[key]
            tokens = _auto_text_tokens(
                text, key, codec, glyph_map, assignments, available, greedy,
                last_token, allow_extension_tokens, name_map
            )
            tokens = preserve_parameterized_tokens(original, tokens, key)
        else:
            text = str(entry.get("editable_text", ""))
            tokens = original
        if preserve_controls:
            assert_controls(original, tokens, key)
        encoded = ({"payload": b"", "consumed_bits": 0, "padding_bits": 0}
                   if (not tokens and int(entry.get("source_length", 0)) == 0)
                   else ({"payload": b"", "consumed_bits": 0, "padding_bits": 0}
                         if allocation_only else codec.encode(tokens)))
        if not allocation_only and len(encoded["payload"]) > 0xFF:
            raise ValueError(
                f"selector 0x{key:02X}: encoded payload is "
                f"{len(encoded['payload'])} bytes; length prefix only supports 255 bytes"
            )
        encoded_total += 1 + len(encoded["payload"])
        entry["translation_text"] = text
        entry["translation_tokens"] = tokens
        entry["translation_consumed_bits"] = encoded["consumed_bits"]
        entry["translation_padding_bits"] = encoded["padding_bits"]
        compiled.append({
            "key": key,
            "text_length": len(text),
            "token_count": len(tokens),
            "encoded_length": len(encoded["payload"]),
            "changed": tokens != original,
        })
    capacity = int(result.get("selector_region_size", 0))
    if not allocation_only and capacity and encoded_total > capacity:
        raise ValueError(
            f"compiled selector block is {encoded_total} bytes, but the catalog "
            f"capacity is {capacity} bytes"
        )
    result["translation"] = {
        "format": "dark-savior-program5xx-translation-v1",
        "mode": "automatic-glyph-allocation",
        "preserve_controls": preserve_controls,
        "encoded_selector_bytes": encoded_total,
        "selector_capacity": capacity,
        "compiled_entries": compiled,
    }
    return result, assignments


def best_effort_text(tokens: list[int], proofread_map: Path | None) -> str:
    if proofread_map is None or not proofread_map.exists():
        return ""
    decoder = load_token_decoder()
    text, _ = decoder.decode(tokens, decoder.load_map(proofread_map))
    return text


def extract_catalog(path: Path, program004: bytes,
                    proofread_map: Path | None,
                    script_start: int | None = None,
                    script_end: int | None = None,
                    state_count: int = STATE_COUNT,
                    name_map: dict[int, str] | None = None) -> dict[str, Any]:
    resource_data = path.read_bytes()
    layout = resource_layout(path)
    resource = resource_for_path(path, resource_data)
    record_end = resource.record_end
    codec = Codebook(program004, state_count=state_count)
    references: list[dict[str, Any]] = []
    resolved_script_end = script_end
    if (resolved_script_end is None and path.name.upper() == "PROGRAM.507"
            and script_start == PROGRAM507_DIALOGUE_START):
        resolved_script_end = PROGRAM507_DICTIONARY_START
    if script_start is not None:
        reference_parser = load_reference_parser()
        references = reference_parser.parse_raw_references(
            resource_data,
            script_start,
            len(resource_data) if resolved_script_end is None else resolved_script_end,
        )
    offsets_by_key: dict[int, list[int]] = {
        int(item["key"]): [] for item in resource.entries
    }
    for reference in references:
        offsets_by_key.setdefault(reference["key"], []).append(reference["offset"])
    glyph_map = load_glyph_map(proofread_map) if proofread_map else {}
    last_token = EXTENDED_GLYPH_LAST if state_count == EXTENDED_STATE_COUNT else GLYPH_LAST
    name_map = load_name_translation() if name_map is None else name_map
    entries: list[dict[str, Any]] = []
    for item in resource.entries:
        # Some extended tables end with a real zero-length placeholder; it has
        # no compressed token stream to pass through the decoder.
        decoded = ({"tokens": [], "consumed_bits": 0, "padding_bits": 0}
                   if not item["payload"] else codec.decode(item["payload"]))
        tokens = decoded["tokens"]
        entries.append({
            "key": item["key"],
            "payload_offset": item["payload_offset"],
            "source_length": item["length"],
            "source_payload_hex": item["payload"].hex(),
            "original_tokens": tokens,
            "translation_tokens": list(tokens),
            "protected_controls": [token for token in tokens
                                    if token in CONTROL_TOKENS],
            "text": best_effort_text(tokens, proofread_map),
            "editable_text": editable_text(
                tokens, glyph_map, last_token, name_map
            ),
            "consumed_bits": decoded["consumed_bits"],
            "padding_bits": decoded["padding_bits"],
            "script_reference_offsets": offsets_by_key[item["key"]],
        })
    return {
        "format": "dark-savior-program5xx-token-catalog-v2",
        "program": str(path),
        "resource_id": resource.resource_id,
        "selector_address": f"0x{resource.selector_address:08X}",
        "selector_offset": resource.selector_offset,
        "table_header_size": resource.table_header_size,
        "data_start": resource.data_start,
        "data_end": resource.data_end,
        "selector_region_size": resource.data_end - resource.data_start,
        "tail_size": resource.tail_size,
        "record_count": resource.record_count,
        "complete_record_table": layout is not None,
        "record_boundary_pointer_offset": (
            int(layout["pointer_offset"]) if layout is not None else None
        ),
        "record_boundary": resource.record_end,
        "boundary_byte_at_end": resource.boundary_byte_at_end,
        # Keep the 507-specific names for existing analysis consumers.
        "graphics_start": record_end if path.name.upper() == "PROGRAM.507" else None,
        "boundary_byte_before_graphics": (
            resource.boundary_byte_at_end
            if path.name.upper() == "PROGRAM.507" else None
        ),
        "script_reference_range": (
            {"start": script_start,
             "end": len(resource_data) if resolved_script_end is None else resolved_script_end}
            if script_start is not None else None
        ),
        "script_reference_event_count": len(references),
        "script_references": references,
        "header_words": [f"0x{word:08X}" for word in resource.header_words()],
        "entries": entries,
        "codec": {
            "program004_base": f"0x{PROGRAM004_BASE:08X}",
            "program004_table": f"0x{PROGRAM004_TABLE:08X}",
            "state_count": state_count,
            "terminator": f"0x{TERMINATOR:03X}",
        },
    }


def text_candidate(catalog: dict[str, Any]) -> str:
    """Render a catalog in the project's line-oriented text format."""
    lines: list[str] = []
    for item in catalog.get("entries", []):
        text = str(item.get("editable_text", ""))
        text = text.replace("\n", "\\n").replace("\r", "\\r")
        lines.append(
            f"[{int(item['key']):04d}] @0x{int(item['payload_offset']):05X} "
            f"len={int(item['source_length'])} | {text}"
        )
    return "\n".join(lines) + ("\n" if lines else "")


def append_missing_text_candidate(path: Path, catalog: dict[str, Any]) -> dict[str, Any]:
    """Append catalog entries absent from an existing translation draft.

    Existing lines, comments, translations, and their formatting are retained
    byte-for-byte.  This is intentionally append-only so re-extracting a larger
    catalog cannot overwrite work already done by a translator.
    """
    existing_bytes = path.read_bytes() if path.exists() else b""
    existing = existing_bytes.decode("utf-8-sig")
    present: set[int] = set()
    for line_number, raw in enumerate(existing.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = CANDIDATE_LINE_RE.match(line)
        if not match:
            raise ValueError(
                f"{path}:{line_number}: invalid candidate line; cannot merge"
            )
        key = int(match.group(1), 10)
        if key in present:
            raise ValueError(f"{path}:{line_number}: duplicate selector 0x{key:02X}")
        present.add(key)

    missing = [item for item in catalog.get("entries", [])
               if int(item["key"]) not in present]
    if not missing:
        return {"path": str(path), "existing_entries": len(present),
                "appended_entries": 0}
    newline = "\r\n" if b"\r\n" in existing_bytes else "\n"
    addition = text_candidate({"entries": missing}).replace("\n", newline)
    separator = (newline.encode("ascii")
                 if existing_bytes and not existing.endswith(("\n", "\r"))
                 else b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Append bytes so an existing BOM, line endings, and every existing byte
    # remain unchanged.
    path.write_bytes(existing_bytes + separator + addition.encode("utf-8"))
    return {"path": str(path), "existing_entries": len(present),
            "appended_entries": len(missing),
            "first_appended_selector": int(missing[0]["key"]),
            "last_appended_selector": int(missing[-1]["key"])}


def assert_controls(original: list[int], translated: list[int], key: int) -> None:
    original_controls = [token for token in original if token in FLOW_CONTROL_TOKENS]
    translated_controls = [token for token in translated if token in FLOW_CONTROL_TOKENS]
    if original_controls != translated_controls:
        raise ValueError(
            f"selector 0x{key:02X} changed protected controls: "
            f"original={original_controls!r}, translated={translated_controls!r}"
        )


def build_resource(source_path: Path, catalog_path: Path, output_path: Path,
                   program004: bytes, preserve_controls: bool,
                   state_count: int = STATE_COUNT,
                   selector_relocation: bool = False,
                   allow_grow: bool = False) -> dict[str, Any]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    return build_resource_catalog(source_path, catalog, output_path, program004,
                                  preserve_controls, state_count,
                                  selector_relocation=selector_relocation,
                                  allow_grow=allow_grow)


def build_resource_catalog(source_path: Path, catalog: dict[str, Any],
                           output_path: Path, program004: bytes,
                           preserve_controls: bool,
                           state_count: int = STATE_COUNT,
                           value_bits: int | None = None,
                           selector_relocation: bool = False,
                           allow_grow: bool = False,
                           selector_dram: bool = False) -> dict[str, Any]:
    source_data = source_path.read_bytes()
    layout = resource_layout(source_path)
    resource = resource_for_path(source_path, source_data)
    catalog_entries = {int(item["key"]): item for item in catalog.get("entries", [])}
    expected_keys = {int(item["key"]) for item in resource.entries}
    missing_keys = expected_keys - set(catalog_entries)
    if missing_keys:
        raise ValueError(
            f"catalog is missing {len(missing_keys)} selector entries"
        )
    if set(catalog_entries) != expected_keys:
        raise ValueError(
            f"catalog must contain exactly {len(expected_keys)} record entries"
        )
    if catalog.get("resource_id") != resource.resource_id:
        raise ValueError("catalog resource_id does not match source")
    codec = Codebook(program004, state_count=state_count, value_bits=value_bits)
    payloads: list[bytes] = []
    reports: list[dict[str, Any]] = []
    for source_item in resource.entries:
        key = source_item["key"]
        catalog_item = catalog_entries[key]
        expected_hex = catalog_item.get("source_payload_hex")
        if expected_hex and expected_hex.lower() != source_item["payload"].hex():
            raise ValueError(
                f"catalog/source mismatch at selector 0x{key:02X}; "
                "re-extract the catalog from this exact source"
            )
        original_tokens = normalize_tokens(catalog_item.get("original_tokens", []))
        translated_value = catalog_item.get("translation_tokens", original_tokens)
        translated_tokens = normalize_tokens(translated_value)
        if preserve_controls:
            assert_controls(original_tokens, translated_tokens, key)
        encoded = ({"payload": b"", "consumed_bits": 0, "padding_bits": 0}
                   if (not translated_tokens and source_item["length"] == 0)
                   else codec.encode(translated_tokens))
        payload = encoded["payload"]
        if len(payload) > 0xFF:
            raise ValueError(
                f"selector 0x{key:02X} encoded payload is {len(payload)} bytes; "
                "length prefix only supports 255 bytes"
            )
        payloads.append(payload)
        reports.append({
            "key": key,
            "old_length": source_item["length"],
            "new_length": len(payload),
            "old_tokens": len(original_tokens),
            "new_tokens": len(translated_tokens),
            "consumed_bits": encoded["consumed_bits"],
            "padding_bits": encoded["padding_bits"],
            "changed": payload != source_item["payload"],
        })
    block_end = (resource.record_end
                 if resource.record_end is not None else resource.data_end)
    capacity = block_end - resource.data_start
    relocation_report: dict[str, Any] | None = None
    external_selector_block: bytes | None = None
    if selector_dram:
        if selector_relocation:
            raise ValueError(
                "selector_dram cannot be combined with in-module selector relocation"
            )
        # Serialize every record at its new length outside the 5xx resource and
        # rebuild the bank offsets in the copied selector header. The original
        # file remains a stable 64 KiB image and only its selector pointer is
        # patched after the CD payload receives this block.
        external_selector_block = (
            rebuild_selector_header(resource, payloads, preserve_offsets=False)
            + pack_selector_block(resource, payloads, preserve_offsets=False)
        )
        result = bytearray(source_data)
        block_size = len(external_selector_block)
    elif selector_relocation:
        result, relocation_report = relocate_resource_bytes(
            source_data, payloads, allow_grow=allow_grow,
            record_layout=layout,
        )
        block_size = int(relocation_report["selector_new_bytes"])
    else:
        block = pack_selector_block(resource, payloads)
        if len(block) > capacity:
            raise ValueError(
                f"rewritten selector block is {len(block)} bytes, but the original "
                f"selector region has only {capacity} bytes; refusing to overwrite "
                "the unknown following region"
            )
        result = bytearray(source_data)
        result[resource.selector_offset:resource.data_start] = (
            rebuild_selector_header(resource, payloads, preserve_offsets=True)
        )
        result[resource.data_start:resource.data_start + len(block)] = block
        block_size = len(block)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(result)
    report = {
        "source": str(source_path),
        "output": str(output_path),
        "resource_id": resource.resource_id,
        "selector_offset": resource.selector_offset,
        "data_start": resource.data_start,
        "old_selector_bytes": capacity,
        "new_selector_bytes": block_size,
        "free_bytes": max(0, capacity - block_size),
        "selector_relocation": selector_relocation,
        "record_count": len(resource.entries),
        "old_record_end": resource.record_end,
        "changed_entries": sum(item["changed"] for item in reports),
        "preserve_controls": preserve_controls,
        "selector_dram": selector_dram,
        "selector_table_bytes": block_size,
        "selector_table_sha256": (
            hashlib.sha256(external_selector_block).hexdigest()
            if external_selector_block is not None else None
        ),
        "entries": reports,
    }
    if relocation_report is not None:
        report["relocation"] = relocation_report
    if external_selector_block is not None:
        report["_selector_block"] = external_selector_block
    return report


def verify_resource(path: Path, program004: bytes,
                    state_count: int = STATE_COUNT,
                    value_bits: int | None = None) -> dict[str, Any]:
    data = path.read_bytes()
    resource = resource_for_path(path, data)
    codec = Codebook(program004, state_count=state_count, value_bits=value_bits)
    exact = 0
    decoded_ok = 0
    mismatches: list[dict[str, Any]] = []
    for item in resource.entries:
        if not item["payload"]:
            decoded = {"tokens": []}
            encoded = {"payload": b""}
            roundtrip_tokens = []
        else:
            decoded = codec.decode(item["payload"])
            encoded = codec.encode(decoded["tokens"])
            roundtrip_tokens = codec.decode(encoded["payload"])["tokens"]
        if roundtrip_tokens == decoded["tokens"]:
            decoded_ok += 1
        if encoded["payload"] == item["payload"]:
            exact += 1
        else:
            consumed = decoded["consumed_bits"]
            original_bits = "".join(f"{byte:08b}" for byte in item["payload"])
            encoded_bits = "".join(f"{byte:08b}" for byte in encoded["payload"])
            mismatches.append({
                "key": item["key"],
                "old_length": len(item["payload"]),
                "new_length": len(encoded["payload"]),
                "consumed_bits": consumed,
                "original_consumed": original_bits[:consumed],
                "encoded_consumed": encoded_bits[:consumed],
                "original_padding": original_bits[consumed:],
                "encoded_padding": encoded_bits[consumed:],
            })
    return {
        "program": str(path),
        "resource_id": resource.resource_id,
        "selector_offset": f"0x{resource.selector_offset:04X}",
        "data_start": f"0x{resource.data_start:04X}",
        "data_end": f"0x{resource.data_end:04X}",
        "record_end": (f"0x{resource.record_end:04X}"
                       if resource.record_end is not None else None),
        "entries": len(resource.entries),
        "decoded_roundtrip": decoded_ok,
        "exact_payload_roundtrip": exact,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:20],
    }


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--program004", type=Path, required=True,
                        help="original D_SAVIOR/PROGRAM.004")
    parser.add_argument("--state-count", type=lambda value: int(value, 0),
                        default=STATE_COUNT,
                        help=("decoder state count; default 0x30B uses the game's "
                              "original variable-length PROGRAM.004 codebook; "
                              "0x400 is used by the extended-variable build"))
    parser.add_argument(
        "--name-translation", type=Path,
        default=DEFAULT_NAME_TRANSLATION,
        help=("translated PROGRAM.004 name catalog used for "
              "<NAME:0xNN:译名> markers"),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    extract = sub.add_parser("extract", help="write a token catalog")
    extract.add_argument("--program", type=Path, action="append", required=True)
    extract.add_argument("--output", type=Path,
                         help="catalog output for one --program")
    extract.add_argument("--output-dir", type=Path,
                         help="write PROGRAM.<id>.catalog.json for each program")
    extract.add_argument("--translation-template", type=Path,
                         help="write an editable key->text translation JSON")
    extract.add_argument("--translation-template-dir", type=Path,
                         help="write one editable translation JSON per program")
    extract.add_argument("--text-output", type=Path,
                         help="write one line-oriented text catalog")
    extract.add_argument("--text-output-dir", type=Path,
                         help="write one line-oriented text catalog per program")
    extract.add_argument(
        "--append-translation", type=Path,
        help=("append missing selector lines to an existing text translation "
              "draft without changing any existing line"),
    )
    extract.add_argument("--script-start", type=lambda value: int(value, 0),
                         help="optional PROGRAM.507 script range start")
    extract.add_argument("--script-end", type=lambda value: int(value, 0),
                         help="optional PROGRAM.507 script range end")
    extract.add_argument("--proofread-map", type=Path,
                         default=REPO_ROOT / "work/fonts/proofread/font-00/glyphs.csv")
    add_common_arguments(extract)

    build = sub.add_parser("build", help="rebuild one PROGRAM.5xx")
    build.add_argument("--source", type=Path, required=True)
    build.add_argument("--catalog", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--no-preserve-controls", action="store_true")
    build.add_argument("--relocate-selectors", action="store_true",
                       help="repack the selector block and patch in-module pointers")
    build.add_argument("--allow-grow", action="store_true",
                       help="allow the resource file to grow during relocation")
    add_common_arguments(build)

    compile_parser = sub.add_parser(
        "compile", help="compile editable translation text into token arrays"
    )
    compile_parser.add_argument("--catalog", type=Path, required=True)
    compile_parser.add_argument("--translations", type=Path, required=True)
    compile_parser.add_argument("--glyph-map", type=Path,
                                default=REPO_ROOT / "work/fonts/proofread/font-00/glyphs.csv")
    compile_parser.add_argument("--output", type=Path, required=True)
    compile_parser.add_argument("--no-preserve-controls", action="store_true")
    add_common_arguments(compile_parser)

    build_text = sub.add_parser(
        "build-text", help="compile editable text and rebuild one PROGRAM.5xx"
    )
    build_text.add_argument("--source", type=Path, required=True)
    build_text.add_argument("--catalog", type=Path, required=True)
    build_text.add_argument("--translations", type=Path, required=True)
    build_text.add_argument("--glyph-map", type=Path,
                            default=REPO_ROOT / "work/fonts/proofread/font-00/glyphs.csv")
    build_text.add_argument("--output", type=Path, required=True)
    build_text.add_argument("--compiled-catalog", type=Path,
                            help="also save the compiled catalog for review")
    build_text.add_argument("--no-preserve-controls", action="store_true")
    build_text.add_argument("--relocate-selectors", action="store_true",
                            help="repack the selector block and patch in-module pointers")
    build_text.add_argument("--allow-grow", action="store_true",
                            help="allow the resource file to grow during relocation")
    add_common_arguments(build_text)

    verify = sub.add_parser("verify", help="verify original payload roundtrips")
    verify.add_argument("--program", type=Path, action="append", required=True)
    verify.add_argument("--output", type=Path)
    add_common_arguments(verify)

    args = parser.parse_args()
    program004 = args.program004.read_bytes()
    name_map = load_name_translation(args.name_translation)
    if args.command == "extract":
        if args.output is not None and len(args.program) != 1:
            raise SystemExit("--output requires exactly one --program")
        if args.output is None and args.output_dir is None:
            raise SystemExit("provide --output or --output-dir")
        if args.script_end is not None and args.script_start is None:
            raise SystemExit("--script-end requires --script-start")
        if (args.translation_template is not None and
                args.translation_template_dir is not None):
            raise SystemExit("choose one translation template output option")
        if args.text_output is not None and args.text_output_dir is not None:
            raise SystemExit("choose one text output option")
        if args.text_output is not None and len(args.program) != 1:
            raise SystemExit("--text-output requires exactly one --program")
        if args.append_translation is not None and len(args.program) != 1:
            raise SystemExit("--append-translation requires exactly one --program")
        if args.translation_template is not None and len(args.program) != 1:
            raise SystemExit("--translation-template requires exactly one --program")
        for path in args.program:
            catalog = extract_catalog(path, program004, args.proofread_map,
                                      args.script_start, args.script_end,
                                      args.state_count, name_map)
            output = args.output if args.output is not None else (
                args.output_dir / f"{path.name}.catalog.json"
            )
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
            template_output = args.translation_template
            if template_output is None and args.translation_template_dir is not None:
                template_output = args.translation_template_dir / (
                    f"{path.name}.translations.json"
                )
            if template_output is not None:
                template = {
                    "format": "dark-savior-program5xx-translation-v1",
                    "catalog": str(output),
                    "entries": {
                        f"0x{item['key']:02X}": item["editable_text"]
                        for item in catalog["entries"]
                    },
                }
                template_output.parent.mkdir(parents=True, exist_ok=True)
                template_output.write_text(
                    json.dumps(template, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            text_output = args.text_output
            if text_output is None and args.text_output_dir is not None:
                text_output = args.text_output_dir / f"{path.name}.txt"
            if text_output is not None:
                text_output.parent.mkdir(parents=True, exist_ok=True)
                text_output.write_text(text_candidate(catalog),
                                       encoding="utf-8", newline="")
            merge_report = None
            if args.append_translation is not None:
                merge_report = append_missing_text_candidate(
                    args.append_translation, catalog
                )
            print(json.dumps({
                "program": str(path),
                "output": str(output),
                "resource_id": catalog["resource_id"],
                "entries": len(catalog["entries"]),
                "selector_offset": f"0x{catalog['selector_offset']:04X}",
                "data_start": f"0x{catalog['data_start']:04X}",
                "data_end": f"0x{catalog['data_end']:04X}",
                "record_count": catalog["record_count"],
                "append_translation": merge_report,
            }, ensure_ascii=False))
    elif args.command == "build":
        report = build_resource(args.source, args.catalog, args.output,
                                program004, not args.no_preserve_controls,
                                args.state_count,
                                selector_relocation=args.relocate_selectors,
                                allow_grow=args.allow_grow)
        print(json.dumps({
            key: value for key, value in report.items() if key != "entries"
        }, ensure_ascii=False, indent=2))
    elif args.command in ("compile", "build-text"):
        catalog = json.loads(args.catalog.read_text(encoding="utf-8-sig"))
        translations = translation_entries(
            json.loads(args.translations.read_text(encoding="utf-8-sig"))
        )
        glyph_map = load_glyph_map(args.glyph_map)
        compiled = compile_catalog(
            catalog, translations, glyph_map, program004,
            not args.no_preserve_controls,
            args.state_count, name_map,
        )
        if args.command == "compile":
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(compiled, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            summary = compiled["translation"]["compiled_entries"]
            print(json.dumps({
                "catalog": str(args.catalog),
                "output": str(args.output),
                "entries": len(summary),
                "changed_entries": sum(item["changed"] for item in summary),
                "encoded_bytes": sum(item["encoded_length"] + 1 for item in summary),
            }, ensure_ascii=False, indent=2))
        else:
            report = build_resource_catalog(
                args.source, compiled, args.output, program004,
                not args.no_preserve_controls,
                args.state_count,
                selector_relocation=args.relocate_selectors,
                allow_grow=args.allow_grow,
            )
            if args.compiled_catalog is not None:
                args.compiled_catalog.parent.mkdir(parents=True, exist_ok=True)
                args.compiled_catalog.write_text(
                    json.dumps(compiled, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            print(json.dumps({
                key: value for key, value in report.items() if key != "entries"
            }, ensure_ascii=False, indent=2))
    elif args.command == "verify":
        reports = [verify_resource(path, program004, args.state_count)
                   for path in args.program]
        result = {"resources": reports,
                  "all_exact": all(
                      item["exact_payload_roundtrip"] == item["entries"]
                      for item in reports
                  )}
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n",
                                   encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["all_exact"]:
            raise SystemExit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
