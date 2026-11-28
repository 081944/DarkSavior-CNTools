#!/usr/bin/env python3
"""Build an editable ISO9660 data track from a Saturn Patcher extraction."""

from __future__ import annotations

import argparse
import io
import re
import struct
from pathlib import Path

import pycdlib


SKIP_FILE = re.compile(r"^\d+\._(?:PRE|POST|TRK)$", re.I)
# Keep analysis outputs out of the disc tree. Their sort position changes the
# numeric file IDs used by the game's original loader.
SKIP_SIDECAR = re.compile(
    r"\.(?:imcp|i64|id0|id1|nam|til|idb|log)$", re.I
)
ORIGINAL_ROOT_NAMES = (
    "0BOOT.BIN", "DS_CDDA", "D_SAVIOR", "INDEX.HTM", "README.TXT",
    "_ABSPR7.TXT", "_BIBPR7.TXT", "_CPYPR7.TXT",
)


def root_entry_key(name: str) -> tuple[int, str]:
    """Keep native numeric directory IDs; append generated entries."""
    name = name.upper().split(";")[0]
    return (ORIGINAL_ROOT_NAMES.index(name), "") if name in ORIGINAL_ROOT_NAMES else (len(ORIGINAL_ROOT_NAMES), name)


def directory_records(data: bytes) -> list[bytes]:
    records = []
    offset = 0
    while offset < len(data):
        size = data[offset]
        if not size:
            offset = (offset // 2048 + 1) * 2048
            continue
        if size < 34 or offset + size > len(data) or offset % 2048 + size > 2048:
            raise ValueError("invalid ISO directory record")
        records.append(data[offset:offset + size])
        offset += size
    return records


def original_cdda_records() -> list[bytes]:
    """CDDA entries point into the existing AUDIO track, not copied WAV data."""
    original = Path(__file__).resolve().parents[1] / "input/original/Dark Savior (Japan) (Track 1).bin"
    with original.open("rb") as handle:
        def sector(lba: int) -> bytes:
            handle.seek(lba * 2352 + 16)
            data = handle.read(2048)
            if len(data) != 2048:
                raise ValueError("original ISO directory is outside data track")
            return data
        pvd = sector(16)
        if pvd[1:6] != b"CD001":
            raise ValueError("original track has no ISO9660 descriptor")
        root_lba, root_size = struct.unpack_from("<I", pvd, 158)[0], struct.unpack_from("<I", pvd, 166)[0]
        root = directory_records(b"".join(sector(root_lba + i) for i in range((root_size + 2047) // 2048)))
        cdda = next(r for r in root if r[33:33 + r[32]] == b"DS_CDDA")
        lba, size = struct.unpack_from("<I", cdda, 2)[0], struct.unpack_from("<I", cdda, 10)[0]
        records = directory_records(b"".join(sector(lba + i) for i in range((size + 2047) // 2048)))[2:]
    if len(records) != 13 or any(not r[33:33 + r[32]].startswith(b"CDDA.") for r in records):
        raise ValueError("unexpected original CDDA directory")
    return records


def iso_name(name: str) -> str:
    cleaned = name.upper()
    return cleaned if ";" in cleaned else f"{cleaned};1"


def build(source: Path, destination: Path, ipbin: Path | None, volume_id: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=1, vol_ident=volume_id[:32].upper())
    added_dirs: set[str] = set()
    cdda_records = original_cdda_records() if (source / "DS_CDDA").is_dir() else []
    if cdda_records:
        iso.add_directory(iso_path="/DS_CDDA")
        added_dirs.add("/DS_CDDA")
        for record in cdda_records:
            name = record[33:33 + record[32]].decode("ascii")
            iso.add_fp(io.BytesIO(b""), 0, iso_path="/DS_CDDA/" + name)

    files = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if relative.parts[0].upper() == "DS_CDDA":
            continue
        if SKIP_SIDECAR.search(relative.name):
            continue
        if len(relative.parts) == 1 and SKIP_FILE.match(relative.name):
            continue
        files.append((relative, path))

    for relative, path in sorted(files, key=lambda item: str(item[0]).upper()):
        parts = list(relative.parts)
        parent_parts = parts[:-1]
        for index in range(1, len(parent_parts) + 1):
            directory = "/" + "/".join(p.upper() for p in parent_parts[:index])
            if directory not in added_dirs:
                iso.add_directory(iso_path=directory)
                added_dirs.add(directory)
        iso_path = "/" + "/".join(p.upper() for p in parent_parts + [iso_name(parts[-1])])
        iso.add_file(str(path), iso_path=iso_path)

    iso.write(str(destination))
    root_record = iso.get_record(iso_path="/")
    root_offset, root_size = root_record.extent_location() * 2048, root_record.data_length
    cdda_offset = iso.get_record(iso_path="/DS_CDDA").extent_location() * 2048 if cdda_records else None
    iso.close()

    with destination.open("r+b") as handle:
        # pycdlib sorts '_' after 'Z'; the game uses original numeric IDs.
        handle.seek(root_offset)
        records = directory_records(handle.read(root_size))
        ordered = records[:2] + sorted(records[2:], key=lambda r: root_entry_key(r[33:33 + r[32]].decode("ascii")))
        packed = bytearray()
        for record in ordered:
            if len(packed) % 2048 + len(record) > 2048:
                packed.extend(bytes(2048 - len(packed) % 2048))
            packed.extend(record)
        if len(packed) > root_size:
            raise ValueError("reordered root directory exceeds allocated space")
        handle.seek(root_offset)
        handle.write(packed + bytes(root_size - len(packed)))
        if cdda_offset is not None:
            handle.seek(cdda_offset)
            current = directory_records(handle.read(2048))
            # Keep generated '.'/'..' pointers, preserve original audio extents,
            # lengths, attributes and names byte for byte.
            data = b"".join(current[:2] + cdda_records)
            if len(data) > 2048:
                raise ValueError("CDDA records exceed one sector")
            handle.seek(cdda_offset)
            handle.write(data + bytes(2048 - len(data)))
            original_sectors = (Path(__file__).resolve().parents[1] / "input/original/Dark Savior (Japan) (Track 1).bin").stat().st_size // 2352
            if destination.stat().st_size > original_sectors * 2048:
                raise ValueError("rebuilt data exceeds original track; CDDA extents would move")

    if ipbin is not None:
        boot = ipbin.read_bytes()
        if len(boot) != 16 * 2048:
            raise ValueError(f"IP.BIN must be exactly 32768 bytes, got {len(boot)}")
        with destination.open("r+b") as handle:
            handle.seek(0)
            handle.write(boot)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ipbin", type=Path)
    parser.add_argument("--volume-id", default="DARK_SAVIOR")
    args = parser.parse_args()
    build(args.source, args.output, args.ipbin, args.volume_id)
    print(f"Created editable data ISO: {args.output}")


if __name__ == "__main__":
    main()
