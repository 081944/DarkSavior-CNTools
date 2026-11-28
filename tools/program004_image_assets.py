#!/usr/bin/env python3
"""Export supported PROGRAM.004 image families using source palettes and caller rules."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_FORMAT = "dark-savior-static-ui-v3"
PROGRAM_SOURCE = "D_SAVIOR/PROGRAM.004"
PROGRAM_SHA256 = "5990f0b041602e597bed2d3138918b16e889b5dc48678ab799d016e894162c44"

# Palette16 combines the character's palette mask with the pixel nibble using
# OR. The reviewed HUD scene's name map contains 20CC..20D1, so all six cells
# use palette mask 2.
# These are the active CRAM words captured from that scene, in Saturn's
# big-endian RGB555 format.
HUD_RUNTIME_CRAM_WORDS = (
    0x0140, 0xBC00, 0x7BDE, 0x5EF7, 0x4210, 0x318C, 0x2108, 0x0842,
    0x9084, 0x10C7, 0x212A, 0x2D8D, 0x35CF, 0x4653, 0x5AF8, 0x6F9D,
)
HUD_TILE_PALETTE_MASKS = (0x2, 0x2, 0x2, 0x2, 0x2, 0x2)


def resolve_path(value: str | Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise SystemExit(f"{label} does not exist: {path}")
    return path


def source_data(path: Path) -> bytes:
    data = require_file(path, PROGRAM_SOURCE).read_bytes()
    digest = sha256(data)
    if digest != PROGRAM_SHA256:
        raise SystemExit(f"unexpected PROGRAM.004 SHA-256: {digest}")
    return data


def decode_ring_lzss(data: bytes, offset: int, length: int) -> bytes:
    if offset < 0 or length <= 0:
        raise ValueError("invalid LZSS source interval")
    stream = data[offset:offset + length]
    if len(stream) != length:
        raise ValueError(f"LZSS stream exceeds PROGRAM.004 at 0x{offset:X}")
    window = bytearray(4096)
    initialized = bytearray([1] * 0xFEE + [0] * 18)
    write = 0xFEE
    cursor = 0
    output = bytearray()
    while cursor < len(stream):
        flags = stream[cursor]
        cursor += 1
        for bit in range(8):
            if cursor >= len(stream):
                break
            if flags & (1 << bit):
                values = (stream[cursor],)
                cursor += 1
                reference = None
            else:
                if cursor + 2 > len(stream):
                    raise ValueError("truncated LZSS backreference")
                low, packed = stream[cursor:cursor + 2]
                cursor += 2
                reference = low | ((packed & 0xF0) << 4)
                values = range((packed & 0x0F) + 3)
            for index in values:
                if reference is None:
                    value = index
                else:
                    read = (reference + index) & 0xFFF
                    if not initialized[read]:
                        raise ValueError(
                            f"LZSS references uninitialized window byte at 0x{read:X}"
                        )
                    value = window[read]
                output.append(value)
                window[write] = value
                initialized[write] = 1
                write = (write + 1) & 0xFFF
                if len(output) > 0x80000:
                    raise ValueError("LZSS output exceeds VDP2 VRAM capacity")
    if not output or len(output) % 32:
        raise ValueError(f"LZSS output is not 32-byte tile aligned at 0x{offset:X}")
    return bytes(output)


def expand_2bpp(raw: bytes, width: int, height: int) -> bytes:
    expected = (width * height * 2 + 7) // 8
    if len(raw) != expected:
        raise ValueError("2bpp source length does not match dimensions")
    pixels = [value for byte in raw for value in (
        (byte >> 6) & 3, (byte >> 4) & 3, (byte >> 2) & 3, byte & 3)]
    return bytes(pixels[:width * height])


def expand_4bpp(raw: bytes, width: int, height: int) -> bytes:
    if len(raw) != width * height // 2:
        raise ValueError("4bpp source length does not match dimensions")
    return bytes(value for byte in raw for value in (byte >> 4, byte & 15))


def atlas_pixels(decoded: bytes, columns: int = 32) -> tuple[bytes, int, int]:
    tiles = len(decoded) // 32
    if columns <= 0:
        raise ValueError("tile atlas column count must be positive")
    rows = (tiles + columns - 1) // columns
    pixels = bytearray(columns * 8 * rows * 8)
    for tile in range(tiles):
        tile_pixels = expand_4bpp(decoded[tile * 32:(tile + 1) * 32], 8, 8)
        x = (tile % columns) * 8
        y = (tile // columns) * 8
        for row in range(8):
            start = row * 8
            target = (y + row) * columns * 8 + x
            pixels[target:target + 8] = tile_pixels[start:start + 8]
    return bytes(pixels), columns * 8, rows * 8


def replay_tile_object(
    copies: list[tuple[bytes, int, int, str, int, int]],
    object_width: int,
    object_height: int,
) -> tuple[bytes, bytes, bytes, int]:
    if object_width <= 0 or object_height <= 0:
        raise ValueError("object grid must be nonempty")
    graphics = bytearray(object_width * object_height * 32)
    occupied = bytearray(object_width * object_height)
    for decoded, columns, rows, order, origin_column, origin_row in copies:
        if len(decoded) != columns * rows * 32:
            raise ValueError("decoded tiles do not fill the caller's rectangle")
        if order not in {"row-major", "column-major"}:
            raise ValueError(f"unknown input tile order: {order}")
        if (origin_column < 0 or origin_row < 0 or
                origin_column + columns > object_width or
                origin_row + rows > object_height):
            raise ValueError("copy rectangle exceeds object grid")
        for column in range(columns):
            for row in range(rows):
                source_tile = (row * columns + column if order == "row-major"
                               else column * rows + row)
                object_tile = ((origin_column + column) * object_height +
                               origin_row + row)
                source_start = source_tile * 32
                target_start = object_tile * 32
                graphics[target_start:target_start + 32] = decoded[source_start:source_start + 32]
                occupied[object_tile] = 1
    display_tiles = bytearray(len(graphics))
    tile_map = bytearray(object_width * object_height * 2)
    for row in range(object_height):
        for column in range(object_width):
            object_tile = column * object_height + row
            display_tile = row * object_width + column
            display_tiles[display_tile * 32:(display_tile + 1) * 32] = (
                graphics[object_tile * 32:(object_tile + 1) * 32])
            tile_map[display_tile * 2:(display_tile + 1) * 2] = object_tile.to_bytes(2, "big")
    pixels, _, _ = atlas_pixels(bytes(display_tiles), object_width)
    return pixels, bytes(graphics), bytes(tile_map), sum(occupied)

def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Exporter:
    def __init__(self, source: Path, output: Path):
        self.data = source_data(source)
        self.output = output
        self.root = output / "PROGRAM.004"
        self.rules = read_json(Path(__file__).with_name("program004_image_rules.json"))
        if self.rules["source_sha256"] != sha256(self.data):
            raise ValueError("rule/source hash mismatch")
        self.assets: list[dict[str, Any]] = []
        self.unresolved: list[dict[str, Any]] = []
        self.intervals: list[dict[str, Any]] = []
        self.streams: dict[int, bytes] = {}
        self.palettes: dict[str, list[int]] = {}
        self.palette_rules: dict[str, Any] = {}
        self.direct_tiles: dict[int, list[tuple[bytes, str]]] = {}
        self.owned_files: list[str] = []

    def span(self, start: int, size: int, kind: str, reference: str) -> bytes:
        if start < 0 or size <= 0 or start + size > len(self.data):
            raise ValueError(f"source bounds: {reference} {start:#x}+{size:#x}")
        self.intervals.append({"start": start, "end": start + size,
                               "kind": kind, "reference": reference})
        return self.data[start:start + size]

    def path(self, relative: str) -> Path:
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("output path escapes exporter directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.owned_files.append(relative)
        return path

    def stream(self, header: int, header_size: int = 2) -> bytes:
        if header not in self.streams:
            prefix = self.span(header, header_size, "image-header", f"{header:05X}")
            length = int.from_bytes(prefix[-2:], "big")
            self.span(header + header_size, length, "compressed-image-payload", f"{header:05X}")
            self.streams[header] = decode_ring_lzss(self.data, header + header_size, length)
        return self.streams[header]

    def palette(self, name: str, offset: int, copies: dict | None = None,
                values: dict | None = None, loader: str = "") -> None:
        raw = self.span(offset, 32, "palette", name)
        original = [int.from_bytes(raw[index:index + 2], "big") for index in range(0, 32, 2)]
        words = original.copy()
        for target, source_index in (copies or {}).items():
            words[int(target)] = original[source_index]
        for target, word in (values or {}).items():
            words[int(target)] = word
        self.palettes[name] = words
        self.palette_rules[name] = {"source_offset": offset, "copy_original_entries": copies or {},
                                    "set_entries": values or {}, "loader": loader, "words": words}

    def runtime_palette(self, name: str, words: list[int], evidence: str) -> None:
        if len(words) != 16:
            raise ValueError("runtime HUD palette must contain 16 entries")
        self.palettes[name] = list(words)
        self.palette_rules[name] = {
            "source_offset": None, "copy_original_entries": {}, "set_entries": {},
            "loader": "runtime CRAM", "words": list(words), "runtime_evidence": evidence,
        }

    def palettes_init(self) -> None:
        for name, rule in self.rules["palettes"].items():
            self.palette(name, rule["offset"], rule["copy"], rule.get("set"), loader=rule["loader"])
        for name, rule in self.rules["headers"]["palettes"].items():
            self.palette(name, rule["offset"], rule["copy"], loader="C554/C6E8")
        self.palette("ability-list", 0x27FDE, {4: 3}, loader="AE98 -> CA98 -> CAB0")
        self.palette("ability-status", 0x27FDE, {4: 3}, {14: 0x528F, 15: 0x8000},
                     "A498 -> CBA4")
        for group in range(4):
            self.palette(f"item-bank{group}", 0x2801E + 32 * group, {4: 3},
                         loader="9C80 F080/F081 -> CB10 -> CAB0")
        self.palette("portrait", 0x280BE, values={4: 0}, loader="CB28")
        self.palette("label7C0", 0x27D9E, {5: 10, 14: 8, 15: 6},
                     {8: 0x621F, 9: 0x23FF, 10: 0x7D84}, "C554")
        self.palette("tail-base", 0x2825E, loader="3DF2 -> 13318")
        for mask in sorted(set(HUD_TILE_PALETTE_MASKS)):
            self.runtime_palette(
                f"hud-cram-{mask:X}",
                [HUD_RUNTIME_CRAM_WORDS[mask | index] for index in range(16)],
                "Ymir VDP2 snapshot: NBG1 PNCNB=0xC00E, map masks D,D,2,2,A,A",
            )
        phases = self.span(0x1758, 16, "animation-table", "CD8C")
        for phase in range(8):
            word = int.from_bytes(phases[phase * 2:phase * 2 + 2], "big")
            self.palette(f"portrait-phase{phase}", 0x280BE, values={4: word}, loader="CB28/CD8C")
            self.palette(f"tab-phase{phase}", 0x27D9E, values={14: word}, loader="C0D8/CD8C")

    def emit(self, asset_id: str, pixels: bytes, size: tuple[int, int],
             palette_names: str | list[str], metadata: dict[str, Any],
             alpha: str = "index-zero", state: str = "code-derived") -> None:
        family = asset_id.split("/")[0]
        width, height = size
        if len(pixels) != width * height:
            raise ValueError(f"pixel dimensions mismatch: {asset_id}")
        names = [palette_names] * len(pixels) if isinstance(palette_names, str) else palette_names
        palette_ids = list(dict.fromkeys(names))
        linear = metadata.get("pixel_format") == "linear-2bpp-MSB-first"
        if linear:
            png_pixels = expand_2bpp(self.data[metadata["source_offset"]:
                                             metadata["source_offset"] + metadata["source_bytes"]], width, height)
            palette_words = [self.palettes[palette_ids[0]][index] for index in metadata["index_map"]]
            tile_groups = []
            transparency = bytes(0 if index == 0 else 255 for index in metadata["index_map"])
        else:
            palette_words = [word for name in palette_ids for word in self.palettes[name]]
            group_by_name = {name: index for index, name in enumerate(palette_ids)}
            png_pixels = bytes(group_by_name[name] * 16 + index for name, index in zip(names, pixels))
            tile_groups = [group_by_name[names[row * width + column]]
                           for row in range(0, height, 8) for column in range(0, width, 8)]
            transparency = bytes(0 if index % 16 == 0 else 255 for index in range(len(palette_words)))
        palette_rgb = [component for word in palette_words
                       for component in ((word & 31) << 3, ((word >> 5) & 31) << 3, ((word >> 10) & 31) << 3)]
        if alpha == "opaque-base":
            transparency = bytes([255] * len(palette_words))
        elif alpha == "index-15":
            transparency = bytes(0 if index % 16 == 15 else 255
                                 for index in range(len(palette_words)))
        image = Image.frombytes("P", size, png_pixels)
        image.putpalette(palette_rgb + [0] * (768 - len(palette_rgb)))
        image.info["transparency"] = transparency
        filename = asset_id.replace("/", "-") + ".png"
        image.save(self.path(filename))
        writeback = {"kind": "linear-2bpp" if linear else "tiles-4bpp",
                     "source_offset": metadata.get("source_offset"),
                     "source_bytes": metadata.get("source_bytes"),
                     "stream_header": metadata.get("source_header"),
                     "header_bytes": metadata.get("header_bytes", 2),
                     "decoded_offset": metadata.get("decoded_offset", 0),
                     "order": metadata.get("source_tile_order", "column-major" if family in {"headers", "menu"} else "row-major")}
        if writeback["stream_header"] is not None:
            header = writeback["stream_header"]
            length_offset = header + writeback["header_bytes"] - 2
            writeback["compressed_capacity"] = int.from_bytes(self.data[length_offset:length_offset + 2], "big")
        record = {"id": asset_id, "family": family, "path": f"PROGRAM.004/{filename}",
                  "source": PROGRAM_SOURCE, "source_sha256": PROGRAM_SHA256,
                  "size": size, "pixel_dimensions": size, "bpp": 2 if linear else 4,
                  "colors": len(palette_words), "palette_ids": palette_ids, "palette_rgb": palette_rgb,
                  "transparency": list(transparency), "tile_palette_groups": tile_groups,
                  "png_indices_sha256": sha256(png_pixels),
                  "rgba_sha256": sha256(image.convert("RGBA").tobytes()), "writeback": writeback,
                  "importable": True, "writer": "program004-pixels-v1",
                  "state": state,
                  "edit_contract": "Keep P mode, dimensions, palette and transparency. Edit pixels within each tile's palette group.",
                  **metadata}
        self.assets.append(record)

    def tiles(self, raw: bytes, columns: int, rows: int, order: str,
              base: str, patches: list | None = None) -> list[tuple[bytes, str]]:
        if columns <= 0 or rows <= 0 or len(raw) != columns * rows * 32:
            raise ValueError("tile rectangle does not match payload")
        if order not in {"column-major", "row-major"}:
            raise ValueError(f"unsupported tile order: {order}")
        result = []
        for row in range(rows):
            for column in range(columns):
                tile = column * rows + row if order == "column-major" else row * columns + column
                result.append((raw[tile * 32:(tile + 1) * 32], base))
        for left, top, width, height, palette_name in patches or []:
            if left < 0 or top < 0 or left + width > columns or top + height > rows:
                raise ValueError("palette rectangle exceeds tile grid")
            for row in range(top, top + height):
                for column in range(left, left + width):
                    index = row * columns + column
                    result[index] = result[index][0], palette_name
        return result

    def emit_tiles(self, asset_id: str, tiles: list[tuple[bytes, str]],
                   columns: int, metadata: dict[str, Any], **options: Any) -> None:
        if len(tiles) % columns:
            raise ValueError("incomplete tile rectangle")
        pixels, width, height = atlas_pixels(b"".join(tile[0] for tile in tiles), columns)
        names = [tiles[(row // 8) * columns + column // 8][1]
                 for row in range(height) for column in range(width)]
        self.emit(asset_id, pixels, (width, height), names, metadata, **options)

    def raw_family(self) -> None:
        pointers = self.span(0x1B5D8, 82 * 4, "pointer-table", "primary82")
        self.pointer_entries = []
        for index in range(82):
            offset = int.from_bytes(pointers[index * 4:index * 4 + 4], "big") - 0x292000
            if not 0 <= offset < len(self.data) - 2:
                raise ValueError(f"invalid primary pointer {index}")
            self.pointer_entries.append({"index": index, "source_offset": offset,
                                         "format": "raw-4bpp-tiles" if index < 54 else "bounded-lzss"})
        selector_bytes = self.span(0xDF48, 38 * 3, "selector-table", "item38")
        self.selectors = []
        groups: dict[int, set[int]] = {}
        for selector in range(38):
            field0, group, parameter = selector_bytes[selector * 3:selector * 3 + 3]
            index = 16 + field0
            if not 16 <= index <= 43 or group > 3:
                raise ValueError(f"invalid item selector {selector}")
            groups.setdefault(index, set()).add(group)
            self.selectors.append({"selector": selector, "record_offset": 0xDF48 + selector * 3,
                                   "pointer_index": index, "palette_id": f"item-bank{group}",
                                   "map_attribute": 0x8000 + (group << 12), "field2": parameter})
        for index in range(54):
            offset = self.pointer_entries[index]["source_offset"]
            columns = 1 if index == 0 or index >= 44 else 3
            size = columns * columns * 32
            if self.pointer_entries[index + 1]["source_offset"] != offset + size:
                raise ValueError(f"raw pointer stride mismatch: {index}")
            raw = self.span(offset, size, "raw-image-payload", f"idx{index}")
            if index == 0:
                variants = ["ability-list"]
            elif index < 15:
                variants = ["ability-list"]
            elif index == 15:
                variants = ["item-bank0"]
            elif index < 44:
                variants = [f"item-bank{group}" for group in sorted(groups[index])]
            else:
                variants = ["item-bank0"]
            for palette_name in variants:
                metadata = {"pointer_index": index, "source_offset": offset, "source_bytes": size,
                            "pixel_format": "4bpp-8x8-tiles-row-major-high-nibble-first",
                            "context": self.palette_rules[palette_name]["loader"]}
                if index >= 44:
                    metadata["context"] += "; quantity overlay inherits base icon palette"
                if index in (16, 28):
                    metadata["user_validation"] = "2026-09-24: meat/blue rose appearance and color"
                self.emit_tiles(f"raw/index-{index:02d}-{palette_name}",
                                self.tiles(raw, columns, columns, "row-major", palette_name),
                                columns, metadata)
        raw = self.span(0x1A1D4, 288, "raw-image-payload", "portrait")
        for palette_name in ["portrait"]:
            self.emit_tiles(f"portrait/{palette_name}", self.tiles(raw, 3, 3, "row-major", palette_name),
                            3, {"source_offset": 0x1A1D4, "source_bytes": 288,
                                "pixel_format": "4bpp-8x8-tiles-row-major",
                                "evidence": "source/RAM/VRAM palette chain; selected phase is time-dependent"})

    def labels(self) -> None:
        styles = {"name": 0x1535C, "status": 0x15364, "footer": 0x1536C}
        maps = {name: self.span(offset, 4, "2bpp-index-map", name) for name, offset in styles.items()}
        self.span(0x15930, 20, "descriptor", "status-label")
        self.span(0x33144, 20, "descriptor", "name-label")
        labels = ["ATTACK", "DEFENSE", "SPEED", "SWORD", "HP", "BHP", "POINT", "TIME", "ITEM", "PTS"]
        for family, count, start, width, height in [
                ("status", 10, 0x19E1E, 40, 9), ("name-static", 19, 0x36514, 80, 16)]:
            for slot in range(count):
                size = width * height // 4
                offset = start + slot * size
                raw = self.span(offset, size, "2bpp-image-payload", f"{family}/{slot}")
                source_pixels = expand_2bpp(raw, width, height)
                if family == "status" and slot == 8:
                    self.unresolved.append({"id": "status/08-ITEM", "source_offset": offset,
                                            "source_bytes": size, "size": [width, height],
                                            "reason": "2bpp drawing style/index map not bound"})
                    continue
                style = "name" if family == "name-static" or slot == 7 else ("status" if slot < 4 else "footer")
                pixels = bytes(maps[style][index] for index in source_pixels)
                self.emit(f"{family}/{slot:02d}", pixels, (width, height), "label7C0",
                          {"source_offset": offset, "source_bytes": size, "pixel_format": "linear-2bpp-MSB-first",
                           "label": labels[slot] if family == "status" else f"slot{slot:02d}",
                           "index_map_offset": styles[style], "index_map": list(maps[style]),
                           "source_pixel_indices_sha256": sha256(source_pixels),
                           "evidence": "7 status labels and name slot0 matched saved RAM/VRAM",
                           "selector_mapping": "unresolved" if family == "name-static" and slot else "documented"},
                          alpha="skip-write-coverage",
                          state="candidate-slice" if family == "name-static" and slot else "code-derived")

    def direct(self) -> None:
        for rule in self.rules["direct"]:
            header = int(rule["header"], 0)
            raw = self.stream(header)
            tiles = self.tiles(raw, rule["columns"], rule["rows"], rule["order"], rule["base"], rule["patches"])
            self.direct_tiles[header] = tiles
            self.emit_tiles(f"direct/{header:05X}", tiles, rule["columns"],
                            {"source_header": header, "pixel_format": "lzss-4bpp-tiles",
                             "source_tile_order": rule["order"], "palette_patches": rule["patches"],
                             "calls": rule["calls"], "decoded_sha256": sha256(raw)})

    def indexed_images(self) -> None:
        for entry in self.pointer_entries:
            if entry["format"] != "bounded-lzss":
                continue
            index = entry["index"]
            matches = [rule for rule in self.rules["indexed_families"]
                       if rule["first_index"] <= index < rule["first_index"] + rule["count"]]
            if len(matches) > 1:
                raise ValueError(f"overlapping image-family rules for index {index}")
            if not matches:
                continue
            rule = matches[0]
            header = entry["source_offset"]
            raw = self.stream(header)
            columns = rule.get("columns")
            if columns is None and rule.get("columns_from_payload"):
                columns, remainder = divmod(len(raw), rule["rows"] * 32)
                if remainder or columns <= 0:
                    raise ValueError(f"index {index} does not fill its family's tile rows")
            if columns is None:
                raise ValueError(f"index {index} has no width rule")
            if "frame_reference_index" in rule:
                reference = self.stream(self.pointer_entries[rule["frame_reference_index"]]["source_offset"])
                if len(raw) != len(reference) or any(
                        raw[tile * 32:(tile + 1) * 32] != reference[tile * 32:(tile + 1) * 32]
                        for tile in rule["frame_tiles"]):
                    raise ValueError(f"index {index} does not match its family's source frame")
            tiles = self.tiles(raw, columns, rule["rows"], rule["order"], rule["palette"])
            label = rule.get("labels", {}).get(str(index), rule["name"])
            binding_notes = self.rules.get("index_binding_notes", {}).get(str(index), {})
            self.emit_tiles(f"indexed/index-{index:02d}-{label}", tiles, columns,
                            {"pointer_index": index, "source_header": header, "matched_rule": rule["name"],
                             "source_tile_order": rule["order"], "calls": rule["calls"],
                             "pixel_format": "lzss-4bpp-tiles", "decoded_sha256": sha256(raw),
                             "binding_notes": binding_notes},
                            state=binding_notes.get("state", "code-derived"))

    def tail(self) -> None:
        directory = self.span(0x33158, 18 * 4, "pointer-table", "embedded517-tail")
        assembly = {14: (24, 4), 15: (4, 4), 16: (24, 5), 17: (8, 5)}
        for slot in range(18):
            pointer = int.from_bytes(directory[slot * 4:slot * 4 + 4], "big")
            if pointer == 0:
                continue
            header = pointer - 0x292000
            if not 0x331A0 <= header < 0x36514:
                raise ValueError("tail pointer outside source image region")
            raw = self.stream(header, 6)
            columns, rows = assembly.get(slot, (self.data[header + 2] & 0x7F, self.data[header + 3]))
            order = "row-major" if slot in assembly else "column-major"
            self.emit_tiles(f"tail/slot-{slot:02d}", self.tiles(raw, columns, rows, order, "tail-base"), columns,
                            {"directory_slot": slot, "source_header": header, "header_bytes": 6,
                             "source_tile_order": order, "pixel_format": "lzss-4bpp-tiles",
                             "context": "3CBC/3D20/3C4C; assembly14..17 uses 9EA8",
                             "limitations": "Source base palette, not live fade/compositing; slots16/17 can use dynamic bank790"},
                            state="base-palette")

    def resident(self) -> None:
        resident = self.stream(0x2629C)
        # NBG0's battle HUD name is a separate six-tile slice in the shared
        # resident stream. It is not one of the 80x16 static resident names.
        source_tiles = self.tiles(resident[0x1980:0x1A40], 6, 1, "row-major", "tail-base")
        hud_tiles = [
            (tile[0], f"hud-cram-{mask:X}")
            for tile, mask in zip(source_tiles, HUD_TILE_PALETTE_MASKS)
        ]
        self.emit_tiles(
            "hud/name-hp",
            hud_tiles,
            6,
            {"source_header": 0x2629C, "decoded_offset": 0x1980,
             "source_tile_order": "row-major", "pixel_format": "lzss-4bpp-tiles",
             "map": "NBG1 map row 3 columns 6..11; character words 0x20CC..0x20D1",
             "evidence": "Ymir VDP2 snapshot: VRAM 0x61980",
             "palette_masks": list(HUD_TILE_PALETTE_MASKS),
             "palette_evidence": "Ymir VDP2 snapshot: PNCNB=0xC00E and map words 20CC..20D1 all use mask 2; Palette16 uses mask OR pixel",
             "runtime_cram_words": list(HUD_RUNTIME_CRAM_WORDS)},
            alpha="index-15",
        )
        for name, content, offset in [
                ("character-name-jack", "ジャック", 0x2240), ("left-item", "アイテム", 0x2340),
                ("left-equipment", "そうび", 0x2440), ("left-status", "ステータス", 0x2540),
                ("right-jack", "ジャック", 0x2640), ("item", "アイテム", 0x2740),
                ("equipment", "そうび", 0x2840), ("status", "ステータス", 0x2940)]:
            self.emit_tiles(f"menu/{name}",
                            self.tiles(resident[offset:offset + 256], 2, 4, "column-major", "common740"), 2,
                            {"source_header": 0x2629C, "decoded_offset": offset, "label": content,
                             "context": "inactive menu tabs, C554 bank740"})
        header_rules = self.rules["headers"]
        for selector in range(8):
            variant = next(rule for rule in header_rules["variants"].values() if selector in rule["selectors"])
            offset = (0x155 + selector * 36) * 32
            patches = [patch["rect"] + [patch["palette"]] for patch in variant["patches"]]
            self.emit_tiles(f"headers/header-{selector:02d}",
                            self.tiles(resident[offset:offset + 1152], 12, 3, "column-major", variant["base"], patches),
                            12, {"selector": selector, "source_header": 0x2629C, "decoded_offset": offset,
                                 "palette_patches": patches,
                                 "evidence": "saved map/palette match" if selector in (0, 4) else "code-derived; no scene check"})
        self.span(0x27C98, 192, "raw-fill-patterns", "BC7C/F8CC repeated fills; not standalone editable images")
    def pending(self) -> None:
        candidates = {entry["source_offset"]: {"pointer_index": entry["index"]}
                      for entry in self.pointer_entries[54:]}
        candidates.update({0x1A2F4: {}, 0x1B3AA: {},
                           0x2460A: {"tile_dimensions": [10, 12], "source_tile_order": "column-major"},
                           0x25E84: {"tile_dimensions": [12, 12], "source_tile_order": "column-major"}})
        for header, metadata in sorted(candidates.items()):
            if any(asset["writeback"]["stream_header"] == header for asset in self.assets):
                continue
            raw = self.stream(header)
            self.unresolved.append({"id": f"stream/{header:05X}", "source_header": header,
                                    "compressed_bytes": int.from_bytes(self.data[header:header + 2], "big"),
                                    "decoded_bytes": len(raw), "decoded_sha256": sha256(raw),
                                    "reason": "palette binding unresolved" if metadata.get("tile_dimensions")
                                    else "consumer rectangle/map and palette binding unresolved", **metadata})

    def coverage(self) -> dict[str, Any]:
        for start, end, name in self.rules["exclusions"]:
            self.span(start, end - start, "excluded-nonimage-envelope", name)
        points = sorted({0, len(self.data)} | {edge for span in self.intervals for edge in (span["start"], span["end"])})
        segments = []
        for start, end in zip(points, points[1:]):
            matching = [span for span in self.intervals if span["start"] <= start and span["end"] >= end]
            kinds = sorted({span["kind"] for span in matching}) or ["unclassified"]
            segments.append({"start": start, "end": end, "kinds": kinds,
                             "references": sorted({span["reference"] for span in matching})})
        return {"intervals": self.intervals, "segments": segments,
                "unclassified": [segment for segment in segments if segment["kinds"] == ["unclassified"]],
                "note": "Byte accounting only. A compressed stream being covered does not establish all its images or layouts."}

    def run(self) -> dict[str, Any]:
        manifest_path = self.root / "manifest.json"
        manifest = read_json(manifest_path) if manifest_path.exists() else {"format": MANIFEST_FORMAT, "assets": []}
        if manifest.get("format") != MANIFEST_FORMAT:
            raise ValueError("output contains an incompatible manifest")
        previous = manifest.get("program004", {})
        self.palettes_init()
        self.raw_family()
        self.labels()
        self.direct()
        self.indexed_images()
        self.resident()
        self.tail()
        self.pending()
        for entry in self.pointer_entries:
            index = entry["index"]
            entry["exported_paths"] = [asset["path"] for asset in self.assets if asset.get("pointer_index") == index]
            pending = next((item for item in self.unresolved if item.get("pointer_index") == index), None)
            if entry["exported_paths"]:
                entry["status"] = "exported"
            elif pending is not None:
                entry["status"] = "unresolved"
                entry["reason"] = pending["reason"]
            else:
                raise ValueError(f"primary index {index} has no export or unresolved record")
        coverage = self.coverage()
        counts = dict(sorted(Counter(asset["family"] for asset in self.assets).items()))
        report = {"format": "program004-editable-v1", "source_sha256": sha256(self.data),
                  "counts": {"editable_images": len(self.assets), "by_family": counts,
                             "unresolved_resources": len(self.unresolved)},
                  "primary_index": self.pointer_entries, "item_selectors": self.selectors,
                  "palettes": self.palette_rules, "unresolved": self.unresolved,
                  "withheld": ["composed document pages and animation phases",
                               "fill patterns", "duplicate palettes and digit variants"],
                  "coverage": coverage, "owned_files": sorted(self.owned_files),
                  "edit_contract": "PNG pixels only; P mode, dimensions, palettes, tile palette groups and alpha remain fixed. Shared stream edits affect all game consumers. Compressed growth beyond the original slot is rejected.",
                  "not_a_total_image_count": True}
        for relative in previous.get("owned_files", []):
            target = self.root / relative
            if not target.resolve().is_relative_to(self.root.resolve()):
                raise ValueError("previous manifest contains an unsafe output path")
            if relative not in report["owned_files"] and target.is_file():
                target.unlink()
        manifest = {"format": MANIFEST_FORMAT, "source": PROGRAM_SOURCE,
                    "source_kind": "original-disc-files", "asset_path_base": "imageori",
                    "runtime_inputs_used_for_export": False,
                    "assets": self.assets, "program004": report}
        self.output.mkdir(parents=True, exist_ok=True)
        write_json(manifest_path, manifest)
        return {"output": str(self.root), "manifest": str(manifest_path), **report["counts"]}



def export(source: Path, imageori: Path, cram_path: Path | None = None,
           palette_base: int = 0x740) -> dict[str, Any]:
    if cram_path is not None or palette_base != 0x740:
        raise ValueError("runtime CRAM overrides are no longer supported; palettes are source-derived")
    return Exporter(source, imageori).run()


def encode_pixels(pixels: bytes, asset: dict[str, Any]) -> bytes:
    width, height = asset["pixel_dimensions"]
    spec = asset["writeback"]
    if spec["kind"] == "linear-2bpp":
        if any(index > 3 for index in pixels) or len(pixels) % 4:
            raise ValueError(f"invalid 2bpp pixel indices: {asset['path']}")
        return bytes((pixels[index] << 6) | (pixels[index + 1] << 4) |
                     (pixels[index + 2] << 2) | pixels[index + 3]
                     for index in range(0, len(pixels), 4))
    columns, rows = width // 8, height // 8
    packed = bytearray(columns * rows * 32)
    for row in range(rows):
        for column in range(columns):
            group = asset["tile_palette_groups"][row * columns + column]
            source_tile = column * rows + row if spec["order"] == "column-major" else row * columns + column
            for pixel_row in range(8):
                for pair in range(4):
                    offset = (row * 8 + pixel_row) * width + column * 8 + pair * 2
                    high, low = pixels[offset:offset + 2]
                    if high // 16 != group or low // 16 != group:
                        raise ValueError(f"pixel uses another tile's palette group: {asset['path']} tile {column},{row}")
                    packed[source_tile * 32 + pixel_row * 4 + pair] = ((high & 15) << 4) | (low & 15)
    return bytes(packed)


def read_edit(path: Path, asset: dict[str, Any]) -> bytes:
    with Image.open(path) as image:
        image.load()
        if image.mode != "P" or image.size != tuple(asset["pixel_dimensions"]):
            raise ValueError(f"keep indexed P mode and original dimensions: {path}")
        palette = image.getpalette()
        expected = asset["palette_rgb"]
        if palette is None or palette[:len(expected)] != expected:
            raise ValueError(f"palette edits are not supported for shared/program-modified palettes: {path}")
        transparency = image.info.get("transparency")
        if isinstance(transparency, int):
            actual = [0 if index == transparency else 255 for index in range(asset["colors"])]
        elif isinstance(transparency, bytes):
            actual = list(transparency[:asset["colors"]])
            actual.extend([255] * (asset["colors"] - len(actual)))
        else:
            actual = [255] * asset["colors"]
        if actual != asset["transparency"]:
            raise ValueError(f"keep original PNG transparency: {path}")
        return image.tobytes()


def rebuild_source(data: bytes, assets: list[dict[str, Any]],
                   edits: dict[str, Path]) -> tuple[bytes, dict[str, Any]]:
    from rebuild_static_ui_images import ring_compress_optimized

    if sha256(data) != PROGRAM_SHA256:
        raise ValueError("PROGRAM.004 writer requires the original source revision")
    rebuilt = bytearray(data)
    raw_changes: dict[int, int] = {}
    stream_changes: dict[int, dict[int, int]] = {}
    original_streams: dict[int, bytes] = {}
    header_sizes: dict[int, int] = {}
    changed_assets = []
    checked_assets = 0
    for asset in assets:
        path = asset["path"]
        if path not in edits:
            continue
        if asset.get("writer") != "program004-pixels-v1":
            raise ValueError(f"unsupported PROGRAM.004 writeback asset: {path}")
        pixels = read_edit(edits[path], asset)
        packed = encode_pixels(pixels, asset)
        spec = asset["writeback"]
        header = spec["stream_header"]
        if header is None:
            offset = spec["source_offset"]
            if len(packed) != spec["source_bytes"]:
                raise ValueError(f"packed size mismatch: {path}")
            original = data
            changes = raw_changes
        else:
            if header not in original_streams:
                header_sizes[header] = spec["header_bytes"]
                payload = header + header_sizes[header]
                length = int.from_bytes(data[payload - 2:payload], "big")
                original_streams[header] = decode_ring_lzss(data, payload, length)
            original = original_streams[header]
            offset = spec["decoded_offset"]
            changes = stream_changes.setdefault(header, {})
        if offset < 0 or offset + len(packed) > len(original):
            raise ValueError(f"writeback interval out of bounds: {path}")
        if original[offset:offset + len(packed)] == packed:
            checked_assets += 1
            continue
        for index, value in enumerate(packed, offset):
            if index in changes and changes[index] != value:
                raise ValueError(f"conflicting shared pixels at {index:#x}: {path}")
            changes[index] = value
        changed_assets.append({"path": path, "status": "accepted", "packed_bytes": len(packed)})
        checked_assets += 1
    streams = []
    for header, changes in stream_changes.items():
        if not changes:
            continue
        decoded = bytearray(original_streams[header])
        for offset, value in changes.items():
            decoded[offset] = value
        encoded = ring_compress_optimized(bytes(decoded), initial_zero_prefix=True)
        payload = header + header_sizes[header]
        capacity = int.from_bytes(data[payload - 2:payload], "big")
        if len(encoded) > capacity:
            raise ValueError(f"PROGRAM.004 stream {header:#x} needs {len(encoded)} bytes; original slot is {capacity}. No output written.")
        if decode_ring_lzss(encoded, 0, len(encoded)) != bytes(decoded):
            raise ValueError(f"LZSS re-encode verification failed: {header:#x}")
        rebuilt[payload - 2:payload] = len(encoded).to_bytes(2, "big")
        rebuilt[payload:payload + capacity] = encoded.ljust(capacity, b"\0")
        streams.append({"header": header, "old_bytes": capacity, "new_bytes": len(encoded),
                        "decoded_bytes": len(decoded), "roundtrip_verified": True})
    for offset, value in raw_changes.items():
        rebuilt[offset] = value
    if len(rebuilt) != len(data):
        raise ValueError("writeback changed PROGRAM.004 file size")
    return bytes(rebuilt), {"source": PROGRAM_SOURCE, "status": "imported" if changed_assets else "unchanged",
                            "assets": changed_assets, "streams": streams, "checked_assets": checked_assets,
                            "source_sha256": sha256(data), "output_sha256": sha256(bytes(rebuilt)),
                            "raw_changed_bytes": sum(data[offset] != value for offset, value in raw_changes.items()),
                            "palette_updates": 0}


def rebuild_file(source: Path, imageori: Path, imageedit: Path, output: Path) -> dict[str, Any]:
    manifest = read_json(imageori / "PROGRAM.004" / "manifest.json")
    assets = [asset for asset in manifest["assets"] if asset["source"] == PROGRAM_SOURCE]
    if not assets:
        raise ValueError("export PROGRAM.004 before rebuilding")
    if output.resolve() == source.resolve():
        raise ValueError("write to a new PROGRAM.004 file, not the original")
    edits = {asset["path"]: imageedit / asset["path"] for asset in assets
             if (imageedit / asset["path"]).is_file()}
    data, report = rebuild_source(source_data(source), assets, edits)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    return {"output": str(output), **report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("export")
    command.add_argument("source", type=Path)
    command.add_argument("output", type=Path)
    rebuild_command = commands.add_parser("rebuild")
    rebuild_command.add_argument("source", type=Path)
    rebuild_command.add_argument("imageori", type=Path)
    rebuild_command.add_argument("imageedit", type=Path)
    rebuild_command.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "export":
        result = export(resolve_path(args.source), resolve_path(args.output))
    else:
        result = rebuild_file(resolve_path(args.source), resolve_path(args.imageori),
                              resolve_path(args.imageedit), resolve_path(args.output))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
