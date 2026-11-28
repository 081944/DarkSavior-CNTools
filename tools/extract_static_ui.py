#!/usr/bin/env python3
"""Extract confirmed Dark Savior static UI from original disc files.

The title and its menu labels are embedded in 0BOOT.BIN, not PROGRAM files.
Runtime captures are optional verification inputs and never export sources.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

from PIL import Image

from program_image_assets import decompress_lzss


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE = 0x06010000
FORMAT = "dark-savior-static-ui-v3"
BOOT_SHA256 = "4ad9698017c66631c3d6a3d745fd2df68639b223987c93c422457aad3836100d"
MENU_NAMES = ("press", "start", "button", "now-loading", "copyright", "sound-test")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def span(data: bytes, start: int, size: int) -> bytes:
    if start < 0 or size < 0 or start + size > len(data):
        raise ValueError(f"invalid source span: {start:#x}+{size:#x}")
    return data[start:start + size]


def decode_ring_lzss(data: bytes, start: int, size: int) -> bytes:
    """SH-2 bounded LZSS: absolute 4 KiB window positions, LSB-first flags.

    The game initializes positions 0..0xFED to zero, then writes at 0xFEE.
    Reject references to the initial uninitialized tail instead of inventing it.
    A descriptor supplies the compressed length; there is no zero terminator.
    """
    stream = span(data, start, size)
    window = bytearray(4096)
    initialized = bytearray([1] * 0xFEE + [0] * 18)
    write = 0xFEE
    cursor = 0
    output = bytearray()
    while cursor < len(stream):
        flags = stream[cursor]
        cursor += 1
        if cursor == len(stream):
            raise ValueError("LZSS ends with an empty flag group")
        for bit in range(8):
            if cursor == len(stream):
                break
            if flags & (1 << bit):
                values = (stream[cursor],)
                cursor += 1
                position = None
            else:
                low, packed = span(stream, cursor, 2)
                cursor += 2
                position = low | ((packed & 0xF0) << 4)
                values = range((packed & 15) + 3)
            for index in values:
                if position is None:
                    value = index
                else:
                    read = (position + index) & 0xFFF
                    if not initialized[read]:
                        raise ValueError("LZSS refers to uninitialized window bytes")
                    value = window[read]
                output.append(value)
                if len(output) > 0x80000:
                    raise ValueError("LZSS output exceeds VDP2 VRAM capacity")
                window[write] = value
                initialized[write] = 1
                write = (write + 1) & 0xFFF
    if not output or len(output) % 32:
        raise ValueError("decoded stream is not a whole 32-byte character unit")
    return bytes(output)


def palette_rgb(raw: bytes) -> list[int]:
    rgb = []
    for (word,) in struct.iter_unpack(">H", raw):
        # Saturn/Ymir Color555 stores R in bits 0..4, G in 5..9,
        # and B in 10..14.  The high bit is the CRAM control/alpha bit.
        rgb.extend(((word & 31) << 3,
                    ((word >> 5) & 31) << 3,
                    ((word >> 10) & 31) << 3))
    return rgb + [0] * (768 - len(rgb))


def render_page(tiles: bytes, palette: bytes, names: bytes,
                width: int, height: int, bpp: int = 8) -> Image.Image:
    if not (0 < width <= 128 and 0 < height <= 128):
        raise ValueError("invalid tile-map dimensions")
    if len(names) != width * height * 2:
        raise ValueError("tile-map length disagrees with dimensions")
    if bpp not in (4, 8):
        raise ValueError("unsupported pixel depth")
    if bpp == 8 and max(tiles) >= len(palette) // 2:
        raise ValueError("pixel index exceeds palette")
    result = Image.new("P", (width * 8, height * 8))
    result.putpalette(palette_rgb(palette))
    for index, (character,) in enumerate(struct.iter_unpack(">H", names)):
        if bpp == 8 and character & 1:
            raise ValueError("unaligned 8bpp character number")
        if bpp == 4:
            raw = span(tiles, (character & 0xFFF) * 32, 32)
            bank = (character >> 12) * 16
            tile = bytes(bank + value for byte in raw for value in (byte >> 4, byte & 15))
        else:
            tile = span(tiles, character * 32, 64)
        result.paste(Image.frombytes("P", (8, 8), tile),
                     ((index % width) * 8, (index // width) * 8))
    result.info["transparency"] = 0
    return result


def asset(data: bytes, source: str, name: str, descriptor: int | None,
          palette_offset: int, colors: int, stream_offset: int, packed: int,
          map_offset: int, width: int, height: int, tiles: bytes,
          codec: str, map_descriptor: int | None, bpp: int = 8) -> tuple[dict, Image.Image]:
    palette = span(data, palette_offset, colors * 2)
    names = span(data, map_offset, width * height * 2)
    image = render_page(tiles, palette, names, width, height, bpp)
    record = {
        "id": name, "source": source, "source_sha256": sha(data),
        "descriptor_offset": descriptor, "map_descriptor_offset": map_descriptor,
        "palette_offset": palette_offset, "palette_bytes": len(palette),
        "stream_offset": stream_offset, "compressed_bytes": packed,
        "decoded_bytes": len(tiles), "decoded_sha256": sha(tiles),
        "map_offset": map_offset, "map_bytes": len(names),
        "map_dimensions": [width, height], "pixel_dimensions": list(image.size),
        "bpp": bpp, "colors": colors,
        "pixel_format": f"{bpp}bpp indexed, 8x8 tiles; character number uses 32-byte units",
        "palette_format": "big-endian Saturn Color555/BGR555, low five bits red; index 0 transparent",
        "codec": codec,
        "pixel_indices_sha256": sha(image.tobytes()),
        "source_mapping": "confirmed static descriptor and bounded decode",
    }
    return record, image


def image_path(record: dict) -> str:
    """Return the stable source-first path used by imageori/imageedit."""
    source_name = Path(record["source"]).name
    asset_name = Path(record["id"]).name + ".png"
    return f"{source_name}/{asset_name}"


SAVE_BASE = 0x06030000
FONT_OFFSET = 0x227E4
FONT_COUNT = 221
WIDTH_OFFSET = 0x29664
KERN_OFFSET = 0x29744
STRINGS_OFFSET = 0x29800


def save_font_palette(data: bytes) -> bytes:
    # 0x060330B4 copies these six colors to CRAM indices 2..7.
    return b"\0" * 4 + span(data, 0x297E4, 12)


def save_glyph(data: bytes, code: int) -> Image.Image:
    if not 33 <= code < 33 + FONT_COUNT:
        raise ValueError(f"invalid PROGRAM.506 glyph: {code:#x}")
    raw = span(data, FONT_OFFSET + (code - 33) * 128, 128)
    pixels = [0] * 256
    # 0x06032AD8 copies a column at a time, high nibble above low nibble.
    for x in range(16):
        for y in range(16):
            byte = raw[x * 8 + y // 2]
            pixels[y * 16 + x] = (byte >> 4) if y % 2 == 0 else (byte & 15)
    image = Image.new("P", (16, 16))
    image.putpalette(palette_rgb(save_font_palette(data)))
    image.putdata(pixels)
    image.info["transparency"] = 0
    return image


def save_kerning(data: bytes) -> dict[tuple[int, int], int]:
    pairs = {}
    offset = KERN_OFFSET
    while True:
        a, b, c, d = span(data, offset, 4)
        if a & 128:
            return pairs
        left = ((c & 3) << 8) | d
        right = ((b & 15) << 6) | (c >> 2)
        distance = (a << 4) | (b >> 4)
        pairs[left, right] = distance - 2048 if distance & 1024 else distance
        offset += 4


def save_string(data: bytes, codes: list[int], initial_x: int = 0) -> Image.Image:
    pairs = save_kerning(data)
    ordered = []
    accent = None
    # Dakuten/handakuten precede their base in storage, follow it when drawn.
    for code in codes:
        if code in (0x9C, 0x9D):
            accent = code
        else:
            ordered.append(code)
            if accent is not None:
                ordered.append(accent)
            accent = None
    if accent is not None:
        ordered.append(accent)
    canvas = Image.new("P", (1024, 16))
    canvas.putpalette(palette_rgb(save_font_palette(data)))
    cursor = initial_x
    previous = -1
    for code in ordered:
        cursor += pairs.get((previous, code), 0)
        if code == 32:
            cursor += 7
        else:
            glyph = save_glyph(data, code)
            width = data[WIDTH_OFFSET + code - 33]
            if cursor < 0 or cursor + width > canvas.width:
                raise ValueError("string exceeds drawing canvas")
            glyph = glyph.crop((0, 0, width, 16))
            mask = Image.frombytes("L", glyph.size,
                                   bytes(255 if value else 0 for value in glyph.tobytes()))
            canvas.paste(glyph, (cursor, 0), mask)
            cursor += width + 1
        previous = code
    result = canvas.crop((0, 0, max(1, cursor), 16))
    result.info["transparency"] = 0
    return result


def save_load_assets(source: Path, include_text: bool = True) -> list[tuple[dict, Image.Image]]:
    data = (source / "D_SAVIOR/PROGRAM.506").read_bytes()
    assets = []
    for descriptor, name, bpp in ((0x3BBC, "globe", 8),
                                  (0x3BD0, "background", 8),
                                  (0x3BE4, "frame-tiles", 4)):
        colors, size, pal, src, maps = struct.unpack_from(">5I", data, descriptor)
        pal, src, maps = pal - SAVE_BASE, src - SAVE_BASE, maps - SAVE_BASE
        width, height, names = struct.unpack_from(">HHI", data, maps)
        tiles = decode_ring_lzss(data, src, size)
        record, picture = asset(data, "D_SAVIOR/PROGRAM.506", f"save-load/{name}",
                                descriptor, pal, colors, src, size, names - SAVE_BASE,
                                width, height, tiles, "lzss-ring4096-zero-prefix-fee-bounded",
                                maps, bpp)
        if bpp == 4:
            # The game replaces grayscale entries 2..7 in the first two banks.
            palette = bytearray(span(data, pal, colors * 2))
            for bank in (0, 16):
                palette[bank * 2 + 4:bank * 2 + 16] = span(data, 0x297E4, 12)
            picture.putpalette(palette_rgb(palette))
            record["palette_overrides"] = {"source_offset": 0x297E4, "bytes": 12,
                                            "destination_indices": [[2, 7], [18, 23]]}
        assets.append((record, picture))
    if not include_text:
        return assets
    common = {"source": "D_SAVIOR/PROGRAM.506", "source_sha256": sha(data),
              "font_offset": FONT_OFFSET, "font_bytes": FONT_COUNT * 128,
              "glyph_count": FONT_COUNT, "glyph_first_id": 33,
              "width_table_offset": WIDTH_OFFSET, "width_table_bytes": FONT_COUNT,
              "kerning_table_offset": KERN_OFFSET, "palette_offset": 0x297E4,
              "palette_bytes": 12, "palette_indices": [2, 7],
              "pixel_format": "4bpp, 16x16 column-major glyphs, 128 bytes each",
              "codec": "uncompressed-font-and-string-composition",
              "source_mapping": "PROGRAM.506 draw routines 0x06033DE0/0x06032AD8"}
    atlas = Image.new("P", (16 * 16, 14 * 16))
    atlas.putpalette(palette_rgb(save_font_palette(data)))
    for index in range(FONT_COUNT):
        atlas.paste(save_glyph(data, index + 33), (index % 16 * 16, index // 16 * 16))
    record = dict(common, id="save-load/font-atlas",
                  original_png="original/save-load/font-atlas.png",
                  pixel_dimensions=list(atlas.size), pixel_indices_sha256=sha(atlas.tobytes()))
    assets.append((record, atlas))
    offset = STRINGS_OFFSET
    index = 0
    while True:
        length = struct.unpack(">H", span(data, offset, 2))[0]
        if length == 0xFFFF:
            break
        if length % 2 or length > 256:
            raise ValueError("invalid save/load string length")
        codes = [v[0] for v in struct.iter_unpack(">H", span(data, offset + 2, length))]
        if span(data, offset + 2 + length, 2) != b"\0\0":
            raise ValueError("save/load string lacks terminator")
        # 0x06032C0C adds three blank columns for these button labels.
        initial = 3 if index in (3, 4, 14, 15) else 0
        picture = save_string(data, codes, initial)
        name = f"save-load/text/{index:02d}"
        record = dict(common, id=name, original_png=f"original/{name}.png",
                      string_index=index, string_offset=offset, string_bytes=length + 4,
                      character_ids=codes, initial_x=initial, pixel_dimensions=list(picture.size),
                      pixel_indices_sha256=sha(picture.tobytes()))
        assets.append((record, picture))
        offset += (length & 0xFFFE) + 4
        index += 1
    return assets


def save_load_text_exports(source: Path) -> tuple[dict, list[dict], str]:
    """Export PROGRAM.506 font/string data as catalogs, not image assets."""
    data = (source / "D_SAVIOR/PROGRAM.506").read_bytes()
    glyphs = []
    for code in range(33, 33 + FONT_COUNT):
        offset = FONT_OFFSET + (code - 33) * 128
        raw = span(data, offset, 128)
        glyphs.append({
            "character_id": code,
            "file_offset": offset,
            "bytes": len(raw),
            "width": data[WIDTH_OFFSET + code - 33],
            "sha256": sha(raw),
            "pixels_hex": raw.hex(),
        })
    kerning = [
        {"left_id": left, "right_id": right, "adjust": distance}
        for (left, right), distance in sorted(save_kerning(data).items())
    ]
    font = {
        "format": "dark-savior-program506-font-v1",
        "source": "D_SAVIOR/PROGRAM.506",
        "source_sha256": sha(data),
        "glyph_offset": FONT_OFFSET,
        "glyph_bytes": FONT_COUNT * 128,
        "glyph_count": FONT_COUNT,
        "glyph_first_id": 33,
        "glyph_layout": "16x16 4bpp, column-major; high nibble precedes low nibble",
        "width_table_offset": WIDTH_OFFSET,
        "width_table_bytes": FONT_COUNT,
        "kerning_table_offset": KERN_OFFSET,
        "palette_offset": 0x297E4,
        "palette_bytes": 12,
        "palette_hex": span(data, 0x297E4, 12).hex(),
        "glyphs": glyphs,
        "kerning": kerning,
    }
    strings = []
    offset = STRINGS_OFFSET
    index = 0
    lines = [
        "# PROGRAM.506 save/load string catalog",
        "# [selector] @0xFILE_OFFSET len=BYTES | PROGRAM.506 glyph tokens",
    ]
    while True:
        length = struct.unpack(">H", span(data, offset, 2))[0]
        if length == 0xFFFF:
            break
        if length % 2 or length > 256:
            raise ValueError("invalid save/load string length")
        raw = span(data, offset + 2, length)
        if span(data, offset + 2 + length, 2) != b"\0\0":
            raise ValueError("save/load string lacks terminator")
        ids = [item[0] for item in struct.iter_unpack(">H", raw)]
        initial_x = 3 if index in (3, 4, 14, 15) else 0
        strings.append({
            "index": index,
            "file_offset": offset,
            "length": length,
            "record_bytes": length + 4,
            "character_ids": ids,
            "initial_x": initial_x,
            "source_mapping": "PROGRAM.506 string table and draw routine",
        })
        token_text = "".join(f"<0x{value:02X}>" for value in ids)
        lines.append(f"[{index:04d}] @0x{offset:05X} len={length} | {token_text}")
        offset += (length & 0xFFFE) + 4
        index += 1
    return font, strings, "\n".join(lines) + "\n"


def descriptor_asset(source: Path, relative_source: str, descriptor: int,
                     name: str, base: int, bpp: int) -> tuple[dict, Image.Image]:
    """Extract a descriptor-backed indexed page with its own map and palette."""
    data = (source / relative_source).read_bytes()
    colors, packed, palette, stream, maps = struct.unpack_from(">5I", data, descriptor)
    palette -= base
    stream -= base
    maps -= base
    width, height, names = struct.unpack_from(">HHI", data, maps)
    tiles = decode_ring_lzss(data, stream, packed)
    if bpp == 8 and (len(tiles) % 64 or max(tiles) >= colors):
        raise ValueError(f"{relative_source} descriptor {descriptor:#x} is not a valid 8bpp page")
    record, picture = asset(
        data, relative_source, name, descriptor, palette, colors, stream, packed,
        names - base, width, height, tiles,
        "lzss-ring4096-zero-prefix-fee-bounded", maps, bpp,
    )
    record["module_base"] = base
    record["descriptor_format"] = "five big-endian u32 fields: colors, packed bytes, palette, stream, map"
    return record, picture


def _manifest_path(path: Path, output: Path) -> str:
    """Prefer project-relative paths for sidecars outside the image tree."""
    try:
        return str(path.relative_to(output)).replace("\\", "/")
    except ValueError:
        try:
            return str(path.resolve().relative_to(Path.cwd().resolve())).replace("\\", "/")
        except ValueError:
            return str(path.resolve()).replace("\\", "/")


def extract(source: Path, output: Path, font_output: Path | None = None,
            text_output: Path | None = None) -> None:
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"output must be new or empty: {output}")
    boot = (source / "0BOOT.BIN").read_bytes()
    if sha(boot) != BOOT_SHA256:
        raise ValueError("0BOOT.BIN differs from the verified Japanese revision")
    assets: list[tuple[dict, Image.Image]] = []
    banks = ((0x2104, "title/logo", 1),
             (0x2118, "title/background", 1),
             (0x212C, "brand/climax", 1),
             (0x2140, "title", 6))
    for offset, label, count in banks:
        colors, size, pal, src, maps = struct.unpack_from(">5I", boot, offset)
        pal, src, maps = pal - BASE, src - BASE, maps - BASE
        tiles = decode_ring_lzss(boot, src, size)
        for index in range(count):
            table = maps + index * 8
            width, height, names = struct.unpack_from(">HHI", boot, table)
            name = label if count == 1 else f"title/{MENU_NAMES[index]}"
            assets.append(asset(boot, "0BOOT.BIN", name, offset, pal, colors,
                                src, size, names - BASE, width, height, tiles,
                                "lzss-ring4096-zero-prefix-fee-bounded", table))
    # Smaller embedded logo used by a separate display module.
    small = (source / "D_SAVIOR/PROGRAM.450").read_bytes()
    colors, size, dims, pal, src, names = struct.unpack_from(">6I", small, 0x1A8)
    pal, src, names = pal - 0x260000, src - 0x260000, names - 0x260000
    tiles = decode_ring_lzss(small, src, size)
    assets.append(asset(small, "D_SAVIOR/PROGRAM.450", "title/logo-small", 0x1A8,
                        pal, colors, src, size, names, dims >> 16, dims & 0xFFFF,
                        tiles, "lzss-ring4096-zero-prefix-fee-bounded", None))
    game_over = (source / "D_SAVIOR/PROGRAM.338").read_bytes()
    tiles, end = decompress_lzss(game_over, 0xF40)
    if end != len(game_over) or len(tiles) != 0x7580:
        raise ValueError("PROGRAM.338 no longer matches its verified layout")
    assets.append(asset(game_over, "D_SAVIOR/PROGRAM.338", "game-over/page", None,
                        0, 32, 0xF40, end - 0xF40, 0x40, 64, 30, tiles,
                        "lzss-distance4096-zero-terminator", None))
    # Alternate game-over page.  Its 207-color palette and 64-byte tiles make
    # this an 8bpp page even though the map entries use Saturn 32-byte units.
    assets.append(descriptor_asset(
        source, "D_SAVIOR/PROGRAM.496", 0xAA0, "game-over/page-496",
        0x06030000, 8,
    ))
    # PROGRAM.506 backgrounds, globe and frame tiles contain no translatable
    # text.  Keep them in the source tree and export only their font/string
    # sidecars below; save_load_assets remains available for verification.
    font_export, string_export, string_text = save_load_text_exports(source)
    # Validate every asset before creating the export.
    output.mkdir(parents=True, exist_ok=True)
    records = []
    for record, image in assets:
        record["path"] = image_path(record)
        target = output / record["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target, transparency=0)
        record["png_sha256"] = sha(target.read_bytes())
        records.append(record)
    # Keep imageori image-only.  PROGRAM.506's text/font catalogs belong to
    # their normal translation inputs, not beside editable PNGs.
    text_dir = (text_output if text_output is not None
                else PROJECT_ROOT / "work/text/program5xx")
    font_dir = (font_output if font_output is not None
                else PROJECT_ROOT / "work/fonts")
    text_dir.mkdir(parents=True, exist_ok=True)
    font_dir.mkdir(parents=True, exist_ok=True)
    font_path = font_dir / "PROGRAM.506.json"
    strings_path = text_dir / "PROGRAM.506.json"
    strings_text_path = text_dir / "PROGRAM.506.txt"
    font_path.write_text(json.dumps(font_export, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    strings_path.write_text(json.dumps({
        "format": "dark-savior-program506-string-catalog-v1",
        "source": "D_SAVIOR/PROGRAM.506",
        "source_sha256": font_export["source_sha256"],
        "string_count": len(string_export),
        "strings": string_export,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    strings_text_path.write_text(string_text, encoding="utf-8")
    for relative_source in sorted({record["source"] for record in records}):
        resource = Path(relative_source).name
        manifest = {"format": FORMAT, "source_root": str(source.resolve()),
                    "source": relative_source, "source_kind": "original-disc-files",
                    "asset_path_base": "imageori",
                    "assets": [record for record in records if record["source"] == relative_source],
                    "runtime_inputs_used_for_export": False,
                    "reproduce": (
                        f'python tools/extract_static_ui.py extract --source "{source}" '
                        '--output work/imageori')}
        (output / resource / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"assets": len(records), "output": str(output.resolve()),
                      "font_exports": [_manifest_path(font_path, output)],
                      "text_exports": [_manifest_path(strings_path, output),
                                       _manifest_path(strings_text_path, output)]}))



def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("extract")
    export.add_argument("--source", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--font-output", type=Path,
                        help="sidecar directory for PROGRAM.506 font data")
    export.add_argument("--text-output", type=Path,
                        help="sidecar directory for PROGRAM.506 text catalogs")
    args = parser.parse_args()
    extract(args.source, args.output, args.font_output, args.text_output)



if __name__ == "__main__":
    main()
