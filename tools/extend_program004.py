#!/usr/bin/env python3
"""Build the original-variable PROGRAM.004 extension used by translation builds.

The decoder returns a ten-bit logical token, but its codewords are a tree walk
whose length is determined by the tree stored in PROGRAM.004. The old helper
replaced that tree with a fixed-depth 10-bit tree. This module preserves the
original variable-length state trees, appends extension leaves only to states
that need them, and gives extension states a compact shared continuation tree.
The resulting table is still decoded by the game's original variable-length
reader; it is not a fixed 10-bit stream.

The expanded font is placed in the confirmed zero-filled tail. The byte-sized
advance table immediately following the bitmap is moved with it and receives
one zero entry for the terminator plus advances for newly written Chinese
glyphs taken from the corresponding font descriptor's bitmap-cell width. A
DRAM install copies that complete
extended payload before the
original initializer can reuse the PROGRAM.004 tail. Affected state trees may
be rebuilt, so original glyph slots and old codewords are not treated as
immutable translation constraints.
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import struct
import zlib
from pathlib import Path
from typing import Any


BASE = 0x00292000
TABLE_OFFSET = 0x28EC4
ORIGINAL_STATE_COUNT = 0x30B
STATE_COUNT = 0x400
TOKEN_MAX = 0x3FF
VALUE_BITS = 11
TERMINATOR = 0x30A
EXTENDED_GLYPH_FIRST = 0x30B

# ``extend_bytes`` can run the small 0x400-token smoke test without changing
# the legacy 10-bit defaults used by the source-code parser.  These values are
# deliberately scoped to one build invocation; the module is not concurrent.
_ACTIVE_STATE_COUNT = STATE_COUNT
_ACTIVE_TOKEN_MAX = TOKEN_MAX
_ACTIVE_VALUE_BITS = VALUE_BITS
_ACTIVE_TREE_LIMIT: int | None = None
_ACTIVE_EXTERNAL_LAYOUT = False
_EXTERNAL_FORWARD_CURSOR = 0
_EXTERNAL_BACKWARD_CURSOR = TABLE_OFFSET


def _active_state_count() -> int:
    return _ACTIVE_STATE_COUNT


def _active_token_max() -> int:
    return _ACTIVE_TOKEN_MAX


def _active_value_bits() -> int:
    return _ACTIVE_VALUE_BITS


def _active_tree_limit() -> int:
    return (_ACTIVE_TREE_LIMIT if _ACTIVE_TREE_LIMIT is not None
            else TREE_RUNTIME_SAFE_END)


def _advance_tree_cursor(cursor: int, block: dict[str, Any]) -> int:
    """Advance the forward allocator without following external backfill."""
    if _ACTIVE_EXTERNAL_LAYOUT:
        return _EXTERNAL_FORWARD_CURSOR
    return int(block["tree_end"])


def _tree_storage_offset() -> int:
    # The widened state table consumes the original gap after TABLE_OFFSET.
    # Start the relocated 11-bit trees immediately after that table so every
    # table entry remains representable as a signed 16-bit displacement.
    if _active_value_bits() == 11:
        return (TABLE_OFFSET + _active_state_count() * 2 + 3) & ~3
    return TREE_STORAGE_OFFSET

DESCRIPTOR_OFFSET = 0x15908
DESCRIPTOR_SIZE = 0x14
FONT_INDEX = 0
FONT01_INDEX = 1
FONT_WIDTH = 11
FONT_HEIGHT = 13
FONT_BPP = 1
FONT_FIRST = 0x021
FONT01_WIDTH = 11
FONT01_HEIGHT = 11
FONT01_FIRST = 0x021
FONT01_ORIGINAL_LAST = 0x0FD

# These ranges were checked against the extracted Japanese PROGRAM.004.  The
# tree range is inside the signed-offset window of the state table.  The
# extended font must remain inside the original PROGRAM.004 load size. The
# original image has a confirmed zero-filled range near its end, so the
# bitmap and relocated advance table fit without changing the loader's size.
TREE_STORAGE_OFFSET = 0x2D342
TREE_STORAGE_END = 0x2E000
# The loader/runtime keeps the bytes below this boundary intact.  The tail
# after it is reused as work RAM after PROGRAM.004 initialization.
TREE_RUNTIME_SAFE_END = 0x2DC00
# The game keeps its dialogue stream structure at a fixed place inside the
# module, and those bytes overwrite whatever the builder put there.  The range
# is absolute, not relative to the relocated tree: the tree start moves with
# the codebook geometry, while this window does not.  The startup hook carries
# the real contents of this window and writes them into DRAM; measured at the
# PROGRAM.004 init wrapper, exactly these 96 bytes differ from the disc image.
TREE_RUNTIME_CLOBBER_START = 0x2D30C
TREE_RUNTIME_CLOBBER_END = 0x2D36C
# The original module keeps a 444-byte table at file 0x2D186 (runtime
# 0x002BF186) that the game reads through a single literal at file 0x133EC; a
# two-snapshot test shows the game never writes its static part.  The ten-bit
# build stores its few relocated trees above it, so the table survives.  An
# eleven-bit build re-packs every tree, and a contiguous layout would run
# straight through it, which corrupts the dialogue background.  The allocator
# skips the window and the build restores its bytes afterwards, so the trees
# continue in the runtime clobber window instead.
TREE_GAME_TABLE_START = 0x2D186
TREE_GAME_TABLE_END = TREE_RUNTIME_CLOBBER_END
PROGRAM004_SAFE_START = 0x2D36C
PROGRAM004_SAFE_END = 0x2DC00
OVERFLOW_A_START = 0x2DC00
OVERFLOW_A_END = 0x2E000
OVERFLOW_B_START = 0x37D00
OVERFLOW_B_END = 0x3E000
# The logical codebook may cross the physical safe window.  The signed table
# offsets still need to address the complete logical range from TABLE_OFFSET.
TREE_VIRTUAL_END = TABLE_OFFSET + 0x8000
# Physical locations available to the early PROGRAM.004 hook.  The first
# range is the original codebook space; the latter two are copied before the
# game reuses them.  PROGRAM004_SAFE_* is deliberately absent.
TREE_STAGE_RANGES = (
    (0x00000, TREE_GAME_TABLE_START),
    (OVERFLOW_A_START, OVERFLOW_A_END),
    (OVERFLOW_B_START, OVERFLOW_B_END),
)
# Compatibility names used by existing font/layout reports.
FONT_STORAGE_OFFSET = OVERFLOW_B_START
FONT_STORAGE_END = OVERFLOW_B_END
# PROGRAM.507 occupies the runtime window 0x002C0000-0x002CFFFF.  The
# expanded font therefore cannot be copied from FONT_STORAGE_OFFSET after
# that resource has loaded.  Keep a second copy after the original file end,
# which maps at 0x002D0000 and remains outside the PROGRAM.507 window.
FONT_SOURCE_STORAGE_OFFSET = 0x3E000

# Saturn's 4 MiB DRAM cartridge is mapped by the Saturn bus at 0x22400000.
# The first longword is a process marker; the relocated bitmap and its
# byte-sized advance table follow immediately after it.
DRAM_BASE = 0x22400000
DRAM_DATA_OFFSET = 4
DRAM_MARKER = 0x44524D31  # "DRM1"
# The game reuses the PROGRAM.004 tail around 0x2BF340 as a runtime stream
# buffer after startup. Keep the decoder mirror in DRAM and preserve the
# original signed offsets by using the same table-to-tree displacement.
# Keep the mirror beyond the complete relocated font payload.  The previous
# 0x4000 placement overlapped the font bitmap/advance area and was overwritten
# as soon as the font copy completed.
# Keep the mirror at the end of the 4 MiB cartridge, away from the low DRAM
# workspace used by the game after startup.  The font remains at the base;
# only the table/tree mirror is relocated here.
DRAM_CODEBOOK_TABLE_OFFSET = 0x3F0000
DRAM_CODEBOOK_TREE_OFFSET = (
    DRAM_CODEBOOK_TABLE_OFFSET + TREE_STORAGE_OFFSET - TABLE_OFFSET
)

CD_SECTOR_SIZE = 2048
CD_PAYLOAD_HEADER_SIZE = 0x100
CD_PAYLOAD_MAGIC = b"DSCNDRM1"
CD_PAYLOAD_CRC_OFFSET = 0x0C
CD_DEFAULT_CODEBOOK_OFFSET = 0x10000
CD_HIRQ = 0x25890008
CD_CR1 = 0x25890018
# Use a longword at the transfer aperture: a word read can consume both
# FIFO words on Beetle, while Yabause-derived cores do not implement the
# register-window data alias (0x25890000) at all.
CD_DATA_PORT = 0x25818000
CD_DATA_ACCESS_BITS = 32
# Uncached A-bus cartridge IDs: 0x5A is 1 MiB and 0x5C is 4 MiB DRAM.
CART_ID_ADDRESS = 0x24FFFFFF
SUPPORTED_DRAM_CARTRIDGE_IDS = (0x5A, 0x5C)
MISSING_DRAM_MESSAGE = "  未发现1MB或4MB DRAM卡\n请安装后重新开始游戏"
SELECTOR_HOOK_ADDRESS = BASE + 0x12FCC
SELECTOR_HOOK_SIGNATURE = bytes.fromhex('4f2267435271d110410b6453')
# These literals are the four code paths that initialize the decoder context's
# table pointer. They all point at PROGRAM.004 + TABLE_OFFSET in the original.
TABLE_POINTER_SLOTS = (0x1A48, 0x2BB8, 0x2C1C, 0x2C8C)
# These literals point at the word immediately following the original state
# table.  That word is the decoder's initial state (0x030A).  Growing the
# table overwrites the old location, so keep the value in the appended tail
# and redirect all four users.
INITIAL_STATE_POINTER_SLOTS = (0x1A44, 0x2BB4, 0x2C18, 0x2C88)
INITIAL_STATE_VALUE = 0x030A
FONT_HOOK_OFFSET = 0x124
FONT_HOOK_ADDRESS = BASE + FONT_HOOK_OFFSET
# The variable-length decoder stores its table pointer in the context passed
# in R4.  Existing contexts can outlive the startup hook, so redirect this
# entry point as well as the static initializer literals.
DECODER_HOOK_ADDRESS = BASE + 0x13018
DECODER_STOLEN_WORDS = 6

# The eleven-bit value scaling hook replaces the decoder prologue at 0x2A50A4.
# Its jump patch is twelve bytes wide, so it displaces six original
# instructions; the last one restores the byte remainder mask in R5.
DECODER_VALUE_HOOK_WORDS = 6
DECODER_VALUE_MASK_INSTRUCTION = 0xE507  # mov #7,r5
DECODER_VALUE_STOLEN_WORDS = DECODER_VALUE_HOOK_WORDS
DECODER_VALUE_PATCH_WORDS = (0xD001, 0x402B, 0x0009, 0x0009)

CONTROL_TOKENS = {0x00, 0x02, 0x07, 0x20, 0x9A}
# A short, currently unused terminator-state leaf keeps extension glyphs
# compact while limiting the compatibility cost to one original token.
SPLIT_TOKEN = 0x067


def u16(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def u32(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def put_u32(data: bytearray, offset: int, value: int) -> None:
    struct.pack_into(">I", data, offset, value & 0xFFFFFFFF)


def _align4(data: bytearray) -> None:
    while len(data) % 4:
        data.extend(b"\x00")


class _Sh2Builder:
    """Small encoder for the instructions used by the DRAM startup hook."""

    def __init__(self, base_address: int) -> None:
        self.base_address = base_address
        self.data = bytearray()
        self.labels: dict[str, int] = {}
        self.literal_fixups: list[tuple[int, str]] = []
        self.branch_fixups: list[tuple[int, int, str]] = []

    @property
    def address(self) -> int:
        return self.base_address + len(self.data)

    def align4(self) -> None:
        while len(self.data) % 4:
            # Instruction streams are always even-sized, but embedded font
            # payloads can end on an odd byte.  A 2-byte NOP cannot converge
            # from an odd alignment, so use zero byte padding in that case.
            if len(self.data) % 2:
                self.data.append(0)
            else:
                self.emit16(0x0009)

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"duplicate SH-2 label: {name}")
        self.labels[name] = len(self.data)

    def emit16(self, value: int) -> None:
        self.data.extend(struct.pack(">H", value & 0xFFFF))

    def emit32(self, value: int) -> None:
        self.data.extend(struct.pack(">I", value & 0xFFFFFFFF))

    def literal(self, register: int, name: str) -> None:
        self.align4()
        self.literal_fixups.append((len(self.data), name))
        self.emit16(0xD000 | ((register & 0xF) << 8))

    def branch8(self, opcode: int, name: str) -> None:
        self.branch_fixups.append((len(self.data), opcode & 0xFF00, name))
        self.emit16(opcode & 0xFF00)

    def branch12(self, name: str) -> None:
        self.branch_fixups.append((len(self.data), 0xA000, name))
        self.emit16(0xA000)

    def finish(self, values: dict[str, int | str],
               trailing_data: list[tuple[str, bytes]] | None = None) -> bytes:
        self.align4()
        value_fixups: list[tuple[int, str]] = []
        for name, value in values.items():
            self.label(name)
            if isinstance(value, str):
                value_fixups.append((len(self.data), value))
                self.emit32(0)
            else:
                self.emit32(value)
        for name, payload in trailing_data or []:
            self.align4()
            self.label(name)
            self.data.extend(payload)
        for offset, name in value_fixups:
            if name not in self.labels:
                raise ValueError(f"missing SH-2 value label: {name}")
            struct.pack_into(">I", self.data, offset,
                             self.base_address + self.labels[name])
        for offset, name in self.literal_fixups:
            if name not in self.labels:
                raise ValueError(f"missing SH-2 literal label: {name}")
            instruction_address = self.base_address + offset
            target_address = self.base_address + self.labels[name]
            displacement = target_address - (instruction_address + 4)
            if displacement < 0 or displacement % 4:
                raise ValueError(f"invalid PC literal displacement for {name}")
            displacement //= 4
            if displacement > 0xFF:
                raise ValueError(f"PC literal is out of range for {name}")
            word = struct.unpack_from(">H", self.data, offset)[0]
            struct.pack_into(">H", self.data, offset,
                             word | displacement)
        for offset, opcode, name in self.branch_fixups:
            if name not in self.labels:
                raise ValueError(f"missing SH-2 branch label: {name}")
            instruction_address = self.base_address + offset
            target_address = self.base_address + self.labels[name]
            displacement = target_address - (instruction_address + 4)
            if displacement % 2:
                raise ValueError(f"unaligned SH-2 branch target for {name}")
            displacement //= 2
            limit = 2048 if opcode == 0xA000 else 128
            if not -limit <= displacement < limit:
                raise ValueError(f"short SH-2 branch is out of range for {name}")
            struct.pack_into(">H", self.data, offset,
                             opcode | (displacement & (limit * 2 - 1)))
        return bytes(self.data)


def put_bit(data: bytearray, bit_offset: int, value: int) -> None:
    byte_offset, remainder = divmod(bit_offset, 8)
    mask = 0x80 >> remainder
    if value:
        data[byte_offset] |= mask
    else:
        data[byte_offset] &= ~mask


def get_bit(data: bytes | bytearray, bit_offset: int) -> int:
    byte_offset, remainder = divmod(bit_offset, 8)
    return (data[byte_offset] >> (7 - remainder)) & 1


def extract_bits(data: bytes | bytearray, bit_offset: int,
                 bit_count: int) -> bytes:
    """Extract a bit-aligned range and repack it from its first bit."""
    if bit_offset < 0 or bit_count < 0:
        raise ValueError("bit range must be non-negative")
    if bit_offset + bit_count > len(data) * 8:
        raise ValueError("bit range is outside the source data")
    result = bytearray((bit_count + 7) // 8)
    for bit in range(bit_count):
        put_bit(result, bit, get_bit(data, bit_offset + bit))
    return bytes(result)


def descriptor(data: bytes | bytearray) -> dict[str, int]:
    offset = DESCRIPTOR_OFFSET + FONT_INDEX * DESCRIPTOR_SIZE
    return {
        "offset": offset,
        "width": u16(data, offset),
        "height": u16(data, offset + 2),
        "bpp": u16(data, offset + 4),
        "first": u16(data, offset + 6),
        "start": u32(data, offset + 8) - BASE,
        "end": u32(data, offset + 12) - BASE,
        "aux2": u32(data, offset + 16),
    }


def _font01_payload(report: dict[str, Any] | None) -> tuple[bytes, int, int, int] | None:
    """Return staged font-01 payload and its bitmap/advance geometry."""
    if not report or report.get("skipped"):
        return None
    payload_hex = report.get("extension_payload_hex")
    if not isinstance(payload_hex, str) or not payload_hex:
        return None
    try:
        payload = bytes.fromhex(payload_hex)
    except ValueError as error:
        raise ValueError("font-01 extension payload is not hexadecimal") from error
    glyph_count = int(report.get("glyph_count", 0))
    bitmap_bytes = int(report.get("bitmap_bytes", 0))
    advance_bytes = int(report.get("advance_bytes", glyph_count))
    expected_bitmap_bytes = (
        (glyph_count * FONT01_WIDTH * FONT01_HEIGHT + 7) // 8
    )
    if glyph_count <= FONT01_ORIGINAL_LAST - FONT01_FIRST:
        raise ValueError("font-01 extension report has no expanded glyphs")
    if bitmap_bytes != expected_bitmap_bytes or advance_bytes != glyph_count:
        raise ValueError("font-01 extension geometry is inconsistent")
    if len(payload) != bitmap_bytes + advance_bytes:
        raise ValueError(
            "font-01 extension payload size mismatch: "
            f"expected {bitmap_bytes + advance_bytes}, got {len(payload)}"
        )
    return payload, bitmap_bytes, advance_bytes, glyph_count


def validate_source(data: bytes) -> dict[str, int]:
    info = descriptor(data)
    actual = (info["width"], info["height"], info["bpp"], info["first"])
    expected = (FONT_WIDTH, FONT_HEIGHT, FONT_BPP, FONT_FIRST)
    if actual != expected:
        raise ValueError(f"unexpected dialogue font descriptor: {actual!r}")
    if not 0 <= info["start"] < info["end"] <= len(data):
        raise ValueError("dialogue font range is outside PROGRAM.004")
    glyph_bits = FONT_WIDTH * FONT_HEIGHT
    glyph_count = ((info["end"] - info["start"]) * 8) // glyph_bits
    if info["first"] + glyph_count - 1 != TERMINATOR - 1:
        raise ValueError(
            f"expected original font to end at 0x{TERMINATOR - 1:03X}, "
            f"got 0x{info['first'] + glyph_count - 1:03X}"
        )
    if data[TREE_STORAGE_OFFSET:TREE_STORAGE_END] != b"\0" * (
            TREE_STORAGE_END - TREE_STORAGE_OFFSET):
        raise ValueError("tree storage range is not zero-filled in the source")
    if not (FONT_STORAGE_OFFSET < FONT_STORAGE_END <= len(data)):
        raise ValueError("internal font storage is outside PROGRAM.004")
    if data[FONT_STORAGE_OFFSET:FONT_STORAGE_END] != b"\0" * (
            FONT_STORAGE_END - FONT_STORAGE_OFFSET):
        raise ValueError("font storage range is not zero-filled in the source")
    return info | {"glyph_count": glyph_count, "glyph_bits": glyph_bits}


def _load_original_codebook(data: bytes) -> Any:
    """Load the repository codec without making the extension a package API."""
    import importlib.util

    path = Path(__file__).with_name("rebuild_program5xx.py")
    spec = importlib.util.spec_from_file_location("program5xx_for_extension", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Codebook(data, state_count=ORIGINAL_STATE_COUNT)


def token_weights(data: bytes) -> list[int]:
    """Estimate original token frequency from the original state trees."""
    codec = _load_original_codebook(data)
    weights = [1] * (TOKEN_MAX + 1)
    for book in codec.by_state.values():
        for token in book:
            weights[token] += 1
    for token in CONTROL_TOKENS:
        weights[token] += ORIGINAL_STATE_COUNT
    return weights


def variable_tree(weights: list[int], tokens: list[int] | None = None
                  ) -> tuple[list[int], list[int], dict[int, str]]:
    """Return preorder shape, left-to-right values, and variable codewords."""
    if tokens is None:
        target_state_count = _active_state_count()
        target_token_max = _active_token_max()
        tokens = list(range(target_state_count))
    if len(weights) != len(tokens):
        raise ValueError("variable tree weights and token lists differ in length")

    serial = 0
    heap: list[tuple[int, int, tuple[Any, ...]]] = []
    for token, weight in zip(tokens, weights):
        heapq.heappush(heap, (weight, serial, ("leaf", token)))
        serial += 1
    while len(heap) > 1:
        left_weight, _, left = heapq.heappop(heap)
        right_weight, _, right = heapq.heappop(heap)
        heapq.heappush(
            heap,
            (left_weight + right_weight, serial, ("node", left, right)),
        )
        serial += 1
    root = heap[0][2]
    shape: list[int] = []
    leaves: list[int] = []
    codes: dict[int, str] = {}

    def visit(node: tuple[Any, ...], bits: str) -> None:
        if node[0] == "leaf":
            shape.append(1)
            token = int(node[1])
            leaves.append(token)
            codes[token] = bits
            return
        shape.append(0)
        visit(node[1], bits + "0")
        visit(node[2], bits + "1")

    visit(root, "")
    if len(shape) != 2 * len(tokens) - 1 or len(leaves) != len(tokens):
        raise ValueError("generated tree is not a full binary tree")
    code_lengths = {len(code) for code in codes.values()}
    if len(tokens) == STATE_COUNT and code_lengths == {10}:
        raise ValueError("generated codebook unexpectedly uses a fixed 10-bit tree")
    return shape, leaves, codes


def put_bits(data: bytearray, bit_offset: int, value: int, width: int) -> None:
    for index in range(width):
        put_bit(data, bit_offset + index,
                (value >> (width - index - 1)) & 1)


def _write_tree_block(data: bytearray, start: int, tokens: list[int],
                      weights: list[int]) -> dict[str, Any]:
    shape, leaves, codes = variable_tree(weights, tokens)
    return _write_shape_block(data, start, shape, leaves, codes)


def _write_shape_block(data: bytearray, start: int, shape: list[int],
                       leaves: list[int], codes: dict[int, str]
                       ) -> dict[str, Any]:
    value_bits = len(leaves) * _active_value_bits()
    shape_bits = len(shape)
    tree_start = start + (value_bits + 7) // 8
    tree_end = tree_start + (shape_bits + 7) // 8
    if tree_end > len(data):
        data.extend(b"\0" * (tree_end - len(data)))

    # Values are immediately before the byte-aligned tree start.  A partial
    # leading byte is padding; the decoder addresses values relative to the
    # tree start, so no padding is allowed between values.
    value_start_bit = tree_start * 8 - value_bits
    for index, token in enumerate(leaves):
        put_bits(data, value_start_bit + index * _active_value_bits(),
                 token, _active_value_bits())
    for index, bit in enumerate(shape):
        put_bit(data, tree_start * 8 + index, bit)
    tree_offset = tree_start - TABLE_OFFSET
    if not _ACTIVE_EXTERNAL_LAYOUT and not -0x8000 <= tree_offset <= 0x7FFF:
        raise ValueError(f"tree offset does not fit signed 16-bit table entries: {tree_offset}")
    lengths = [len(code) for code in codes.values()]
    return {
        "storage_start": start,
        "tree_start": tree_start,
        "tree_end": tree_end,
        "tree_offset": tree_offset,
        "value_bits": value_bits,
        "shape_bits": shape_bits,
        "tree_bytes": tree_end - start,
        "token_count": len(leaves),
        "code_length_min": min(lengths),
        "code_length_max": max(lengths),
        "code_length_counts": {
            str(length): lengths.count(length)
            for length in sorted(set(lengths))
        },
        "sample_codes": {
            f"0x{token:03X}": codes[token]
            for token in leaves
            if token in (0x00, 0x20, 0x21, TERMINATOR, 0x30B, TOKEN_MAX)
        },
    }


def _exact_tree(codec: Any, state: int) -> tuple[list[int], list[int], dict[int, str]]:
    """Recreate one original tree with its original codewords unchanged."""
    book = codec._derive_state(state)
    root: dict[str, Any] = {}
    for token, item in book.items():
        node = root
        bits = item["bits"]
        for bit in bits:
            node = node.setdefault(bit, {})
        node["token"] = token
    shape: list[int] = []
    leaves: list[int] = []
    codes: dict[int, str] = {}

    def visit(node: dict[str, Any], prefix: str) -> None:
        if "token" in node:
            shape.append(1)
            token = int(node["token"])
            leaves.append(token)
            codes[token] = prefix
            return
        shape.append(0)
        visit(node["0"], prefix + "0")
        visit(node["1"], prefix + "1")

    visit(root, "")
    return shape, leaves, codes


def _copy_exact_tree(data: bytearray, source: bytes, codec: Any, state: int,
                     start: int) -> dict[str, Any]:
    """Relocate a tree bit-for-bit when the physical table overwrites it."""
    book = codec._derive_state(state)
    count = len(book)
    value_bits = count * _active_value_bits()
    source_tree_start = TABLE_OFFSET + codec.image.s16(codec.table + 2 * state)
    shape_bits = max(item["tree_bits"] for item in book.values())
    tree_start = start + (value_bits + 7) // 8
    value_start = tree_start * 8 - value_bits
    source_value_start = source_tree_start * 8 - value_bits
    # The source image stores 10-bit leaves. Re-encode the logical token at
    # each original index into the widened 11-bit value area instead of
    # copying raw bits, which would shift every value after the first one.
    leaves = [token for token, _ in sorted(book.items(),
                                           key=lambda item: item[1]["index"])]
    for index, token in enumerate(leaves):
        put_bits(data, value_start + index * _active_value_bits(), token,
                 _active_value_bits())
    for bit in range(shape_bits):
        put_bit(data, tree_start * 8 + bit,
                get_bit(source, source_tree_start * 8 + bit))
    tree_end = tree_start + (shape_bits + 7) // 8
    codes = {token: item["bits"] for token, item in book.items()}
    lengths = [len(value) for value in codes.values()]
    return {
        "storage_start": start,
        "tree_start": tree_start,
        "tree_end": tree_end,
        "tree_offset": tree_start - TABLE_OFFSET,
        "value_bits": value_bits,
        "shape_bits": shape_bits,
        "tree_bytes": tree_end - start,
        "token_count": count,
        "code_length_min": min(lengths),
        "code_length_max": max(lengths),
        "code_length_counts": {
            str(length): lengths.count(length)
            for length in sorted(set(lengths))
        },
        "sample_codes": {
            f"0x{token:03X}": codes[token]
            for token in codes
            if token in (0x00, 0x20, 0x21, TERMINATOR, 0x30B, TOKEN_MAX)
        },
    }


def _append_tree_block(data: bytearray, source: bytes, start: int,
                       codec: Any, state: int, additions: set[int],
                       split_token: int | None = None,
                       keep_tokens: set[int] | None = None) -> dict[str, Any]:
    """Append leaves below one deliberately unused original leaf.

    The terminator tree has no spare prefix bits, so one rarely-used leaf is
    split into a variable subtree. Keeping the other prefixes in this one
    tree reduces unrelated changes; it is an implementation optimization,
    not a requirement that old codewords remain immutable.
    """
    original = codec._derive_state(state)
    if not original:
        # The translation reuses a glyph slot the original text never used, so
        # the original codebook has no tree for this state at all and there is
        # no leaf to split.  Build a fresh tree containing exactly the tokens
        # the translation needs after this state (the transition set already
        # includes the implicit terminator).
        tokens = sorted({TERMINATOR, *(keep_tokens or ()), *additions})
        weights = [4 if token == TERMINATOR else 1 for token in tokens]
        block = _write_tree_block(data, start, tokens, weights)
        block["rebuilt_empty_state"] = f"0x{state:03X}"
        return block
    if split_token is None:
        candidates = [token for token in original
                      if token not in CONTROL_TOKENS]
        if not candidates:
            candidates = list(original)
        # Keep the historical split leaf when available. Its codeword and
        # resulting selector sizes are part of the existing resource budget;
        # choosing a different deepest leaf can add bytes to otherwise
        # unchanged Japanese selectors.
        if SPLIT_TOKEN in candidates:
            split_token = SPLIT_TOKEN
        else:
            split_token = max(
                candidates,
                key=lambda token: (original[token]["tree_bits"], -token),
            )
    if split_token not in original:
        raise ValueError(f"split token 0x{split_token:03X} is not in state 0x{state:03X}")
    subtree_tokens = [split_token] + sorted(additions)
    subtree_weights = [max(2, len(original[split_token]["bits"]) + 1)] + [1] * len(additions)
    subtree_shape, subtree_leaves, subtree_codes = variable_tree(
        subtree_weights, subtree_tokens
    )
    source_tree_start = TABLE_OFFSET + codec.image.s16(codec.table + 2 * state)
    shape_bits = max(item["tree_bits"] for item in original.values())
    original_shape = [get_bit(source, source_tree_start * 8 + bit)
                      for bit in range(shape_bits)]
    split_bit = original[split_token]["tree_bits"] - 1
    shape = original_shape[:split_bit] + subtree_shape + original_shape[split_bit + 1:]
    leaves = [token for token, _ in sorted(original.items(),
                                           key=lambda item: item[1]["index"])]
    split_index = leaves.index(split_token)
    leaves[split_index:split_index + 1] = subtree_leaves
    codes = {
        token: item["bits"] for token, item in original.items()
        if token != split_token
    }
    split_prefix = original[split_token]["bits"]
    for token, bits in subtree_codes.items():
        codes[token] = split_prefix + bits
    block = _write_shape_block(data, start, shape, leaves, codes)
    block["split_token"] = f"0x{split_token:03X}"
    return block


def _tree_weights(codec: Any, tokens: list[int]) -> list[int]:
    presence = {token: 0 for token in tokens}
    for book in codec.by_state.values():
        for token in book:
            if token in presence:
                presence[token] += 1
    weights = [1 + presence[token] for token in tokens]
    for index, token in enumerate(tokens):
        if token in CONTROL_TOKENS:
            weights[index] += ORIGINAL_STATE_COUNT
    return weights


def _tree_windows() -> tuple[tuple[int, int], ...]:
    """Ranges a widened build must keep the relocated trees out of."""
    if _ACTIVE_EXTERNAL_LAYOUT:
        # The external codebook is not executed from PROGRAM.004, so the
        # module's game-table window is available as ordinary blob storage.
        return ()
    if _active_value_bits() == 10:
        return ()
    return ((TREE_GAME_TABLE_START, PROGRAM004_SAFE_END),)


def _tree_overlaps_protected(block: dict[str, Any]) -> bool:
    """True when a freshly written tree covers a protected range."""
    start = int(block["tree_start"])
    end = int(block["tree_end"])
    return any(start < window_end and end > window_start
               for window_start, window_end in _tree_windows())


def _place_tree(write: Any, cursor: int) -> dict[str, Any]:
    """Write one relocated tree, keeping it clear of every protected range."""
    global _EXTERNAL_FORWARD_CURSOR, _EXTERNAL_BACKWARD_CURSOR
    if _ACTIVE_EXTERNAL_LAYOUT:
        table_end = TABLE_OFFSET + _active_state_count() * 2
        block = write(cursor)
        tree_offset = int(block["tree_offset"])
        if (table_end <= int(block["storage_start"])
                and -0x8000 <= tree_offset <= 0x7FFF):
            _EXTERNAL_FORWARD_CURSOR = max(
                _EXTERNAL_FORWARD_CURSOR, int(block["tree_end"])
            )
            return block

        # The forward half has exhausted the positive signed-offset range.
        # Re-run the writer immediately before the table.  Tree block sizes
        # are independent of their absolute address, so the probe above gives
        # us the exact number of bytes needed for the backward placement.
        block_size = int(block["tree_end"]) - int(block["storage_start"])
        candidate = (_EXTERNAL_BACKWARD_CURSOR - block_size) & ~0x3
        block = write(candidate)
        tree_offset = int(block["tree_offset"])
        if (int(block["tree_end"]) > _EXTERNAL_BACKWARD_CURSOR
                or not -0x8000 <= tree_offset <= 0x7FFF):
            raise ValueError(
                "external codebook cannot place tree within signed 16-bit "
                f"offsets: start=0x{int(block['tree_start']):X}, "
                f"offset={tree_offset}"
            )
        _EXTERNAL_BACKWARD_CURSOR = int(block["storage_start"])
        return block
    block = write(cursor)
    if not _tree_overlaps_protected(block):
        return block
    for window_start, window_end in _tree_windows():
        if int(block["tree_start"]) < window_end \
                and int(block["tree_end"]) > window_start:
            block = write(window_end)
            if not _tree_overlaps_protected(block):
                break
    return block


def _stage_virtual_tree(data: bytearray, virtual_data: bytes,
                        start: int, end: int) -> list[dict[str, int]]:
    """Scatter a logical tree span into the P004 staging ranges.

    Table entries retain their logical offsets, while the early P001-dispatched
    hook copies each physical fragment into the matching DRAM offset.  The
    permanent hook window is never used as a source range.
    """
    if start < 0 or end < start:
        raise ValueError("invalid logical tree staging range")
    logical = start
    segments: list[dict[str, int]] = []
    for range_start, range_end in TREE_STAGE_RANGES:
        physical = max(range_start, start)
        if physical >= range_end:
            continue
        while physical < range_end and logical < end:
            for skip_start, skip_end in _tree_windows():
                if skip_start <= logical < skip_end:
                    logical = skip_end
                    break
            else:
                next_skip = min(
                    [skip_start for skip_start, _ in _tree_windows()
                     if skip_start > logical] + [end]
                )
                size = min(range_end - physical, end - logical,
                           next_skip - logical)
                if size <= 0:
                    raise ValueError("tree staging made no progress")
                data[physical:physical + size] = virtual_data[
                    logical:logical + size
                ]
                segments.append({
                    "logical_start": logical,
                    "physical_start": physical,
                    "size": size,
                })
                physical += size
                logical += size
    if logical < end:
        raise ValueError(
            "PROGRAM.004 staging ranges cannot hold the logical codebook: "
            f"remaining=0x{end - logical:X}"
        )
    return segments


def materialize_virtual_codebook(data: bytes,
                                 tree: dict[str, Any]) -> bytes:
    """Return a contiguous codebook view for offline resource compilation."""
    external_virtual = tree.get("_external_virtual_codebook")
    if external_virtual is not None:
        return bytes(external_virtual)
    start = int(tree["storage_start"])
    end = int(tree["storage_end"])
    result = bytearray(data)
    for item in tree.get("staging_segments", []):
        logical_start = int(item["logical_start"])
        physical_start = int(item["physical_start"])
        size = int(item["size"])
        result[logical_start:logical_start + size] = data[
            physical_start:physical_start + size
        ]
    if end > len(result):
        result.extend(b"\0" * (end - len(result)))
    return bytes(result)


def _external_codebook_layout(work: bytearray,
                              blocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Pack the external codebook around a table with signed tree offsets."""
    unique: dict[tuple[int, int], dict[str, Any]] = {}
    for block in blocks.values():
        key = (int(block["storage_start"]), int(block["tree_end"]))
        unique[key] = block
    if not unique:
        raise ValueError("external codebook has no tree blocks")
    blob_start = min(
        TABLE_OFFSET,
        *(int(block["storage_start"]) for block in unique.values()),
    )
    blob_end = max(
        TABLE_OFFSET + _active_state_count() * 2,
        *(int(block["tree_end"]) for block in unique.values()),
    )
    if blob_start < 0 or blob_end > len(work) or blob_start >= blob_end:
        raise ValueError(
            "external codebook layout is outside the virtual PROGRAM.004 image"
        )
    table_offset = TABLE_OFFSET - blob_start
    codebook = bytes(work[blob_start:blob_end])
    if table_offset + _active_state_count() * 2 > len(codebook):
        raise ValueError("external codebook does not contain the complete state table")
    return {
        "blob": codebook,
        "table_offset": table_offset,
        "blob_start": blob_start,
        "blob_end": blob_end,
        "tree_start": min(int(block["tree_start"]) for block in unique.values()),
        "tree_end": max(int(block["tree_end"]) for block in unique.values()),
        "block_count": len(unique),
    }


def write_variable_tree(data: bytearray,
                        transitions: dict[int, set[int]] | None = None
                        ) -> dict[str, Any]:
    """Build relocated extension trees without using the runtime work area.

    The first build pass has no transitions yet, so it receives one complete
    tree to make automatic glyph allocation permissive. The final pass keeps
    the original state trees and only appends extension leaves to states that
    actually need them. All extension states share a compact continuation tree
    containing the observed successors after an extension glyph.
    """
    source = bytes(data)
    # Build against a virtual contiguous image first.  The physical output is
    # scattered only after all signed table offsets have been finalized.
    work = bytearray(source)
    target_state_count = _active_state_count()
    target_token_max = _active_token_max()
    original = _load_original_codebook(source)
    extension_tokens = set(range(EXTENDED_GLYPH_FIRST, target_state_count))

    # The allocation prepass must accept every possible extension glyph after
    # an extension glyph (including consecutive extension glyphs), but it
    # does not need to expose those leaves from every original state: the
    # allocator accepts any unused extension token for the first edge from an
    # original state. Repack every original tree once and share one full
    # continuation tree to keep the prepass within the runtime-safe window.
    if transitions is None:
        cursor = _tree_storage_offset()
        blocks: dict[str, Any] = {}
        prepass_by_source: dict[tuple[int, int], dict[str, Any]] = {}
        for state in range(ORIGINAL_STATE_COUNT):
            # The first extension edge starts at the terminator state.  The
            # allocator accepts any unused extension token there, so the
            # original terminator tree need not be repacked in the prepass;
            # the shared continuation tree below is a superset of it.
            if state == TERMINATOR:
                continue
            book = original._derive_state(state)
            if not book:
                continue
            tree_start = TABLE_OFFSET + original.image.s16(
                original.table + 2 * state
            )
            shape_bits = max(item["tree_bits"] for item in book.values())
            tree_key = (tree_start, tree_start + (shape_bits + 7) // 8)
            block = prepass_by_source.get(tree_key)
            if block is None:
                block = _place_tree(
                        lambda at, state=state: _copy_exact_tree(
                        work, source, original, state, at
                    ),
                    cursor,
                )
                prepass_by_source[tree_key] = block
                blocks[f"prepass_0x{state:03X}"] = block
                cursor = _advance_tree_cursor(cursor, block)
                struct.pack_into(">h", work, TABLE_OFFSET + state * 2,
                             block["tree_offset"])
        continuation = _place_tree(
                lambda at: _write_tree_block(
                work, at, list(range(target_state_count)),
                _tree_weights(original, list(range(target_state_count))),
            ),
            cursor,
        )
        for state in range(TERMINATOR, target_state_count):
            struct.pack_into(">h", work, TABLE_OFFSET + state * 2,
                             continuation["tree_offset"])
        blocks["prepass_continuation"] = continuation
        cursor = _advance_tree_cursor(cursor, continuation)
        if not _ACTIVE_EXTERNAL_LAYOUT and _tree_storage_offset() < TREE_GAME_TABLE_START:
            work[TREE_GAME_TABLE_START:TREE_GAME_TABLE_END] = source[
                TREE_GAME_TABLE_START:TREE_GAME_TABLE_END
            ]
        if not _ACTIVE_EXTERNAL_LAYOUT and cursor > _active_tree_limit():
            raise ValueError(
                "extended variable codebook allocation prepass exceeds the "
                f"configured tree range; end=0x{cursor:X}, "
                f"limit=0x{_active_tree_limit():X}"
            )
        data[TABLE_OFFSET:TABLE_OFFSET + target_state_count * 2] = work[
            TABLE_OFFSET:TABLE_OFFSET + target_state_count * 2
        ]
        staging_segments = (_stage_virtual_tree(
            data, work, _tree_storage_offset(), cursor
        ) if _active_value_bits() == 11 and not _ACTIVE_EXTERNAL_LAYOUT else []) \
            if _active_value_bits() == 11 else [{
            "logical_start": _tree_storage_offset(),
            "physical_start": _tree_storage_offset(),
            "size": cursor - _tree_storage_offset(),
        }]
        external_layout = (_external_codebook_layout(work, blocks)
                           if _ACTIVE_EXTERNAL_LAYOUT else None)
        return {
            "storage_start": _tree_storage_offset(),
            "storage_end": cursor,
            "state_count": target_state_count,
            "modified_original_states": [],
            "modified_state_count": 0,
            "shared_tree_states": target_state_count - EXTENDED_GLYPH_FIRST,
            "continuation_states": ["0x30B", f"0x{target_token_max:03X}"],
            "blocks": blocks,
            "continuation": continuation,
            "uniform_10bit_tree": False,
            "staging_segments": staging_segments,
            "staging_end": max(
                (item["physical_start"] + item["size"]
                 for item in staging_segments),
                default=_tree_storage_offset(),
            ),
            "_external_virtual_codebook": bytes(work)
            if _ACTIVE_EXTERNAL_LAYOUT else None,
            "_external_codebook": (external_layout["blob"]
                                    if external_layout else None),
            "external_codebook_table_offset": (
                external_layout["table_offset"] if external_layout else None
            ),
            "external_codebook_blob_start": (
                external_layout["blob_start"] if external_layout else None
            ),
            "external_codebook_blob_end": (
                external_layout["blob_end"] if external_layout else None
            ),
        }

    requested = {
        int(state): {int(token) for token in values}
        for state, values in transitions.items()
        if 0 <= int(state) < target_state_count and values
    }
    invalid = sorted(
        token for values in requested.values() for token in values
        if not 0 <= token < target_state_count
    )
    if invalid:
        raise ValueError(
            f"transition token is outside {_active_value_bits()}-bit range: {invalid[0]}"
        )

    extension_tokens = {
        token for values in requested.values() for token in values
        if token >= EXTENDED_GLYPH_FIRST
    }
    # The final continuation tree only needs edges that occur after an
    # extension token in an actual compiled translation.  Adding every
    # control token here creates unreachable leaves and can push the tree
    # beyond the signed table-offset window for large translation sets.
    continuation_tokens = {TERMINATOR}
    for state, values in requested.items():
        if state >= EXTENDED_GLYPH_FIRST:
            continuation_tokens.update(values)
    continuation_tokens = sorted(continuation_tokens)

    cursor = _tree_storage_offset()
    blocks: dict[str, Any] = {}
    modified_states: list[int] = []
    relocated_states: list[int] = []
    shared_tree_blocks: dict[tuple[Any, ...], dict[str, Any]] = {}

    # Expanding the state table from 0x30B to 0x400 entries consumes the
    # bytes immediately after the original table.  The original state-0 tree
    # starts inside that range, so preserve it in the relocated tree area
    # unless this build is already replacing state 0 with an extension leaf.
    expanded_table_start = TABLE_OFFSET + ORIGINAL_STATE_COUNT * 2
    expanded_table_end = TABLE_OFFSET + _active_state_count() * 2
    # A ten-bit build leaves the leaf values exactly as the original stored
    # them, so every tree the widened table does not overwrite stays valid in
    # place and only the overwritten ones have to move.  An eleven-bit build
    # re-packs every leaf value, so *every* reachable tree has to be rewritten.
    relocate_only_overwritten = _active_value_bits() == 10
    modified_original_states = {
        state for state, values in requested.items()
        if state < ORIGINAL_STATE_COUNT and values
    }
    for state in range(ORIGINAL_STATE_COUNT):
        if state in modified_original_states:
            continue
        book = original._derive_state(state)
        if not book:
            continue
        tree_start = TABLE_OFFSET + original.image.s16(
            original.table + 2 * state
        )
        shape_bits = max(item["tree_bits"] for item in book.values())
        tree_end = tree_start + (shape_bits + 7) // 8
        if relocate_only_overwritten and (
                tree_start >= expanded_table_end or tree_end <= expanded_table_start):
            continue
        tree_key = ("original", tree_start, tree_end)
        block = shared_tree_blocks.get(tree_key)
        if block is None:
            block = _place_tree(
                lambda at: _copy_exact_tree(work, source, original, state, at),
                cursor,
            )
            shared_tree_blocks[tree_key] = block
            cursor = _advance_tree_cursor(cursor, block)
        blocks[f"relocated_0x{state:03X}"] = block
        struct.pack_into(">h", work, TABLE_OFFSET + state * 2,
                         block["tree_offset"])
        relocated_states.append(state)

    for state in sorted(requested):
        if state >= ORIGINAL_STATE_COUNT:
            continue
        additions = requested[state]
        if not additions:
            continue
        source_tree_start = TABLE_OFFSET + original.image.s16(
            original.table + 2 * state
        )
        source_book = original._derive_state(state)
        source_shape_bits = max(
            (item["tree_bits"] for item in source_book.values()),
            default=0,
        )
        tree_key = (
            "modified", source_tree_start, source_shape_bits,
            tuple(sorted(additions)),
        )
        block = shared_tree_blocks.get(tree_key)
        if block is None:
            block = _place_tree(
                lambda at: _append_tree_block(
                    work, source, at, original, state, additions,
                    keep_tokens=requested[state],
                ),
                cursor,
            )
            shared_tree_blocks[tree_key] = block
            cursor = _advance_tree_cursor(cursor, block)
        blocks[f"0x{state:03X}"] = block
        struct.pack_into(">h", work, TABLE_OFFSET + state * 2,
                         block["tree_offset"])
        modified_states.append(state)

    continuation = _place_tree(
        lambda at: _write_tree_block(work, at, continuation_tokens,
                                     _tree_weights(original, continuation_tokens)),
        cursor,
    )
    for state in range(EXTENDED_GLYPH_FIRST, target_state_count):
        struct.pack_into(">h", work, TABLE_OFFSET + state * 2,
                         continuation["tree_offset"])
    blocks["continuation"] = continuation
    cursor = _advance_tree_cursor(cursor, continuation)
    # A tree that crossed the protected window was rewritten after it, leaving a
    # stray copy behind; the game's own bytes must win.  Only builds whose
    # storage starts below the window do this, so the ten-bit layout (which
    # deliberately stores trees in the clobber window) is untouched.
    if not _ACTIVE_EXTERNAL_LAYOUT and _tree_storage_offset() < TREE_GAME_TABLE_START:
        for name, block in blocks.items():
            if _tree_overlaps_protected(block):
                raise ValueError(
                    f"relocated tree {name} overlaps the game table window "
                    f"0x{TREE_GAME_TABLE_START:X}-0x{TREE_GAME_TABLE_END:X}"
                )
        work[TREE_GAME_TABLE_START:TREE_GAME_TABLE_END] = source[
            TREE_GAME_TABLE_START:TREE_GAME_TABLE_END]
    if not _ACTIVE_EXTERNAL_LAYOUT and cursor > _active_tree_limit():
        raise ValueError(
            "extended variable codebook exceeds the configured tree range; "
            f"end=0x{cursor:X}, limit=0x{_active_tree_limit():X}"
        )
    data[TABLE_OFFSET:TABLE_OFFSET + target_state_count * 2] = work[
        TABLE_OFFSET:TABLE_OFFSET + target_state_count * 2
    ]
    if _active_value_bits() == 11 and not _ACTIVE_EXTERNAL_LAYOUT:
        staging_segments = _stage_virtual_tree(data, work,
                                                _tree_storage_offset(), cursor)
    elif _ACTIVE_EXTERNAL_LAYOUT:
        staging_segments = []
    else:
        data[_tree_storage_offset():cursor] = work[
            _tree_storage_offset():cursor
        ]
        staging_segments = [{
            "logical_start": _tree_storage_offset(),
            "physical_start": _tree_storage_offset(),
            "size": cursor - _tree_storage_offset(),
        }]
    external_layout = (_external_codebook_layout(work, blocks)
                       if _ACTIVE_EXTERNAL_LAYOUT else None)
    return {
        "storage_start": _tree_storage_offset(),
        "storage_end": cursor,
        "state_count": target_state_count,
        "modified_original_states": [f"0x{state:03X}"
                                      for state in modified_states],
        "modified_state_count": len(modified_states),
        "relocated_original_states": [f"0x{state:03X}"
                                      for state in relocated_states],
        "relocated_original_state_count": len(relocated_states),
        "shared_tree_states": target_state_count - EXTENDED_GLYPH_FIRST,
        "continuation_states": ["0x30B", f"0x{target_token_max:03X}"],
        "blocks": blocks,
        "continuation": continuation,
        "continuation_token_count": len(continuation_tokens),
        "uniform_10bit_tree": False,
        "staging_segments": staging_segments,
        "staging_end": max(
            (item["physical_start"] + item["size"]
             for item in staging_segments),
            default=_tree_storage_offset(),
        ),
        "_external_virtual_codebook": bytes(work)
        if _ACTIVE_EXTERNAL_LAYOUT else None,
        "_external_codebook": (external_layout["blob"]
                                if external_layout else None),
        "external_codebook_table_offset": (
            external_layout["table_offset"] if external_layout else None
        ),
        "external_codebook_blob_start": (
            external_layout["blob_start"] if external_layout else None
        ),
        "external_codebook_blob_end": (
            external_layout["blob_end"] if external_layout else None
        ),
    }


def copy_extended_font(data: bytearray, info: dict[str, int]) -> dict[str, Any]:
    target_token_max = _active_token_max()
    new_count = target_token_max - FONT_FIRST + 1
    new_bits = new_count * info["glyph_bits"]
    new_bytes = (new_bits + 7) // 8
    new_start = FONT_STORAGE_OFFSET
    new_end = new_start + new_bytes
    advance_start = info["end"]
    old_advance_end = advance_start + info["glyph_count"]
    new_advance_start = new_end
    new_advance_end = new_advance_start + new_count
    if new_advance_end > FONT_STORAGE_END:
        raise ValueError("extended dialogue font and advance table do not fit the zero range")
    if old_advance_end > len(data):
        raise ValueError("original dialogue font advance table is outside PROGRAM.004")
    for bit in range(info["glyph_count"] * info["glyph_bits"]):
        put_bit(data, new_start * 8 + bit,
                get_bit(data, info["start"] * 8 + bit))

    old_advance = bytes(data[advance_start:old_advance_end])
    data[new_advance_start:new_advance_start + len(old_advance)] = old_advance
    data[new_advance_start + (TERMINATOR - FONT_FIRST)] = 0
    extension_start = new_advance_start + (0x30B - FONT_FIRST)
    extension_count = target_token_max - EXTENDED_GLYPH_FIRST + 1
    data[extension_start:extension_start + extension_count] = bytes([FONT_WIDTH]) * extension_count

    descriptor_offset = info["offset"]
    put_u32(data, descriptor_offset + 8, BASE + new_start)
    put_u32(data, descriptor_offset + 12, BASE + new_end)
    return {
        "start": new_start,
        "end": new_end,
        "bytes": new_bytes,
        "first_token": FONT_FIRST,
        "last_token": target_token_max,
        "glyph_count": new_count,
        "terminator_token": TERMINATOR,
        "usable_glyph_slots": new_count - 1,
        "old_advance_file_range": [advance_start, old_advance_end],
        "advance_file_range": [new_advance_start, new_advance_end],
        "advance_bytes": new_count,
        "extension_advance": FONT_WIDTH,
    }


def _pc_literal_offset(instruction_offset: int, instruction: int) -> int:
    """Return the file offset addressed by a SH-2 ``mov.l @(pc),Rn``."""
    if instruction & 0xF000 != 0xD000:
        raise ValueError(f"expected PC-relative mov.l, got 0x{instruction:04X}")
    # SH-2 uses the word-aligned PC rounded down to a longword boundary for
    # PC-relative longword loads. The original instruction is at +0x126, so
    # its literal at +0x2C8 is deliberately not derived from +0x126+4.
    return (instruction_offset & ~3) + 4 + (instruction & 0xFF) * 4


def _build_dram_hook(code_address: int, marker_address: int,
                     marker_value: int, copy_segments: list[tuple[str, int, int, int]],
                     original_pointer_value: int,
                     preinit_copy_segments: list[tuple[str, int, int, int]]
                     | None = None,
                     table_pointer_slots: tuple[int, ...] = (),
                     table_pointer_value: int = 0,
                     preinit_guard_address: int = 0,
                     preinit_guard_value: int = 0,
                     tree_copy: tuple[int | bytes, int, int] | None = None,
                     embedded_extension_payload: bytes | None = None,
                     embedded_extension_bitmap_bytes: int = 0,
                     include_loader: bool = True,
                     standalone: bool = False,
                     clear_marker: bool = False
                     ) -> tuple[bytes, dict[str, int]]:
    """Build the trampoline and one-shot DRAM copy routine."""
    builder = _Sh2Builder(code_address)
    preinit_copy_segments = preinit_copy_segments or []

    def emit_copy_loop(source_name: str, destination_name: str,
                       size_name: str, loop_name: str) -> None:
        builder.literal(0, source_name)
        builder.literal(1, destination_name)
        builder.literal(2, size_name)
        builder.label(loop_name)
        builder.emit16(0x6304)  # mov.b @r0+,r3
        builder.emit16(0x2130)  # mov.b r3,@r1
        builder.emit16(0x7101)  # add #1,r1
        builder.emit16(0x4210)  # dt r2
        builder.branch8(0x8F00, loop_name)  # bf/s copy_loop
        builder.emit16(0x0009)  # delay slot

    def real_segments(segments):
        """Drop empty ranges: ``dt r2`` wraps at zero and would never stop."""
        return [item for item in segments if item[3] > 0]

    preinit_copy_segments = real_segments(preinit_copy_segments)
    copy_segments = real_segments(copy_segments)

    def emit_copy_loop_after_bitmap(destination_name: str,
                                    size_name: str, gap_name: str,
                                    loop_name: str,
                                    source_gap: int = 0) -> None:
        # The preceding extension-bitmap loop leaves r0 at the extension
        # advance source. The trailing-data writer aligns each labeled block
        # independently, so skip the padding before the embedded advance
        # block when the bitmap length is not longword aligned.
        if source_gap:
            if not 0 <= source_gap <= 3:
                raise ValueError("embedded extension source gap must fit an add immediate")
            builder.emit16(0x7000 | source_gap)  # add #gap,r0
        builder.literal(3, gap_name)
        builder.emit16(0x313C)  # add r3,r1
        builder.literal(2, size_name)
        builder.label(loop_name)
        builder.emit16(0x6304)  # mov.b @r0+,r3
        builder.emit16(0x2130)  # mov.b r3,@r1
        builder.emit16(0x7101)  # add #1,r1
        builder.emit16(0x4210)  # dt r2
        builder.branch8(0x8F00, loop_name)  # bf/s copy_loop
        builder.emit16(0x0009)  # delay slot

    builder.label("trampoline")
    builder.emit16(0x4F22)  # sts.l pr,@-r15
    # The copy loops change SR.T through dt/cmp. Save SR before using the
    # scratch registers and restore it before entering original code.
    builder.emit16(0x0002)  # stc sr,r0
    builder.emit16(0x2F06)  # mov.l r0,@-r15
    # The preinit mirror uses r0-r3. Preserve caller registers, restore them,
    # and then save them again across the original initializer.
    builder.emit16(0x2F26)  # mov.l r2,@-r15
    builder.emit16(0x2F36)  # mov.l r3,@-r15
    builder.emit16(0x2F46)  # mov.l r4,@-r15
    builder.emit16(0x2F56)  # mov.l r5,@-r15
    builder.emit16(0x2F16)  # mov.l r1,@-r15
    if preinit_copy_segments and preinit_guard_address:
        # The init wrapper can be called again after the PROGRAM.004 tail has
        # become a runtime work area.  Only the first call may read the
        # relocated codebook from that source; subsequent calls must retain the
        # already-copied DRAM mirror.
        builder.literal(0, "preinit_guard_address")
        builder.emit16(0x6502)  # mov.l @r0,r5
        builder.literal(1, "preinit_guard_value")
        builder.emit16(0x3510)  # cmp/eq r1,r5
        builder.branch8(0x8900, "preinit_done")  # bt preinit_done
        builder.emit16(0x0009)  # delay slot
    for name, source, destination, size in preinit_copy_segments:
        emit_copy_loop(f"{name}_source", f"{name}_destination",
                       f"{name}_size", f"preinit_copy_{name}")
    if tree_copy is not None:
        tree_source, _destination, _size = tree_copy
        if isinstance(tree_source, bytes):
            # ``mov.l @(pc),r0`` loads the value at the literal label.  The
            # embedded bytes are data, so load a pointer literal first instead
            # of interpreting the leading bytes as an address.
            emit_copy_loop("embedded_tree_pointer", "tree_destination",
                           "tree_size", "preinit_copy_tree")
        else:
            # The tree payload lives in a loaded image (for example IP.BIN), so
            # its address is a plain literal and no copy of it is embedded here.
            emit_copy_loop("tree_source", "tree_destination",
                           "tree_size", "preinit_copy_tree")
    if preinit_copy_segments and preinit_guard_address:
        builder.literal(0, "preinit_guard_address")
        builder.literal(1, "preinit_guard_value")
        builder.emit16(0x2012)  # mov.l r1,@r0
        builder.label("preinit_done")
    if standalone:
        builder.literal(0, "marker_address")
        builder.literal(1, "marker_value")
        builder.emit16(0x2012)  # mov.l r1,@r0
    elif not include_loader and clear_marker:
        # Cartridge RAM can survive a Ymir reset or a saved profile. The
        # deferred font hook must not mistake a previous run for a completed
        # copy in the current program image.
        builder.literal(0, "marker_address")
        builder.literal(1, "marker_clear_value")
        builder.emit16(0x2012)  # mov.l r1,@r0
    builder.emit16(0x61F6)  # mov.l @r15+,r1
    builder.emit16(0x65F6)  # mov.l @r15+,r5
    builder.emit16(0x64F6)  # mov.l @r15+,r4
    builder.emit16(0x63F6)  # mov.l @r15+,r3
    builder.emit16(0x62F6)  # mov.l @r15+,r2
    builder.emit16(0x60F6)  # mov.l @r15+,r0
    builder.emit16(0x400E)  # ldc r0,sr
    if standalone:
        builder.emit16(0x4F26)  # lds.l @r15+,pr
        builder.emit16(0x000B)  # rts
        builder.emit16(0x0009)
    else:
        # Loading the original function pointer uses r1 as a temporary.
        # Preserve the caller's r1 until the callee is entered.
        builder.emit16(0x2F16)  # mov.l r1,@-r15
        builder.literal(1, "original_pointer_value")
        builder.emit16(0x6012)  # mov.l @r1,r0
        builder.emit16(0x61F6)  # mov.l @r15+,r1
        builder.emit16(0x400B)  # jsr @r0
        builder.emit16(0x0009)  # delay slot
        if table_pointer_slots:
            # The original initializer must see its ROM table. Redirect
            # decoder contexts only after it returns.
            builder.emit16(0x2F06)  # mov.l r0,@-r15
            builder.emit16(0x2F16)  # mov.l r1,@-r15
            builder.literal(1, "table_pointer_value")
            for index, slot in enumerate(table_pointer_slots):
                builder.literal(0, f"table_pointer_slot_{index}")
                builder.emit16(0x2012)  # mov.l r1,@r0
            builder.emit16(0x61F6)  # mov.l @r15+,r1
            builder.emit16(0x60F6)  # mov.l @r15+,r0
        builder.emit16(0x4F26)  # lds.l @r15+,pr
        builder.emit16(0x000B)  # rts
        builder.emit16(0x0009)  # delay slot
    if include_loader:
        # The preinit copy loops advance r0 through their source ranges. Reload
        # the loader entry before calling it instead of jumping to tree end.
        # The loader has its own dt/cmp loops and therefore changes SR.T after
        # the first restore above. Save SR again so the original initializer
        # sees exactly the condition state it had at the hook entry.
        builder.emit16(0x0002)  # stc sr,r0
        builder.emit16(0x2F06)  # mov.l r0,@-r15
        builder.literal(0, "loader_address")
        builder.emit16(0x2F26)  # mov.l r2,@-r15
        builder.emit16(0x2F36)  # mov.l r3,@-r15
        builder.emit16(0x2F46)  # mov.l r4,@-r15
        builder.emit16(0x2F56)  # mov.l r5,@-r15
        builder.emit16(0x2F16)  # mov.l r1,@-r15
        builder.emit16(0x400B)  # jsr @r0
        builder.emit16(0x0009)  # delay slot
        builder.emit16(0x61F6)  # mov.l @r15+,r1
        builder.emit16(0x65F6)  # mov.l @r15+,r5
        builder.emit16(0x64F6)  # mov.l @r15+,r4
        builder.emit16(0x63F6)  # mov.l @r15+,r3
        builder.emit16(0x62F6)  # mov.l @r15+,r2
        builder.emit16(0x60F6)  # mov.l @r15+,r0 (saved SR)
        builder.emit16(0x400E)  # ldc r0,sr

    if include_loader:
        builder.align4()
        builder.label("loader_entry")
        builder.literal(4, "marker_address")
        builder.emit16(0x6542)  # mov.l @r4,r5
        builder.literal(2, "marker_value")
        builder.emit16(0x3520)  # cmp/eq r2,r5
        builder.branch8(0x8900, "loader_done")  # bt loader_done
        builder.emit16(0x0009)  # delay slot

        embedded_sources = {}
        if embedded_extension_payload is not None:
            embedded_sources = {
                # A PC-relative longword load reads an address literal, not
                # the payload bytes themselves.  Keep the pointer in the
                # value table and the bitmap in trailing data.
                "extension_bitmap": "embedded_extension_bitmap_pointer",
                "extension_advance": "embedded_extension_advance",
            }
        copy_order = list(copy_segments)
        if embedded_extension_payload is not None:
        # Keep the extension advance copy directly after its bitmap copy so
        # the source pointer can be carried in r0 between the two loops.
            by_name = {item[0]: item for item in copy_order}
            if "extension_bitmap" in by_name and "extension_advance" in by_name:
                extension_bitmap = by_name["extension_bitmap"]
                extension_advance = by_name["extension_advance"]
                copy_order = [item for item in copy_order
                              if item[0] not in {"extension_bitmap",
                                                 "extension_advance"}]
                insert_at = next(index for index, item in enumerate(copy_order)
                                 if item[0] == "original_bitmap") + 1
                copy_order[insert_at:insert_at] = [extension_bitmap,
                                                   extension_advance]
        for name, source, destination, size in copy_order:
            if (embedded_extension_payload is not None
                    and name == "extension_advance"):
                bitmap = next(item for item in copy_order
                              if item[0] == "extension_bitmap")
                gap = destination - (bitmap[2] + bitmap[3])
                if gap < 0:
                    raise ValueError("extension advance destination precedes bitmap end")
                emit_copy_loop_after_bitmap(
                    f"{name}_destination", f"{name}_size",
                    "extension_advance_destination_gap", f"copy_{name}",
                    ((-embedded_extension_bitmap_bytes) & 3))
            else:
                emit_copy_loop(embedded_sources.get(name, f"{name}_source"),
                               f"{name}_destination", f"{name}_size", f"copy_{name}")
        builder.literal(2, "marker_value_after_copy")
        builder.emit16(0x2422)  # mov.l r2,@r4
        builder.label("loader_done")
        builder.emit16(0x000B)  # rts
        builder.emit16(0x0009)  # delay slot

    builder.align4()
    values = {
        "marker_address": marker_address,
        "marker_value": marker_value,
        "marker_value_after_copy": marker_value,
        "marker_clear_value": 0,
        "original_pointer_value": original_pointer_value,
    }
    if include_loader:
        values["loader_address"] = code_address + builder.labels["loader_entry"]
    for name, source, destination, size in copy_segments:
        values[f"{name}_source"] = source
        values[f"{name}_destination"] = destination
        values[f"{name}_size"] = size
    if embedded_extension_payload is not None and include_loader:
        values["embedded_extension_bitmap_pointer"] = "embedded_extension_bitmap"
        bitmap = next(item for item in copy_segments
                      if item[0] == "extension_bitmap")
        advance = next(item for item in copy_segments
                       if item[0] == "extension_advance")
        gap = advance[2] - (bitmap[2] + bitmap[3])
        if gap < 0:
            raise ValueError("extension advance destination precedes bitmap end")
        values["extension_advance_destination_gap"] = gap
    if table_pointer_slots:
        values["table_pointer_value"] = table_pointer_value
        for index, slot in enumerate(table_pointer_slots):
            values[f"table_pointer_slot_{index}"] = BASE + slot
    if preinit_copy_segments and preinit_guard_address:
        values["preinit_guard_address"] = preinit_guard_address
        values["preinit_guard_value"] = preinit_guard_value
    for name, source, destination, size in preinit_copy_segments:
        values[f"{name}_source"] = source
        values[f"{name}_destination"] = destination
        values[f"{name}_size"] = size
    trailing_data: list[tuple[str, bytes]] = []
    if tree_copy is not None:
        tree_source, tree_destination, tree_size = tree_copy
        values["tree_destination"] = tree_destination
        values["tree_size"] = tree_size
        if isinstance(tree_source, bytes):
            values["embedded_tree_pointer"] = "embedded_tree"
            trailing_data.append(("embedded_tree", tree_source))
        else:
            values["tree_source"] = tree_source
    if embedded_extension_payload is not None:
        trailing_data.extend([
            ("embedded_extension_bitmap",
             embedded_extension_payload[:embedded_extension_bitmap_bytes]),
            ("embedded_extension_advance",
             embedded_extension_payload[embedded_extension_bitmap_bytes:]),
        ])
    code = builder.finish(values, trailing_data)
    labels = {
        name: code_address + offset for name, offset in builder.labels.items()
    }
    if include_loader:
        labels["loader"] = labels["loader_entry"]
    return code, labels


def prepare_dram_warning(data: bytes, glyph_map: dict[int, str]) -> dict[str, Any]:
    """Resolve the warning against this build's resident glyphs, never pin IDs."""
    info = descriptor(data)
    glyph_bits = info['width'] * info['height']
    if (info['start'], info['end'], info['first'], info['width'], info['height'],
            info['bpp']) != (0x16730, 0x19B35, FONT_FIRST, 11, 13, 1):
        raise ValueError('无 DRAM 提示校验失败：004 本地 font-00 布局不匹配')
    tokens = [0x07]  # Original dialogue-start control.
    mapping = {}
    failures = []
    for char in MISSING_DRAM_MESSAGE:
        if char == '\n':
            tokens.append(0)
            continue
        if char == ' ':
            tokens.append(0x20)
            continue
        candidates = sorted(token for token, value in glyph_map.items()
                            if value == char and FONT_FIRST <= token < TERMINATOR)
        if not candidates:
            failures.append(f'“{char}”缺少 004 本地字形（可能已移入扩展字库）')
            continue
        token = candidates[0]
        bit_start = info['start'] * 8 + (token - FONT_FIRST) * glyph_bits
        advance = data[info['end'] + token - FONT_FIRST]
        if not any(get_bit(data, bit_start + bit) for bit in range(glyph_bits)):
            failures.append(f'“{char}”的本地位图为空')
        if not 0 < advance <= FONT_WIDTH:
            failures.append(f'“{char}”的本地字距无效：{advance}')
        tokens.append(token)
        mapping[char] = token
    if failures:
        raise ValueError('无 DRAM 提示校验失败：' + '；'.join(dict.fromkeys(failures)))
    tokens.extend((0x02, 0xFFFF))  # Wait/end dialogue, then decoder EOF (-1).
    return {'message': MISSING_DRAM_MESSAGE, 'tokens': tokens,
            'glyphs': mapping, 'font_start': BASE + info['start'],
            'font_end': BASE + info['end']}


def _build_warning_selector(code_address: int, selector_table: int,
                            warning: dict[str, Any]) -> tuple[bytes, dict[str, int]]:
    """Intercept before bank/record reads; all 507 selectors share one message."""
    b = _Sh2Builder(code_address)
    b.label('warning_selector')
    b.literal(0, 'cart_id')
    b.emit16(0x6000)  # mov.b @r0,r0
    b.emit16(0x885A)  # cmp/eq #0x5A,r0
    b.branch8(0x8900, 'selector_normal')
    b.emit16(0x885C)  # cmp/eq #0x5C,r0
    b.branch8(0x8900, 'selector_normal')
    b.emit16(0x5141)  # mov.l @(4,r4),r1: context's selector table
    b.literal(0, 'selector_table')
    b.emit16(0x3100)  # cmp/eq r0,r1
    b.branch8(0x8B00, 'selector_normal')
    b.literal(1, 'message_pointer')
    b.emit16(0x2412)  # context table marker = resident message address
    b.emit16(0x1413)  # context cursor = same address
    # The caller already stored the destination text context at 0x002D00C4.
    # Force font-00 even if the previous selector used the small UI font.
    b.literal(0, 'text_context')
    b.emit16(0x6002)
    b.literal(1, 'font_descriptor')
    b.emit16(0x101A)  # mov.l r1,@(40,r0)
    b.emit16(0x000B)
    b.emit16(0x0009)
    b.label('selector_normal')
    b.emit16(0x4F22)
    b.emit16(0x6743)
    b.emit16(0x5271)
    # Re-encode the stolen PC-relative call instead of copying its displacement.
    b.literal(1, 'bank_helper')
    b.emit16(0x410B)
    b.emit16(0x6453)
    b.literal(1, 'selector_continue')
    b.emit16(0x412B)
    b.emit16(0x0009)
    code = b.finish({
        'cart_id': CART_ID_ADDRESS, 'selector_table': selector_table,
        'message_pointer': 'warning_message', 'text_context': 0x002D00C4,
        'font_descriptor': BASE + DESCRIPTOR_OFFSET,
        'bank_helper': 0x002A6988, 'selector_continue': SELECTOR_HOOK_ADDRESS + 12,
    }, [('warning_message', struct.pack('>' + 'H' * len(warning['tokens']),
                                       *warning['tokens']))])
    return code, {name: code_address + offset for name, offset in b.labels.items()}


def _build_cd_dram_hook(code_address: int, original_pointer_value: int,
                        directory_file_id: int, file_id: int,
                        sector_count: int, dram_address: int,
                        guard_address: int, guard_value: int,
                        table_pointer_slots: tuple[int, ...],
                        table_pointer_value: int,
                        resident_fonts: tuple[tuple[int, int, int], ...] = (),
                        restore_directory_file_id: int = 0,
                        ) -> tuple[bytes, dict[str, int]]:
    """Load one ISO file into DRAM through the Saturn CD Block.

    Enter a small payload directory and consume each 2048-byte sector with
    512 longword reads. Avoid directory paging: Yabause-derived Read File
    indexes the 256-entry cache without subtracting the page offset.
    """
    if not 2 <= directory_file_id <= 0xFF:
        raise ValueError("CD directory file id must fit in the first directory page")
    if not 2 <= file_id <= 0xFF:
        raise ValueError("CD payload file id must fit in the first directory page; use ZZCN/ZZCN.BIN")
    if not 0 <= restore_directory_file_id <= 0xFF:
        raise ValueError("CD return directory file id must fit in the first directory page")
    if dram_address % 4:
        raise ValueError("CD DRAM destination must be longword aligned")
    if not 1 <= sector_count <= 0xFFFF:
        raise ValueError("CD payload sector count must fit in 16 bits")

    builder = _Sh2Builder(code_address)
    pool_values: dict[str, int] = {}
    pool_fixups: list[tuple[int, str]] = []
    finish_fixups: list[int] = []
    label_counter = 0

    def unique(prefix: str) -> str:
        nonlocal label_counter
        label_counter += 1
        return f"{prefix}_{label_counter}"

    def emit16(value: int) -> None:
        builder.emit16(value)

    def mov_imm8(register: int, value: int) -> None:
        if not -128 <= value <= 255:
            raise ValueError(f"8-bit immediate is out of range: {value}")
        emit16(0xE000 | ((register & 0xF) << 8) | (value & 0xFF))

    def extu_b(register: int) -> None:
        emit16(0x600C | ((register & 0xF) << 8) | ((register & 0xF) << 4))

    def shll8(register: int) -> None:
        emit16(0x4018 | ((register & 0xF) << 8))

    def shll16(register: int) -> None:
        emit16(0x4028 | ((register & 0xF) << 8))

    def add_imm(register: int, value: int) -> None:
        if not -128 <= value <= 127:
            raise ValueError(f"signed 8-bit immediate is out of range: {value}")
        emit16(0x7000 | ((register & 0xF) << 8) | (value & 0xFF))

    def add_reg(source: int, target: int) -> None:
        emit16(0x300C | ((target & 0xF) << 8) | ((source & 0xF) << 4))

    def mov_reg(source: int, target: int) -> None:
        emit16(0x6003 | ((target & 0xF) << 8) | ((source & 0xF) << 4))

    def load_u16(register: int, value: int, temp: int) -> None:
        value &= 0xFFFF
        high = (value >> 8) & 0xFF
        low = value & 0xFF
        mov_imm8(register, high)
        if high:
            extu_b(register)
            shll8(register)
        if low == 0:
            return
        if low <= 0x7F:
            add_imm(register, low)
        else:
            mov_imm8(temp, low)
            extu_b(temp)
            add_reg(temp, register)

    def load_u32(register: int, value: int, temp: int, scratch: int) -> None:
        load_u16(register, (value >> 16) & 0xFFFF, temp)
        shll16(register)
        load_u16(scratch, value & 0xFFFF, temp)
        add_reg(scratch, register)

    def pooled_load(register: int, name: str, value: int) -> None:
        builder.align4()
        offset = len(builder.data)
        emit16(0xD000 | ((register & 0xF) << 8))
        pool_values[name] = value & 0xFFFFFFFF
        pool_fixups.append((offset, name))

    def emit_constant_pool() -> None:
        after = unique("constants_after")
        builder.branch8(0xA000, after)
        emit16(0x0009)
        builder.align4()
        for name, value in pool_values.items():
            builder.label(name)
            builder.emit32(value)
        builder.label(after)

    def jump_finish() -> None:
        builder.align4()
        emit16(0xD001)
        emit16(0x0009)
        emit16(0x402B)
        emit16(0x0009)
        finish_fixups.append(len(builder.data))
        builder.emit32(0)

    def clear_hirq() -> None:
        load_u16(0, 0xC000, 1)
        emit16(0x2401)  # mov.w r0,@r4

    def command(values: tuple[int, int, int, int]) -> None:
        for index, value in enumerate(values):
            load_u16(0, value, 1)
            emit16(0x2801)  # mov.w r0,@r8
            if index != 3:
                add_imm(8, 4)
        add_imm(8, -12)

    def wait_hirq(mask: int, name: str, timeout: int = 0x00100000) -> None:
        loop = unique(f"{name}_loop")
        ready = unique(f"{name}_ready")
        load_u32(6, timeout, 1, 2)
        builder.label(loop)
        emit16(0x6041)  # mov.w @r4,r0
        if mask > 0xFF:
            emit16(0x4019)  # shlr8 r0; HIRQ_EFLS is in the high byte
            mask >>= 8
        emit16(0xC800 | mask)  # tst #mask,r0
        builder.branch8(0x8B00, ready)  # bf ready
        emit16(0x4610)  # dt r6
        builder.branch8(0x8F00, loop)  # bf/s loop
        emit16(0x0009)
        jump_finish()
        builder.label(ready)

    def issue_and_wait(values: tuple[int, int, int, int], name: str) -> None:
        clear_hirq()
        command(values)
        wait_hirq(0x01, name)
        emit16(0x8586)  # mov.w @(12,r8),r0; acknowledge CR4 response

    builder.label("trampoline")
    emit16(0x4F22)  # sts.l pr,@-r15
    emit16(0x2F06)  # save original r0
    emit16(0x0002)  # stc sr,r0
    emit16(0x2F06)  # save sr
    for register in range(1, 11):
        emit16(0x2F06 | (register << 4))

    pooled_load(4, "hirq", CD_HIRQ)
    pooled_load(5, "dram_destination", dram_address)
    pooled_load(7, "guard_address", guard_address)
    pooled_load(8, "cr1", CD_CR1)
    pooled_load(3, "data_port", CD_DATA_PORT)
    emit_constant_pool()

    if resident_fonts:
        # Branch before the first DRAM read or CD command. Descriptors must be
        # restored BEFORE the original initializer creates rendering contexts.
        load_u32(0, CART_ID_ADDRESS, 1, 2)
        emit16(0x6000)
        emit16(0x885A)
        builder.branch8(0x8900, 'cart_present')
        emit16(0x885C)
        builder.branch8(0x8900, 'cart_present')
        for descriptor_address, bitmap_address, advance_address in resident_fonts:
            load_u32(0, descriptor_address, 1, 2)
            load_u32(3, bitmap_address, 1, 2)
            emit16(0x1032)  # mov.l r3,@(8,r0)
            load_u32(3, advance_address, 1, 2)
            emit16(0x1033)  # mov.l r3,@(12,r0)
        load_u32(0, BASE + 0x130DC, 1, 2)
        load_u16(3, 0xE609, 1)  # Native codebook leaves remain ten bits.
        emit16(0x2031)
        jump_finish()
        builder.label('cart_present')

    load_required = unique("load_required")
    emit16(0x6172)  # mov.l @r7,r1
    load_u32(2, guard_value, 6, 0)
    emit16(0x3120)  # cmp/eq r2,r1
    builder.branch8(0x8B00, load_required)  # bf load_required
    emit16(0x0009)
    jump_finish()
    builder.label(load_required)

    issue_and_wait((0x7500, 0, 0, 0), "abort")
    issue_and_wait((0x483C, 0, 0, 0), "reset_selector")
    wait_hirq(0x40, "selector_reset_complete")
    issue_and_wait((0x4401, 0, 0, 0), "filter_mode")
    issue_and_wait((0x4601, 0, 0, 0), "filter_connection")
    issue_and_wait((0x6000, 0, 0, 0), "sector_length")
    issue_and_wait((0x3000, 0, 0, 0), "connect_cd")
    issue_and_wait((0x7000, 0, 0x00FF, 0xFFFF), "root_directory")
    wait_hirq(0x0200, "root_directory_complete", 0x01000000)
    issue_and_wait((0x7000, 0, 0, directory_file_id), "payload_directory")
    wait_hirq(0x0200, "payload_directory_complete", 0x01000000)
    issue_and_wait((0x7400, 0, 0, file_id), "read_file")

    load_u16(9, sector_count, 1)
    sector_loop = unique("sector_loop")
    copy_loop = unique("sector_copy_loop")
    builder.label(sector_loop)
    # CSCT is an arrival event, not a buffer-nonempty condition. Other
    # commands clear it while sectors can accumulate in partition 0.
    load_u32(10, 0x00100000, 1, 2)
    sector_poll = unique("sector_poll")
    sector_available = unique("sector_available")
    builder.label(sector_poll)
    issue_and_wait((0x5100, 0, 0, 0), "sector_count")
    emit16(0x2008)  # tst r0,r0; CR4 contains the partition sector count
    builder.branch8(0x8B00, sector_available)
    emit16(0x4A10)  # dt r10
    builder.branch8(0x8F00, sector_poll)
    emit16(0x0009)
    jump_finish()
    builder.label(sector_available)
    issue_and_wait((0x6300, 0, 0, 1), "get_sector")
    wait_hirq(0x02, "sector_data_ready")
    load_u16(2, CD_SECTOR_SIZE // 4, 1)
    builder.label(copy_loop)
    emit16(0x6032)  # mov.l @r3,r0
    emit16(0x2502)  # mov.l r0,@r5
    add_imm(5, 4)
    emit16(0x4210)  # dt r2
    builder.branch8(0x8F00, copy_loop)
    emit16(0x0009)
    issue_and_wait((0x0600, 0, 0, 0), "end_sector")
    wait_hirq(0x80, "sector_transfer_complete")
    emit16(0x4910)  # dt r9
    sectors_done = unique("sectors_done")
    builder.branch8(0x8900, sectors_done)  # bt sectors_done
    builder.branch12(sector_loop)
    emit16(0x0009)
    builder.label(sectors_done)
    if restore_directory_file_id and restore_directory_file_id != directory_file_id:
        # Keep the game's original directory context after using ZZCN.
        issue_and_wait((0x7000, 0, 0x00FF, 0xFFFF), "return_root")
        wait_hirq(0x0200, "return_root_complete", 0x01000000)
        issue_and_wait((0x7000, 0, 0, restore_directory_file_id), "return_directory")
        wait_hirq(0x0200, "return_directory_complete", 0x01000000)
    load_u32(1, guard_value, 2, 6)
    emit16(0x2712)  # mov.l r1,@r7
    jump_finish()

    builder.label("finish")
    for register in range(10, 0, -1):
        emit16(0x60F6 | (register << 8))
    emit16(0x60F6)  # saved SR
    emit16(0x400E)  # ldc r0,sr
    emit16(0x60F6)  # original r0
    emit16(0x2F16)  # preserve r1 while resolving original init
    builder.literal(1, "original_pointer_value")
    emit16(0x6012)  # mov.l @r1,r0
    emit16(0x61F6)
    emit16(0x400B)  # jsr @r0
    emit16(0x0009)
    if table_pointer_slots:
        emit16(0x2F06)
        emit16(0x2F16)
        if resident_fonts:
            builder.literal(0, 'finish_cart_id')
            emit16(0x6000)
            emit16(0x885A)
            builder.branch8(0x8900, 'table_redirect')
            emit16(0x885C)
            builder.branch8(0x8B00, 'skip_table_redirect')
            builder.label('table_redirect')
            builder.literal(1, "table_pointer_value")
        for index, _slot in enumerate(table_pointer_slots):
            builder.literal(0, f"table_pointer_slot_{index}")
            emit16(0x2012)
        if resident_fonts:
            builder.label('skip_table_redirect')
        emit16(0x61F6)
        emit16(0x60F6)
    emit16(0x4F26)
    emit16(0x000B)
    emit16(0x0009)

    values: dict[str, int] = {
        "original_pointer_value": original_pointer_value,
        "table_pointer_value": table_pointer_value,
    }
    if resident_fonts:
        values['finish_cart_id'] = CART_ID_ADDRESS
    for index, slot in enumerate(table_pointer_slots):
        values[f"table_pointer_slot_{index}"] = BASE + slot
    code = builder.finish(values)
    mutable = bytearray(code)
    finish_address = code_address + builder.labels["finish"]
    for offset in finish_fixups:
        struct.pack_into(">I", mutable, offset, finish_address)
    for offset, name in pool_fixups:
        instruction_address = code_address + offset
        target_address = code_address + builder.labels[name]
        displacement = target_address - ((instruction_address + 4) & ~3)
        if displacement < 0 or displacement % 4 or displacement // 4 > 0xFF:
            raise ValueError(f"local PC literal is out of range for {name}")
        word = struct.unpack_from(">H", mutable, offset)[0]
        struct.pack_into(">H", mutable, offset, word | (displacement // 4))
    return bytes(mutable), {
        name: code_address + offset for name, offset in builder.labels.items()
    }


def _build_ip_relocation_stub(bootstrap_address: int,
                               source_address: int,
                               destination_address: int,
                               size: int) -> bytes:
    """Build the tiny IP-resident copier that materializes the main hook.

    The main hook is assembled for ``destination_address`` (0x06001000), but
    the Saturn IP image maps at 0x06002000.  This stub therefore copies the
    main hook from its safe IP source window to the required runtime address,
    restores the caller state, and jumps to the materialized code.
    """
    if bootstrap_address % 2 or source_address % 2 or destination_address % 2:
        raise ValueError("IP relocation addresses must be word aligned")
    if size <= 0:
        raise ValueError("IP relocation payload must not be empty")
    builder = _Sh2Builder(bootstrap_address)
    builder.emit16(0x0003)  # stc sr,r3
    builder.emit16(0x2F36)  # mov.l r3,@-r15
    builder.emit16(0x2F06)  # mov.l r0,@-r15
    builder.emit16(0x2F16)  # mov.l r1,@-r15
    builder.emit16(0x2F26)  # mov.l r2,@-r15
    builder.literal(0, "source")
    builder.literal(1, "destination")
    builder.literal(2, "size")
    builder.label("copy_loop")
    builder.emit16(0x6304)  # mov.b @r0+,r3
    builder.emit16(0x2130)  # mov.b r3,@r1
    builder.emit16(0x7101)  # add #1,r1
    builder.emit16(0x4210)  # dt r2
    builder.branch8(0x8F00, "copy_loop")  # bf/s copy_loop
    builder.emit16(0x0009)  # delay slot
    builder.emit16(0x62F6)  # mov.l @r15+,r2
    builder.emit16(0x61F6)  # mov.l @r15+,r1
    builder.emit16(0x60F6)  # mov.l @r15+,r0
    builder.emit16(0x63F6)  # mov.l @r15+,r3 (saved SR)
    builder.emit16(0x400E)  # ldc r3,sr
    builder.literal(0, "entry")
    builder.emit16(0x402B)  # jmp @r0
    builder.emit16(0x0009)  # delay slot
    return builder.finish({
        "source": source_address,
        "destination": destination_address,
        "size": size,
        "entry": destination_address,
    })


def _build_deferred_font_hook(code_address: int,
                              continuation_address: int,
                              marker_address: int, marker_value: int,
                              copy_segments: list[tuple[str, int, int, int]],
                              stolen_instructions: list[int]
                              ) -> tuple[bytes, dict[str, int]]:
    """Copy the font after PROGRAM.507 is mapped, then resume its caller."""
    builder = _Sh2Builder(code_address)
    # Empty ranges would make the ``dt``-counted copy loop wrap and never end.
    copy_segments = [item for item in copy_segments if item[3] > 0]

    for instruction in stolen_instructions:
        builder.emit16(instruction)

    for register, opcode in ((0, 0x2F06), (1, 0x2F16),
                             (2, 0x2F26), (3, 0x2F36)):
        builder.emit16(opcode)
    # This is an inline trampoline, so preserve the condition flag as well
    # as the general registers. The copy loops use dt/cmp and would otherwise
    # change SR.T before the original caller resumes at the continuation.
    builder.emit16(0x0002)  # stc sr,r0
    builder.emit16(0x2F06)  # mov.l r0,@-r15
    builder.literal(0, "marker_address")
    builder.emit16(0x6002)  # mov.l @r0,r0
    builder.literal(1, "marker_value")
    builder.emit16(0x3010)  # cmp/eq r1,r0
    builder.branch8(0x8900, "font_done")  # bt font_done
    builder.emit16(0x0009)

    def emit_copy_loop(source_name: str, destination_name: str,
                       size_name: str, loop_name: str) -> None:
        builder.literal(0, source_name)
        builder.literal(1, destination_name)
        builder.literal(2, size_name)
        builder.label(loop_name)
        builder.emit16(0x6304)  # mov.b @r0+,r3
        builder.emit16(0x2130)  # mov.b r3,@r1
        builder.emit16(0x7101)  # add #1,r1
        builder.emit16(0x4210)  # dt r2
        builder.branch8(0x8F00, loop_name)
        builder.emit16(0x0009)

    for name, source, destination, size in copy_segments:
        emit_copy_loop(f"{name}_source", f"{name}_destination",
                       f"{name}_size", f"copy_{name}")
    builder.literal(0, "marker_address")
    builder.literal(2, "marker_value")
    builder.emit16(0x2022)  # mov.l r2,@r0
    builder.label("font_done")
    builder.emit16(0x60F6)  # mov.l @r15+,r0 (saved SR)
    builder.emit16(0x400E)  # ldc r0,sr
    # Keep the saved r0 on the stack until the jump delay slot. Loading the
    # continuation into r0 must not expose that address to the original code.
    for opcode in (0x63F6, 0x62F6, 0x61F6):
        builder.emit16(opcode)
    builder.literal(0, "continuation_address")
    builder.emit16(0x402B)  # jmp @r0
    builder.emit16(0x60F6)  # mov.l @r15+,r0
    builder.align4()
    values = {
        "marker_address": marker_address,
        "marker_value": marker_value,
        "continuation_address": continuation_address,
    }
    for name, source, destination, size in copy_segments:
        values[f"{name}_source"] = source
        values[f"{name}_destination"] = destination
        values[f"{name}_size"] = size
    return builder.finish(values), {
        name: code_address + offset for name, offset in builder.labels.items()
    }


def _build_decoder_redirect_hook(code_address: int,
                                 decoder_address: int,
                                 continuation_address: int,
                                 table_pointer_value: int,
                                 stolen_instructions: list[int],
                                 warning_address: int = 0
                                 ) -> tuple[bytes, dict[str, int]]:
    """Rewrite a decoder context's table pointer before running its body.

    The decoder's first six instructions establish its stack frame, copy
    ``R4`` to ``R9``, and read the relocated table pointer. Replaying them
    here preserves the original ABI; the continuation starts at the first
    instruction after that initial context read.
    """
    if len(stolen_instructions) != DECODER_STOLEN_WORDS:
        raise ValueError(
            f"decoder hook must replay exactly {DECODER_STOLEN_WORDS} instructions"
        )
    builder = _Sh2Builder(code_address)
    builder.label("decoder_trampoline")
    if warning_address:
        builder.literal(1, 'warning_address')
        builder.emit16(0x6042)  # mov.l @r4,r0
        builder.emit16(0x3010)
        builder.branch8(0x8B00, 'decoder_check_cart')
        builder.label('warning_read')
        builder.emit16(0x5143)  # mov.l @(12,r4),r1
        builder.emit16(0x6011)  # sign-extend u16; FFFF returns EOF
        builder.emit16(0x4011)  # cmp/pz r0
        builder.branch8(0x8B00, 'warning_return')
        builder.emit16(0x7102)
        builder.emit16(0x1413)
        builder.label('warning_return')
        builder.emit16(0x000B)
        builder.emit16(0x0009)
        builder.label('decoder_check_cart')
        builder.literal(0, 'decoder_cart_id')
        builder.emit16(0x6000)
        builder.emit16(0x885A)
        builder.branch8(0x8900, 'decoder_dram')
        builder.emit16(0x885C)
        builder.branch8(0x8B00, 'decoder_native')
        builder.label('decoder_dram')
    builder.literal(1, "decoder_table_pointer")
    builder.emit16(0x2412)  # mov.l r1,@r4
    builder.label('decoder_native')
    for instruction in stolen_instructions:
        builder.emit16(instruction)
    builder.literal(0, "decoder_continuation")
    builder.emit16(0x402B)  # jmp @r0
    builder.emit16(0x0009)  # delay slot
    values = {
        "decoder_table_pointer": table_pointer_value,
        "decoder_continuation": continuation_address,
    }
    if warning_address:
        values.update(warning_address=warning_address, decoder_cart_id=CART_ID_ADDRESS)
    code = builder.finish(values)
    return code, {
        name: code_address + offset for name, offset in builder.labels.items()
    }


def _build_decoder_value_width_hook(code_address: int,
                                    continuation_address: int,
                                    stolen_instructions: list[int],
                                    check_cart: bool = False
                                    ) -> tuple[bytes, dict[str, int]]:
    """Replace the decoder's fixed ``index * 10`` arithmetic with ``* 11``.

    The jump patch installed at 0x2A50A4 is twelve bytes long (``mov.l
    @(4,PC),r0`` / ``jmp @r0`` / two NOPs / the four-byte target), so it
    overwrites six instructions: the five that build ``index * 10`` plus the
    ``mov #7,r5`` that supplies the byte remainder mask.  The hook therefore
    replays all six, derives the plain index from the existing 4x copy, adds it
    to the ten-bit result and returns to 0x2A50B0.  The separate immediate patch
    at 0x2A50DC changes the bit loop from ten iterations to eleven.
    """
    if len(stolen_instructions) != DECODER_VALUE_STOLEN_WORDS:
        raise ValueError(
            "decoder value hook must replay exactly "
            f"{DECODER_VALUE_STOLEN_WORDS} instructions"
        )
    if stolen_instructions[-1] != DECODER_VALUE_MASK_INSTRUCTION:
        raise ValueError(
            "decoder value hook must replay the remainder mask setup, got "
            f"0x{stolen_instructions[-1]:04X}"
        )
    builder = _Sh2Builder(code_address)
    builder.label("decoder_value_trampoline")
    for instruction in stolen_instructions:
        builder.emit16(instruction)
    if check_cart:
        builder.literal(0, 'value_cart_id')
        builder.emit16(0x6000)
        builder.emit16(0x885A)
        builder.branch8(0x8900, 'value_dram')
        builder.emit16(0x885C)
        builder.branch8(0x8B00, 'value_continue')
        builder.label('value_dram')
    # r1 currently contains index * 4; recover index, then add it to index * 10.
    builder.emit16(0x4121)  # shar r1
    builder.emit16(0x4121)  # shar r1
    builder.emit16(0x321C)  # add r1,r2 => index * 11
    builder.label('value_continue')
    builder.literal(0, "decoder_value_continuation")
    builder.emit16(0x402B)  # jmp @r0
    builder.emit16(0x0009)  # delay slot
    values = {
        "decoder_value_continuation": continuation_address,
    }
    if check_cart:
        values['value_cart_id'] = CART_ID_ADDRESS
    code = builder.finish(values)
    return code, {
        name: code_address + offset for name, offset in builder.labels.items()
    }


def install_dram_font(data: bytes, font_report: dict[str, Any] | None = None,
                      config: dict[str, Any] | None = None,
                      selector_tables: list[dict[str, Any]] | None = None
                      ) -> tuple[bytes, dict[str, Any]]:
    """Install the final font in DRAM and hook the PROGRAM.004 init.

    ``data`` still contains the fully patched temporary font at this point.
    The production ``internal`` mode copies the complete, bit-contiguous
    extended bitmap and advance table from PROGRAM.004's temporary storage
    before the original initializer can reuse that tail. The older split modes
    are retained for standalone probes only; they must not be used for the
    game build because their external source is subject to module load order.
    """
    options = config or {}
    selector_tables = list(selector_tables or [])
    dram_base = int(options.get("base", DRAM_BASE), 0) \
        if isinstance(options.get("base", DRAM_BASE), str) \
        else int(options.get("base", DRAM_BASE))
    marker_value = int(options.get("marker", DRAM_MARKER), 0) \
        if isinstance(options.get("marker", DRAM_MARKER), str) \
        else int(options.get("marker", DRAM_MARKER))
    data_offset = int(options.get("data_offset", DRAM_DATA_OFFSET), 0) \
        if isinstance(options.get("data_offset", DRAM_DATA_OFFSET), str) \
        else int(options.get("data_offset", DRAM_DATA_OFFSET))
    hook_address = int(options.get("hook", FONT_HOOK_ADDRESS), 0) \
        if isinstance(options.get("hook", FONT_HOOK_ADDRESS), str) \
        else int(options.get("hook", FONT_HOOK_ADDRESS))
    code_storage = str(options.get("code_storage", "program004_tail"))
    if code_storage not in (
            "program004_tail", "ip_high", "program004_stage_high",
            "program004_safe"):
        raise ValueError(
            "dram_font.code_storage must be program004_tail, ip_high, "
            "program004_stage_high, or program004_safe"
        )
    # Where the decoder reads its codebook from.  ``dram_mirror`` copies the
    # state table and every tree into the cartridge and redirects the decoder
    # there, which is required when the trees live in memory the game reuses.
    # ``in_place`` keeps the trees inside the module image, so the decoder keeps
    # using the module's own table and the startup hook stays small.
    codebook_storage = str(options.get("codebook_storage", "dram_mirror"))
    if codebook_storage not in ("dram_mirror", "in_place"):
        raise ValueError("dram_font.codebook_storage must be dram_mirror or in_place")
    codebook_in_place = codebook_storage == "in_place"
    high_code_address = int(options.get("high_code_address", 0x06003240), 0) \
        if isinstance(options.get("high_code_address", 0x06003240), str) \
        else int(options.get("high_code_address", 0x06003240))
    high_code_capacity = int(options.get("high_code_capacity", 0x1000), 0) \
        if isinstance(options.get("high_code_capacity", 0x1000), str) \
        else int(options.get("high_code_capacity", 0x1000))
    ip_base = int(options.get("ip_base", 0x06002000), 0) \
        if isinstance(options.get("ip_base", 0x06002000), str) \
        else int(options.get("ip_base", 0x06002000))
    ip_code_source_address = int(
        options.get("ip_code_source_address", 0x06004000), 0
    ) if isinstance(options.get("ip_code_source_address", 0x06004000), str) else int(
        options.get("ip_code_source_address", 0x06004000)
    )
    ip_bootstrap_address = int(
        options.get("ip_bootstrap_address", 0x06003240), 0
    ) if isinstance(options.get("ip_bootstrap_address", 0x06003240), str) else int(
        options.get("ip_bootstrap_address", 0x06003240)
    )
    decoder_hook_address = int(options.get("decoder_hook", DECODER_HOOK_ADDRESS), 0) \
        if isinstance(options.get("decoder_hook", DECODER_HOOK_ADDRESS), str) \
        else int(options.get("decoder_hook", DECODER_HOOK_ADDRESS))
    decoder_value_hook_address = int(
        options.get("decoder_value_hook", BASE + 0x130A4), 0
    ) if isinstance(options.get("decoder_value_hook", BASE + 0x130A4), str) else int(
        options.get("decoder_value_hook", BASE + 0x130A4)
    )
    decoder_loop_count_address = BASE + 0x130DC
    defer_font = bool(options.get("defer_font", False))
    font_load_hook_address = int(options.get("font_load_hook", BASE + 0x1378A), 0) \
        if isinstance(options.get("font_load_hook", BASE + 0x1378A), str) \
        else int(options.get("font_load_hook", BASE + 0x1378A))
    if data_offset < 4 or data_offset % 4:
        raise ValueError("dram_font.data_offset must be a 4-byte-aligned offset >= 4")
    if hook_address < BASE or hook_address >= BASE + len(data):
        raise ValueError(f"DRAM font hook is outside PROGRAM.004: 0x{hook_address:08X}")
    if decoder_hook_address < BASE or decoder_hook_address >= BASE + len(data):
        raise ValueError(
            f"DRAM decoder hook is outside PROGRAM.004: 0x{decoder_hook_address:08X}"
        )
    if decoder_hook_address % 2:
        raise ValueError("DRAM decoder hook must be word aligned")
    if decoder_value_hook_address < BASE or decoder_value_hook_address >= BASE + len(data):
        raise ValueError(
            f"DRAM decoder value hook is outside PROGRAM.004: 0x{decoder_value_hook_address:08X}"
        )
    if decoder_value_hook_address % 2:
        raise ValueError("DRAM decoder value hook must be word aligned")
    if defer_font and options.get("source_mode") in (
            "split_embedded", "p004_segments", "p004_old_plus_p352",
            "cd_file"):
        # The deferred hook would have to carry the embedded extension payload
        # inside its own instruction blob, which this build does not lay out.
        raise ValueError(
            "dram_font.defer_font is not supported together with "
            "source_mode=split_embedded"
        )

    result = bytearray(data)
    # The expanded 0x400-entry table occupies the original table's adjacent
    # data area, including the shared initial-state word.  Capture that word
    # before any table rewrite and relocate it after the source payload.
    initial_state_pointer = u32(result, INITIAL_STATE_POINTER_SLOTS[0])
    if any(u32(result, slot) != initial_state_pointer
           for slot in INITIAL_STATE_POINTER_SLOTS[1:]):
        raise ValueError("PROGRAM.004 initial-state pointer literals disagree")
    initial_state_offset = initial_state_pointer - BASE
    if not 0 <= initial_state_offset <= len(result) - 2:
        raise ValueError("PROGRAM.004 initial-state pointer is outside the image")
    # ``data`` may already contain the expanded table, so the old location can
    # no longer be read here.  Its value is fixed by the original image and is
    # validated by the pointer target in the unmodified source.
    initial_state_value = INITIAL_STATE_VALUE
    descriptor_info = descriptor(result)
    target_token_max = _active_token_max()
    source_mode = options.get("source_mode", "single")
    font01_info = _font01_payload((font_report or {}).get("font01"))
    font01_payload = font01_info[0] if font01_info else b""
    font01_bitmap_bytes = font01_info[1] if font01_info else 0
    font01_advance_bytes = font01_info[2] if font01_info else 0
    font01_glyph_count = font01_info[3] if font01_info else 0
    segmented_p004 = options.get("source_mode") in (
        "p004_segments", "p004_old_plus_p352", "cd_file")
    glyph_count = int((font_report or {}).get(
        "glyph_count", target_token_max - descriptor_info["first"] + 1
    ))
    if (not segmented_p004 and
            descriptor_info["first"] + glyph_count - 1 != target_token_max):
        raise ValueError(
            "DRAM font installation requires the complete extended dialogue font"
        )
    bitmap_start = descriptor_info["start"]
    bitmap_end = descriptor_info["end"]
    advance_start = bitmap_end
    payload_end = advance_start + glyph_count
    if not 0 <= bitmap_start < bitmap_end <= payload_end <= len(result):
        raise ValueError("temporary dialogue font and advance table are outside PROGRAM.004")
    payload = bytes(result[bitmap_start:payload_end])
    font01_destination = None
    if font01_info and source_mode not in (
            "internal", "single", "cd_file"):
        raise ValueError(
            "expanded font-01 requires dram_font.source_mode=internal or cd_file"
        )
    if font01_info and source_mode in ("internal", "single"):
        payload += font01_payload
    extension_payload = b""
    if source_mode not in ("single", "internal", "split", "split_embedded",
                           "p004_segments", "p004_old_plus_p352", "cd_file"):
        raise ValueError(
            "dram_font.source_mode must be single, internal, split, "
            "split_embedded, p004_segments, p004_old_plus_p352, or cd_file"
        )
    external_source_address = options.get("source_address")
    if source_mode == "internal":
        # The original PROGRAM.004 image overlaps the fixed PROGRAM.507
        # runtime window from 0x002C0000 through 0x002CFFFF.  The temporary
        # font at FONT_STORAGE_OFFSET is therefore replaced before the init
        # hook can copy it.  Stage the startup source after the original image
        # so it maps at 0x002D0000, immediately beyond PROGRAM.507.
        source_storage_offset = FONT_SOURCE_STORAGE_OFFSET
        source_storage_end = source_storage_offset + len(payload)
        if source_storage_offset % 4:
            raise ValueError("internal font source storage must be 4-byte aligned")
        if len(result) < source_storage_end:
            result.extend(b"\0" * (source_storage_end - len(result)))
        if result[source_storage_offset:source_storage_end] != b"\0" * len(payload):
            raise ValueError("internal font source storage would overwrite non-zero data")
        result[source_storage_offset:source_storage_end] = payload
        source_address = BASE + source_storage_offset
    elif source_mode == "split_embedded":
        # PROGRAM.507 is loaded after PROGRAM.004 initialization. Its tail
        # cannot be used as the startup hook's source, so stage the extension
        # payload in PROGRAM.004's zero-filled tail below.
        source_storage_offset = None
        source_storage_end = None
        source_address = None
    elif source_mode in ("p004_segments", "p004_old_plus_p352", "cd_file"):
        source_storage_offset = None
        source_storage_end = None
        source_address = None
    elif external_source_address is not None:
        source_address = int(external_source_address, 0) \
            if isinstance(external_source_address, str) else int(external_source_address)
        source_storage_offset = None
        source_storage_end = None
    elif source_mode == "single":
        # This legacy mode is retained for standalone probes.  It is not
        # suitable for the game build because the loader uses a fixed module
        # mapping and does not expose bytes appended past PROGRAM.004's image.
        source_storage_offset = int(options.get(
            "source_storage_offset", FONT_SOURCE_STORAGE_OFFSET
        ), 0) if isinstance(options.get("source_storage_offset",
                                          FONT_SOURCE_STORAGE_OFFSET), str) else int(
            options.get("source_storage_offset", FONT_SOURCE_STORAGE_OFFSET)
        )
        if source_storage_offset < len(result):
            raise ValueError("font source storage must be outside the original PROGRAM.004 image")
        if source_storage_offset % 4:
            raise ValueError("font source storage must be 4-byte aligned")
        source_storage_end = source_storage_offset + len(payload)
        if len(result) < source_storage_end:
            result.extend(b"\0" * (source_storage_end - len(result)))
        if result[source_storage_offset:source_storage_end] != b"\0" * len(payload):
            raise ValueError("font source storage would overwrite non-zero data")
        result[source_storage_offset:source_storage_end] = payload
        source_address = BASE + source_storage_offset
    else:
        raise ValueError(
            "split DRAM font source requires dram_font.source_address"
        )
    # Use the appended image tail so the relocated value survives the game's
    # normal PROGRAM.004 work-area reuse.  Internal mode already stages the
    # complete font there; place the state slot after that payload.
    #
    # The original state pointer is deliberately unaligned (0x...4DA): it
    # points at a 16-bit word, and the initializer later updates its first
    # byte with ``mov.b r0,@r8``. Keep the same +2 placement in the aligned
    # four-byte slot below. Pointing at the slot base would turn that byte
    # update into a write to the high byte of an artificial 32-bit value.
    state_storage_offset = (
        PROGRAM004_SAFE_END - 4 if segmented_p004
        else FONT_SOURCE_STORAGE_OFFSET
    )
    if source_mode == "internal" and source_storage_end is not None:
        state_storage_offset = max(state_storage_offset, source_storage_end)
    state_storage_offset = (state_storage_offset + 3) & ~3
    initial_state_storage_end = state_storage_offset + 4
    if len(result) < initial_state_storage_end:
        result.extend(b"\0" * (initial_state_storage_end - len(result)))
    state_slot = result[state_storage_offset:initial_state_storage_end]
    expected_state_slot = b"\0\0" + struct.pack(">H", initial_state_value)
    if state_slot not in (b"\0" * 4, expected_state_slot):
        raise ValueError("initial-state storage would overwrite non-zero data")
    result[state_storage_offset:initial_state_storage_end] = expected_state_slot
    relocated_state_address = BASE + state_storage_offset + 2
    for slot in INITIAL_STATE_POINTER_SLOTS:
        put_u32(result, slot, relocated_state_address)

    destination = dram_base + data_offset
    marker_address = dram_base

    hook_offset = hook_address - BASE
    original_first = u16(result, hook_offset)
    original_pointer_instruction = u16(result, hook_offset + 2)
    if original_first != 0x4F22:
        raise ValueError(
            f"PROGRAM.004 init hook signature changed: first opcode 0x{original_first:04X}"
        )
    pointer_slot = _pc_literal_offset(hook_offset + 2,
                                      original_pointer_instruction)
    if not 0 <= pointer_slot <= len(result) - 4:
        raise ValueError("PROGRAM.004 init function pointer literal is outside the image")
    original_pointer_slot_address = BASE + pointer_slot
    original_pointer_value = u32(result, pointer_slot)

    tree_storage_start = _tree_storage_offset()
    tree_end = int((font_report or {}).get("tree_storage_end", tree_storage_start))
    # The extension report is normally nested under the caller's report. If
    # it is not available, use the first zero-filled byte after the tree table.
    if tree_end <= TREE_STORAGE_OFFSET:
        tree_end = tree_storage_start
        while tree_end < TREE_STORAGE_END and result[tree_end] != 0:
            tree_end += 1
    # The loader reuses the beginning of the PROGRAM.004 tail as a stream
    # buffer during startup. Keep executable code after the generated tree;
    # placing the trampoline at TREE_STORAGE_OFFSET makes the loader overwrite
    # its own entry while the original initializer is still running.
    # Measured on the running game: the module is loaded by about t=24s, the
    # game overwrites everything from file 0x37D00 upwards with its own buffer
    # at about t=30s, and the module init wrapper only runs at about t=34s.  The
    # far tail is therefore already destroyed when any hook there would run, so
    # every widened build keeps its trees and its hook below the work area: the
    # trees are split around the game table window inside the module image and
    # the hook follows them in the same never-written hole.
    code_start = (PROGRAM004_SAFE_START if code_storage == "program004_safe"
                  else (tree_end + 3) & ~3)
    code_limit_end = (PROGRAM004_SAFE_END - 4
                      if code_storage == "program004_safe" else
                      TREE_RUNTIME_SAFE_END)
    code_address = (BASE + PROGRAM004_SAFE_START
                    if code_storage == "program004_safe" else
                    high_code_address
                    if code_storage in ("ip_high", "program004_stage_high")
                    else BASE + code_start)
    cd_file_mode = source_mode == "cd_file"
    warning = (font_report or {}).get('missing_dram_warning')
    resident_fonts = ()
    warning_labels: dict[str, int] = {}
    if options.get('missing_dram_warning', False):
        if not warning:
            raise ValueError('无 DRAM 提示未通过构建字形校验')
        if not cd_file_mode or code_storage != 'program004_safe' or codebook_in_place:
            raise ValueError('无 DRAM 提示需要 cd_file/program004_safe/dram_mirror')
        if result[SELECTOR_HOOK_ADDRESS-BASE:SELECTOR_HOOK_ADDRESS-BASE+12] != SELECTOR_HOOK_SIGNATURE:
            raise ValueError('507 selector hook signature changed')
        resident_fonts = tuple(
            (BASE + DESCRIPTOR_OFFSET + index * DESCRIPTOR_SIZE,
             u32(result, DESCRIPTOR_OFFSET + index * DESCRIPTOR_SIZE + 8),
             u32(result, DESCRIPTOR_OFFSET + index * DESCRIPTOR_SIZE + 12))
            for index in (0, 1))
        if any(not BASE <= start < end < BASE + 0x20000
               for _, start, end in resident_fonts):
            raise ValueError('无 DRAM 提示要求两套原字库描述符仍指向 004 本地')
    else:
        warning = None
    if selector_tables and not cd_file_mode:
        raise ValueError("external selector tables require source_mode=cd_file")
    cd_codebook_offset_value = options.get(
        "cd_codebook_offset", CD_DEFAULT_CODEBOOK_OFFSET
    )
    cd_codebook_offset = (
        int(cd_codebook_offset_value, 0)
        if isinstance(cd_codebook_offset_value, str)
        else int(cd_codebook_offset_value)
    )
    external_codebook = (font_report or {}).get("external_codebook")
    if external_codebook is not None:
        if not isinstance(external_codebook, (bytes, bytearray)):
            raise ValueError("external codebook payload must be raw bytes")
        external_codebook = bytes(external_codebook)
    external_table_offset = int(
        (font_report or {}).get("external_codebook_table_offset", 0)
    )
    if external_codebook is not None and not 0 <= external_table_offset < len(external_codebook):
        raise ValueError("external codebook table offset is outside its payload")
    if external_codebook is not None and not cd_file_mode:
        raise ValueError("external codebook payload currently requires source_mode=cd_file")
    codebook_table_destination = dram_base + (
        (cd_codebook_offset + external_table_offset)
        if cd_file_mode and external_codebook is not None
        else cd_codebook_offset if cd_file_mode else DRAM_CODEBOOK_TABLE_OFFSET
    )
    external_tree_start = int(
        (font_report or {}).get("external_codebook_blob_start", tree_storage_start)
    )
    codebook_tree_destination = codebook_table_destination + (
        external_tree_start - TABLE_OFFSET
    )
    # Reserve the longword immediately before the mirrored table as a
    # persistent once-only marker.  It is outside both the font payload and
    # the codebook mirror, so repeated calls to the init wrapper cannot
    # overwrite the DRAM tree from the reused PROGRAM.004 work area.
    preinit_guard_address = codebook_table_destination - 4
    preinit_guard_value = 0x43424F4B  # "CBOK"
    codebook_tree_size = tree_end - tree_storage_start
    # Table entries are signed offsets from the table base and point at both
    # the original trees before TREE_STORAGE_OFFSET and the newly built trees
    # in the reserved tail.  Mirroring only the tail leaves the original
    # entries pointing into zero-filled DRAM, which makes the bit reader walk
    # indefinitely. Keep the table-relative layout intact by copying the
    # complete contiguous span from the table through the new tree end.
    codebook_mirror_source = BASE + TABLE_OFFSET
    codebook_mirror_size = tree_end - TABLE_OFFSET
    if external_codebook is not None:
        codebook_mirror_source = 0
        codebook_mirror_size = len(external_codebook)
    codebook_mirror_end = codebook_table_destination + codebook_mirror_size
    if codebook_mirror_size <= _active_state_count() * 2:
        raise ValueError("DRAM codebook mirror must include the original tree span")
    if codebook_tree_size <= 0:
        raise ValueError("DRAM codebook mirror has no tree payload")
    if codebook_table_destination % 4:
        raise ValueError("DRAM codebook table must be longword aligned")
    external_payload_end = (
        dram_base + cd_codebook_offset + len(external_codebook)
        if cd_file_mode and external_codebook is not None
        else codebook_mirror_end
    )
    if external_payload_end > dram_base + 0x400000:
        raise ValueError("DRAM codebook mirror exceeds the DRAM cartridge")
    if source_mode == "internal":
        # Keep the original bitstream intact.  In particular, the physical
        # 0x30A terminator slot remains between the original and extension
        # glyphs; copying byte-sized pieces would shift 0x30B because 745 *
        # 11 * 13 is not byte-aligned.
        terminator_bit_start = (
            bitmap_start * 8
            + (TERMINATOR - FONT_FIRST) * FONT_WIDTH * FONT_HEIGHT
        )
        if any(get_bit(result, terminator_bit_start + bit)
               for bit in range(FONT_WIDTH * FONT_HEIGHT)):
            raise ValueError("extended font terminator glyph slot is not blank")
        original_source_address = source_address
        original_copy_size = len(payload)
        extension_source_address = source_address
        extension_destination_address = destination
        extension_copy_size = 0
        extension_count = target_token_max - TERMINATOR
        extension_bitmap_bytes = 0
        bitmap_bytes = bitmap_end - bitmap_start
        advance_bytes = glyph_count
        copy_segments = [
            ("extended_font", source_address, destination, len(payload)),
        ]
    elif source_mode in (
            "split", "split_embedded", "p004_segments",
            "p004_old_plus_p352", "cd_file"):
        old_glyph_count = TERMINATOR - FONT_FIRST
        old_bitmap_bits = old_glyph_count * FONT_WIDTH * FONT_HEIGHT
        old_bitmap_bytes = (old_glyph_count * FONT_WIDTH * FONT_HEIGHT + 7) // 8
        # The original bitmap ends seven bits into its final byte.  Copy the
        # complete bytes first, then carry those seven bits into a repacked
        # extension stream so the terminator slot and new glyphs stay aligned.
        original_bitmap_copy_bytes = old_bitmap_bytes - 1
        original_source_address = BASE + 0x16730
        original_copy_size = original_bitmap_copy_bytes + old_glyph_count
        extension_source_address = source_address
        extension_destination_address = destination + original_bitmap_copy_bytes
        configured_extension_count = int(options.get("extension_glyph_count", 0))
        patched = (font_report or {}).get("patched_glyphs", [])
        tokens = [
            int(item["token"], 0)
            for item in patched
            if isinstance(item, dict) and item.get("token") is not None
        ]
        required_extension_count = max(tokens, default=TERMINATOR) - TERMINATOR
        # A stale manifest must not truncate the DRAM payload when the
        # translation allocates a higher extension token (for example 0x30C).
        report_extension_count = int((font_report or {}).get(
            "extension_count", 0
        ))
        extension_count = max(configured_extension_count,
                              required_extension_count,
                              report_extension_count)
        if not 1 <= extension_count <= target_token_max - TERMINATOR:
            raise ValueError(
                "split DRAM font source requires extension_glyph_count in the extended glyph range"
            )
        extension_bitmap_bits = (
            old_bitmap_bits - original_bitmap_copy_bytes * 8
            + FONT_WIDTH * FONT_HEIGHT
            + extension_count * FONT_WIDTH * FONT_HEIGHT
        )
        extension_bitmap_bytes = (extension_bitmap_bits + 7) // 8
        # cd_file builds the complete font payload below and stores it in
        # ZZCN.BIN. It must not consume PROGRAM.004 overflow B as a second
        # font source; that staging path is only for P004-segmented loaders.
        if segmented_p004:
            extension_payload = bytes.fromhex(
                str((font_report or {}).get("extension_payload_hex", ""))
            )
            if len(extension_payload) != extension_bitmap_bytes + extension_count + 1:
                raise ValueError("P004 staged font payload size mismatch")
            extension_payload_bitmap = extension_payload[:extension_bitmap_bytes]
        else:
            extension_payload_bitmap = extract_bits(
                result,
                bitmap_start * 8 + original_bitmap_copy_bytes * 8,
                extension_bitmap_bits,
            )
        # The physical terminator slot (0x30A) is part of the relocated
        # advance table.  It must remain between the original glyph widths
        # and the extension widths, even though its value is zero.
        extension_advance_start = bitmap_end + old_glyph_count + 1
        if not segmented_p004:
            extension_payload = (
                extension_payload_bitmap +
                bytes([0]) +
                bytes(result[extension_advance_start:
                             extension_advance_start + extension_count])
            )
        extension_copy_size = len(extension_payload)
        if segmented_p004 and source_mode != "cd_file":
            tree_staging_end = int((font_report or {}).get(
                "tree_staging_end", OVERFLOW_B_START
            ))
            extension_stage_offset = max(
                OVERFLOW_B_START, (tree_staging_end + 3) & ~3
            )
            extension_stage_end = extension_stage_offset + len(extension_payload)
            if extension_stage_end > OVERFLOW_B_END:
                raise ValueError(
                    "P004 overflow B cannot hold the staged extension font: "
                    f"end=0x{extension_stage_end:X}, limit=0x{OVERFLOW_B_END:X}"
                )
            result[extension_stage_offset:extension_stage_end] = extension_payload
            extension_source_address = BASE + extension_stage_offset
            source_storage_offset = extension_stage_offset
            source_storage_end = extension_stage_end
        if source_mode == "split_embedded":
            # The hook embeds this payload after its instructions. The
            # placeholder is replaced by the embedded-data label below.
            source_storage_offset = None
            source_storage_end = None
            extension_source_address = 0
        bitmap_bytes = original_bitmap_copy_bytes + extension_bitmap_bytes
        advance_bytes = old_glyph_count + 1 + extension_count
        # The renderer indexes the advance table from the descriptor's
        # bitmap_end pointer. Keep both bitmap ranges contiguous in DRAM and
        # move both advance ranges after them; copying the old payload as one
        # block would leave the old advance table in the middle of the bitmap.
        if source_mode == "cd_file":
            # The CD loader copies final_font_payload as one assembled block;
            # no P004-side bitmap/advance segments are needed in this mode.
            copy_segments = []
        else:
            copy_segments = [
                ("original_bitmap", original_source_address, destination,
                 original_bitmap_copy_bytes),
                ("extension_bitmap", extension_source_address,
                 extension_destination_address, extension_bitmap_bytes),
                ("original_advance", original_source_address + old_bitmap_bytes,
                 destination + bitmap_bytes, old_glyph_count),
                ("extension_advance", extension_source_address + extension_bitmap_bytes,
                 destination + bitmap_bytes + old_glyph_count, extension_count + 1),
            ]
    else:
        original_source_address = source_address
        original_copy_size = len(payload)
        extension_source_address = source_address
        extension_destination_address = destination + len(payload)
        extension_copy_size = 0
        extension_count = 0
        extension_bitmap_bytes = 0
        bitmap_bytes = bitmap_end - bitmap_start
        advance_bytes = glyph_count
        copy_segments = [("payload", source_address, destination, len(payload))]

    # Mirror the complete contiguous span from the state table through the end
    # of the relocated trees before the original initializer lets the game reuse
    # the PROGRAM.004 tail.  Keeping the span contiguous preserves the original
    # signed table-to-tree displacement, so every table entry stays valid
    # whatever the leaf value width is.
    codebook_tree_source = BASE + tree_storage_start
    codebook_table_copy_size = codebook_mirror_size
    tree_staging_segments = list((font_report or {}).get(
        "tree_staging_segments", []
    ))
    if segmented_p004 and not cd_file_mode and not tree_staging_segments:
        raise ValueError("P004 segmented mode has no staged codebook fragments")
    external_p352_mode = source_mode == "p004_old_plus_p352"
    p352_payload = bytearray()
    p352_segments: list[dict[str, int | str]] = []
    p352_tree_sources: dict[int, int] = {}
    p352_append_offset = 0
    p352_runtime_base = 0
    cd_payload = b""
    cd_payload_unpadded_size = 0
    cd_payload_crc32 = 0
    cd_payload_sector_count = 0
    cd_guard_address = 0
    selector_bundle_offset = 0
    selector_bundle_size = 0
    selector_reports: list[dict[str, Any]] = []

    if external_p352_mode:
        def parse_option_int(name: str, default: int) -> int:
            value = options.get(name, default)
            return int(value, 0) if isinstance(value, str) else int(value)

        p352_append_offset = parse_option_int("p352_append_offset", 0)
        p352_runtime_base = parse_option_int("p352_runtime_base", 0x06080000)
        if p352_append_offset < 0 or p352_append_offset % 4:
            raise ValueError("p352_append_offset must be a non-negative 4-byte offset")
        if p352_runtime_base % 4:
            raise ValueError("p352_runtime_base must be 4-byte aligned")

        def append_external(name: str, payload: bytes,
                            logical_start: int | None = None) -> int:
            while len(p352_payload) % 4:
                p352_payload.append(0)
            payload_offset = len(p352_payload)
            p352_payload.extend(payload)
            item: dict[str, int | str] = {
                "name": name,
                "payload_offset": payload_offset,
                "file_offset": p352_append_offset + payload_offset,
                "runtime_address": p352_runtime_base + p352_append_offset + payload_offset,
                "size": len(payload),
            }
            if logical_start is not None:
                item["logical_start"] = logical_start
            p352_segments.append(item)
            return p352_runtime_base + p352_append_offset + payload_offset

        # Keep the first tree fragment in the original PROGRAM.004 tree area.
        # Only the temporary overflow fragments are moved to PROGRAM.352, so
        # the P004 init hook does not depend on the overwritten module tail.
        for index, item in enumerate(tree_staging_segments):
            physical_start = int(item["physical_start"])
            size = int(item["size"])
            if physical_start >= OVERFLOW_A_START:
                payload = bytes(result[physical_start:physical_start + size])
                p352_tree_sources[index] = append_external(
                    f"codebook_tree_{index}", payload,
                    int(item["logical_start"]),
                )

        if not extension_payload:
            raise ValueError("P352 external mode has no extension font payload")
        p352_extension_source = append_external(
            "font_extension", extension_payload
        )
        source_storage_offset = None
        source_storage_end = None
    else:
        p352_extension_source = 0

    if segmented_p004:
        # The carrier copies only the state table, the protected game table,
        # and the generated tree fragments.  The permanent safe window is not
        # part of any source segment.
        carrier_copy_segments = [
            ("codebook_table", BASE + TABLE_OFFSET,
             codebook_table_destination, _active_state_count() * 2),
            ("codebook_game_table", BASE + TREE_GAME_TABLE_START,
             codebook_table_destination + TREE_GAME_TABLE_START - TABLE_OFFSET,
             TREE_GAME_TABLE_END - TREE_GAME_TABLE_START),
        ]
        for index, item in enumerate(tree_staging_segments):
            logical_start = int(item["logical_start"])
            physical_start = int(item["physical_start"])
            size = int(item["size"])
            source_address_for_segment = (
                p352_tree_sources.get(index, BASE + physical_start)
            )
            carrier_copy_segments.append((
                f"codebook_tree_{index}",
                source_address_for_segment,
                codebook_table_destination + logical_start - TABLE_OFFSET,
                size,
            ))
        preinit_copy_segments = []
    else:
        carrier_copy_segments = []
        preinit_copy_segments = [
            ("codebook_mirror", codebook_mirror_source,
             codebook_table_destination, codebook_mirror_size),
        ]

    # The module image is loaded from disc, with one exception: the game's
    # dialogue stream structure sits at a fixed absolute range and overwrites
    # those bytes, so the mirror brings the wrong contents for that window.
    # Embed the window's real bytes in the hook and copy them over the mirror.
    if tree_end <= tree_storage_start:
        raise ValueError("DRAM codebook tree payload is empty")
    # The mirrored span starts at the table, so the clobbered window is fixed
    # relative to that same base.  It can extend below the relocated tree, where
    # it overwrites original trees the decoder still reaches.
    clobber_start = max(TREE_RUNTIME_CLOBBER_START, TABLE_OFFSET)
    clobber_end = min(TREE_RUNTIME_CLOBBER_END, tree_end)
    if clobber_start < clobber_end and not segmented_p004:
        tree_patch = bytes(result[clobber_start:clobber_end])
        patch_offset = clobber_start - TABLE_OFFSET
        patch_size = len(tree_patch)
    else:
        tree_patch = b""
        patch_offset = 0
        patch_size = 0
    tree_copy_source: int | bytes = tree_patch
    tree_copy = (tree_copy_source, codebook_table_destination + patch_offset,
                 patch_size) if patch_size and not segmented_p004 else None

    if external_p352_mode:
        remapped_copy_segments = []
        for name, source, destination, size in copy_segments:
            if name == "extension_bitmap":
                source = p352_extension_source
            elif name == "extension_advance":
                source = p352_extension_source + extension_bitmap_bytes
            remapped_copy_segments.append((name, source, destination, size))
        copy_segments = remapped_copy_segments

    if segmented_p004 and not cd_file_mode:
        carrier_copy_segments.extend(copy_segments)
    table_pointer_slots: tuple[int, ...] = TABLE_POINTER_SLOTS
    if segmented_p004 and codebook_in_place:
        raise ValueError("p004_segments requires codebook_storage=dram_mirror")
    if codebook_in_place:
        # The trees stay inside the module image and the decoder keeps reading
        # them through the module's own state table, so there is no DRAM mirror
        # to install, no table pointer to redirect and no clobbered window to
        # patch.  Dropping all three keeps the startup hook small enough for the
        # remaining never-written tail hole.
        preinit_copy_segments = []
        tree_copy = None
        table_pointer_slots = ()
        preinit_guard_address = 0
        preinit_guard_value = 0

    if cd_file_mode:
        if data_offset < CD_PAYLOAD_HEADER_SIZE or data_offset % 4:
            raise ValueError(
                "cd_file DRAM data_offset must be 4-byte aligned and at least 0x100"
            )
        if cd_codebook_offset % 4:
            raise ValueError("cd_file codebook offset must be 4-byte aligned")
        original_bitmap = bytes(result[
            original_source_address - BASE:
            original_source_address - BASE + original_bitmap_copy_bytes
        ])
        original_advance_offset = original_source_address - BASE + old_bitmap_bytes
        original_advance = bytes(result[
            original_advance_offset:original_advance_offset + old_glyph_count
        ])
        final_font_payload = (
            original_bitmap
            + extension_payload[:extension_bitmap_bytes]
            + original_advance
            + extension_payload[extension_bitmap_bytes:]
        )
        if font01_info:
            font01_destination = destination + len(final_font_payload)
            final_font_payload += font01_payload
        expected_font_size = bitmap_bytes + advance_bytes
        expected_font_size += len(font01_payload)
        if len(final_font_payload) != expected_font_size:
            raise ValueError(
                "cd_file font payload size mismatch: "
                f"expected {expected_font_size}, got {len(final_font_payload)}"
            )
        if data_offset + len(final_font_payload) > cd_codebook_offset:
            raise ValueError("cd_file font payload overlaps the codebook section")

        if external_codebook is not None:
            # The external layout already contains the complete state table
            # and all tree blocks around it.  Its header points at the table
            # inside this blob, not necessarily at the blob's first byte.
            codebook_payload = bytearray(external_codebook)
            state_table_size = _active_state_count() * 2
            if external_table_offset + state_table_size > len(codebook_payload):
                raise ValueError(
                    "external codebook payload is missing state-table bytes"
                )
        else:
            codebook_payload = bytearray(codebook_mirror_size)
            state_table_size = _active_state_count() * 2
            codebook_payload[:state_table_size] = result[
                TABLE_OFFSET:TABLE_OFFSET + state_table_size
            ]
            game_table_offset = TREE_GAME_TABLE_START - TABLE_OFFSET
            codebook_payload[
                game_table_offset:
                game_table_offset + TREE_GAME_TABLE_END - TREE_GAME_TABLE_START
            ] = result[TREE_GAME_TABLE_START:TREE_GAME_TABLE_END]
            for item in tree_staging_segments:
                logical_start = int(item["logical_start"])
                physical_start = int(item["physical_start"])
                size = int(item["size"])
                relative_start = logical_start - TABLE_OFFSET
                relative_end = relative_start + size
                if not 0 <= relative_start < relative_end <= len(codebook_payload):
                    raise ValueError("cd_file codebook segment is outside the mirror")
                codebook_payload[relative_start:relative_end] = result[
                    physical_start:physical_start + size
                ]

        cd_payload_unpadded_size = cd_codebook_offset + len(codebook_payload)
        if selector_tables:
            selector_bundle_offset = (cd_payload_unpadded_size + 3) & ~3
            selector_payload = bytearray(
                b"\0" * (selector_bundle_offset - cd_payload_unpadded_size)
            )
            for item in selector_tables:
                block = item.get("block")
                if not isinstance(block, bytes) or len(block) < 2:
                    raise ValueError("selector DRAM table must be a non-empty byte block")
                while ((selector_bundle_offset + len(selector_payload)) % 4) != 0:
                    selector_payload.append(0)
                payload_offset = selector_bundle_offset + len(selector_payload)
                selector_payload.extend(block)
                selector_reports.append({
                    "path": str(item["path"]),
                    "resource_id": int(item["resource_id"]),
                    "record_count": int(item["record_count"]),
                    "payload_offset": payload_offset,
                    "payload_size": len(block),
                    "dram_address": dram_base + payload_offset,
                    "sha256": hashlib.sha256(block).hexdigest(),
                })
            selector_bundle_size = len(selector_payload)
            cd_payload_unpadded_size = selector_bundle_offset + selector_bundle_size
        else:
            selector_payload = b""
        cd_image = bytearray(cd_payload_unpadded_size)
        cd_image[data_offset:data_offset + len(final_font_payload)] = final_font_payload
        cd_image[cd_codebook_offset:cd_codebook_offset + len(codebook_payload)] = codebook_payload
        if selector_payload:
            cd_image[selector_bundle_offset:selector_bundle_offset + len(selector_payload)] = selector_payload
            struct.pack_into(
                ">4s4I", cd_image, 0x40,
                b"SELT", 1, len(selector_reports),
                selector_bundle_offset, selector_bundle_size,
            )
        cd_payload_crc32 = zlib.crc32(cd_image[CD_PAYLOAD_HEADER_SIZE:]) & 0xFFFFFFFF
        cd_payload_sector_count = (
            cd_payload_unpadded_size + CD_SECTOR_SIZE - 1
        ) // CD_SECTOR_SIZE
        cd_payload_size = cd_payload_sector_count * CD_SECTOR_SIZE
        struct.pack_into(
            ">8s14I", cd_image, 0,
            CD_PAYLOAD_MAGIC,
            1,
            cd_payload_crc32,
            cd_payload_unpadded_size,
            cd_payload_sector_count,
            data_offset,
            len(final_font_payload),
            destination,
            cd_codebook_offset,
            len(codebook_payload),
            codebook_table_destination,
            _active_state_count(),
            target_token_max,
            _active_value_bits(),
            CD_PAYLOAD_HEADER_SIZE,
        )
        cd_image.extend(b"\0" * (cd_payload_size - len(cd_image)))
        cd_payload = bytes(cd_image)
        cd_guard_address = dram_base + cd_payload_size
        if cd_guard_address + 4 > dram_base + 0x400000:
            raise ValueError("cd_file payload and guard exceed the DRAM cartridge")
        marker_address = cd_guard_address
        marker_value = cd_payload_crc32

    for slot in TABLE_POINTER_SLOTS:
        if u32(result, slot) != BASE + TABLE_OFFSET:
            raise ValueError(
                f"decoder table pointer literal changed at file offset 0x{slot:X}"
            )

    if cd_file_mode:
        directory_file_id = int(options.get("cd_directory_file_id", 0))
        payload_file_id = int(options.get("cd_file_id", 0))
        code, labels = _build_cd_dram_hook(
            code_address,
            original_pointer_value,
            directory_file_id,
            payload_file_id,
            cd_payload_sector_count,
            dram_base,
            cd_guard_address,
            cd_payload_crc32,
            table_pointer_slots,
            codebook_table_destination,
            resident_fonts,
            int(options.get("cd_restore_directory_file_id", 0)),
        )
        labels["init_entry"] = labels["trampoline"]
        code_end = code_start + len(code)
        if code_end > code_limit_end:
            raise ValueError(
                "P004 CD loader exceeds the permanent safe hook area: "
                f"end=0x{code_end:X}, limit=0x{code_limit_end:X}"
            )
    elif segmented_p004:
        if external_p352_mode:
            code, labels = _build_dram_hook(
                code_address,
                marker_address,
                marker_value,
                [],
                original_pointer_value,
                carrier_copy_segments,
                table_pointer_slots=table_pointer_slots,
                table_pointer_value=codebook_table_destination,
                preinit_guard_address=preinit_guard_address,
                preinit_guard_value=preinit_guard_value,
                include_loader=False,
            )
            labels["init_entry"] = labels["trampoline"]
        else:
            carrier_code, carrier_labels = _build_dram_hook(
                code_address,
                marker_address,
                marker_value,
                [],
                original_pointer_value,
                carrier_copy_segments,
                include_loader=False,
                standalone=True,
            )
            init_code_start = (code_start + len(carrier_code) + 3) & ~3
            init_code_address = BASE + init_code_start
            init_code, init_labels = _build_dram_hook(
                init_code_address,
                marker_address,
                marker_value,
                [],
                original_pointer_value,
                [],
                table_pointer_slots=table_pointer_slots,
                table_pointer_value=codebook_table_destination,
                include_loader=False,
            )
            code = carrier_code + b"\0" * (
                init_code_start - code_start - len(carrier_code)
            ) + init_code
            labels = dict(carrier_labels)
            labels.update(init_labels)
            labels["carrier_entry"] = carrier_labels["trampoline"]
            labels["init_entry"] = init_labels["trampoline"]
            code_end = init_code_start + len(init_code)
        code_end = code_start + len(code)
        if code_end > code_limit_end:
            raise ValueError(
                "P004 permanent safe hook area is too small: "
                f"end=0x{code_end:X}, limit=0x{code_limit_end:X}"
            )
    elif defer_font:
        # PROGRAM.507 is loaded after PROGRAM.004. Keep the bootstrap small:
        # it mirrors the codebook and redirects readers, while a second hook
        # copies the font from PROGRAM.507 on the first text-stream access.
        init_code, init_labels = _build_dram_hook(
            code_address,
            marker_address,
            marker_value,
            [],
            original_pointer_value,
            preinit_copy_segments,
            table_pointer_slots=table_pointer_slots,
            table_pointer_value=codebook_table_destination,
            preinit_guard_address=preinit_guard_address,
            preinit_guard_value=preinit_guard_value,
            tree_copy=tree_copy,
            include_loader=False,
        )
        deferred_hook_offset = font_load_hook_address - BASE
        deferred_patch_size = 10
        if (deferred_hook_offset < 0 or
                deferred_hook_offset + deferred_patch_size > len(result)):
            raise ValueError(
                f"deferred font hook is outside PROGRAM.004: 0x{font_load_hook_address:08X}"
            )
        stolen_instructions = [
            u16(result, deferred_hook_offset + offset)
            for offset in range(0, deferred_patch_size, 2)
        ]
        deferred_code_start = (code_start + len(init_code) + 3) & ~3
        deferred_code_address = BASE + deferred_code_start
        deferred_code, deferred_labels = _build_deferred_font_hook(
            deferred_code_address,
            font_load_hook_address + deferred_patch_size,
            marker_address,
            marker_value,
            copy_segments,
            stolen_instructions,
        )
        code = init_code + b"\0" * (deferred_code_start - code_start - len(init_code)) \
            + deferred_code
        labels = {name: code_address + offset
                  for name, offset in init_labels.items()}
        labels.update(deferred_labels)
        code_end = deferred_code_start + len(deferred_code)
        if code_storage == "program004_tail" and code_end > TREE_RUNTIME_SAFE_END:
            raise ValueError(
                "deferred DRAM font hook exceeds PROGRAM.004 runtime-safe tail by "
                f"{code_end - TREE_RUNTIME_SAFE_END} bytes"
            )
    else:
        code, labels = _build_dram_hook(
            code_address,
            marker_address,
            marker_value,
            copy_segments,
            original_pointer_value,
            preinit_copy_segments,
            table_pointer_slots=table_pointer_slots,
            table_pointer_value=codebook_table_destination,
            preinit_guard_address=preinit_guard_address,
            preinit_guard_value=preinit_guard_value,
            tree_copy=tree_copy,
            embedded_extension_payload=(extension_payload
                                         if source_mode == "split_embedded" else None),
            embedded_extension_bitmap_bytes=(extension_bitmap_bytes
                                             if source_mode == "split_embedded" else 0),
        )
        code_end = code_start + len(code)
        if code_storage == "program004_tail" and code_end > code_limit_end:
            raise ValueError(
                f"DRAM startup hook ends at 0x{code_end:X}, past its limit "
                f"0x{code_limit_end:X}"
            )

    if warning:
        table507 = next((item['dram_address'] for item in selector_reports
                         if Path(item['path']).name.upper() == 'PROGRAM.507'), None)
        if table507 is None:
            raise ValueError('无 DRAM 提示需要 PROGRAM.507 的外置文本表')
        warning_start = (code_start + len(code) + 3) & ~3
        warning_code, warning_labels = _build_warning_selector(
            code_address + warning_start - code_start, table507, warning)
        code += b'\0' * (warning_start - code_start - len(code)) + warning_code
        code_end = code_start + len(code)
        labels.update(warning_labels)

    # Static table literals only affect contexts initialized after the hook.
    # Redirect the decoder entry itself so contexts created before or during
    # initialization are corrected immediately before their first table read.
    # An in-place codebook needs no redirection at all.
    decoder_hook_offset = decoder_hook_address - BASE
    decoder_stolen_instructions = [
        u16(result, decoder_hook_offset + offset)
        for offset in range(0, DECODER_STOLEN_WORDS * 2, 2)
    ]
    decoder_code_address = 0
    decoder_code = b""
    decoder_labels: dict[str, int] = {}
    decoder_continuation_address = decoder_hook_address + DECODER_STOLEN_WORDS * 2
    if not codebook_in_place:
        decoder_code_start = (code_start + len(code) + 3) & ~3
        decoder_code_address = code_address + (decoder_code_start - code_start)
        decoder_code, decoder_labels = _build_decoder_redirect_hook(
            decoder_code_address,
            decoder_hook_address,
            decoder_continuation_address,
            codebook_table_destination,
            decoder_stolen_instructions,
            warning_labels.get('warning_message', 0),
        )
        code = code + b"\0" * (decoder_code_start - code_start - len(code)) \
            + decoder_code
        labels.update(decoder_labels)
        code_end = decoder_code_start + len(decoder_code)
    else:
        decoder_code_start = (code_start + len(code) + 3) & ~3

    # The value-width hook only applies when leaf values are packed wider than
    # the ten bits the original decoder addresses.  A ten-bit build keeps the
    # original decoder body completely untouched.
    value_hook_offset = decoder_value_hook_address - BASE
    value_stolen_instructions: list[int] = []
    value_code = b""
    value_labels: dict[str, int] = {}
    value_code_start = (code_start + len(code) + 3) & ~3
    value_code_address = code_address + (value_code_start - code_start)
    if _active_value_bits() != 10:
        value_stolen_instructions = [
            u16(result, value_hook_offset + offset)
            for offset in range(0, DECODER_VALUE_STOLEN_WORDS * 2, 2)
        ]
        value_code, value_labels = _build_decoder_value_width_hook(
            value_code_address,
            decoder_value_hook_address + DECODER_VALUE_STOLEN_WORDS * 2,
            value_stolen_instructions,
            check_cart=bool(warning),
        )
        code = code + b"\0" * (value_code_start - code_start - len(code)) \
            + value_code
        labels.update(value_labels)
        code_end = value_code_start + len(value_code)
        if code_storage == "program004_tail" and code_end > code_limit_end:
            raise ValueError(
                f"DRAM decoder hook ends at 0x{code_end:X}, past its limit "
                f"0x{code_limit_end:X}"
            )
    if source_mode == "split_embedded":
        source_storage_offset = None
        source_storage_end = None
        source_address = labels["embedded_extension_bitmap"]
        extension_source_address = source_address
    # The hook deliberately replaces the generated tree bytes in the
    # zero-filled runtime tail; those bytes are preserved in ``tree_prefix``
    # and copied to DRAM before the original initializer runs.  Only reject
    # non-zero data beyond the generated tree, where an accidental overlap
    # would still be destructive.
    configured_stage_address = options.get("stage_address")
    stage_address = (
        int(configured_stage_address, 0)
        if isinstance(configured_stage_address, str)
        else int(configured_stage_address)
    ) if configured_stage_address is not None else 0
    if code_storage == "program004_stage_high" and not stage_address:
        # The widened tree occupies the historical 0x2BF370 staging hole.
        # Place the one-shot copier immediately after it so the tree remains
        # intact until the DRAM mirror has been installed.
        stage_address = BASE + ((tree_end + 3) & ~3)
    stage_blob = None
    bootstrap_blob = None
    if code_storage == "program004_tail":
        post_tree_start = max(code_start, tree_end)
        # A widened build writes its hook over the staged font area, which the
        # split_embedded mode never reads, so non-zero bytes there are expected.
        if (_tree_storage_offset() >= TREE_GAME_TABLE_START
                and result[post_tree_start:code_end]
                != b"\0" * (code_end - post_tree_start)):
            raise ValueError("DRAM startup hook would overwrite non-zero PROGRAM.004 data")
        result[code_start:code_end] = code
    elif code_storage == "program004_stage_high":
        # The PROGRAM.004 tail is only a pre-initializer staging area.  The
        # original initializer clears it through TREE_RUNTIME_SAFE_END, so
        # copy the complete high-memory hook before calling that initializer.
        if len(code) > high_code_capacity:
            raise ValueError(
                f"staged high-memory DRAM hook is {len(code)} bytes, "
                f"but the configured high-memory window only has "
                f"{high_code_capacity} bytes"
            )
        stage_builder = _Sh2Builder(stage_address)
        stage_builder.emit16(0x0002)  # stc sr,r0
        stage_builder.emit16(0x2F06)  # mov.l r0,@-r15
        stage_builder.emit16(0x2F26)  # mov.l r2,@-r15
        stage_builder.emit16(0x2F36)  # mov.l r3,@-r15
        stage_builder.literal(0, "stage_source")
        stage_builder.literal(1, "stage_destination")
        stage_builder.literal(2, "stage_size")
        stage_builder.label("stage_copy_loop")
        stage_builder.emit16(0x6304)  # mov.b @r0+,r3
        stage_builder.emit16(0x2130)  # mov.b r3,@r1
        stage_builder.emit16(0x7101)  # add #1,r1
        stage_builder.emit16(0x4210)  # dt r2
        stage_builder.branch8(0x8F00, "stage_copy_loop")  # bf/s
        stage_builder.emit16(0x0009)  # delay slot
        stage_builder.emit16(0x63F6)  # mov.l @r15+,r3
        stage_builder.emit16(0x62F6)  # mov.l @r15+,r2
        stage_builder.emit16(0x60F6)  # mov.l @r15+,r0 (saved SR)
        stage_builder.emit16(0x400E)  # ldc r0,sr
        stage_builder.literal(0, "stage_entry")
        stage_builder.emit16(0x402B)  # jmp @r0
        stage_builder.emit16(0x0009)  # delay slot
        stage_blob = stage_builder.finish(
            {
                "stage_source": "stage_payload",
                "stage_destination": code_address,
                "stage_size": len(code),
                "stage_entry": code_address,
            },
            [("stage_payload", code)],
        )
        stage_end = stage_address - BASE + len(stage_blob)
        # The staged copier is dead as soon as it has copied the high-memory
        # hook and jumped into it, which happens before the original
        # initializer - the call that reuses this tail as work RAM - is
        # entered.  It may therefore use the whole zero-filled tail rather than
        # only the part below TREE_RUNTIME_SAFE_END.
        if stage_end > TREE_STORAGE_END:
            raise ValueError(
                "staged high-memory DRAM hook exceeds the zero-filled "
                f"PROGRAM.004 tail by {stage_end - TREE_STORAGE_END} bytes"
            )
        result[stage_address - BASE:stage_end] = stage_blob
    elif code_storage == "program004_safe":
        if code_start != PROGRAM004_SAFE_START or code_end > PROGRAM004_SAFE_END:
            raise ValueError(
                "P004 safe hook is outside 0x2D36C-0x2DC00"
            )
        result[code_start:code_end] = code
    elif len(code) > high_code_capacity:
        raise ValueError(
            f"DRAM high-memory hook is {len(code)} bytes, "
            f"but the IP window only has {high_code_capacity} bytes"
        )

    if code_storage == "ip_high":
        if ip_code_source_address == code_address:
            raise ValueError("IP Hook source and runtime destination must differ")
        bootstrap_blob = _build_ip_relocation_stub(
            ip_bootstrap_address, ip_code_source_address, code_address, len(code)
        )
        # The stub runs from IP.BIN while it copies the hook to its runtime
        # address.  If either IP-resident block sits inside that destination
        # range, the copy overwrites the code that is performing it and the
        # hook is never materialized.
        destination_end = code_address + len(code)
        for label, address, size in (
                ("bootstrap stub", ip_bootstrap_address, len(bootstrap_blob)),
                ("hook source", ip_code_source_address, len(code))):
            if address < destination_end and address + size > code_address:
                raise ValueError(
                    f"IP {label} at 0x{address:08X} overlaps the hook "
                    f"destination range 0x{code_address:08X}-0x{destination_end:08X}"
                )

    # Replace the original wrapper with an absolute jump. Its old body is
    # reproduced in the trampoline and still calls the same init function.
    hook_target_address = (
        labels["init_entry"] if segmented_p004 else
        stage_address if code_storage == "program004_stage_high"
        else ip_bootstrap_address if code_storage == "ip_high"
        else code_address
    )
    hook_patch = struct.pack(">HHHHI", 0xD001, 0x402B, 0x0009, 0x0009,
                             hook_target_address)
    if hook_offset + len(hook_patch) > len(result):
        raise ValueError("DRAM startup hook patch is outside PROGRAM.004")
    result[hook_offset:hook_offset + len(hook_patch)] = hook_patch
    if warning:
        selector_patch = struct.pack('>HHHHI', 0xD001, 0x402B, 0x0009, 0x0009,
                                     warning_labels['warning_selector'])
        result[SELECTOR_HOOK_ADDRESS-BASE:SELECTOR_HOOK_ADDRESS-BASE+12] = selector_patch

    if not codebook_in_place:
        decoder_patch = struct.pack(">HHHHI", 0xD001, 0x402B, 0x0009, 0x0009,
                                    decoder_code_address)
        if decoder_hook_offset + len(decoder_patch) > len(result):
            raise ValueError("DRAM decoder hook patch is outside PROGRAM.004")
        result[decoder_hook_offset:decoder_hook_offset + len(decoder_patch)] = decoder_patch

    if _active_value_bits() != 10:
        value_hook_patch = struct.pack(
            ">HHHHI", *DECODER_VALUE_PATCH_WORDS, value_code_address
        )
        # The stolen window and the jump patch must stay the same size, or the
        # hook returns into the middle of the embedded target address.
        if len(value_hook_patch) != DECODER_VALUE_STOLEN_WORDS * 2:
            raise ValueError(
                f"decoder value hook patch is {len(value_hook_patch)} bytes, "
                f"but {DECODER_VALUE_STOLEN_WORDS} instructions are replayed"
            )
        if value_hook_offset + len(value_hook_patch) > len(result):
            raise ValueError("DRAM decoder value hook patch is outside PROGRAM.004")
        result[value_hook_offset:value_hook_offset + len(value_hook_patch)] = value_hook_patch
        loop_instruction = u16(result, decoder_loop_count_address - BASE)
        if loop_instruction != 0xE609:
            raise ValueError(
                f"unexpected decoder loop count instruction 0x{loop_instruction:04X}"
            )
        struct.pack_into(">H", result, decoder_loop_count_address - BASE, 0xE60A)

    if defer_font:
        deferred_patch = struct.pack(">HHHI", 0xD001, 0x402B, 0x0009,
                                     deferred_code_address)
        result[deferred_hook_offset:deferred_hook_offset + len(deferred_patch)] = deferred_patch

    if font01_info and font01_destination is None:
        font01_destination = destination + len(payload) - len(font01_payload)
    descriptor_offset = descriptor_info["offset"]
    put_u32(result, descriptor_offset + 8, destination)
    put_u32(result, descriptor_offset + 12, destination + bitmap_bytes)
    if font01_destination is not None:
        font01_descriptor_offset = DESCRIPTOR_OFFSET + FONT01_INDEX * DESCRIPTOR_SIZE
        put_u32(result, font01_descriptor_offset + 8, font01_destination)
        put_u32(result, font01_descriptor_offset + 12,
                font01_destination + font01_bitmap_bytes)

    return bytes(result), {
        "enabled": True,
        "missing_dram_warning": ({**warning,
            'selector_hook': SELECTOR_HOOK_ADDRESS,
            'selector_entry': warning_labels['warning_selector'],
            'message_address': warning_labels['warning_message'],
            'reader_entry': decoder_labels['warning_read'],
            'reader_return': decoder_labels['warning_return'],
            'safe_bytes_remaining': PROGRAM004_SAFE_END - code_end,
            'cartridge_id_address': CART_ID_ADDRESS,
            'supported_cartridge_ids': list(SUPPORTED_DRAM_CARTRIDGE_IDS)}
            if warning else None),
        "dram_base": dram_base,
        "marker_address": marker_address,
        "marker_value": marker_value,
        "data_start": destination,
        "data_end": destination + original_copy_size + extension_copy_size
        + len(font01_payload),
        "bitmap_bytes": bitmap_bytes,
        "advance_bytes": advance_bytes,
        "copy_bytes": original_copy_size + extension_copy_size
        + len(font01_payload),
        "font01": {
            "enabled": bool(font01_info),
            "data_start": font01_destination,
            "data_end": (font01_destination + font01_bitmap_bytes
                          + font01_advance_bytes)
            if font01_destination is not None else None,
            "bitmap_bytes": font01_bitmap_bytes,
            "advance_bytes": font01_advance_bytes,
            "glyph_count": font01_glyph_count,
        },
        "source_storage_offset": source_storage_offset,
        "source_storage_end": source_storage_end,
        "source_address": source_address,
        "initial_state_value": initial_state_value,
        "initial_state_storage_offset": state_storage_offset,
        "initial_state_storage_address": relocated_state_address,
        "initial_state_pointer_slots": [f"0x{slot:X}"
                                        for slot in INITIAL_STATE_POINTER_SLOTS],
        "source_mode": source_mode,
        "p352_external_payload_size": len(p352_payload)
        if external_p352_mode else 0,
        "p352_external_segments": p352_segments
        if external_p352_mode else [],
        "p352_external_payload_sha256": hashlib.sha256(bytes(p352_payload)).hexdigest()
        if external_p352_mode else None,
        "_p352_external_payload": bytes(p352_payload)
        if external_p352_mode else None,
        "_cd_payload": cd_payload if cd_file_mode else None,
        "cd_payload_unpadded_size": cd_payload_unpadded_size
        if cd_file_mode else 0,
        "cd_payload_size": len(cd_payload) if cd_file_mode else 0,
        "cd_payload_sectors": cd_payload_sector_count if cd_file_mode else 0,
        "cd_payload_crc32": f"0x{cd_payload_crc32:08X}"
        if cd_file_mode else None,
        "cd_payload_sha256": hashlib.sha256(cd_payload).hexdigest()
        if cd_file_mode else None,
        "cd_payload_header_size": CD_PAYLOAD_HEADER_SIZE
        if cd_file_mode else None,
        "cd_payload_font_offset": data_offset if cd_file_mode else None,
        "cd_payload_codebook_offset": cd_codebook_offset
        if cd_file_mode else None,
        "selector_bundle_offset": selector_bundle_offset if selector_reports else None,
        "selector_bundle_size": selector_bundle_size if selector_reports else 0,
        "selector_tables": selector_reports,
        "cd_payload_guard_address": cd_guard_address
        if cd_file_mode else None,
        "cd_directory_file_id": int(options.get("cd_directory_file_id", 0))
        if cd_file_mode else None,
        "cd_file_id": int(options.get("cd_file_id", 0))
        if cd_file_mode else None,
        "cd_restore_directory_file_id": int(options.get("cd_restore_directory_file_id", 0))
        if cd_file_mode else None,
        "cd_data_port": f"0x{CD_DATA_PORT:08X}" if cd_file_mode else None,
        "cd_data_access_bits": CD_DATA_ACCESS_BITS if cd_file_mode else None,
        "original_source_address": original_source_address,
        "original_copy_size": original_copy_size,
        "extension_source_address": extension_source_address,
        "extension_destination_address": extension_destination_address,
        "extension_copy_size": extension_copy_size,
        "extension_glyph_count": extension_count,
        "extension_bitmap_bytes": extension_bitmap_bytes,
        "extension_payload": extension_payload.hex()
        if source_mode in (
            "split", "split_embedded", "p004_old_plus_p352", "cd_file"
        ) else None,
        "hook_address": hook_address,
        "hook_offset": hook_offset,
        "code_storage": code_storage,
        "codebook_storage": codebook_storage,
        "ip_base": ip_base,
        "ip_code_source_address": ip_code_source_address
        if code_storage == "ip_high" else None,
        "ip_bootstrap_address": ip_bootstrap_address
        if code_storage == "ip_high" else None,
        "code_address": code_address,
        "code_start": (high_code_address
                        if code_storage in ("ip_high", "program004_stage_high")
                        else code_start),
        "code_end": (high_code_address + len(code)
                      if code_storage in ("ip_high", "program004_stage_high")
                      else code_end),
        "code_blob": code.hex() if code_storage == "ip_high" else None,
        "bootstrap_blob": bootstrap_blob.hex()
        if bootstrap_blob is not None else None,
        "bootstrap_bytes": len(bootstrap_blob)
        if bootstrap_blob is not None else None,
        "stage_address": stage_address
        if code_storage == "program004_stage_high" else None,
        "stage_end": (stage_address + len(stage_blob))
        if stage_blob is not None else None,
        "stage_bytes": len(stage_blob) if stage_blob is not None else None,
        "decoder_hook_address": decoder_hook_address,
        "decoder_hook_offset": decoder_hook_offset,
        "decoder_code_start": decoder_code_start,
        "decoder_code_end": decoder_code_start + len(decoder_code),
        "decoder_code_bytes": len(decoder_code),
        "decoder_continuation_address": decoder_continuation_address,
        "decoder_stolen_instructions": [f"0x{word:04X}"
                                         for word in decoder_stolen_instructions],
        "decoder_hook_entry": decoder_labels.get("decoder_trampoline"),
        "decoder_value_hook_address": (decoder_value_hook_address
                                       if value_stolen_instructions else None),
        "decoder_value_code_start": (value_code_start
                                     if value_stolen_instructions else None),
        "decoder_value_code_end": (value_code_start + len(value_code)
                                   if value_stolen_instructions else None),
        "decoder_value_code_bytes": len(value_code),
        "decoder_value_continuation_address": (decoder_value_hook_address + 10
                                               if value_stolen_instructions else None),
        "decoder_value_hook_entry": (value_labels.get("decoder_value_trampoline")
                                     if value_stolen_instructions else None),
        "decoder_loop_count_address": (decoder_loop_count_address
                                       if value_stolen_instructions else None),
        "decoder_loop_count_instruction": ("0xE60A"
                                           if value_stolen_instructions else None),
        "defer_font": defer_font,
        "font_load_hook_address": font_load_hook_address if defer_font else None,
        "font_load_hook_offset": (font_load_hook_address - BASE)
        if defer_font else None,
        "deferred_code_start": deferred_code_start if defer_font else None,
        "deferred_code_end": (deferred_code_start + len(deferred_code))
        if defer_font else None,
        "code_bytes": len(code),
        "loader_address": labels.get("loader"),
        "original_pointer_slot": original_pointer_slot_address,
        "original_pointer_value": original_pointer_value,
        "descriptor_offset": descriptor_offset,
        "descriptor_start": destination,
        "descriptor_end": destination + bitmap_bytes,
        "codebook_table_address": codebook_table_destination,
        "codebook_tree_address": codebook_tree_destination,
        "codebook_preinit_guard_address": preinit_guard_address,
        "codebook_preinit_guard_value": f"0x{preinit_guard_value:08X}",
        "codebook_tree_clobber_range": [TREE_RUNTIME_CLOBBER_START,
                                        TREE_RUNTIME_CLOBBER_END],
        "codebook_tree_size": codebook_tree_size,
        "codebook_tree_embedded_bytes": (len(tree_copy_source)
                                         if isinstance(tree_copy_source, bytes) else 0),
        "codebook_tree_embedded_range": [
            clobber_start, clobber_start + patch_size] if patch_size else None,
        "codebook_mirror_source": codebook_mirror_source,
        "codebook_table_copy_size": codebook_table_copy_size,
        "codebook_tree_source": codebook_tree_source,
        "codebook_tree_copy_size": codebook_tree_size,
        "codebook_mirror_address": codebook_table_destination,
        "codebook_mirror_size": codebook_mirror_size,
        "codebook_mirror_end": codebook_mirror_end,
        "codebook_table_pointer_slots": [f"0x{slot:X}" for slot in table_pointer_slots],
        "codebook_table_pointer_mode": ("module_in_place" if codebook_in_place
                                        else "deferred_after_dram_mirror"),
    }


def verify_extended(path: Path, tree: dict[str, Any], font: dict[str, Any]) -> dict[str, Any]:
    import importlib.util

    rebuild_path = Path(__file__).with_name("rebuild_program5xx.py")
    spec = importlib.util.spec_from_file_location("rebuild_program5xx_verify", rebuild_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(rebuild_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = path.read_bytes()
    target_state_count = _active_state_count()
    target_token_max = _active_token_max()
    codec = module.Codebook(data, state_count=target_state_count,
                            value_bits=_active_value_bits())
    continuation = set(codec.by_state[EXTENDED_GLYPH_FIRST])
    if any(set(codec.by_state[state]) != continuation
           for state in range(EXTENDED_GLYPH_FIRST, target_state_count)):
        raise ValueError("extended states do not share one continuation tree")
    if TERMINATOR not in continuation:
        raise ValueError("continuation tree does not expose the terminator")
    samples = []
    for token in (EXTENDED_GLYPH_FIRST, target_token_max):
        if token in codec.by_state[TERMINATOR]:
            samples.append([token])
    if not samples:
        raise ValueError("extended terminator state has no extension glyph")
    roundtrips = []
    for tokens in samples:
        encoded = codec.encode(tokens)
        decoded = codec.decode(encoded["payload"])
        if decoded["tokens"] != tokens:
            raise ValueError(f"extended variable codec round-trip failed for {tokens!r}")
        roundtrips.append({
            "tokens": [f"0x{token:03X}" for token in tokens],
            "payload_bytes": len(encoded["payload"]),
            "consumed_bits": encoded["consumed_bits"],
        })
    return {
        "state_count": target_state_count,
        "variable_tokens_per_state": len(codec.by_state[0]),
        "continuation_tokens_per_state": len(continuation),
        "value_bits": _active_value_bits(),
        "uniform_10bit_tree": False,
        "roundtrips": roundtrips,
        "tree": tree,
        "font": font,
    }


def extend_bytes(raw: bytes, transitions: dict[int, set[int]] | None = None,
                 state_count: int = STATE_COUNT,
                 token_max: int | None = None,
                 value_bits: int = VALUE_BITS,
                 tree_limit: int | None = None,
                 copy_font: bool = True,
                 external_codebook: bool = False
                 ) -> tuple[bytes, dict[str, Any]]:
    global _ACTIVE_STATE_COUNT, _ACTIVE_TOKEN_MAX, _ACTIVE_VALUE_BITS
    global _ACTIVE_TREE_LIMIT
    global _ACTIVE_EXTERNAL_LAYOUT, _EXTERNAL_FORWARD_CURSOR
    global _EXTERNAL_BACKWARD_CURSOR
    _ACTIVE_STATE_COUNT = int(state_count)
    _ACTIVE_TOKEN_MAX = int(token_max if token_max is not None else state_count - 1)
    _ACTIVE_VALUE_BITS = int(value_bits)
    _ACTIVE_TREE_LIMIT = (int(tree_limit)
                          if tree_limit is not None
                          else TREE_RUNTIME_SAFE_END)
    _ACTIVE_EXTERNAL_LAYOUT = bool(external_codebook)
    _EXTERNAL_FORWARD_CURSOR = _tree_storage_offset()
    _EXTERNAL_BACKWARD_CURSOR = TABLE_OFFSET
    if _ACTIVE_STATE_COUNT <= ORIGINAL_STATE_COUNT:
        raise ValueError("extended state_count must include at least one new state")
    if _ACTIVE_TOKEN_MAX != _ACTIVE_STATE_COUNT - 1:
        raise ValueError("token_max must equal state_count - 1")
    if _ACTIVE_VALUE_BITS < 1 or _ACTIVE_TOKEN_MAX >= (1 << _ACTIVE_VALUE_BITS):
        raise ValueError("token_max does not fit the configured value_bits")
    if not TREE_STORAGE_OFFSET <= _ACTIVE_TREE_LIMIT <= len(raw):
        raise ValueError(
            "tree_limit must be within the PROGRAM.004 image and after the "
            f"tree start (got 0x{_ACTIVE_TREE_LIMIT:X})"
        )
    info = validate_source(raw)
    result = bytearray(raw)
    tree = write_variable_tree(result, transitions)
    # The external codebook is compiled in a virtual image only.  Keep the
    # disc module's original table and tail intact until the CD loader has
    # installed the DRAM mirror and redirected every decoder context.
    if _ACTIVE_EXTERNAL_LAYOUT:
        result = bytearray(raw)
    if copy_font:
        font = copy_extended_font(result, info)
    else:
        font = {
            "start": info["start"],
            "end": info["end"],
            "bytes": info["end"] - info["start"],
            "first_token": info["first"],
            "last_token": info["first"] + info["glyph_count"] - 1,
            "glyph_count": info["glyph_count"],
            "terminator_token": TERMINATOR,
            "usable_glyph_slots": info["glyph_count"] - 1,
            "old_advance_file_range": [info["end"],
                                        info["end"] + info["glyph_count"]],
            "advance_file_range": [info["end"],
                                   info["end"] + info["glyph_count"]],
            "advance_bytes": info["glyph_count"],
            "external_extension_payload": True,
        }
    return bytes(result), {"tree": tree, "font": font}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    source = args.source.resolve()
    output = args.output.resolve()
    if source == output:
        raise SystemExit("source and output must be different files")
    raw = source.read_bytes()
    extended, structure = extend_bytes(raw)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(extended)
    verification = verify_extended(output, structure["tree"], structure["font"])
    report = {
        "format": "dark-savior-program004-original-variable-extension-v2",
        "source": str(source),
        "output": str(output),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "output_sha256": hashlib.sha256(extended).hexdigest(),
        "tree": structure["tree"],
        "font": structure["font"],
        "verification": verification,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
