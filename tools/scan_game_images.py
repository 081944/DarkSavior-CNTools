#!/usr/bin/env python3
"""Structure-driven image export for a Dark Savior resource tree.

No filename selects a decoder or a palette. Unknown layouts and palette
bindings remain explicit. Proven source layouts carry fixed-slot pixel writeback contracts.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct
from typing import Any

from PIL import Image
from scene_image_calls import dispatch_tables, native_image_calls
from engine_image_profile import read_profile
from native_image_analysis import analyze as analyze_native_images

from extract_static_ui import decode_ring_lzss
from image_layouts import bases_for, mode_valid
from image_layouts import (
    render_4bpp_column_major, render_4bpp_map, render_8bpp_map,
)

FORMAT = "dark-savior-image-scan-v5"
MAX_DECODED = 0x80000
SAVE_SHA = "4b06ba018546d0495001b6c8dd82c0b455108e4dab42f3a9c138e675bfbbddbe"
PAGE_SHA = "4601c9faff7bd0455884b9c3a4589e061032ce9263aaf3d0766369eefc780f6a"
BOOT_SHA = "4ad9698017c66631c3d6a3d745fd2df68639b223987c93c422457aad3836100d"
RYU_YA_PAYLOAD_SHA = "39bbb75f8692f79ebb7f631bf971e494f1f3f922da3a7643bb16d352581db1fb"
# These are the four reviewed 5xx source revisions. The payload is duplicated
# in all four modules, but the runtime source offset is module-specific.
RYU_YA_PROFILES = {
    "44cadceffc5101c81e484a92e8980f198eb8aa3ce14222c7b2a7324c415928b7":
        {"module": "PROGRAM.507", "source_offset": 0xD8EA, "runtime_address": 0x2CD8EA,
         "name_slot_count": 23},
    "a542f9b29189448791d0911892b699fbf28094ca2850de71769aaf2e0d62a6a2":
        {"module": "PROGRAM.508", "source_offset": 0xDC3A, "runtime_address": 0x2CDC3A,
         "name_slot_count": 23},
    "e5281d220d726292e9302ecc97497f377312732ad270d20c3747e3a73d7d98ef":
        {"module": "PROGRAM.509", "source_offset": 0x9222, "runtime_address": 0x2C9222,
         "name_slot_count": 17},
    "bc844744db07d63f5df212c7a7d4a0018af635c8aa4eb60b4f3b68fad7e46952":
        {"module": "PROGRAM.517", "source_offset": 0x8514, "runtime_address": 0x2C8514,
         "name_slot_count": 19},
}
RYU_YA_PALETTE_WORDS = [16904, 30653, 2114, 19026]
# The fixed-slot title cards use the same reviewed 16-color CRAM palette as
# the native 5xx tail image path.  The files carry pixels only; the palette
# is supplied by the shared runtime/UI context.
FIXED_SLOT_PALETTE_WORDS = [
    14793, 61307, 57079, 54965, 52851, 48623, 33791, 40167,
    65504, 32799, 64528, 44427, 64478, 50736, 34816, 32768,
]
# PROGRAM.514 and PROGRAM.515 use a compact image-only container.  The
# resource header points at an absolute pointer table, whose entries lead to
# six-byte image headers followed by ring-LZSS streams.  The slot counts are
# part of the reviewed container shape, not filename dispatch.
FIXED_SLOT_BASE = 0x002C0000
FIXED_SLOT_RESOURCE_ID = 0xFF000000
FIXED_SLOT_POINTER = 0x002C000C
# This field varies by image layout (0x0000, 0x0008 or 0x000A); it is kept
# intact during writeback and is only constrained to the reviewed values.
FIXED_SLOT_IMAGE_HEADER_TAGS = {0x0000, 0x0008, 0x000A}
FIXED_SLOT_PROFILES = {16: "PROGRAM.514", 11: "PROGRAM.515"}
# Only verified revisions resolve otherwise ambiguous 4/8bpp interpretations.
# These are explicit format profiles, not filename dispatch.
VERIFIED_MODES = {
    SAVE_SHA: {0x3BBC: 8, 0x3BD0: 8, 0x3BE4: 4},
    BOOT_SHA: {0x2104: 8, 0x2118: 8, 0x212C: 8, 0x2140: 8},
    "cc71ba112abd79e4d28f70169166f5d103e6e4fc45d596c6bcd0b9cfd34b1197": {0x1A8: 8},
    "1b46850bb4599497450078d16e9571ebe0389b0555e975a642f34dfe01b74260": {0xA8C: 8, 0xAA0: 8},
}
# Validated copy-loop ABI: r4=context, r5=destination index, r6=source,
# r7=count. Matching the whole loop avoids classifying an arbitrary copy as
# a palette writer. A match proves a call-local source, not an image binding.
COPY_LOOP = bytes.fromhex(
    "2f864f2226688d0f60436253325c5101637373ff47158f07321c"
    "6865613373ff411522818df97202")
TAIL_CONSUMER = bytes.fromhex("611244086043031e23388d1e6653623372026020")
HEADER_ANCHOR = re.compile(b"[\x01-\x7f]\x00\x00\x00")
# Guard the reviewed native engine, including initialization, dispatch, map
# writing and palette upload. Only the palette-source literal is variable;
# neither a filename nor matching image bytes establishes this render path.
TAIL_ENGINE_END = 0x16000
TAIL_ENGINE_SHA = "b58101f1beee6dc70ffe70b5ee7176066bb6b8ed19b8312d4d030c319b30243f"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def u16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def bounded(data: bytes, offset: int, size: int) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ValueError(f"out of bounds: 0x{offset:X}+0x{size:X}")
    return data[offset:offset + size]


def words(data: bytes, offset: int, count: int) -> list[int]:
    return [v[0] for v in struct.iter_unpack(">H", bounded(data, offset, count * 2))]


def distance_lzss(data: bytes, start: int, limit: int) -> tuple[bytes, int]:
    """Distance variant, bounded by the descriptor before allocation grows."""
    out = bytearray()
    cursor = start
    while True:
        flags = bounded(data, cursor, 1)[0]
        cursor += 1
        for bit in range(8):
            if flags & (1 << bit):
                out.extend(bounded(data, cursor, 1))
                cursor += 1
            else:
                low, packed = bounded(data, cursor, 2)
                cursor += 2
                distance = low | ((packed >> 4) << 8)
                if distance == 0:
                    return bytes(out), cursor
                if distance > len(out):
                    raise ValueError("LZSS distance precedes output")
                for _ in range((packed & 15) + 3):
                    out.append(out[-distance])
            if len(out) > min(limit, MAX_DECODED):
                raise ValueError("LZSS exceeds declared size or safety limit")


def resource(kind: str, identity: str, indices: bytes, size: tuple[int, int],
             ranges: list[tuple[int, int]], **fields: Any) -> dict:
    if len(indices) != size[0] * size[1]:
        raise ValueError("pixel count disagrees with dimensions")
    return {
        "id": identity, "family": kind, "state": "decoded",
        "pixel_dimensions": list(size), "indices_sha256": sha(indices),
        "source_ranges": [list(r) for r in ranges], "_indices": indices,
        "palette_resolution": {"mode": "unresolved", "confidence": "unconfirmed"},
        "transparency": {"mode": "unknown", "preview": "opaque"},
        **fields,
    }


def expand_linear_2bpp(raw: bytes, width: int, height: int) -> bytes:
    expected = (width * height) // 4
    if len(raw) != expected:
        raise ValueError("2bpp source length does not match dimensions")
    return bytes(value for byte in raw for value in (
        (byte >> 6) & 3, (byte >> 4) & 3, (byte >> 2) & 3, byte & 3))


def scan_ryu_ya(data: bytes, file_sha: str | None = None) -> list[dict]:
    """Recognize the verified 5xx RYU-YA source, separate from PROGRAM.004."""
    profile = RYU_YA_PROFILES.get(file_sha or sha(data))
    if profile is None:
        return []
    offset = profile["source_offset"]
    raw = bounded(data, offset, 320)
    if sha(raw) != RYU_YA_PAYLOAD_SHA:
        return []
    indices = expand_linear_2bpp(raw, 80, 16)
    item = resource(
        "verified-5xx-2bpp", "ryu-ya-true-source", indices, (80, 16),
        [(offset, offset + len(raw))], bpp=2, layout="linear 2bpp, MSB-first",
        codec="raw", decoded_sha256=sha(raw),
        reference_asset_id="ryu-ya/true-source",
        interpretation="verified-5xx-source-profile",
        binding_state="direct-module-source",
        reference_metadata={
            "module": profile["module"],
            "source_offset": offset,
            "source_bytes": len(raw),
            "runtime_address": profile["runtime_address"],
            "pixel_format": "linear-2bpp-MSB-first",
            "source_pixel_indices_sha256": sha(indices),
            "evidence": "fixed 5xx revision and exact payload duplicate; separate from PROGRAM.004 resident-name-static-00",
        }, _words=RYU_YA_PALETTE_WORDS.copy())
    item["palette_resolution"] = {
        "mode": "verified-shared-label-palette",
        "confidence": "verified source payload and reviewed label palette",
        "source": "D_SAVIOR/PROGRAM.004 label7C0 entries 0..3",
        "colors": 4,
    }
    item["transparency"] = {
        "mode": "explicit-alpha", "values": [0, 255, 255, 255],
        "basis": "verified 2bpp label palette index map",
    }
    return [item]


def scan_5xx_name_table(data: bytes, file_sha: str | None = None) -> list[dict]:
    """Export the reviewed 80x16 name slots following the RYU-YA slot.

    Slot zero remains the legacy ``ryu-ya-true-source`` resource so existing
    image edits keep working.  The per-revision slot count excludes the
    trailing bytes after the actual name table in PROGRAM.509 and .517.
    """
    profile = RYU_YA_PROFILES.get(file_sha or sha(data))
    if profile is None:
        return []
    slot_size = 320
    count = profile["name_slot_count"]
    bounded(data, profile["source_offset"], count * slot_size)
    resources = []
    for slot in range(1, count):
        offset = profile["source_offset"] + slot * slot_size
        raw = bounded(data, offset, slot_size)
        if not any(raw):
            continue
        indices = expand_linear_2bpp(raw, 80, 16)
        item = resource(
            "verified-5xx-name-table-2bpp", f"program5xx-name-slot-{slot:03d}",
            indices, (80, 16), [(offset, offset + slot_size)], bpp=2,
            layout="linear 2bpp, MSB-first", codec="raw", decoded_sha256=sha(raw),
            reference_asset_id=f"5xx-name-table/slot-{slot:03d}",
            interpretation="verified-5xx-name-table-profile",
            binding_state="direct-module-source",
            reference_metadata={
                "module": profile["module"],
                "slot": slot,
                "source_offset": offset,
                "source_bytes": slot_size,
                "runtime_address": profile["runtime_address"] + slot * slot_size,
                "pixel_format": "linear-2bpp-MSB-first",
                "source_tile_order": "row-major",
                "source_pixel_indices_sha256": sha(indices),
                "evidence": "fixed 5xx revision and reviewed contiguous 80x16 name table",
            }, _words=RYU_YA_PALETTE_WORDS.copy())
        item["palette_resolution"] = {
            "mode": "verified-shared-label-palette",
            "confidence": "verified 2bpp name-table source profile",
            "source": "D_SAVIOR/PROGRAM.004 label7C0 entries 0..3",
            "colors": 4,
        }
        item["transparency"] = {
            "mode": "explicit-alpha", "values": [0, 255, 255, 255],
            "basis": "verified 2bpp label palette index map",
        }
        resources.append(item)
    return resources


def scan_fixed_slot_images(data: bytes) -> tuple[list[dict], list[dict]]:
    """Recognize the reviewed PROGRAM.514/515 image-slot containers."""
    if len(data) < 0x20:
        return [], []
    if (u32(data, 0) != FIXED_SLOT_RESOURCE_ID or
            u32(data, 4) != FIXED_SLOT_POINTER):
        return [], []
    selector_address = u32(data, 8)
    if selector_address < FIXED_SLOT_BASE:
        return [], []
    table = selector_address - FIXED_SLOT_BASE
    if table < 0x20 or table + 4 > len(data):
        return [], []
    first_target = u32(data, table) - FIXED_SLOT_BASE
    table_bytes = first_target - table
    if table_bytes <= 0 or table_bytes % 4:
        return [], []
    slot_count = table_bytes // 4
    profile = FIXED_SLOT_PROFILES.get(slot_count)
    if profile is None:
        return [], []

    pointers: list[int] = []
    for index in range(slot_count):
        raw = u32(data, table + index * 4)
        if raw < FIXED_SLOT_BASE:
            return [], []
        target = raw - FIXED_SLOT_BASE
        if not table + table_bytes <= target < len(data):
            return [], []
        if pointers and target <= pointers[-1]:
            return [], []
        pointers.append(target)

    resources: list[dict] = []
    try:
        for slot, target in enumerate(pointers):
            end = pointers[slot + 1] if slot + 1 < len(pointers) else len(data)
            if target + 6 > end:
                return [], []
            if u16(data, target) not in FIXED_SLOT_IMAGE_HEADER_TAGS:
                return [], []
            width_tiles = data[target + 2] & 127
            height_tiles = data[target + 3]
            packed = u16(data, target + 4)
            stream = target + 6
            if (not width_tiles or not height_tiles or not packed or
                    stream + packed > end):
                return [], []
            decoded = decode_ring_lzss(data, stream, packed)
            expected = width_tiles * height_tiles * 32
            if len(decoded) != expected:
                return [], []
            indices = render_4bpp_column_major(decoded, width_tiles, height_tiles)
            item = resource(
                "fixed-slot-4bpp", f"{profile}-slot-{slot:03d}", indices,
                (width_tiles * 8, height_tiles * 8),
                [(target, stream + packed)],
                slot=slot, pointer_offset=table + slot * 4,
                header_offset=target, slot_end=end,
                module_offset=0, module_runtime_base=FIXED_SLOT_BASE,
                module_profile=profile, bpp=4,
                layout="8x8 tiles, column-major", codec="ring-lzss",
                stream_offset=stream, compressed_bytes=packed,
                decoded_sha256=sha(decoded),
                _words=FIXED_SLOT_PALETTE_WORDS.copy(),
            )
            item["palette_resolution"] = {
                "mode": "verified-shared-5xx-palette",
                "confidence": "reviewed native 5xx image path",
                "source": "D_SAVIOR/PROGRAM.004 shared 16-color tail palette",
                "colors": len(FIXED_SLOT_PALETTE_WORDS),
            }
            item["transparency"] = {
                "mode": "index-zero",
                "basis": "shared 5xx image path uses index 0 as transparent",
            }
            resources.append(item)
    except (ValueError, struct.error, IndexError):
        return [], []

    modules = [{
        "family": "fixed-slot-image-container", "block_offset": 0,
        "runtime_base": FIXED_SLOT_BASE, "table_offset": table,
        "directory_offset": table, "table_end": first_target,
        "resource_end": len(data),
        "profile": profile, "entries": [
            (table + index * 4, target) for index, target in enumerate(pointers)
        ],
    }]
    return resources, modules


def tail_modules(data: bytes) -> list[dict]:
    """Recognize the current module header, including embedded copies.

    The +0x0c self-reference supplies the block runtime base. This detector
    deliberately describes one header family, not every possible game file.
    Table extent comes from the first pointed-to resource, not a slot cap or
    successful decoding of every intervening slot.
    """
    modules = []
    for match in HEADER_ANCHOR.finditer(data):
        start = match.start()
        if start % 2 or start + 64 > len(data):
            continue
        base = u32(data, start + 12) - 0x3C
        if not (0x200000 <= base < 0x300000 or 0x6000000 <= base < 0x6100000):
            continue
        def ptr(field: int) -> int:
            return start + u32(data, start + field) - base
        table, graphics, directory = ptr(0x2C), ptr(0x30), ptr(0x38)
        if not start + 64 <= graphics < directory or table != directory + 20:
            continue
        if table + 4 > len(data) or ptr(4) < start + 64 or ptr(4) >= graphics:
            continue
        end = start + u32(data, directory + 8) - base
        if not table + 4 < end <= len(data):
            continue
        boundary = end
        entries = []
        cursor = table
        while cursor + 4 <= boundary:
            raw = u32(data, cursor)
            if raw:
                target = start + raw - base
                if not cursor + 4 <= target < end:
                    break
                boundary = min(boundary, target)
            else:
                target = None
            entries.append((cursor, target))
            cursor += 4
        if not entries or cursor != boundary or not any(t is not None for _, t in entries):
            continue
        modules.append({"block_offset": start, "runtime_base": base,
                        "graphics_offset": graphics, "directory_offset": directory,
                        "table_offset": table, "table_end": boundary,
                        "resource_end": end, "entries": entries})
    return modules


def scan_tail(data: bytes) -> tuple[list[dict], list[dict]]:
    resources, modules = [], tail_modules(data)
    for module in modules:
        bounds = sorted({target for _, target in module["entries"] if target is not None}
                        | {module["resource_end"]})
        ends = dict(zip(bounds, bounds[1:]))
        for slot, (pointer, target) in enumerate(module["entries"]):
            common = {"family": "tail-index-chain", "slot": slot,
                      "id": f"tail-{module['block_offset']:06X}-slot-{slot:03d}",
                      "pointer_offset": pointer, "header_offset": target,
                      "module_offset": module["block_offset"],
                      "module_runtime_base": module["runtime_base"]}
            if target is None:
                resources.append({**common, "state": "null"})
                continue
            try:
                bounded(data, target, 6)
                width, height = data[target + 2] & 127, data[target + 3]
                packed = u16(data, target + 4)
                if not width or not height or not packed:
                    raise ValueError("header has no self-described rectangle")
                if target + 6 + packed > ends[target]:
                    raise ValueError("compressed stream crosses next resource")
                decoded = decode_ring_lzss(data, target + 6, packed)
                indices = render_4bpp_column_major(decoded, width, height)
                item = resource(common.pop("family"), common.pop("id"), indices,
                                (width * 8, height * 8), [(target, target + 6 + packed)],
                                **common, bpp=4, decoded_sha256=sha(decoded),
                                layout="8x8 tiles, column-major",
                                codec="ring-lzss", compressed_bytes=packed)
                item["transparency"] = {"mode": "index-zero", "basis": "tail family preview rule"}
                resources.append(item)
            except (ValueError, struct.error) as error:
                resources.append({**common, "state": "unresolved-layout-or-stream",
                                  "reason": str(error)})
    return resources, modules


def mapped_resource(data: bytes, kind: str, descriptor: int, base: int,
                    colors: int, palette: int, stream: int, packed: int,
                    map_offset: int, width: int, height: int,
                    map_descriptor: int | None, decoded: bytes,
                    file_sha: str) -> list[dict]:
    names = bounded(data, map_offset, width * height * 2)
    entries = [v[0] for v in struct.iter_unpack(">H", names)]
    palette_words = words(data, palette, colors)
    modes = [bpp for bpp in (8, 4) if mode_valid(decoded, names, colors, bpp)]
    verified_mode = VERIFIED_MODES.get(file_sha, {}).get(descriptor)
    if verified_mode is not None:
        modes = [bpp for bpp in modes if bpp == verified_mode]
    items = []
    for bpp in modes:
        pixels = (render_8bpp_map if bpp == 8 else render_4bpp_map)(decoded, entries, width, height)
        source_ranges = [(descriptor, descriptor + (24 if kind == "six-u32" else 20)),
                         (palette, palette + colors * 2), (stream, stream + packed),
                         (map_offset, map_offset + len(names))]
        if map_descriptor is not None:
            source_ranges.append((map_descriptor, map_descriptor + 8))
        item = resource(kind, f"{kind}-{descriptor:06X}-{map_offset:06X}-{base:X}-{bpp}bpp",
                        pixels, (width * 8, height * 8), source_ranges,
                        descriptor_offset=descriptor, module_base=base,
                        map_offset=map_offset, map_descriptor_offset=map_descriptor,
                        stream_offset=stream, compressed_bytes=packed,
                        decoded_sha256=sha(decoded), bpp=bpp,
                        layout="tile-map", codec="ring-lzss", _words=palette_words,
                        interpretation="ambiguous-bpp" if len(modes) > 1 else "structurally-valid")
        item["palette_resolution"] = {"mode": "descriptor-direct", "confidence": "structural",
                                      "source_offset": palette, "colors": colors,
                                      "runtime_overrides": "unknown"}
        if file_sha == SAVE_SHA and descriptor == 0x3BE4:
            item["_words"] = palette_words.copy()
            override = words(data, 0x297E4, 6)
            item["_words"][2:8] = override
            item["_words"][18:24] = override
            item["palette_resolution"].update({"mode": "descriptor-with-verified-override",
                "override_source_offset": 0x297E4, "override_destinations": [[2, 8], [18, 24]],
                "profile_sha256": SAVE_SHA, "evidence": "code at 0x060330B4"})
        if verified_mode is not None:
            item["interpretation"] = "verified-source-profile"
            item["transparency"] = {"mode": "index-zero",
                                    "basis": "verified page format", "profile_sha256": file_sha}
        items.append(item)
    return items


def scan_descriptors(data: bytes, file_sha: str) -> list[dict]:
    """Cheap descriptor filter, then mutually consistent bounds/decode/map checks."""
    found = []
    # Both 16-bit and 32-bit aligned data occur in game resources.
    for offset in range(0, len(data) - 19, 2):
        if data[offset:offset + 2] != b"\0\0":
            continue
        colors, packed, a, b, c = struct.unpack_from(">5I", data, offset)
        if not 1 <= colors <= 256 or not 0 < packed <= min(len(data), MAX_DECODED):
            continue
        layouts = []
        if min(a, b, c) >= 0x200000:
            layouts.append(("five-u32", a, b, c, None))
        if offset + 24 <= len(data) and 1 <= a >> 16 <= 128 and 1 <= a & 65535 <= 128:
            last = u32(data, offset + 20)
            if min(b, c, last) >= 0x200000:
                layouts.append(("six-u32", b, c, last, a))
        for kind, pal_ptr, stream_ptr, map_ptr, dims in layouts:
            for base in bases_for(data, (pal_ptr, stream_ptr, map_ptr)):
                palette, stream, maps = pal_ptr - base, stream_ptr - base, map_ptr - base
                try:
                    bounded(data, palette, colors * 2)
                    bounded(data, stream, packed)
                    if dims is None:
                        width, height, names = struct.unpack(">HHI", bounded(data, maps, 8))
                        map_offset, map_descriptor = names - base, maps
                    else:
                        width, height = dims >> 16, dims & 65535
                        map_offset, map_descriptor = maps, None
                    if not (1 <= width <= 128 and 1 <= height <= 128):
                        continue
                    bounded(data, map_offset, width * height * 2)
                    decoded = decode_ring_lzss(data, stream, packed)
                    found.extend(mapped_resource(data, kind, offset, base, colors, palette,
                        stream, packed, map_offset, width, height, map_descriptor, decoded, file_sha))
                    # The verified title descriptor owns six map records;
                    # a generic descriptor alone does not encode that count.
                    if file_sha == BOOT_SHA and offset == 0x2140:
                        for index in range(1, 6):
                            at = maps + index * 8
                            w, h, names = struct.unpack(">HHI", bounded(data, at, 8))
                            found.extend(mapped_resource(data, kind, offset, base, colors, palette,
                                stream, packed, names - base, w, h, at, decoded, file_sha))
                except (ValueError, struct.error):
                    continue
    return found


def scan_sprites(data: bytes) -> list[dict]:
    if len(data) < 24 or 8 + u16(data, 10) * 4 != len(data):
        return []
    table_end, offset, descriptors = len(data), 12, []
    while offset + 12 <= table_end:
        row = struct.unpack_from(">6H", data, offset)
        target = 8 + row[0] * 4
        if not offset + 12 <= target < len(data):
            break
        width, height = (row[3] >> 8) * 8, row[3] & 255
        if not width or not height or width * height // 2 != row[4]:
            return []
        descriptors.append((offset, target, width, height, row[4], bool(row[1] & 0x8000)))
        table_end = min(table_end, target)
        offset += 12
    if not descriptors:
        return []
    targets = sorted({r[1] for r in descriptors} | {len(data)})
    boundaries = dict(zip(targets, targets[1:]))
    found, cache = [], {}
    for index, (offset, target, width, height, expected, compressed) in enumerate(descriptors):
        common = {"family": "sprite-container", "id": f"sprite-{index:04d}",
                  "descriptor_offset": offset, "stream_offset": target}
        try:
            key = (target, expected, compressed)
            if key not in cache:
                if compressed:
                    raw, end = distance_lzss(data, target, expected)
                else:
                    raw, end = bounded(data, target, expected), target + expected
                if len(raw) != expected or end > boundaries[target]:
                    raise ValueError("sprite size/boundary mismatch")
                cache[key] = raw, end
            raw, end = cache[key]
            pixels = bytes(v for byte in raw for v in (byte >> 4, byte & 15))
            found.append(resource(common.pop("family"), common.pop("id"), pixels,
                (width, height), [(offset, offset + 12), (target, end)],
                **common, bpp=4, layout="linear packed nibbles",
                codec="distance-lzss" if compressed else "raw", decoded_sha256=sha(raw)))
        except (ValueError, struct.error) as error:
            found.append({**common, "state": "unresolved-stream", "reason": str(error)})
    return found


def scan_fixed_page(data: bytes, file_sha: str) -> list[dict]:
    # A headerless layout has no structural dimensions. Keep the confirmed
    # revision as an explicit exception instead of pretending to infer them.
    if file_sha != PAGE_SHA:
        return []
    decoded, end = distance_lzss(data, 0xF40, MAX_DECODED)
    if end != len(data) or len(decoded) != 0x7580:
        raise ValueError("verified fixed-page profile no longer fits")
    entries = words(data, 0x40, 64 * 30)
    pixels = render_8bpp_map(decoded, entries, 64, 30)
    item = resource("verified-headerless-page", "page-000000", pixels, (512, 240),
                    [(0, len(data))], bpp=8, decoded_sha256=sha(decoded),
                    codec="distance-lzss", stream_offset=0xF40, compressed_bytes=end-0xF40,
                    map_offset=0x40,
                    profile_sha256=PAGE_SHA, _words=words(data, 0, 32))
    item["palette_resolution"] = {"mode": "verified-profile", "source_offset": 0,
                                  "colors": 32, "confidence": "verified-source"}
    item["transparency"] = {"mode": "index-zero", "basis": "verified page profile"}
    return [item]


def literal(data: bytes, pc: int, base: int = 0) -> tuple[int, int] | None:
    op = u16(data, pc)
    register = (op >> 8) & 15
    if op >> 12 == 13:
        at = ((base + pc + 4) & ~3) + (op & 255) * 4 - base
        return register, int.from_bytes(bounded(data, at, 4), "big")
    if op >> 12 == 9:
        at = pc + 4 + (op & 255) * 2
        return register, int.from_bytes(bounded(data, at, 2), "big", signed=True)
    if op >> 12 == 14:
        v = op & 255
        return register, v - 256 if v & 128 else v
    return None


def local_args(data: bytes, call: int, base: int, delay: bool = True) -> dict[int, int]:
    """Only uninterrupted literal/move assignments; unknown instruction kills state."""
    regs: dict[int, int] = {}
    positions = list(range(max(0, call - 24), call, 2))
    if delay:
        positions.append(call + 2)
    for pc in positions:
        try:
            item = literal(data, pc, base)
            op = u16(data, pc)
            if item:
                regs[item[0]] = item[1]
            elif op & 0xF00F == 0x6003:
                dst, src = (op >> 8) & 15, (op >> 4) & 15
                regs.pop(dst, None) if src not in regs else regs.update({dst: regs[src]})
            elif op != 0x0009:
                regs.clear()
        except (ValueError, struct.error):
            regs.clear()
    return regs


def palette_loader_evidence(data: bytes) -> dict:
    """Recover locally constant sources from a recognized shared uploader.

    Never binds its palettes to arbitrary images. Bases require a self-call
    relation to the recognized loop; ambiguous candidates stay unconfirmed.
    """
    loaders = [m.start() for m in re.finditer(re.escape(COPY_LOOP), data) if m.start() % 2 == 0]
    if not loaders:
        return {"loaders": [], "sources": [], "consumers": []}
    calls = []
    for pc in range(0, len(data) - 3, 2):
        op = u16(data, pc)
        if op & 0xF0FF != 0x400B:
            continue
        target = local_args(data, pc, 0, delay=False).get((op >> 8) & 15)
        args = local_args(data, pc, 0)
        if target is None:
            continue
        for loader in loaders:
            base = target - loader
            if base % 0x1000 == 0 and (0x200000 <= base < 0x300000 or 0x6000000 <= base < 0x6100000):
                if all(r in args for r in (4, 5, 6, 7)) and 1 <= args[7] <= 256:
                    if 0 <= args[6] - base <= len(data) - args[7] * 2:
                        calls.append((pc, loader, base, args))
    bases = sorted({v[2] for v in calls})
    sources, consumers = [], []
    if len(bases) == 1:
        base = bases[0]
        for pc, loader, _, regs in calls:
            if not all(r in regs for r in (4, 5, 6, 7)) or not 1 <= regs[7] <= 256:
                continue
            offset, count = regs[6] - base, regs[7]
            if not 0 <= offset <= len(data) - count * 2:
                continue
            sources.append({"source_offset": offset, "colors": count,
                "words": words(data, offset, count), "call_offset": pc,
                "loader_offset": loader, "module_base": base,
                "destination_index": regs[5], "context_address": regs[4],
                "confidence": "recognized-loader-constant-arguments",
                "image_binding": "unresolved"})
        for match in re.finditer(re.escape(TAIL_CONSUMER), data):
            pc = match.start() - 2
            if pc < 0 or pc % 2 or u16(data, pc) >> 12 != 13:
                continue
            value = literal(data, pc, base)
            if value and value[0] == 1:
                consumers.append({"code_offset": pc, "table_pointer_address": value[1],
                                  "family": "tail-index-chain", "palette_binding": "unresolved"})
    return {"loaders": loaders, "candidate_module_bases": bases,
            "sources": sources, "consumers": consumers,
            "tail_render_paths": tail_render_paths(data, sources, consumers)}


def tail_render_paths(data: bytes, sources: list[dict], consumers: list[dict]) -> list[dict]:
    """A reviewed native path, conditional on using the exported tail API.

    This is a code profile, not a general SH-2 control-flow analyzer. Guard a
    superset of the reviewed functions to fail closed on new engine versions.
    Palette bytes and the source pointer are read anew on every invocation.
    """
    if len(data) < TAIL_ENGINE_END:
        return []
    code = bytearray(data[:TAIL_ENGINE_END])
    code[0x3EAC:0x3EB0] = b"\0" * 4
    if sha(code) != TAIL_ENGINE_SHA:
        return []
    source = next((s for s in sources if s["call_offset"] == 0x3DFA
                   and s["loader_offset"] == 0x13318
                   and s["module_base"] == 0x292000
                   and s["destination_index"] == 0x80
                   and s["context_address"] == 0x2D03F4
                   and s["colors"] == 16
                   and s["source_offset"] >= TAIL_ENGINE_END), None)
    consumer = next((c for c in consumers if c["code_offset"] == 0x3CBE
                     and c["table_pointer_address"] == 0x2C002C), None)
    if source is None or consumer is None:
        return []
    return [{"rule": "reviewed-native-tail-api-v1", "code_profile_sha256": TAIL_ENGINE_SHA,
        "guarded_range": [0, TAIL_ENGINE_END], "variable_literal_range": [0x3EAC, 0x3EB0],
        "module_runtime_base": consumer["table_pointer_address"] - 0x2C,
        "entry_offset": 0x3CBC, "export_pointer_offset": 0x4C,
        "scheduler_offset": 0x3D20, "state_machine_offset": 0x3DB4,
        "palette_call_offset": source["call_offset"], "palette_source_offset": source["source_offset"],
        "colors": source["colors"], "words": source["words"],
        "context_address": source["context_address"],
        "context_cram_address": u32(data, 0x1AA0), "relative_color_index": source["destination_index"],
        "cram_color_index": ((u32(data, 0x1AA0) & 0xFFF) // 2 + source["destination_index"]),
        "draw_callback_offset": 0x3C4C, "map_writer_offset": 0x12CC8,
        "map_attribute": u32(data, 0x3CB0), "first_tile": u16(data, 0x3D10),
        "condition": "module loaded at 0x002C0000 and slot passed to native export +0x4C; "
                     "normal rectangle path, before scene-specific overrides/fades",
        "confidence": "reviewed-code-path; per-slot scene usage not established",
        "runtime_scene_verified": False}]


def tail_color_candidates(item: dict, contexts: list[dict]) -> list[dict]:
    """Keep all distinct providers; never pick the first or propagate by pixels."""
    if item.get("family") != "tail-index-chain" or item.get("state") != "decoded":
        return []
    candidates = {}
    width, height = item["pixel_dimensions"]
    for context in contexts:
        for path in context.get("tail_render_paths", []):
            if path["module_runtime_base"] != item["module_runtime_base"]:
                continue
            # Stay within the conservative ten-bit pattern-number range;
            # large rectangles need a separate map-mode/overflow analysis.
            if path["first_tile"] + width // 8 * (height // 8) > 0x400:
                continue
            key = (context["source_sha256"], path["palette_source_offset"], path["rule"])
            if key in candidates:
                candidates[key]["provider_aliases"].append(context["source"])
            else:
                candidates[key] = {**path, "source": context["source"],
                    "source_sha256": context["source_sha256"], "provider_aliases": [context["source"]]}
    return list(candidates.values())


def unclassified_ranges(size: int, ranges: list[list[int]]) -> list[list[int]]:
    result, cursor = [], 0
    for start, end in sorted(ranges):
        if start > cursor:
            result.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < size:
        result.append([cursor, size])
    return result


def scan_data(data: bytes, *, include_native: bool = True) -> dict:
    digest = sha(data)
    result = {"source_sha256": digest, "file_size": len(data), "resources": [],
              "modules": [], "errors": [], "palette_code": palette_loader_evidence(data)}
    for name, detector in [("tail-index-chain", scan_tail),
                           ("fixed-slot-image-container", scan_fixed_slot_images),
                           ("descriptors", lambda d: (scan_descriptors(d, digest), [])),
                           ("sprite-container", lambda d: (scan_sprites(d), [])),
                           ("verified-headerless-page", lambda d: (scan_fixed_page(d, digest), [])),
                           ("verified-5xx-2bpp", lambda d: (scan_ryu_ya(d, digest), [])),
                           ("verified-5xx-name-table-2bpp",
                            lambda d: (scan_5xx_name_table(d, digest), []))]:
        try:
            resources, modules = detector(data)
            result["resources"].extend(resources)
            result["modules"].extend(modules)
        except (ValueError, struct.error, IndexError) as error:
            result["errors"].append({"detector": name, "reason": str(error)})
    try:
        profile = read_profile(data)
        if profile:
            # One source tail slot remains one resource: enrich the structural
            # result instead of counting a profile interpretation a second time.
            tails = {r.get("header_offset"): r for r in result["resources"]
                     if r["family"] == "tail-index-chain" and r.get("header_offset") is not None}
            for item in profile.pop("resources"):
                original = tails.get(item["reference_metadata"].get("source_header"))
                if item["family"] == "resident-tail" and original is not None:
                    identity, family = original["id"], original["family"]
                    original.update(item)
                    original.update(id=identity, family=family)
                    original.pop("reason", None)
                else:
                    result["resources"].append(item)
            result["family_profile"] = profile
    except (ValueError, struct.error, IndexError, KeyError) as error:
        result["errors"].append({"detector": "reviewed-resident-families", "reason": str(error)})
    native = analyze_native_images(data) if include_native else {"providers": []}
    if native["providers"]:
        result["native_copy_analysis"] = native
        for item in result["resources"]:
            meta = item.get("reference_metadata", {})
            header = meta.get("source_header")
            if header is None:
                continue
            length_offset = header + meta.get("header_bytes", 2) - 2
            matches = [call for call in native["calls"] if call["header_offset"] == length_offset]
            if matches:
                item["automatic_copy_evidence"] = [{**call,
                    "upload_layout_matches_export": (
                        call["tile_dimensions"] == [n // 8 for n in item["pixel_dimensions"]]
                        and call["order"] == meta.get("source_tile_order", "column-major" if item["family"] in ("resident-menu", "resident-headers") else "row-major")
                        and not meta.get("decoded_offset", 0)
                        and call["payload_fit"] == "complete")}
                    for call in matches]
            conditional = [call for call in native.get("conditional_calls", [])
                           if call["header_offset"] == length_offset]
            if conditional:
                item["conditional_copy_evidence"] = conditional
    ranges = [r for item in result["resources"] for r in item.get("source_ranges", [])]
    for module in result["modules"]:
        ranges.extend([[module["block_offset"], module["block_offset"] + 64],
                       [module["directory_offset"], module["table_end"]]])
    result["unclassified_ranges"] = unclassified_ranges(len(data), ranges)
    result["status"] = "recognized" if result["resources"] else "unrecognized"
    from rebuild_game_images import annotate_writeback
    annotate_writeback(data, result["resources"])
    return result


def preview(item: dict, colors: bool) -> Image.Image:
    indices = item["_indices"]
    image = Image.frombytes("P", tuple(item["pixel_dimensions"]), indices)
    palette_words = item.get("_words") if colors else None
    if palette_words is None:
        step = 17 if item["bpp"] == 4 and max(indices, default=0) < 16 else 1
        rgb = [v for n in range(256) for v in (min(255, n * step),) * 3]
    else:
        rgb = [v for w in palette_words for v in ((w & 31) << 3, ((w >> 5) & 31) << 3, ((w >> 10) & 31) << 3)]
        rgb += [0] * (768 - len(rgb))
    image.putpalette(rgb)
    mode = item["transparency"]["mode"]
    if mode == "bank-zero":
        image.info["transparency"] = bytes(0 if i % 16 == 0 else 255 for i in range(256))
    elif mode == "index-zero":
        image.info["transparency"] = 0
    elif mode == "explicit-alpha":
        image.info["transparency"] = bytes(item["transparency"]["values"])
    return image


def public(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): public(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [public(v) for v in value]
    return value


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(public(value), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(source: Path, output: Path, patterns: list[str], max_file_bytes: int) -> dict:
    source, output = source.resolve(), output.resolve()
    if not source.is_dir():
        raise ValueError(f"missing source directory: {source}")
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("source and output directories must not overlap")
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"output must be new or empty: {output}")
    all_paths = sorted(p for p in source.rglob("*") if p.is_file())
    paths = [p for p in all_paths if not patterns or any(p.match(pattern) for pattern in patterns)]
    if not paths:
        raise ValueError("no files matched")
    output.mkdir(parents=True, exist_ok=True)
    # Flat, imageori-style folders. Disambiguate equal basenames without
    # recreating source-tree depth or depending on traversal order.
    name_counts = Counter(p.name.casefold() for p in paths)
    folders = {}
    used_names = set()
    for path in paths:
        relative = path.relative_to(source).as_posix()
        name = path.name
        if name_counts[name.casefold()] > 1 or name.casefold() == 'manifest.json':
            name += '--' + sha(relative.encode('utf-8'))[:12]
        while name.casefold() in used_names:
            name += '--' + sha(relative.encode('utf-8'))[:12]
        used_names.add(name.casefold())
        folders[relative] = name
    reports, contexts, duplicates = [], [], defaultdict(list)
    native_modules = []

    def collect_native(data: bytes, relative: str, digest: str) -> None:
        if dispatch_tables(data):
            native_modules.append({"source": relative, "source_sha256": digest, "_data": data})
    dependency_issues = []
    selected = set(paths)
    # Filters select images, not their code dependencies. Inspect the rest of
    # the supplied tree for palette providers, without exporting their images.
    for path in all_paths:
        if path in selected:
            continue
        relative = path.relative_to(source).as_posix()
        try:
            if path.stat().st_size > max_file_bytes:
                dependency_issues.append({"source": relative, "status": "skipped-size-limit"})
                continue
            data = path.read_bytes()
            digest = sha(data)
            collect_native(data, relative, digest)
            code = palette_loader_evidence(data)
            if code.get("consumers"):
                for entry in code["sources"]:
                    entry.update(source=relative, source_sha256=digest)
                contexts.append({"source": relative, "source_sha256": digest,
                                 "dependency_only": True, **code})
        except OSError as error:
            dependency_issues.append({"source": relative, "status": "read-error", "reason": str(error)})
    for index, path in enumerate(paths):
        relative = path.relative_to(source).as_posix()
        folder = output / folders[relative]
        size = path.stat().st_size
        if size > max_file_bytes:
            report = {"status": "skipped-size-limit", "file_size": size, "resources": [],
                      "errors": [], "reason": f"limit={max_file_bytes}; raise --max-file-bytes to scan"}
        else:
            try:
                data = path.read_bytes()
                report = scan_data(data)
                collect_native(data, relative, report["source_sha256"])
            except OSError as error:
                report = {"status": "read-error", "resources": [], "errors": [str(error)]}
        report["source"] = relative
        for item in report["resources"]:
            if item.get("state") != "decoded":
                continue
            category = "source-colors" if "_words" in item else "index-only"
            if item.get("interpretation") == "ambiguous-bpp":
                category = "ambiguous"
            suffix = "--ambiguous" if category == "ambiguous" else ""
            image_path = folder / (item["id"] + suffix + ".png")
            image_path.parent.mkdir(parents=True, exist_ok=True)
            image = preview(item, colors="_words" in item)
            image.save(image_path)
            with Image.open(image_path) as saved:
                if saved.mode != "P" or saved.tobytes() != item["_indices"]:
                    raise ValueError(f"PNG lost pixel indices: {image_path}")
            item["preview"] = image_path.relative_to(output).as_posix()
            item["export_kind"] = category
            if "_words" in item:
                item["palette_resolution"]["source"] = (
                    item["palette_resolution"].get("source") or relative)
            else:
                item["palette_resolution"]["source"] = None
            key = (item["indices_sha256"], *item["pixel_dimensions"])
            duplicates[key].append({"source": relative, "id": item["id"]})
        code = report.get("palette_code", {})
        for entry in code.get("sources", []):
            entry.update(source=relative, source_sha256=report["source_sha256"])
        if code.get("consumers"):
            contexts.append({"source": relative, "source_sha256": report["source_sha256"], **code})
        # Keep only metadata across files; decoded buffers are not accumulated.
        reports.append(public(report))
        if (index + 1) % 25 == 0 or index + 1 == len(paths):
            print(f"scanned {index + 1}/{len(paths)} files", flush=True)
    exports = {context["candidate_module_bases"][0] + path["export_pointer_offset"]
               for context in contexts for path in context.get("tail_render_paths", [])}
    scene_calls = [{**call, "source": module["source"], "source_sha256": module["source_sha256"]}
                   for module in native_modules for call in native_image_calls(module["_data"], exports)]
    # Preserve the index-only original. Colored alternatives describe the
    # reviewed native entry path, not an unconditional per-scene binding.
    conditional_count = 0
    for report in reports:
        for item in report["resources"]:
            if item.get("family") != "tail-index-chain" or item.get("state") != "decoded":
                continue
            if item.get("export_kind") == "source-colors":
                # The reviewed family already specifies its own base colors,
                # including special layouts outside the normal tail API.
                continue
            refs = []
            for context in contexts:
                for consumer in context["consumers"]:
                    if consumer["table_pointer_address"] == item["module_runtime_base"] + 0x2C:
                        refs.append({"code_source": context["source"],
                                     "consumer_offset": consumer["code_offset"],
                                     "palette_calls": [v["call_offset"] for v in context["sources"]],
                                     "binding": "requires-control-flow-and-load-context"})
            item["palette_resolution"]["consumer_candidates"] = refs
            candidates = tail_color_candidates(item, contexts)
            item["palette_resolution"]["consumer_path_status"] = (
                "multiple-providers" if len(candidates) > 1 else "conditional" if candidates else "unresolved")
            item["consumer_previews"] = []
            if candidates:
                with Image.open(output / item["preview"]) as indexed:
                    indices = indexed.tobytes()
                if sha(indices) != item["indices_sha256"]:
                    raise ValueError("index preview changed before conditional color export")
                for candidate in candidates:
                    export_address = next(context["candidate_module_bases"][0]
                                          for context in contexts if context["source"] == candidate["source"])
                    export_address += candidate["export_pointer_offset"]
                    candidate["native_callers"] = [call for call in scene_calls
                        if call["export_pointer_address"] == export_address and call["slot"] == item["slot"]]
                    color_path = (output / folders[report["source"]]
                                  / (item["id"] + "--conditional-" + candidate["source_sha256"] + ".png"))
                    color_path.parent.mkdir(parents=True, exist_ok=True)
                    preview({**item, "_indices": indices, "_words": candidate["words"]}, True).save(color_path)
                    with Image.open(color_path) as saved:
                        if saved.mode != "P" or saved.tobytes() != indices:
                            raise ValueError(f"conditional PNG lost indices: {color_path}")
                    item["consumer_previews"].append({**candidate,
                        "preview": color_path.relative_to(output).as_posix(),
                        "transparency": item["transparency"]})
                    conditional_count += 1
        if any("preview" in item for item in report["resources"]):
            write_json(output / folders[report["source"]] / "manifest.json", report)
    summary = {"format": FORMAT, "source_root": str(source), "output": str(output),
        "analysis_only": False, "files_enumerated": len(paths),
        "layout": "flat-resource-folders-v1",
        "writeback_counts": dict(Counter("editable" if v.get("importable") else "read-only"
            for r in reports for v in r["resources"] if "export_kind" in v)),
        "file_status_counts": dict(Counter(r["status"] for r in reports)),
        "resource_state_counts": dict(Counter(v["state"] for r in reports for v in r["resources"])),
        "export_counts": dict(Counter(v["export_kind"] for r in reports for v in r["resources"] if "export_kind" in v)),
        "family_counts": dict(Counter(v["family"] for r in reports for v in r["resources"])),
        "palette_contexts": contexts,
        "native_image_calls": scene_calls,
        "code_dependency_files_checked": len(all_paths) - len(paths),
        "code_dependency_issues": dependency_issues,
        "conditional_color_previews": conditional_count,
        "identical_index_groups": [v for v in duplicates.values() if len(v) > 1],
        "policies": {"filename_dispatch": False, "shared_palette_fallback": False,
            "unknown_transparency": "opaque preview, unresolved in metadata",
            "palette_candidates": "recognized loader calls; never color-shape ranking",
            "consumer_colors": "guarded native path, conditional on its use; all distinct providers retained",
            "unrecognized": "not proof that the file contains no images",
            "source_colors": "descriptor/profile colors; not necessarily final runtime appearance",
            "writeback": "indexed pixels only; fixed palette, alpha, dimensions and storage capacity; ambiguous layouts read-only",
            "coverage": "supported structural families only; embedded tail headers supported"},
        "files": [{k: r.get(k) for k in ("source", "source_sha256", "file_size", "status", "errors")}
                  | {"resource_count": len(r["resources"]),
                     "report": f"{folders[r['source']]}/manifest.json"} for r in reports
                  if any("preview" in item for item in r["resources"])],
        "skipped_files": [{k: r.get(k) for k in ("source", "source_sha256", "file_size", "status", "errors", "reason")}
                          for r in reports if not any("preview" in item for item in r["resources"])]}
    write_json(output / "manifest.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "work/imageori")
    parser.add_argument("--include", action="append", default=[], help="optional relative path glob; repeatable")
    parser.add_argument("--program", action="append", default=[], help="legacy filename filter, any number accepted")
    parser.add_argument("--max-file-bytes", type=int, default=64 * 1024 * 1024)
    args = parser.parse_args()
    if args.max_file_bytes <= 0:
        parser.error("--max-file-bytes must be positive")
    patterns = args.include + [f"PROGRAM.{v}" if not v.upper().startswith("PROGRAM.") else v for v in args.program]
    try:
        result = run(args.source_root, args.output, patterns, args.max_file_bytes)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({k: result[k] for k in ("files_enumerated", "file_status_counts", "export_counts", "conditional_color_previews", "output")}, indent=2))


if __name__ == "__main__":
    main()
