#!/usr/bin/env python3
"""Scan, export, and rebuild Dark Savior PROGRAM sprite containers.

The supported containers store 4bpp VDP1 pixel indices behind 12-byte
descriptors.  They do not contain palettes, so exported PNGs deliberately use
a stable grayscale palette while preserving the original 0..15 pixel values.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import struct
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROGRAM_NAME = re.compile(r"PROGRAM\.\d{3}\Z")
MANIFEST_FORMAT = "dark-savior-program-image-package-v1"
SCAN_FORMAT = "dark-savior-program-image-scan-v1"
DESCRIPTOR_BASE = 12
DESCRIPTOR_SIZE = 12


@dataclass(frozen=True)
class Descriptor:
    index: int
    offset: int
    words: tuple[int, int, int, int, int, int]
    stream_offset: int
    width: int
    height: int
    unpacked_size: int
    storage: str


@dataclass(frozen=True)
class Stream:
    offset: int
    end: int
    storage: str
    pixels: bytes
    descriptor_indexes: tuple[int, ...]


@dataclass(frozen=True)
class Container:
    path: Path
    data: bytes
    descriptors: tuple[Descriptor, ...]
    streams: tuple[Stream, ...]
    first_stream_offset: int


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_path(value: str | Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def resource_directory(value: str | Path) -> Path:
    path = resolve_path(value)
    nested = path / "D_SAVIOR"
    if nested.is_dir():
        path = nested
    if not path.is_dir():
        raise SystemExit(f"resource directory does not exist: {path}")
    return path


def program_paths(root: Path) -> list[Path]:
    return sorted(
        path for path in root.iterdir()
        if path.is_file() and PROGRAM_NAME.fullmatch(path.name)
    )


def decompress_lzss(data: bytes, offset: int) -> tuple[bytes, int]:
    output = bytearray()
    cursor = offset
    while True:
        if cursor >= len(data):
            raise ValueError("LZSS stream ended before its terminator")
        flags = data[cursor]
        cursor += 1
        for _ in range(8):
            if flags & 1:
                if cursor >= len(data):
                    raise ValueError("LZSS literal exceeds the container")
                output.append(data[cursor])
                cursor += 1
            else:
                if cursor + 2 > len(data):
                    raise ValueError("LZSS reference exceeds the container")
                low = data[cursor]
                packed = data[cursor + 1]
                cursor += 2
                distance = low | ((packed >> 4) << 8)
                if distance == 0:
                    return bytes(output), cursor
                if distance > len(output):
                    raise ValueError(f"invalid LZSS distance 0x{distance:X}")
                length = (packed & 0x0F) + 3
                for _ in range(length):
                    output.append(output[-distance])
            flags >>= 1


def compress_lzss(data: bytes) -> bytes:
    """Encode the game's LSB-first, 12-bit-distance LZSS stream."""
    positions: dict[bytes, deque[int]] = defaultdict(deque)
    output = bytearray()
    cursor = 0
    finished = False
    while not finished:
        flag_offset = len(output)
        output.append(0)
        flags = 0
        for bit in range(8):
            if cursor >= len(data):
                output.extend((0, 0))
                finished = True
                break

            best_distance = 0
            best_length = 0
            if cursor + 3 <= len(data):
                key = data[cursor : cursor + 3]
                candidates = positions[key]
                while candidates and cursor - candidates[0] > 0xFFF:
                    candidates.popleft()
                for candidate in reversed(candidates):
                    distance = cursor - candidate
                    length = 3
                    limit = min(18, len(data) - cursor)
                    while length < limit and data[cursor + length] == data[cursor + length - distance]:
                        length += 1
                    if length > best_length:
                        best_distance = distance
                        best_length = length
                        if length == limit:
                            break

            if best_length >= 3:
                output.extend((
                    best_distance & 0xFF,
                    ((best_distance >> 8) << 4) | (best_length - 3),
                ))
                step = best_length
            else:
                flags |= 1 << bit
                output.append(data[cursor])
                step = 1

            end = cursor + step
            for position in range(cursor, end):
                if position + 3 <= len(data):
                    positions[data[position : position + 3]].append(position)
            cursor = end
        output[flag_offset] = flags
    return bytes(output)


def parse_container(path: Path) -> Container | None:
    data = path.read_bytes()
    if len(data) < DESCRIPTOR_BASE or 8 + int.from_bytes(data[10:12], "big") * 4 != len(data):
        return None

    descriptors: list[Descriptor] = []
    offset = DESCRIPTOR_BASE
    first_stream = len(data)
    while offset + DESCRIPTOR_SIZE <= first_stream:
        words = struct.unpack_from(">6H", data, offset)
        stream_offset = 8 + words[0] * 4
        if stream_offset < offset + DESCRIPTOR_SIZE or stream_offset >= len(data):
            break
        width = (words[3] >> 8) * 8
        height = words[3] & 0xFF
        unpacked_size = words[4]
        if width <= 0 or height <= 0 or width * height // 2 != unpacked_size:
            return None
        storage = "lzss" if words[1] & 0x8000 else "raw"
        descriptors.append(Descriptor(
            index=len(descriptors),
            offset=offset,
            words=words,
            stream_offset=stream_offset,
            width=width,
            height=height,
            unpacked_size=unpacked_size,
            storage=storage,
        ))
        first_stream = min(first_stream, stream_offset)
        offset += DESCRIPTOR_SIZE
    if not descriptors:
        return None

    references: dict[int, list[Descriptor]] = defaultdict(list)
    for descriptor in descriptors:
        references[descriptor.stream_offset].append(descriptor)

    streams: list[Stream] = []
    for stream_offset, refs in sorted(references.items()):
        reference = refs[0]
        signature = {(item.storage, item.width, item.height, item.unpacked_size) for item in refs}
        if len(signature) != 1:
            return None
        if reference.storage == "lzss":
            try:
                pixels, end = decompress_lzss(data, stream_offset)
            except ValueError:
                return None
        else:
            end = stream_offset + reference.unpacked_size
            if end > len(data):
                return None
            pixels = data[stream_offset:end]
        if len(pixels) != reference.unpacked_size:
            return None
        streams.append(Stream(
            offset=stream_offset,
            end=end,
            storage=reference.storage,
            pixels=pixels,
            descriptor_indexes=tuple(item.index for item in refs),
        ))

    for current, following in zip(streams, streams[1:]):
        if current.end > following.offset:
            return None
    return Container(path, data, tuple(descriptors), tuple(streams), first_stream)


def scan_containers(root: Path) -> list[Container]:
    containers: list[Container] = []
    for path in program_paths(root):
        parsed = parse_container(path)
        if parsed is not None:
            containers.append(parsed)
    return containers


def descriptor_json(descriptor: Descriptor) -> dict[str, Any]:
    return {
        "index": descriptor.index,
        "offset": descriptor.offset,
        "words": list(descriptor.words),
        "stream_offset": descriptor.stream_offset,
        "width": descriptor.width,
        "height": descriptor.height,
        "unpacked_size": descriptor.unpacked_size,
        "storage": descriptor.storage,
    }


def scan_record(container: Container) -> dict[str, Any]:
    unique_pixels = sum(len(stream.pixels) for stream in container.streams)
    shared_refs = len(container.descriptors) - len(container.streams)
    return {
        "program": container.path.name,
        "file_size": len(container.data),
        "sha256": sha256_bytes(container.data),
        "descriptor_count": len(container.descriptors),
        "unique_image_count": len(container.streams),
        "shared_descriptor_refs": shared_refs,
        "lzss_image_count": sum(stream.storage == "lzss" for stream in container.streams),
        "raw_image_count": sum(stream.storage == "raw" for stream in container.streams),
        "unique_unpacked_bytes": unique_pixels,
        "max_width": max(item.width for item in container.descriptors),
        "max_height": max(item.height for item in container.descriptors),
        "max_area": max(item.width * item.height for item in container.descriptors),
    }


def indexed_image(pixels: bytes, width: int, height: int) -> Image.Image:
    values: list[int] = []
    for value in pixels:
        values.extend((value >> 4, value & 0x0F))
    image = Image.new("P", (width, height))
    palette = [component for index in range(16) for component in (index * 17,) * 3]
    image.putpalette(palette + [0] * (768 - len(palette)))
    image.putdata(values)
    image.info["transparency"] = 0
    return image


def image_pixels(path: Path, width: int, height: int) -> bytes:
    with Image.open(path) as image:
        image.load()
        if image.mode != "P":
            raise ValueError(f"PNG must remain indexed (mode P): {path}")
        if image.size != (width, height):
            raise ValueError(
                f"PNG dimensions changed from {width}x{height} to "
                f"{image.width}x{image.height}: {path}"
            )
        values = list(image.getdata())
    if any(value < 0 or value > 15 for value in values):
        raise ValueError(f"PNG uses palette indexes outside 0..15: {path}")
    packed = bytearray()
    for offset in range(0, len(values), 2):
        packed.append((values[offset] << 4) | values[offset + 1])
    return bytes(packed)


def selected_containers(root: Path, names: Iterable[str]) -> list[Container]:
    requested = {name.upper() for name in names}
    containers = scan_containers(root)
    if requested:
        available = {item.path.name for item in containers}
        missing = sorted(requested - available)
        if missing:
            raise SystemExit(f"not a supported PROGRAM image container: {', '.join(missing)}")
        containers = [item for item in containers if item.path.name in requested]
    return containers


def command_scan(args: argparse.Namespace) -> None:
    root = resource_directory(args.source)
    containers = selected_containers(root, args.program)
    records = sorted(
        (scan_record(container) for container in containers),
        key=lambda item: (-item["max_area"], item["program"]),
    )
    report = {
        "format": SCAN_FORMAT,
        "source": str(root),
        "summary": {
            "container_count": len(records),
            "descriptor_count": sum(item["descriptor_count"] for item in records),
            "unique_image_count": sum(item["unique_image_count"] for item in records),
            "shared_descriptor_refs": sum(item["shared_descriptor_refs"] for item in records),
            "lzss_image_count": sum(item["lzss_image_count"] for item in records),
            "raw_image_count": sum(item["raw_image_count"] for item in records),
        },
        "containers": records,
    }
    output = resolve_path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(f"report={output}")


def command_export(args: argparse.Namespace) -> None:
    root = resource_directory(args.source)
    output = resolve_path(args.output)
    if output.exists() and any(output.iterdir()):
        raise SystemExit(f"export directory must be empty: {output}")
    containers = selected_containers(root, args.program)
    output.mkdir(parents=True, exist_ok=True)
    manifest_containers: list[dict[str, Any]] = []

    for container in containers:
        baseline_relative = Path("baseline") / container.path.name
        baseline = output / baseline_relative
        baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(container.path, baseline)
        descriptor_by_index = {item.index: item for item in container.descriptors}
        assets: list[dict[str, Any]] = []
        for stream in container.streams:
            descriptor = descriptor_by_index[stream.descriptor_indexes[0]]
            editable_relative = Path("images") / container.path.name / f"{descriptor.index:04d}.png"
            editable = output / editable_relative
            editable.parent.mkdir(parents=True, exist_ok=True)
            indexed_image(stream.pixels, descriptor.width, descriptor.height).save(editable)
            assets.append({
                "id": f"{container.path.name}-{descriptor.index:04d}",
                "editable": editable_relative.as_posix(),
                "stream_offset": stream.offset,
                "stream_end": stream.end,
                "storage": stream.storage,
                "width": descriptor.width,
                "height": descriptor.height,
                "unpacked_size": len(stream.pixels),
                "pixel_sha256": sha256_bytes(stream.pixels),
                "descriptor_indexes": list(stream.descriptor_indexes),
            })
        manifest_containers.append({
            **scan_record(container),
            "baseline": baseline_relative.as_posix(),
            "first_stream_offset": container.first_stream_offset,
            "descriptors": [descriptor_json(item) for item in container.descriptors],
            "assets": assets,
        })

    manifest = {
        "format": MANIFEST_FORMAT,
        "source": str(root),
        "pixel_format": "linear 4bpp, high nibble first",
        "palette_note": "PNG palette is preview-only; pixel indexes 0..15 are written verbatim",
        "summary": {
            "container_count": len(manifest_containers),
            "descriptor_count": sum(item["descriptor_count"] for item in manifest_containers),
            "unique_image_count": sum(item["unique_image_count"] for item in manifest_containers),
        },
        "containers": manifest_containers,
    }
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest["summary"], indent=2))
    print(f"manifest={manifest_path}")


def rebuild_container(container: Container, package: Path, record: dict[str, Any]) -> tuple[bytes, int]:
    assets = record.get("assets")
    if not isinstance(assets, list) or len(assets) != len(container.streams):
        raise ValueError(f"manifest asset count mismatch for {container.path.name}")
    stream_by_offset = {stream.offset: stream for stream in container.streams}
    replacements: dict[int, bytes] = {}
    modified = 0
    for asset in assets:
        offset = int(asset["stream_offset"])
        stream = stream_by_offset.get(offset)
        if stream is None:
            raise ValueError(f"manifest stream 0x{offset:X} is missing from {container.path.name}")
        editable = package / str(asset["editable"])
        pixels = image_pixels(editable, int(asset["width"]), int(asset["height"]))
        if sha256_bytes(stream.pixels) != str(asset["pixel_sha256"]):
            raise ValueError(f"manifest pixel checksum mismatch for {container.path.name} at 0x{offset:X}")
        if pixels != stream.pixels:
            modified += 1
            replacements[offset] = compress_lzss(pixels) if stream.storage == "lzss" else pixels
    if not replacements:
        return container.data, 0

    rebuilt = bytearray(container.data[:container.first_stream_offset])
    new_offsets: dict[int, int] = {}
    for index, stream in enumerate(container.streams):
        while len(rebuilt) % 4:
            rebuilt.append(0)
        new_offsets[stream.offset] = len(rebuilt)
        rebuilt.extend(replacements.get(stream.offset, container.data[stream.offset:stream.end]))
        following = (
            container.streams[index + 1].offset
            if index + 1 < len(container.streams)
            else len(container.data)
        )
        rebuilt.extend(container.data[stream.end:following])
    while (len(rebuilt) - 8) % 4:
        rebuilt.append(0)
    if (len(rebuilt) - 8) // 4 > 0xFFFF:
        raise ValueError(f"rebuilt container exceeds 16-bit longword size: {container.path.name}")

    for descriptor in container.descriptors:
        new_offset = new_offsets[descriptor.stream_offset]
        if (new_offset - 8) % 4:
            raise AssertionError("rebuilt stream offset is not longword aligned")
        struct.pack_into(">H", rebuilt, descriptor.offset, (new_offset - 8) // 4)
    struct.pack_into(">H", rebuilt, 10, (len(rebuilt) - 8) // 4)
    return bytes(rebuilt), modified


def command_import(args: argparse.Namespace) -> None:
    package = resolve_path(args.package)
    manifest_path = package / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"image package manifest does not exist: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != MANIFEST_FORMAT:
        raise SystemExit(f"unsupported image package format: {manifest.get('format')!r}")
    output = resolve_path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    rebuilt_count = 0
    modified_count = 0
    for record in manifest.get("containers", []):
        baseline = package / str(record["baseline"])
        container = parse_container(baseline)
        if container is None:
            raise SystemExit(f"baseline is no longer a supported container: {baseline}")
        if sha256_bytes(container.data) != str(record["sha256"]):
            raise SystemExit(f"baseline checksum mismatch: {baseline}")
        try:
            rebuilt, modified = rebuild_container(container, package, record)
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
        target = output / container.path.name
        target.write_bytes(rebuilt)
        reparsed = parse_container(target)
        if reparsed is None:
            raise SystemExit(f"rebuilt file failed container validation: {target}")
        rebuilt_count += 1
        modified_count += modified
    print(json.dumps({
        "rebuilt_container_count": rebuilt_count,
        "modified_unique_image_count": modified_count,
        "output": str(output),
    }, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    scan = commands.add_parser("scan", help="inventory supported PROGRAM image containers")
    scan.add_argument("source", help="D_SAVIOR directory or extracted tree")
    scan.add_argument("output", help="JSON report path")
    scan.add_argument("--program", action="append", default=[], help="limit to PROGRAM.xxx (repeatable)")
    scan.set_defaults(handler=command_scan)

    export = commands.add_parser("export", help="export indexed PNGs and immutable baselines")
    export.add_argument("source", help="D_SAVIOR directory or extracted tree")
    export.add_argument("output", help="new or empty image package directory")
    export.add_argument("--program", action="append", default=[], help="limit to PROGRAM.xxx (repeatable)")
    export.set_defaults(handler=command_export)

    import_command = commands.add_parser("import", help="rebuild PROGRAM files from an image package")
    import_command.add_argument("package", help="exported image package directory")
    import_command.add_argument("output", help="output directory for rebuilt PROGRAM files")
    import_command.set_defaults(handler=command_import)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
