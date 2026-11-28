#!/usr/bin/env python3
"""Apply sparse indexed-PNG edits to the confirmed static UI resources.

The extractor writes a manifest in each resource folder under ``work/imageori``.  The
editor only needs to copy selected PNGs into the matching paths under
``work/imageedit``.  Missing edits are deliberately ignored; the original
resource remains in the translated tree.
"""
from __future__ import annotations

import hashlib
import json
import struct
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from PIL import Image

from extract_static_ui import decode_ring_lzss
from program_image_assets import compress_lzss, decompress_lzss


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_FORMAT = "dark-savior-static-ui-v3"
REPORT_FORMAT = "dark-savior-static-ui-import-v3"
RING_CODEC = "lzss-ring4096-zero-prefix-fee-bounded"
DISTANCE_CODEC = "lzss-distance4096-zero-terminator"


def resolve_path(value: str | Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_manifest(imageori: Path) -> dict[str, Any]:
    if (imageori / "manifest.json").exists():
        raise ValueError("legacy root image manifest found; re-export into per-resource folders")
    manifest_paths = sorted(imageori.glob("*/manifest.json"))
    if not manifest_paths:
        raise ValueError(f"no per-resource static image manifests found: {imageori}")
    for directory in imageori.iterdir():
        if directory.is_dir() and any(directory.glob("*.png")) and not (directory / "manifest.json").is_file():
            raise ValueError(f"missing static image manifest: {directory / 'manifest.json'}")
    combined: dict[str, Any] = {"format": MANIFEST_FORMAT, "assets": []}
    paths: set[str] = set()
    for path in manifest_paths:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
        if manifest.get("format") != MANIFEST_FORMAT or manifest.get("asset_path_base") != "imageori":
            raise ValueError(f"unsupported static image manifest: {path}")
        source = manifest.get("source")
        if not isinstance(source, str) or Path(source).name != path.parent.name:
            raise ValueError(f"static image manifest source does not match its folder: {path}")
        assets = manifest.get("assets")
        if not isinstance(assets, list):
            raise ValueError(f"static image manifest assets must be a list: {path}")
        for asset in assets:
            if not isinstance(asset, dict) or not isinstance(asset.get("path"), str):
                raise ValueError(f"static image manifest contains an invalid asset: {path}")
            path_value = asset["path"].replace("\\", "/")
            target = imageori / path_value
            if (asset.get("source") != source or not path_value.startswith(path.parent.name + "/")
                    or not target.resolve().is_relative_to(path.parent.resolve())):
                raise ValueError(f"static image asset belongs outside its resource folder: {path_value}")
            if path_value in paths:
                raise ValueError(f"duplicate static image path: {path_value}")
            paths.add(path_value)
            if not target.is_file():
                raise ValueError(f"missing exported static image: {target}")
            combined["assets"].append(asset)
    return combined


def edited_assets(imageori: Path, imageedit: Path,
                  manifest: dict[str, Any] | None = None) -> tuple[dict[str, Path], list[str]]:
    manifest = manifest or load_manifest(imageori)
    known = {
        str(asset["path"]).replace("\\", "/"): asset
        for asset in manifest.get("assets", [])
    }
    found: dict[str, Path] = {}
    if imageedit.is_dir():
        for path in imageedit.rglob("*"):
            if not path.is_file() or path.name.lower() == "manifest.json":
                continue
            relative = path.relative_to(imageedit).as_posix()
            if relative in known:
                found[relative] = path
    # Only report mistakes inside a recognized source directory.  This keeps
    # old pre-v3 exports under imageedit from polluting the build report while
    # still surfacing a typo such as ``PROGRAM.496/wrong-name.png``.
    source_roots = {
        path.split("/", 1)[0]
        for path in known
        if "/" in path
    }
    unknown = sorted(
        path.relative_to(imageedit).as_posix()
        for path in imageedit.rglob("*")
        if path.is_file()
        and path.name.lower() != "manifest.json"
        and path.relative_to(imageedit).as_posix() not in known
        and path.relative_to(imageedit).parts
        and path.relative_to(imageedit).parts[0] in source_roots
    ) if imageedit.is_dir() else []
    return found, unknown


def modified_sources(imageori: Path, imageedit: Path) -> tuple[set[Path], dict[str, Any]]:
    manifest = load_manifest(imageori)
    edits, unknown = edited_assets(imageori, imageedit, manifest)
    source_paths = {
        Path(asset["source"])
        for asset in manifest["assets"]
        if str(asset["path"]).replace("\\", "/") in edits
    }
    return source_paths, {
        "format": REPORT_FORMAT,
        "imageori": str(imageori),
        "imageedit": str(imageedit),
        "edited_paths": sorted(edits),
        "unknown_paths": unknown,
    }


def read_png(path: Path, size: tuple[int, int], colors: int) -> tuple[bytes, dict[int, tuple[int, int, int]]]:
    with Image.open(path) as image:
        image.load()
        if image.mode != "P":
            raise ValueError(f"static UI PNG must be indexed mode P: {path}")
        if image.size != size:
            raise ValueError(
                f"static UI PNG has size {image.size}, expected {size}: {path}"
            )
        pixels = bytes(image.getdata())
        palette = list(image.getpalette() or [])
        transparency = image.info.get("transparency")
    if isinstance(transparency, bytes):
        transparent_indices = [
            index for index, alpha in enumerate(transparency[:colors])
            if alpha == 0
        ]
        if len(transparent_indices) > 1:
            raise ValueError(
                f"static UI PNG has multiple transparent palette entries: {path}"
            )
        transparent = transparent_indices[0] if transparent_indices else 0
    elif transparency is None:
        # Extracted Saturn pages use index 0 as transparent when a PNG does
        # not carry an explicit indexed-PNG transparency marker.
        transparent = 0
    else:
        transparent = int(transparency)
    if transparent < 0 or transparent >= colors:
        raise ValueError(
            f"static UI PNG transparency index {transparent} exceeds the "
            f"{colors}-entry Saturn palette: {path}"
        )
    if any(value >= colors for value in pixels):
        raise ValueError(
            f"static UI PNG uses a palette index outside 0..{colors - 1}: {path}"
        )
    if transparent != 0:
        pixels = bytes(
            0 if value == transparent else
            transparent if value == 0 else value
            for value in pixels
        )
        required_palette_length = max(transparent, 0) * 3 + 3
        if len(palette) < required_palette_length:
            raise ValueError(
                f"static UI PNG palette is missing transparency index "
                f"{transparent}: {path}"
            )
        zero_rgb = palette[0:3]
        transparent_rgb = palette[transparent * 3:transparent * 3 + 3]
        palette[0:3] = transparent_rgb
        palette[transparent * 3:transparent * 3 + 3] = zero_rgb
    used = set(pixels)
    if any(index * 3 + 3 > len(palette) for index in used):
        raise ValueError(f"static UI PNG palette is missing a used entry: {path}")
    return pixels, {
        index: tuple(palette[index * 3:index * 3 + 3])
        for index in used
    }


def palette_word(original: int, rgb: tuple[int, int, int]) -> int:
    """Encode an RGB PNG palette entry as Saturn Color555."""
    red, green, blue = rgb
    return ((original & 0x8000) |
            ((red >> 3) & 0x1F) |
            (((green >> 3) & 0x1F) << 5) |
            (((blue >> 3) & 0x1F) << 10))


def ring_compress(data: bytes) -> bytes:
    """Encode the bounded absolute-window LZSS used by 0BOOT/450/496.

    The stream has no terminator; its descriptor supplies the exact length.
    References use the decoder's absolute 12-bit window position rather than
    the distance encoding used by PROGRAM.338.
    """
    positions: dict[bytes, deque[int]] = defaultdict(deque)
    output = bytearray()
    cursor = 0
    while cursor < len(data):
        flag_offset = len(output)
        output.append(0)
        flags = 0
        for bit in range(8):
            if cursor >= len(data):
                break
            best_candidate = -1
            best_length = 0
            if cursor + 3 <= len(data):
                key = data[cursor:cursor + 3]
                candidates = positions[key]
                while candidates and cursor - candidates[0] > 0xFFF:
                    candidates.popleft()
                for candidate in reversed(candidates):
                    limit = min(18, len(data) - cursor)
                    length = 3
                    while (length < limit and
                           data[cursor + length] == data[candidate + length]):
                        length += 1
                    if length > best_length:
                        best_candidate, best_length = candidate, length
                        if length == limit:
                            break
            if best_length >= 3:
                absolute = (0xFEE + best_candidate) & 0xFFF
                output.extend((absolute & 0xFF,
                               ((absolute >> 8) << 4) | (best_length - 3)))
                step = best_length
            else:
                flags |= 1 << bit
                output.append(data[cursor])
                step = 1
            end = cursor + step
            for position in range(cursor, end):
                if position + 3 <= len(data):
                    positions[data[position:position + 3]].append(position)
            cursor = end
        output[flag_offset] = flags
    return bytes(output)


def ring_compress_optimized(data: bytes, *, initial_zero_prefix: bool = False) -> bytes:
    """Encode the ring-LZSS stream with a bounded dynamic-programming parse."""
    n = len(data)
    if n == 0:
        return b""

    # Keep a bounded set of recent candidates for each three-byte prefix.  A
    # complete candidate list is unnecessary for this 4 KiB window and makes
    # large title screens disproportionately expensive to rebuild.
    positions: dict[bytes, deque[int]] = defaultdict(deque)
    candidates: list[list[int]] = [[] for _ in range(n)]
    for position in range(n):
        if position + 3 > n:
            continue
        key = data[position:position + 3]
        queue = positions[key]
        while queue and position - queue[0] > 0xFFF:
            queue.popleft()
        candidates[position] = list(reversed(queue))[:96]
        queue.append(position)

    matches: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    for position in range(n):
        if position + 3 > n:
            continue
        limit = min(18, n - position)
        by_length: dict[int, int] = {}
        for candidate in candidates[position]:
            length = 3
            while (length < limit and
                   data[position + length] == data[candidate + length]):
                length += 1
            for match_length in range(3, length + 1):
                by_length.setdefault(match_length, candidate)
        if initial_zero_prefix and position < 0xFEE:
            zero_length = 0
            while zero_length < limit and data[position + zero_length] == 0:
                zero_length += 1
            for match_length in range(3, zero_length + 1):
                by_length.setdefault(match_length, -18)
        matches[position] = [
            (length, by_length[length])
            for length in sorted(by_length, reverse=True)
        ]

    infinite = 10**9
    # State is (decoded position, token index modulo eight), because each
    # eight-token group has one flag byte in addition to its token bytes.
    costs = [[infinite] * 8 for _ in range(n + 1)]
    choices: list[list[tuple[int, int] | None]] = [[None] * 8 for _ in range(n)]
    for modulo in range(8):
        costs[n][modulo] = 0
    for position in range(n - 1, -1, -1):
        for modulo in range(8):
            flag_cost = 1 if modulo == 0 else 0
            best_cost = flag_cost + 1 + costs[position + 1][(modulo + 1) & 7]
            best_choice = (1, -1)
            for length, candidate in matches[position]:
                cost = flag_cost + 2 + costs[position + length][(modulo + 1) & 7]
                if cost < best_cost:
                    best_cost = cost
                    best_choice = (length, candidate)
            costs[position][modulo] = best_cost
            choices[position][modulo] = best_choice

    output = bytearray()
    position = 0
    modulo = 0
    flag_offset = -1
    while position < n:
        if modulo == 0:
            flag_offset = len(output)
            output.append(0)
        length, candidate = choices[position][modulo]
        if length == 1:
            output[flag_offset] |= 1 << modulo
            output.append(data[position])
        else:
            absolute = (0xFEE + candidate) & 0xFFF
            output.extend((absolute & 0xFF,
                           ((absolute >> 8) << 4) | (length - 3)))
        position += length
        modulo = (modulo + 1) & 7
    return bytes(output)


def decode_stream(data: bytes, asset: dict[str, Any]) -> bytes:
    offset = int(asset["stream_offset"])
    packed = int(asset["compressed_bytes"])
    codec = str(asset["codec"])
    if codec == RING_CODEC:
        return decode_ring_lzss(data, offset, packed)
    if codec == DISTANCE_CODEC:
        decoded, end = decompress_lzss(data, offset)
        if end - offset != packed:
            raise ValueError(
                f"static image stream length changed unexpectedly at 0x{offset:X}"
            )
        return decoded
    raise ValueError(f"unsupported static image codec: {codec}")


def encode_stream(decoded: bytes, asset: dict[str, Any]) -> bytes:
    codec = str(asset["codec"])
    if codec == RING_CODEC:
        return ring_compress_optimized(decoded)
    if codec == DISTANCE_CODEC:
        return compress_lzss(decoded)
    raise ValueError(f"unsupported static image codec: {codec}")


def build_existing_tile_index(decoded: bytes) -> dict[bytes, int]:
    """Index existing 8bpp tiles without creating new decoded data.

    An 8bpp Saturn character occupies 64 bytes. Name-table values advance in
    32-byte units, so only 64-byte boundaries produce valid even character
    numbers; the intervening 32-byte overlaps must not be used.
    """
    index: dict[bytes, int] = {}
    for offset in range(0, len(decoded) - 63, 64):
        index.setdefault(decoded[offset:offset + 64], offset // 32)
    return index


def tile_bytes(pixels: bytes, image_width: int, index: int, width: int) -> bytes:
    tile_x = (index % width) * 8
    tile_y = (index // width) * 8
    return b"".join(
        pixels[(tile_y + row) * image_width + tile_x:
               (tile_y + row) * image_width + tile_x + 8]
        for row in range(8)
    )


def build_stream_refs(
    data: bytes, stream_assets: list[dict[str, Any]]
) -> dict[int, list[tuple[str, int, int]]]:
    """Return every map reference in a shared stream, including unedited assets."""
    refs: dict[int, list[tuple[str, int, int]]] = defaultdict(list)
    for asset in stream_assets:
        width, height = (int(value) for value in asset["map_dimensions"])
        map_offset = int(asset["map_offset"])
        map_end = map_offset + width * height * 2
        if map_offset < 0 or map_end > len(data):
            raise ValueError(f"static image map is outside source: {asset['id']}")
        for index in range(width * height):
            location = map_offset + index * 2
            character = struct.unpack_from(">H", data, location)[0]
            if character & 1:
                raise ValueError(
                    f"static image uses an odd 8bpp character index "
                    f"0x{character:X}: {asset['id']}"
                )
            refs[character].append((str(asset["id"]), location, index))
    return refs


def apply_stream_tile_edits(
    data: bytes,
    stream_assets: list[dict[str, Any]],
    edited_pixels_by_id: dict[str, bytes],
    original_decoded: bytes,
) -> tuple[bytearray, dict[int, int], dict[str, int], int, int, int, int, int]:
    """Apply shared-stream edits with safe in-place and copy-on-write paths."""
    # Rebuild a complete 8bpp character table from the edited pages.  For a
    # shared stream, unedited sibling pages contribute their original tiles so
    # their maps remain valid while the edited page gets the same global
    # deduplication as the main Logo.
    if stream_assets and all(int(asset.get("bpp", 0)) == 8
                             for asset in stream_assets):
        decoded = bytearray(original_decoded)
        capacity = len(original_decoded) // 64
        tile_numbers: dict[bytes, int] = {}
        target_tiles: dict[str, list[bytes]] = {}
        map_locations: dict[str, list[int]] = {}
        changed_by_asset: dict[str, int] = defaultdict(int)
        protected_tiles: set[bytes] = set()
        for asset in stream_assets:
            asset_id = str(asset["id"])
            width, height = (int(value) for value in asset["map_dimensions"])
            image_width, image_height = (
                int(value) for value in asset["pixel_dimensions"]
            )
            if (image_width, image_height) != (width * 8, height * 8):
                raise ValueError(f"invalid map/image dimensions for {asset['id']}")
            map_offset = int(asset["map_offset"])
            locations = [map_offset + index * 2
                         for index in range(width * height)]
            original_map = [
                struct.unpack_from(">H", data, location)[0]
                for location in locations
            ]
            original_page_tiles = [
                original_decoded[character * 32:character * 32 + 64]
                for character in original_map
            ]
            pixels = edited_pixels_by_id.get(asset_id)
            if pixels is None:
                page_tiles = original_page_tiles
                protected_tiles.update(page_tiles)
            else:
                page_tiles = [
                    tile_bytes(pixels, image_width, index, width)
                    for index in range(width * height)
                ]
                changed_by_asset[asset_id] = sum(
                    left != right
                    for left, right in zip(page_tiles, original_page_tiles)
                )
            target_tiles[asset_id] = page_tiles
            map_locations[asset_id] = locations
            for tile in page_tiles:
                if tile not in tile_numbers:
                    tile_numbers[tile] = len(tile_numbers) * 2

        retile_merges = 0
        while len(tile_numbers) > capacity:
            editable_ids = set(edited_pixels_by_id)
            editable_only = [
                tile for tile in tile_numbers
                if tile not in protected_tiles
            ]
            if not editable_ids or not editable_only or not protected_tiles:
                raise ValueError(
                    f"retiled stream at 0x{int(stream_assets[0]['stream_offset']):X} "
                    f"needs {len(tile_numbers)} tiles, but the original stream "
                    f"holds only {capacity}"
                )
            tile = min(
                editable_only,
                key=lambda current: min(
                    sum(left != right for left, right in zip(current, other))
                    for other in protected_tiles
                ),
            )
            candidate = min(
                protected_tiles,
                key=lambda other: sum(
                    left != right for left, right in zip(tile, other)
                ),
            )
            for asset_id in editable_ids:
                target_tiles[asset_id] = [
                    candidate if current == tile else current
                    for current in target_tiles[asset_id]
                ]
            retile_merges += 1
            tile_numbers = {}
            for asset in stream_assets:
                for tile in target_tiles[str(asset["id"])]:
                    if tile not in tile_numbers:
                        tile_numbers[tile] = len(tile_numbers) * 2
            if retile_merges > 32:
                raise ValueError("retile overflow could not be reduced safely")
        for tile, character in tile_numbers.items():
            start = character * 32
            decoded[start:start + 64] = tile
        map_updates = {
            location: tile_numbers[tile]
            for asset in stream_assets
            for location, tile in zip(
                map_locations[str(asset["id"])],
                target_tiles[str(asset["id"])],
            )
        }
        return (
            decoded, map_updates, dict(changed_by_asset), 0, 0, 0,
            len(tile_numbers), retile_merges,
        )

    decoded = bytearray(original_decoded)
    refs = build_stream_refs(data, stream_assets)
    desired_by_location: dict[int, bytes] = {}
    character_by_location: dict[int, int] = {}
    changed_by_asset: dict[str, int] = defaultdict(int)

    for asset in stream_assets:
        asset_id = str(asset["id"])
        pixels = edited_pixels_by_id.get(asset_id)
        if pixels is None:
            continue
        bpp = int(asset.get("bpp", 0))
        if bpp != 8:
            raise ValueError(
                f"static image writer currently requires 8bpp: {asset['id']}"
            )
        width, height = (int(value) for value in asset["map_dimensions"])
        image_width, image_height = (
            int(value) for value in asset["pixel_dimensions"]
        )
        if (image_width, image_height) != (width * 8, height * 8):
            raise ValueError(f"invalid map/image dimensions for {asset['id']}")
        map_offset = int(asset["map_offset"])
        for index in range(width * height):
            location = map_offset + index * 2
            character = struct.unpack_from(">H", data, location)[0]
            tile_offset = character * 32
            if tile_offset + 64 > len(original_decoded):
                raise ValueError(
                    f"tile {character} is outside decoded stream for {asset['id']}"
                )
            character_by_location[location] = character
            tile = tile_bytes(pixels, image_width, index, width)
            if tile != original_decoded[tile_offset:tile_offset + 64]:
                desired_by_location[location] = tile
                changed_by_asset[asset_id] += 1

    # A character can be overwritten only when every reference in the entire
    # shared stream is edited to the same tile.  Unedited sibling images are
    # therefore treated as hard blockers, rather than being accidentally
    # changed through a shared character table.
    in_place_characters: set[int] = set()
    in_place = 0
    for character in sorted({
        character_by_location[location]
        for location in desired_by_location
    }):
        all_locations = {
            location
            for _asset_id, location, _index in refs.get(character, [])
        }
        if not all_locations or any(
            location not in desired_by_location for location in all_locations
        ):
            continue
        wanted = {desired_by_location[location] for location in all_locations}
        if len(wanted) != 1:
            continue
        start = character * 32
        end = start + 64
        if any(
            other != character and
            start < other * 32 + 64 and other * 32 < end
            for other in refs
        ):
            # Valid 8bpp maps use even character numbers, but refusing an
            # overlap keeps this safe if a malformed map reaches the writer.
            continue
        new_tile = next(iter(wanted))
        decoded[start:end] = new_tile
        in_place_characters.add(character)
        in_place += 1

    # Remaining edits receive an existing identical tile when possible.  New
    # tiles use unreferenced slots first; pages that use every original slot
    # fall back to decoded growth and report that condition to the caller.
    # Rebuild after in-place writes.  An in-place replacement may have
    # invalidated the old tile that a different map entry still needs.
    tile_index = build_existing_tile_index(bytes(decoded))
    free_characters = deque(
        character
        for character in range(0, len(original_decoded) // 32, 2)
        if character not in refs
    )
    allocated_characters: set[int] = set()
    map_updates: dict[int, int] = {}
    reused_slots = 0
    appended_slots = 0
    for location, tile in desired_by_location.items():
        character = character_by_location[location]
        if character in in_place_characters:
            continue
        start = character * 32
        if decoded[start:start + 64] == tile:
            continue
        new_character = tile_index.get(tile)
        if new_character is None:
            while free_characters and free_characters[0] in allocated_characters:
                free_characters.popleft()
            if free_characters:
                new_character = free_characters.popleft()
                allocated_characters.add(new_character)
                tile_offset = new_character * 32
                decoded[tile_offset:tile_offset + 64] = tile
                reused_slots += 1
            else:
                new_character = len(decoded) // 32
                if new_character & 1 or new_character > 0xFFFF:
                    raise ValueError(
                        "static image tile table exceeds even 16-bit indexes"
                    )
                decoded.extend(tile)
                appended_slots += 1
            tile_index[tile] = new_character
        map_updates[location] = new_character

    return (
        decoded, map_updates, dict(changed_by_asset), in_place,
        reused_slots, appended_slots, 0, 0,
    )


def pointer_locations(source: str, data: bytes,
                      assets: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Return (file location, module base) for pointers affected by relocation."""
    source_name = Path(source).name.upper()
    locations: set[tuple[int, int]] = set()
    if source_name == "0BOOT.BIN":
        base = 0x06010000
        descriptors = (0x2104, 0x2118, 0x212C, 0x2140)
        for descriptor in descriptors:
            for field in (8, 12, 16):
                locations.add((descriptor + field, base))
        for asset in assets:
            map_descriptor = asset.get("map_descriptor_offset")
            if map_descriptor is not None:
                locations.add((int(map_descriptor) + 4, base))
    elif source_name == "PROGRAM.450":
        locations.update({(0x1A8 + 12, 0x260000),
                          (0x1A8 + 16, 0x260000),
                          (0x1A8 + 20, 0x260000)})
    elif source_name == "PROGRAM.496":
        base = 0x06030000
        locations.update({(0xAA0 + 8, base),
                          (0xAA0 + 12, base),
                          (0xAA0 + 16, base)})
        for asset in assets:
            map_descriptor = asset.get("map_descriptor_offset")
            if map_descriptor is not None:
                locations.add((int(map_descriptor) + 4, base))
    return sorted(locations)


def translated_offset(offset: int,
                      replacements: list[tuple[int, int, bytes]]) -> int:
    result = offset
    for start, old_size, replacement in replacements:
        if offset >= start + old_size:
            result += len(replacement) - old_size
        elif offset >= start:
            return start + sum(
                len(item[2]) - item[1]
                for item in replacements
                if item[0] < start
            )
    return result


def rebuild_source(data: bytes, source: str, assets: list[dict[str, Any]],
                   edits: dict[str, Path]) -> tuple[bytes, dict[str, Any]]:
    all_by_stream: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for asset in assets:
        all_by_stream[int(asset["stream_offset"])].append(asset)
    by_stream = {
        stream_offset: stream_assets
        for stream_offset, stream_assets in all_by_stream.items()
        if any(
            str(asset["path"]).replace("\\", "/") in edits
            for asset in stream_assets
        )
    }
    if not by_stream:
        return data, {"source": source, "status": "unchanged", "assets": []}

    replacements: list[tuple[int, int, bytes]] = []
    asset_reports: list[dict[str, Any]] = []
    all_map_updates: dict[int, int] = {}
    palette_updates: dict[int, int] = {}
    palette_update_sources: dict[int, str] = {}
    for stream_offset, stream_assets in sorted(by_stream.items()):
        reference = stream_assets[0]
        original_decoded = decode_stream(data, reference)
        edited_pixels_by_id: dict[str, bytes] = {}
        for asset in stream_assets:
            path = str(asset["path"]).replace("\\", "/")
            if path not in edits:
                continue
            size = tuple(int(value) for value in asset["pixel_dimensions"])
            pixels, palette = read_png(
                edits[path], size, int(asset["colors"])
            )
            edited_pixels_by_id[str(asset["id"])] = pixels
            palette_offset = int(asset["palette_offset"])
            for index, rgb in palette.items():
                location = palette_offset + index * 2
                original = struct.unpack_from(">H", data, location)[0]
                word = palette_word(original, rgb)
                prior = palette_updates.get(location)
                if prior is not None and prior != word:
                    prior_path = palette_update_sources[location]
                    raise ValueError(
                        f"conflicting palette entry at 0x{location:X}: "
                        f"{prior_path} vs {path}"
                    )
                palette_updates[location] = word
                palette_update_sources[location] = path

        (
            decoded,
            map_updates,
            changed_by_asset,
            in_place,
            reused_slots,
            appended_slots,
            retiled_tiles,
            retile_merges,
        ) = apply_stream_tile_edits(
            data, stream_assets, edited_pixels_by_id, original_decoded
        )
        for location, character in map_updates.items():
            prior = all_map_updates.get(location)
            if prior is not None and prior != character:
                raise ValueError(f"conflicting edited map entry at 0x{location:X}")
            all_map_updates[location] = character

        encoded = encode_stream(bytes(decoded), reference)
        replacements.append((
            stream_offset, int(reference["compressed_bytes"]), encoded
        ))

        for asset in stream_assets:
            path = str(asset["path"]).replace("\\", "/")
            if path not in edits:
                continue
            asset_reports.append({
                "path": path,
                "status": "accepted",
                "stream_offset": stream_offset,
                "changed_tiles": changed_by_asset.get(str(asset["id"]), 0),
                "in_place_tiles": in_place,
                "reused_slots": reused_slots,
                "appended_slots": appended_slots,
                "retiled_tiles": retiled_tiles,
                "retile_merges": retile_merges,
                "decoded_bytes_before": len(original_decoded),
                "decoded_bytes_after": len(decoded),
                "appended_bytes": max(0, len(decoded) - len(original_decoded)),
            })

    replacements.sort(key=lambda item: item[0])
    for previous, current in zip(replacements, replacements[1:]):
        if previous[0] + previous[1] > current[0]:
            raise ValueError(f"static image streams overlap in {source}")
    oversized = [
        {
            "stream_offset": start,
            "old_bytes": old_size,
            "new_bytes": len(replacement),
        }
        for start, old_size, replacement in replacements
        if len(replacement) > old_size
    ]
    if oversized:
        oversized_offsets = {item["stream_offset"] for item in oversized}
        return data, {
            "source": source,
            "status": "skipped_oversize",
            "reason": "rebuilt compressed stream is longer than the original stream",
            "assets": [
                {"path": str(asset["path"]).replace("\\", "/"),
                 "status": "skipped_oversize"}
                for asset in assets
                if (int(asset["stream_offset"]) in oversized_offsets and
                    str(asset["path"]).replace("\\", "/") in edits)
            ],
            "streams": oversized,
            "source_sha256": sha256(data),
            "output_sha256": sha256(data),
        }
    # Keep every compressed stream in its original file slot.  The decoder
    # uses the descriptor length, so trailing zero padding is ignored while
    # all following module data and absolute pointers keep their old offsets.
    rebuilt = bytearray(data)
    for start, old_size, replacement in replacements:
        rebuilt[start:start + old_size] = replacement.ljust(old_size, b"\0")

    for location, character in all_map_updates.items():
        struct.pack_into(">H", rebuilt, location, character)

    for location, word in palette_updates.items():
        struct.pack_into(">H", rebuilt, location, word)

    # Update packed stream lengths in every descriptor sharing the stream.
    for start, old_size, replacement in replacements:
        for asset in assets:
            if int(asset["stream_offset"]) != start:
                continue
            descriptor = asset.get("descriptor_offset")
            if descriptor is None:
                continue
            struct.pack_into(">I", rebuilt, int(descriptor) + 4,
                             len(replacement))

    return bytes(rebuilt), {
        "source": source,
        "status": "imported",
        "assets": asset_reports,
        "streams": [
            {"old_offset": start, "old_bytes": old_size,
             "new_bytes": len(replacement), "slot_bytes": old_size,
             "delta": len(replacement) - old_size,
             "padded_bytes": old_size - len(replacement)}
            for start, old_size, replacement in replacements
        ],
        "source_sha256": sha256(data),
        "output_sha256": sha256(bytes(rebuilt)),
        "palette_updates": len(palette_updates),
    }


def apply(imageori: Path, imageedit: Path, source_tree: Path,
          output_tree: Path) -> dict[str, Any]:
    manifest = load_manifest(imageori)
    edits, unknown = edited_assets(imageori, imageedit, manifest)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for asset in manifest["assets"]:
        grouped[str(asset["source"])].append(asset)
    reports: list[dict[str, Any]] = []
    for source, assets in sorted(grouped.items()):
        source_path = output_tree / source
        if not any(str(asset["path"]).replace("\\", "/") in edits for asset in assets):
            reports.append({"source": source, "status": "skipped", "assets": []})
            continue
        if not source_path.is_file():
            raise ValueError(f"static image source is missing from output tree: {source_path}")
        data = source_path.read_bytes()
        expected_hashes = {str(asset["source_sha256"]) for asset in assets}
        if source == "D_SAVIOR/PROGRAM.004":
            from program004_image_assets import rebuild_source as rebuild_program004

            original = (source_tree / source).read_bytes()
            if len(expected_hashes) != 1 or sha256(original) not in expected_hashes:
                raise ValueError(f"static image source checksum mismatch: {source_tree / source}")
            if len(data) < len(original):
                raise ValueError(f"translated PROGRAM.004 is shorter than its source: {source_path}")
            image_rebuilt, report = rebuild_program004(original, assets, edits)
            changed_paths = {item["path"] for item in report["assets"]}
            intervals = set()
            for asset in assets:
                if asset["path"] not in changed_paths:
                    continue
                spec = asset["writeback"]
                if spec["stream_header"] is None:
                    start = spec["source_offset"]
                    size = spec["source_bytes"]
                else:
                    start = spec["stream_header"]
                    size = spec["header_bytes"] + spec["compressed_capacity"]
                intervals.add((start, start + size))
            merged = bytearray(data)
            for start, end in sorted(intervals):
                if data[start:end] != original[start:end]:
                    raise ValueError(
                        f"PROGRAM.004 image slot {start:#x}..{end:#x} conflicts with earlier build changes")
                merged[start:end] = image_rebuilt[start:end]
            rebuilt = bytes(merged)
            report["original_source_sha256"] = sha256(original)
            report["source_sha256"] = sha256(data)
            report["output_sha256"] = sha256(rebuilt)
            report["merged_into_translated"] = data != original
            report["image_intervals"] = [list(interval) for interval in sorted(intervals)]
        else:
            if len(expected_hashes) != 1 or sha256(data) not in expected_hashes:
                raise ValueError(f"static image source checksum mismatch: {source_path}")
            rebuilt, report = rebuild_source(data, source, assets, edits)
        if report["status"] == "imported":
            source_path.write_bytes(rebuilt)
        reports.append(report)
    return {
        "format": REPORT_FORMAT,
        "imageori": str(imageori),
        "imageedit": str(imageedit),
        "edited_paths": sorted(edits),
        "unknown_paths": unknown,
        "sources": reports,
        "applied_count": sum(item["status"] == "imported" for item in reports),
        "skipped_count": sum(item["status"] == "skipped" for item in reports),
        "oversize_count": sum(
            item["status"] == "skipped_oversize" for item in reports
        ),
        "decoded_growth_count": sum(
            item["status"] == "imported" and any(
                int(asset.get("appended_bytes", 0)) > 0
                for asset in item.get("assets", [])
            )
            for item in reports
        ),
    }
