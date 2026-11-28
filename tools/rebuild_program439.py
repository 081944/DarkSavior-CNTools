#!/usr/bin/env python3
"""Extract and rebuild the fixed-layout PROGRAM.439 sound-test text.

PROGRAM.439 has an independent 16x16 4bpp font and a small byte-oriented
text table.  Each text record occupies a fixed 4-byte-aligned slot and ends
with ``FF 00``.  A standalone ``FF`` inside the record is a display control,
not a record terminator.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


FONT_OFFSET = 0xC638
FONT_COUNT = 256
BYTES_PER_GLYPH = 128
GLYPH_WIDTH = 16
GLYPH_HEIGHT = 16
OPAQUE_INDEX = 7
PRESERVE_CHARACTERS = frozenset("0123456789")
TEXT_START = 0x2FDA0
TEXT_END = 0x300B0
EXPECTED_RECORD_COUNT = 55
CONTROL_TOKEN = 0xFF
PADDING_CHARACTER = " "
TOKEN_MARKER_RE = re.compile(r"<0[xX]([0-9A-Fa-f]{1,2})>")
LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)


def is_cjk_ideograph(char: str) -> bool:
    """Return whether a character belongs to a Unicode CJK ideograph block."""
    codepoint = ord(char)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x20000 <= codepoint <= 0x323AF
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align4(value: int) -> int:
    return (value + 3) & ~3


def load_proofread_map(path: Path, source: bytes | None = None
                       ) -> tuple[dict[int, str], dict[str, int]]:
    """Load the manually verified token map and validate its source evidence."""
    token_to_char: dict[int, str] = {}
    char_to_token: dict[str, int] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        expected_fields = {"token", "char", "file_offset", "bytes", "sha256"}
        if not reader.fieldnames or not expected_fields.issubset(reader.fieldnames):
            raise ValueError(
                "PROGRAM.439 proofread map must contain token, char, file_offset, "
                "bytes and sha256"
            )
        for row in reader:
            token_text = (row.get("token") or "").strip()
            if not token_text:
                continue
            token = int(token_text, 0)
            if not 0 <= token < FONT_COUNT:
                raise ValueError(f"PROGRAM.439 token is outside 0x000..0x0FF: {token_text}")
            if token in token_to_char:
                raise ValueError(f"duplicate PROGRAM.439 token: {token_text}")
            file_offset = int((row.get("file_offset") or "").strip(), 0)
            if file_offset != FONT_OFFSET + token * BYTES_PER_GLYPH:
                raise ValueError(
                    f"PROGRAM.439 token {token_text} has unexpected file offset "
                    f"0x{file_offset:X}"
                )
            if int((row.get("bytes") or "").strip(), 0) != BYTES_PER_GLYPH:
                raise ValueError(f"PROGRAM.439 token {token_text} has invalid byte count")
            if source is not None:
                glyph = source[file_offset:file_offset + BYTES_PER_GLYPH]
                if len(glyph) != BYTES_PER_GLYPH:
                    raise ValueError(f"PROGRAM.439 token {token_text} is outside the source")
                if sha256(glyph) != (row.get("sha256") or "").strip():
                    raise ValueError(f"PROGRAM.439 token {token_text} source hash does not match")
            char = (row.get("char") or "").rstrip("\t")
            if char and len(char) != 1:
                raise ValueError(f"PROGRAM.439 token {token_text} has invalid char {char!r}")
            if char and char in char_to_token:
                raise ValueError(f"duplicate PROGRAM.439 character: {char!r}")
            token_to_char[token] = char
            if char:
                char_to_token[char] = token
    expected = set(range(FONT_COUNT))
    if set(token_to_char) != expected:
        missing = sorted(expected - set(token_to_char))
        raise ValueError(f"PROGRAM.439 proofread map does not cover all glyphs: {missing}")
    return token_to_char, char_to_token


def parse_records(data: bytes) -> list[dict[str, Any]]:
    """Parse only the verified text range, respecting aligned record slots."""
    if len(data) < TEXT_END:
        raise ValueError("PROGRAM.439 is shorter than the verified text range")
    records: list[dict[str, Any]] = []
    cursor = TEXT_START
    while cursor < TEXT_END:
        terminator = data.find(b"\xff\x00", cursor, TEXT_END)
        if terminator < 0:
            raise ValueError(f"PROGRAM.439 record at 0x{cursor:X} has no FF00 terminator")
        slot_end = align4(terminator + 2)
        if slot_end > TEXT_END:
            raise ValueError(f"PROGRAM.439 record at 0x{cursor:X} crosses text boundary")
        padding = data[terminator + 2:slot_end]
        if any(padding):
            raise ValueError(f"PROGRAM.439 record at 0x{cursor:X} has non-zero padding")
        body = data[cursor:terminator]
        records.append({
            "key": len(records),
            "offset": cursor,
            "source_length": len(body),
            "slot_end": slot_end,
            "terminator_offset": terminator,
            "padding_length": len(padding),
            "original_bytes_hex": body.hex(),
            "original_tokens": list(body),
        })
        cursor = slot_end
    if cursor != TEXT_END:
        raise ValueError(f"PROGRAM.439 text table ended at 0x{cursor:X}, expected 0x{TEXT_END:X}")
    if len(records) != EXPECTED_RECORD_COUNT:
        raise ValueError(
            f"PROGRAM.439 record count changed: expected {EXPECTED_RECORD_COUNT}, "
            f"got {len(records)}"
        )
    return records


def decode_text(tokens: list[int], token_to_char: dict[int, str]) -> str:
    result: list[str] = []
    for token in tokens:
        if token == CONTROL_TOKEN:
            result.append("<0xFF>")
        elif token_to_char.get(token):
            result.append(token_to_char[token])
        else:
            result.append(f"<0x{token:02X}>")
    return "".join(result)


def extract_catalog(source: Path, proofread_map: Path) -> dict[str, Any]:
    data = source.read_bytes()
    token_to_char, _ = load_proofread_map(proofread_map, data)
    records = parse_records(data)
    for record in records:
        record["text"] = decode_text(record["original_tokens"], token_to_char)
        record["controls"] = [
            token for token in record["original_tokens"] if token == CONTROL_TOKEN
        ]
        record["padding_hex"] = "00" * int(record["padding_length"])
    return {
        "format": "dark-savior-program439-text-catalog-v1",
        "source": str(source),
        "source_sha256": sha256(data),
        "text_start": f"0x{TEXT_START:X}",
        "text_end": f"0x{TEXT_END:X}",
        "record_count": len(records),
        "terminator": "FF 00",
        "alignment": 4,
        "font": {
            "offset": f"0x{FONT_OFFSET:X}",
            "bytes": FONT_COUNT * BYTES_PER_GLYPH,
            "format": "16x16 4bpp row-major, high nibble first",
        },
        "entries": records,
    }


def text_candidate(catalog: dict[str, Any]) -> str:
    lines = [
        f"[{int(item['key']):04d}] @0x{int(item['offset']):05X} "
        f"len={int(item['source_length'])} | {item['text']}"
        for item in catalog.get("entries", [])
    ]
    return "\n".join(lines) + ("\n" if lines else "")


def _parse_translation(path: Path) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE_RE.match(raw)
        if not match:
            raise ValueError(f"{path}:{line_number}: invalid PROGRAM.439 translation line")
        columns = match.group(4).split("|", 1)
        key = int(match.group(1))
        if key in result:
            raise ValueError(f"{path}:{line_number}: duplicate selector {key}")
        result[key] = {
            "line": line_number,
            "offset": int(match.group(2), 16),
            "length": int(match.group(3)),
            "source": columns[0],
            "target": columns[1] if len(columns) == 2 else None,
        }
    return result


def _tokenize(text: str, char_to_token: dict[str, int], assignments: dict[str, int]
              ) -> list[int]:
    tokens: list[int] = []
    cursor = 0
    while cursor < len(text):
        if text[cursor] == "<":
            marker = TOKEN_MARKER_RE.match(text, cursor)
            if marker is None:
                raise ValueError(f"invalid PROGRAM.439 token marker near {text[cursor:]!r}")
            token = int(marker.group(1), 16)
            if token > 0xFF:
                raise ValueError(f"PROGRAM.439 token marker is outside byte range: {token}")
            tokens.append(token)
            cursor = marker.end()
            continue
        char = text[cursor]
        token = char_to_token.get(char)
        if token is None:
            token = assignments.get(char)
            if token is None:
                raise ValueError(f"PROGRAM.439 has no glyph slot for {char!r}")
        tokens.append(token)
        cursor += 1
    return tokens


def _literal_characters(text: str) -> list[str]:
    """Return prose characters while skipping byte markers as a unit."""
    result: list[str] = []
    cursor = 0
    while cursor < len(text):
        if text[cursor] == "<":
            marker = TOKEN_MARKER_RE.match(text, cursor)
            if marker is None:
                raise ValueError(f"invalid PROGRAM.439 token marker near {text[cursor:]!r}")
            cursor = marker.end()
            continue
        result.append(text[cursor])
        cursor += 1
    return result


def render_glyph(char: str, font_path: Path, font_size: int, threshold: int,
                 baseline_y: int) -> bytes:
    font = ImageFont.truetype(str(font_path), font_size)
    canvas = Image.new("L", (GLYPH_WIDTH, GLYPH_HEIGHT), 0)
    draw = ImageDraw.Draw(canvas)
    origin_x = 0
    origin_y = baseline_y
    bbox = draw.textbbox((origin_x, origin_y), char, font=font, anchor="ls")
    if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise ValueError(f"font has no drawable glyph for {char!r}")
    # Keep the configured baseline for normal glyphs, but make the smallest
    # translation needed for a newly rendered glyph to fit its fixed cell.
    if bbox[0] < 0:
        origin_x -= bbox[0]
    if bbox[2] > GLYPH_WIDTH:
        origin_x -= bbox[2] - GLYPH_WIDTH
    if bbox[1] < 0:
        origin_y -= bbox[1]
    if bbox[3] > GLYPH_HEIGHT:
        origin_y -= bbox[3] - GLYPH_HEIGHT
    bbox = draw.textbbox((origin_x, origin_y), char, font=font, anchor="ls")
    if bbox[0] < 0 or bbox[2] > GLYPH_WIDTH or bbox[1] < 0 or bbox[3] > GLYPH_HEIGHT:
        raise ValueError(f"PROGRAM.439 glyph {char!r} does not fit 16x16: bbox={bbox}")
    draw.text((origin_x, origin_y), char, font=font, fill=255, anchor="ls")
    pixels = list(canvas.getdata())
    packed = bytearray(BYTES_PER_GLYPH)
    for index, alpha in enumerate(pixels):
        value = OPAQUE_INDEX if alpha >= threshold else 0
        byte_offset = index // 2
        if index % 2 == 0:
            packed[byte_offset] = value << 4
        else:
            packed[byte_offset] |= value
    return bytes(packed)


def _target_characters(records: list[dict[str, Any]], translations: dict[int, dict[str, Any]],
                       token_to_char: dict[int, str]) -> set[str]:
    required: set[str] = set()
    for record in records:
        item = translations[record["key"]]
        text = item["target"] if item["target"] else decode_text(record["original_tokens"], token_to_char)
        required.update(_literal_characters(text))
    return required


def rebuild(source: Path, output: Path, translation: Path, proofread_map: Path,
            font_path: Path | None = None, font_size: int = 16,
            threshold: int = 128, baseline_y: int = 13,
            assignments_output: Path | None = None,
            map_output: Path | None = None) -> dict[str, Any]:
    original = source.read_bytes()
    token_to_char, char_to_token = load_proofread_map(proofread_map, original)
    records = parse_records(original)
    translations = _parse_translation(translation)
    if set(translations) != set(range(len(records))):
        raise ValueError(
            f"PROGRAM.439 translation selectors must be 0..{len(records) - 1}"
        )
    for record in records:
        item = translations[record["key"]]
        if item["offset"] != record["offset"] or item["length"] != record["source_length"]:
            raise ValueError(
                f"selector {record['key']:04d} metadata does not match source"
            )
        expected_source = decode_text(record["original_tokens"], token_to_char)
        if item["source"] != expected_source:
            raise ValueError(
                f"selector {record['key']:04d} source text does not match glyph map: "
                f"{item['source']!r} != {expected_source!r}"
            )

    required = _target_characters(records, translations, token_to_char)
    marker_values = {
        int(match.group(1), 16)
        for item in translations.values()
        for match in TOKEN_MARKER_RE.finditer(item["target"] or "")
    }
    preserved_tokens = {
        token for token, char in token_to_char.items()
        if char in PRESERVE_CHARACTERS
    }
    available = [
        token for token in range(FONT_COUNT)
        if token != 0 and token not in marker_values and token not in preserved_tokens and (
            not token_to_char[token] or token_to_char[token] not in required
        )
    ]
    assignments: dict[str, int] = {}
    for item in translations.values():
        target = item["target"]
        if not target:
            continue
        for char in _literal_characters(target):
            if char in char_to_token or char in assignments:
                continue
            if not available:
                raise ValueError(f"PROGRAM.439 glyph slots exhausted while assigning {char!r}")
            assignments[char] = available.pop(0)

    # Existing CJK slots are reused by the translated text, but their original
    # bitmap would otherwise keep the old font style. Redraw only literal
    # target characters so a source-only rebuild remains byte-identical.
    redraw_chars = set(assignments)
    for item in translations.values():
        if not item["target"]:
            continue
        redraw_chars.update(
            char
            for char in _literal_characters(item["target"])
            if char not in PRESERVE_CHARACTERS
            and is_cjk_ideograph(char)
            and char in char_to_token
        )

    result = bytearray(original)
    compiled: list[dict[str, Any]] = []
    effective_map = dict(token_to_char)
    effective_map.update({token: char for char, token in assignments.items()})
    padding_token = char_to_token.get(PADDING_CHARACTER)
    if padding_token is None:
        raise ValueError(
            "PROGRAM.439 proofread map must define a space glyph for fixed-slot padding"
        )
    for record in records:
        item = translations[record["key"]]
        target = item["target"]
        target_tokens = (
            record["original_tokens"] if not target
            else _tokenize(target, char_to_token, assignments)
        )
        if b"\xff\x00" in bytes(target_tokens):
            raise ValueError(
                f"selector {record['key']:04d} target contains reserved FF00 "
                "record terminator sequence"
            )
        source_controls = [t for t in record["original_tokens"] if t == CONTROL_TOKEN]
        target_controls = [t for t in target_tokens if t == CONTROL_TOKEN]
        if source_controls != target_controls:
            raise ValueError(
                f"selector {record['key']:04d} must preserve <0xFF> controls"
            )
        source_length = int(record["source_length"])
        start = int(record["offset"])
        end = int(record["slot_end"])
        # Keep every original control boundary, not only the final FF00.
        # The renderer treats standalone FF as a fixed text segment boundary;
        # moving one shifts the bytes displayed after it.
        source_control_positions = [
            index for index, token in enumerate(record["original_tokens"])
            if token == CONTROL_TOKEN
        ]
        source_boundaries = [-1] + source_control_positions + [source_length]
        source_segment_lengths = [
            right - left - 1
            for left, right in zip(source_boundaries, source_boundaries[1:])
        ]
        target_segments: list[list[int]] = []
        current: list[int] = []
        for token in target_tokens:
            if token == CONTROL_TOKEN:
                target_segments.append(current)
                current = []
            else:
                current.append(token)
        target_segments.append(current)
        if len(target_segments) != len(source_segment_lengths):
            raise ValueError(
                f"selector {record['key']:04d} has mismatched text segments"
            )
        padded_tokens: list[int] = []
        segment_padding_lengths: list[int] = []
        for segment, capacity in zip(target_segments, source_segment_lengths):
            if len(segment) > capacity:
                raise ValueError(
                    f"selector {record['key']:04d} segment has {len(segment)} bytes, "
                    f"original segment capacity is {capacity}"
                )
            padded_tokens.extend(segment)
            padding_length = capacity - len(segment)
            segment_padding_lengths.append(padding_length)
            padded_tokens.extend([padding_token] * padding_length)
            if len(segment_padding_lengths) < len(source_segment_lengths):
                padded_tokens.append(CONTROL_TOKEN)
        if len(padded_tokens) != source_length:
            raise AssertionError(
                f"selector {record['key']:04d} fixed-slot padding has wrong length"
            )
        payload = bytes(padded_tokens) + b"\xff\x00"
        result[start:end] = payload + b"\0" * (end - start - len(payload))
        compiled.append({
            "selector": record["key"],
            "offset": start,
            "length": record["source_length"],
            "slot_capacity": source_length,
            "target_length": len(target_tokens),
            "padding_length": sum(segment_padding_lengths),
            "segment_padding_lengths": segment_padding_lengths,
            "changed": target_tokens != record["original_tokens"],
        })

    rendered: list[dict[str, Any]] = []
    redrawn: list[dict[str, Any]] = []
    if redraw_chars:
        if font_path is None or not font_path.is_file():
            raise FileNotFoundError(
                "PROGRAM.439 font is required for new or redrawn glyphs"
            )
        effective_char_to_token = dict(char_to_token)
        effective_char_to_token.update(assignments)
        for char in sorted(redraw_chars, key=lambda value: effective_char_to_token[value]):
            token = effective_char_to_token[char]
            start = FONT_OFFSET + token * BYTES_PER_GLYPH
            result[start:start + BYTES_PER_GLYPH] = render_glyph(
                char, font_path, font_size, threshold, baseline_y
            )
            item = {"char": char, "token": f"0x{token:02X}"}
            rendered.append(item)
            if char not in assignments:
                redrawn.append(item)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result)
    if assignments_output is not None:
        assignments_output.parent.mkdir(parents=True, exist_ok=True)
        with assignments_output.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["char", "token"])
            for char, token in assignments.items():
                writer.writerow([char, f"0x{token:02X}"])
    if map_output is not None:
        map_output.parent.mkdir(parents=True, exist_ok=True)
        with map_output.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["token", "char"])
            for token in range(FONT_COUNT):
                writer.writerow([f"0x{token:02X}", effective_map.get(token, "")])
    return {
        "format": "dark-savior-program439-rebuild-v1",
        "source": str(source),
        "output": str(output),
        "translation": str(translation),
        "proofread_map": str(proofread_map),
        "source_sha256": sha256(original),
        "output_sha256": sha256(bytes(result)),
        "record_count": len(records),
        "changed_entries": sum(item["changed"] for item in compiled),
        "new_assignments": {char: f"0x{token:02X}" for char, token in assignments.items()},
        "rendered_glyphs": rendered,
        "redrawn_glyphs": redrawn,
        "preserved_characters": sorted(PRESERVE_CHARACTERS),
        "preserved_tokens": {
            char: f"0x{token:02X}"
            for token, char in token_to_char.items()
            if char in PRESERVE_CHARACTERS
        },
        "compiled_records": compiled,
        "assignments_output": str(assignments_output) if assignments_output else None,
        "map_output": str(map_output) if map_output else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--proofread-map", type=Path, required=True)
    parser.add_argument("--catalog-output", type=Path)
    parser.add_argument("--text-output", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--translation", type=Path)
    parser.add_argument("--font", type=Path)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--threshold", type=int, default=128)
    parser.add_argument("--baseline-y", type=int, default=13)
    parser.add_argument("--assignments-output", type=Path)
    parser.add_argument("--map-output", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    proofread = args.proofread_map.resolve(strict=True)
    if args.catalog_output or args.text_output:
        catalog = extract_catalog(source, proofread)
        if args.catalog_output:
            args.catalog_output.resolve().parent.mkdir(parents=True, exist_ok=True)
            args.catalog_output.resolve().write_text(
                json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        if args.text_output:
            args.text_output.resolve().parent.mkdir(parents=True, exist_ok=True)
            args.text_output.resolve().write_text(text_candidate(catalog), encoding="utf-8")
    if args.output or args.translation:
        if args.output is None or args.translation is None:
            parser.error("--output and --translation must be provided together")
        report = rebuild(
            source, args.output.resolve(), args.translation.resolve(), proofread,
            args.font.resolve() if args.font else None, args.font_size, args.threshold,
            args.baseline_y,
            args.assignments_output.resolve() if args.assignments_output else None,
            args.map_output.resolve() if args.map_output else None,
        )
        if args.report:
            args.report.resolve().parent.mkdir(parents=True, exist_ok=True)
            args.report.resolve().write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
