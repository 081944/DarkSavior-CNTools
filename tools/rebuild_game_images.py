#!/usr/bin/env python3
"""Lossless, fixed-slot pixel import for scan_game_images v5 packages.

Source resources are re-parsed before import; package offsets are never trusted
as write instructions. Confirmed local 8bpp page palettes support Color555 edits
and transparent-index normalization. Conditional color PNGs remain index-only.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile

from PIL import Image
from extract_static_ui import decode_ring_lzss
from program_image_assets import compress_lzss, decompress_lzss
from rebuild_static_ui_images import ring_compress_optimized, read_png, palette_word

FORMAT = "dark-savior-image-scan-v5"
WRITER = "game-image-pixels-v1"


class ImageImportError(ValueError):
    """A recoverable error tied to one or more edited image resources."""

    def __init__(self, message, identities=()):
        super().__init__(message)
        self.identities = tuple(identities)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def bounded(data, start, size):
    if start < 0 or size < 0 or start + size > len(data):
        raise ValueError(f"invalid storage range: {start:#x}+{size:#x}")
    return data[start:start + size]


def unpack(data, spec):
    start, capacity = spec['offset'], spec['capacity']
    encoded = bounded(data, start, capacity)
    if spec['codec'] == 'raw':
        return encoded
    if spec['codec'] == 'ring-lzss':
        lengths = [int.from_bytes(bounded(data, at, size), 'big') for at, size in spec['length_fields']]
        if not lengths or len(set(lengths)) != 1 or not 0 < lengths[0] <= capacity:
            raise ValueError('inconsistent compressed length fields')
        return decode_ring_lzss(data, start, lengths[0])
    if spec['codec'] == 'distance-lzss':
        raw, end = decompress_lzss(encoded, 0)
        if end > capacity:
            raise ValueError('distance stream exceeds original capacity')
        return raw
    raise ValueError('unsupported codec')


def locations(data, spec):
    """Yield source byte, bit shift, bit count and palette bank per pixel."""
    width, height = spec['dimensions']
    layout = spec['layout']
    offset = spec.get('decoded_offset', 0)
    if layout in ('linear-2bpp', 'linear-4bpp'):
        bits = 2 if layout == 'linear-2bpp' else 4
        per_byte = 8 // bits
        for i in range(width * height):
            yield offset + i // per_byte, (per_byte-1-i % per_byte)*bits, bits, 0
        return
    columns, rows = width // 8, height // 8
    if width % 8 or height % 8:
        raise ValueError('tile image dimensions are not multiples of eight')
    for y in range(height):
        for x in range(width):
            tile = (y // 8) * columns + x // 8
            if layout == 'map':
                entry = int.from_bytes(bounded(data, spec['map_offset'] + tile*2, 2), 'big')
                bits = spec['bpp']
                character, bank = (entry, 0) if bits == 8 else (entry & 4095, entry >> 12)
                if bits == 8 and character & 1:
                    raise ValueError('odd 8bpp character number')
                start = character * 32
            else:
                bits = 4
                bank = spec['tile_banks'][tile]
                number = (x // 8)*rows + y // 8 if spec['order'] == 'column-major' else tile
                start = offset + number * 32
            if bits == 8:
                yield start + (y % 8)*8 + x % 8, 0, 8, bank
            else:
                yield start + (y % 8)*4 + (x % 8)//2, 4 if x % 2 == 0 else 0, 4, bank


def render(data, spec, raw=None):
    raw = unpack(data, spec) if raw is None else raw
    pixels = bytearray()
    for at, shift, bits, bank in locations(data, spec):
        value = bounded(raw, at, 1)[0]
        pixels.append(((value >> shift) & ((1 << bits)-1)) + bank*16)
    return bytes(pixels)


def make_spec(data, item):
    width, height = item['pixel_dimensions']
    spec = {'writer': WRITER, 'dimensions': [width, height], 'bpp': item['bpp'],
            'length_fields': [], 'decoded_offset': 0,
            'palette_entries': len(item['_words']) if '_words' in item else 1 << item['bpp']}
    meta = item.get('reference_metadata')
    if meta is not None:
        if meta.get('source_header') is not None:
            header = meta['source_header']; size = meta.get('header_bytes', 2)
            length = header + size - 2
            spec.update(codec='ring-lzss', offset=header+size,
                        capacity=int.from_bytes(bounded(data, length, 2), 'big'), length_fields=[[length, 2]])
        else:
            spec.update(codec='raw', offset=meta['source_offset'], capacity=meta['source_bytes'])
        family = item['reference_asset_id'].split('/')[0]
        spec.update(layout='linear-2bpp' if item['bpp'] == 2 else 'tiles',
                    decoded_offset=meta.get('decoded_offset', 0),
                    order=meta.get('source_tile_order', 'column-major' if family in ('headers', 'menu') else 'row-major'))
    elif item['family'] == 'tail-index-chain':
        header = item['header_offset']
        spec.update(codec='ring-lzss', offset=header+6, capacity=item['compressed_bytes'],
                    length_fields=[[header+4, 2]], layout='tiles', order='column-major')
    elif item['family'] == 'fixed-slot-4bpp':
        header = item['header_offset']
        spec.update(codec='ring-lzss', offset=header+6,
                    capacity=item['compressed_bytes'],
                    length_fields=[[header+4, 2]], layout='tiles',
                    order='column-major')
    elif item['family'] == 'sprite-container':
        start, end = item['source_ranges'][1]
        spec.update(codec=item['codec'], offset=start, capacity=end-start, layout='linear-4bpp')
    elif item['family'] in ('five-u32', 'six-u32', 'verified-headerless-page'):
        spec.update(codec=item['codec'], offset=item['stream_offset'], capacity=item['compressed_bytes'],
                    layout='map', map_offset=item['map_offset'])
        if item.get('descriptor_offset') is not None:
            spec['length_fields'] = [[item['descriptor_offset']+4, 4]]
    else:
        raise ValueError('no inverse layout implemented')
    if spec['layout'] == 'tiles':
        indices = item['_indices']; banks = []
        for y in range(0, height, 8):
            for x in range(0, width, 8):
                groups = {indices[(y+j)*width+x+i] // 16 for j in range(8) for i in range(8)}
                if len(groups) != 1:
                    raise ValueError('palette bank changes within a tile')
                banks.append(groups.pop())
        spec['tile_banks'] = banks
    raw = unpack(data, spec)
    spec['decoded_bytes'] = len(raw)
    if render(data, spec, raw) != item['_indices']:
        raise ValueError('inverse layout does not reproduce exported indices')
    return spec


def annotate_writeback(data, items):
    for item in items:
        item['importable'] = False
        if item.get('state') != 'decoded':
            item['writeback_reason'] = 'resource is not decoded'
            continue
        if item.get('interpretation') == 'ambiguous-bpp':
            item['writeback_reason'] = 'ambiguous bit depth; preview only'
            continue
        try:
            item['writeback'] = make_spec(data, item)
            item['importable'] = True
            item['edit_contract'] = 'P-mode pixel indices only; preserve dimensions, palette, alpha and tile palette banks; fixed source capacity'
            if local_palette(data, item) is not None:
                item['edit_contract'] = 'P-mode local 8bpp page: editable Color555 palette; one transparent index normalized to zero; fixed source capacity'
        except (ValueError, KeyError, IndexError, struct.error) as error:
            item['writeback_reason'] = str(error)


def alpha(image):
    value = image.info.get('transparency')
    if isinstance(value, int):
        return bytes(0 if i == value else 255 for i in range(256))
    if isinstance(value, bytes):
        return value[:256].ljust(256, b'\xff')
    return b'\xff'*256


def read_edit(path, expected):
    with Image.open(path) as image:
        image.load()
        if image.mode != 'P' or image.size != expected.size:
            raise ValueError(f'keep P mode and original dimensions: {path}')
        if image.getpalette() != expected.getpalette() or alpha(image) != alpha(expected):
            raise ValueError(f'palette/alpha changes are not supported: {path}')
        return image.tobytes()


def local_palette(data, item):
    """Resolve only a re-parsed, direct on-disc page palette, never a preview."""
    resolution = item.get('palette_resolution', {})
    if (item.get('family') not in ('five-u32', 'six-u32', 'verified-headerless-page')
            or item.get('bpp') != 8
            or item.get('transparency', {}).get('mode') != 'index-zero'
            or resolution.get('mode') not in ('descriptor-direct', 'verified-profile')):
        return None
    start = resolution['source_offset']
    words = item.get('_words', [])
    if not words or bounded(data, start, len(words)*2) != b''.join(w.to_bytes(2, 'big') for w in words):
        raise ValueError('local palette does not match source bytes')
    return start, len(words)


def read_page_edit(path, expected, data, item):
    """Legacy Logo contract, with explicit rejection of unrepresentable alpha."""
    start, count = local_palette(data, item)
    with Image.open(path) as image:
        image.load()
        if image.mode != 'P' or image.size != expected.size:
            raise ValueError(f'keep P mode and original dimensions: {path}')
        values = alpha(image)
        if any(value not in (0, 255) for value in values):
            raise ValueError(f'partial alpha is not supported by index-zero pages: {path}')
        transparent = [i for i, value in enumerate(values) if value == 0]
        if image.info.get('transparency') is not None and (len(transparent) != 1 or transparent[0] >= count):
            raise ValueError(f'page requires one transparent palette index inside its palette: {path}')
    pixels, colors = read_png(path, expected.size, count)
    # Only used entries carry editing intent. Keep the Saturn high bit, which
    # is not alpha, and leave unused palette storage alone as the old writer did.
    words = {i: palette_word(int.from_bytes(data[start+i*2:start+i*2+2], 'big'), rgb)
             for i, rgb in colors.items() if i != 0}
    return pixels, words


def write_pixels(data, spec, pixels, changes, identity=None):
    for value, (at, shift, bits, bank) in zip(pixels, locations(data, spec)):
        value -= bank*16
        if not 0 <= value < (1 << bits):
            raise ImageImportError(
                'pixel exceeds bit depth or changes a tile palette bank',
                (identity,) if identity else (),
            )
        key = (at, shift, bits)
        if key in changes and changes[key] != value:
            raise ValueError(f'conflicting shared pixel at decoded byte {at:#x}')
        changes[key] = value


def retile(data, raw, items, edits, compact=False):
    """Exact copy-on-write inside the existing decoded tile capacity.

    Every known map contributes requirements, including unedited maps. No color
    quantization or nearest-tile substitution is allowed when capacity is full.
    """
    bpps = {i['writeback']['bpp'] for i in items}
    if len(bpps) != 1:
        raise ValueError('shared map stream has conflicting bit depths')
    bits = bpps.pop(); tile_size = bits*8
    requested, entries = {}, {}
    for item in items:
        spec = item['writeback']; w, h = spec['dimensions']
        pixels = edits.get(item['id'], item['_indices'])
        for index in range(w*h//64):
            location = spec['map_offset'] + index*2
            entry = int.from_bytes(bounded(data, location, 2), 'big')
            bank = entry >> 12 if bits == 4 else 0
            x, y = index % (w//8)*8, index // (w//8)*8
            tile = bytes(v for row in range(8) for v in pixels[(y+row)*w+x:(y+row)*w+x+8])
            if bits == 4:
                if any(v//16 != bank for v in tile):
                    raise ImageImportError(
                        'map palette bank changes are not supported',
                        tuple(edits),
                    )
                tile = bytes(((tile[j] & 15) << 4) | (tile[j+1] & 15) for j in range(0,64,2))
            if location in requested and requested[location] != tile:
                raise ValueError(f'conflicting shared map entry at {location:#x}')
            requested[location] = tile
            entries[location] = entry
    original = [raw[i:i+tile_size] for i in range(0,len(raw),tile_size)]
    if any(len(tile) != tile_size for tile in original):
        raise ValueError('partial tile in map stream')
    required = set(requested.values())
    if len(required) > len(original):
        raise ImageImportError(
            'decoded tile capacity exceeded: current replacement image needs '
            f'{len(required)} tiles, original slot holds {len(original)} tiles',
            tuple(edits),
        )
    # Reserve one existing copy of every required tile before allocating new
    # tiles, so an edited page cannot destroy a sibling page's original tile.
    assigned = {}
    if not compact:
        for number, tile in enumerate(original):
            if tile in required:
                assigned.setdefault(tile, number)
    free = iter(i for i in range(len(original)) if i not in set(assigned.values()))
    decoded = bytearray(len(raw)) if compact else bytearray(raw)
    for tile in requested.values():
        if tile not in assigned:
            number = next(free)
            assigned[tile] = number
            decoded[number*tile_size:(number+1)*tile_size] = tile
    updates = {}
    for location, tile in requested.items():
        number = assigned[tile]*(tile_size//32)
        if number > (4095 if bits == 4 else 65535):
            raise ImageImportError('tile index exceeds map encoding', tuple(edits))
        updates[location] = number | (entries[location] & 0xF000 if bits == 4 else 0)
    return bytes(decoded), updates


def rebuild_source(data, items, edits, palette_edits=None):
    """Return new bytes and report; all validation happens before file writes."""
    by_id = {i['id']: i for i in items}
    palette_edits = palette_edits or {}
    if len(by_id) != len(items) or (set(edits) | set(palette_edits))-set(by_id):
        raise ValueError('unknown or duplicate resource id')
    for identity, pixels in edits.items():
        item = by_id[identity]
        if not item.get('importable'):
            raise ValueError(f'resource is read-only: {identity}')
        if len(pixels) != len(item['_indices']):
            raise ValueError(f'pixel count mismatch: {identity}')
        if max(pixels,default=0) >= item['writeback']['palette_entries']:
            raise ImageImportError(
                f'pixel exceeds original palette: {identity}', (identity,)
            )
    changed = {k:v for k,v in edits.items() if v != by_id[k]['_indices']}
    palette_updates, palette_owners, palette_changed = {}, {}, set()
    for identity, values in palette_edits.items():
        item = by_id[identity]
        palette = local_palette(data, item)
        if not item.get('importable') or palette is None:
            raise ValueError(f'palette edits are not supported for this resource: {identity}')
        start, count = palette
        for index, word in values.items():
            if not 0 <= index < count or not 0 <= word <= 65535:
                raise ImageImportError(
                    'palette entry exceeds source capacity', (identity,)
                )
            at = start + index*2
            old = int.from_bytes(data[at:at+2], 'big')
            if (word ^ old) & 0x8000:
                raise ImageImportError(
                    'palette edit changes non-color high bit', (identity,)
                )
            if at in palette_updates and palette_updates[at] != word:
                raise ValueError(f'conflicting shared palette entry at {at:#x}: {palette_owners[at]} vs {identity}')
            palette_updates[at] = word
            palette_owners[at] = identity
            if word != old:
                palette_changed.add(identity)
    result = {'status': 'unchanged', 'edited_assets': sorted(set(changed) | palette_changed), 'streams': [],
              'palette_updates': 0, 'palette_affected_assets': [],
              'affected_assets': [], 'write_ranges': [], 'source_sha256': sha(data)}
    if not changed and not palette_changed:
        result['output_sha256'] = sha(data)
        return data, result
    groups = defaultdict(list)
    for item in items:
        if item.get('importable'):
            s = item['writeback']
            groups[(s['codec'],s['offset'],s['capacity'])].append(item)
    patches = {}
    protected = []
    def patch(start, content):
        bounded(data, start, len(content))
        protected.append((start,start+len(content)))
        for at, value in enumerate(content, start):
            if at in patches and patches[at] != value:
                raise ValueError(f'conflicting physical writes at {at:#x}')
            patches[at] = value
    for at, word in palette_updates.items():
        content = word.to_bytes(2, 'big')
        if data[at:at+2] != content:
            # Palette writes must not alias a map, compressed stream or header.
            for item in items:
                spec = item.get('writeback')
                if not spec:
                    continue
                ranges = [(spec['offset'], spec['offset']+spec['capacity'])]
                ranges += [(p, p+n) for p,n in spec['length_fields']]
                if spec['layout'] == 'map':
                    ranges.append((spec['map_offset'], spec['map_offset']+len(item['_indices'])//32))
                descriptor = item.get('descriptor_offset')
                if descriptor is not None:
                    ranges.append((descriptor, descriptor+(24 if item['family']=='six-u32' else 20)))
                if any(a < at+2 and at < b for a,b in ranges):
                    raise ImageImportError(
                        'palette overlaps image storage or descriptors', (identity,)
                    )
            patch(at, content)
            result['palette_updates'] += 1
    for (codec, start, capacity), members in groups.items():
        if not any(i['id'] in changed for i in members):
            continue
        spec = members[0]['writeback']
        if any(i['writeback']['decoded_bytes'] != spec['decoded_bytes'] for i in members):
            raise ValueError('conflicting stream lengths')
        # A second interpretation of overlapping storage must not be silently
        # overwritten, including read-only/ambiguous interpretations.
        member_ids = {i['id'] for i in members}
        for other in items:
            if other['id'] in member_ids:
                continue
            ospec = other.get('writeback')
            ranges = [(ospec['offset'], ospec['offset']+ospec['capacity'])] if ospec else other.get('source_ranges', [])
            if codec != 'raw' and any(a < start+capacity and start < b for a,b in ranges):
                raise ValueError(f'overlapping resource interpretation: {other["id"]}')
        raw = unpack(data, spec)
        maps = [i for i in members if i['writeback']['layout'] == 'map']
        if maps:
            if len(maps) != len(members):
                raise ValueError('mixed mapped and direct access to shared stream')
            # An unchanged PNG supplied by the user does not veto intentional
            # direct aliases, but map siblings are always preserved exactly.
            decoded, updates = retile(data, raw, members, changed)
        else:
            changes = {}
            for item in members:
                if item['id'] in changed:
                    write_pixels(
                        data, item['writeback'], changed[item['id']], changes, item['id']
                    )
            decoded = bytearray(raw)
            for (at, shift, bits), value in changes.items():
                if not 0 <= at < len(decoded):
                    raise ValueError('pixel edit exceeds decoded storage')
                mask = ((1 << bits)-1) << shift
                decoded[at] = (decoded[at] & (255 ^ mask)) | value << shift
            decoded = bytes(decoded)
        if decoded == raw:
            for at, value in (updates.items() if maps else ()):
                if data[at:at+2] != value.to_bytes(2,'big'):
                    patch(at,value.to_bytes(2,'big'))
            result['streams'].append({'offset':start,'codec':codec,'capacity':capacity,
                                      'decoded_bytes':len(decoded),'original_encoding_preserved':True})
            continue
        if codec == 'ring-lzss':
            encoded = ring_compress_optimized(decoded, initial_zero_prefix=True)
            if decode_ring_lzss(encoded,0,len(encoded)) != decoded:
                raise ValueError('ring LZSS roundtrip failed')
        elif codec == 'distance-lzss':
            encoded = compress_lzss(decoded)
            if decompress_lzss(encoded,0)[0] != decoded:
                raise ValueError('distance LZSS roundtrip failed')
        else:
            encoded = decoded
        compacted = False
        if len(encoded) > capacity and maps and codec in ('ring-lzss', 'distance-lzss'):
            # The old Logo importer globally deduplicated tiles in page order.
            # Try that exact layout, including all unedited sibling pages, to
            # avoid wasting compressed space on fragmented or unreferenced tiles.
            candidate, candidate_updates = retile(data, raw, members, changed, compact=True)
            packed = (ring_compress_optimized(candidate, initial_zero_prefix=True)
                      if codec == 'ring-lzss' else compress_lzss(candidate))
            recovered = (decode_ring_lzss(packed, 0, len(packed)) if codec == 'ring-lzss'
                         else decompress_lzss(packed, 0)[0])
            if recovered != candidate:
                raise ValueError('compact tile compression roundtrip failed')
            if len(packed) < len(encoded):
                decoded, encoded, updates = candidate, packed, candidate_updates
                compacted = True
        if len(encoded) > capacity:
            raise ImageImportError(
                f'compressed capacity exceeded at {start:#x}: current replacement '
                f'image size = {len(encoded)} bytes, original slot size = {capacity} '
                'bytes; no output written',
                tuple(i['id'] for i in members if i['id'] in changed or
                      i['id'] in palette_changed),
            )
        patch(start,encoded.ljust(capacity,b'\0'))
        for at, value in (updates.items() if maps else ()):
            if data[at:at+2] != value.to_bytes(2,'big'):
                patch(at,value.to_bytes(2,'big'))
        for item in members:
            for at, size in item['writeback']['length_fields']:
                if len(encoded) >= 1 << (size*8):
                    raise ValueError('compressed length exceeds field capacity')
                patch(at,len(encoded).to_bytes(size,'big'))
        result['streams'].append({'offset':start,'codec':codec,'capacity':capacity,
                                  'encoded_bytes':len(encoded),'decoded_bytes':len(decoded),
                                  'compacted_tiles':compacted})
    rebuilt = bytearray(data)
    for at,value in patches.items():
        rebuilt[at] = value
    rebuilt = bytes(rebuilt)
    for item in items:
        if not item.get('importable'):
            continue
        actual = render(rebuilt,item['writeback'])
        if item['id'] in changed and actual != changed[item['id']]:
            raise ValueError(f're-export differs from edit: {item["id"]}')
        palette = local_palette(data, item)
        color_changed = False
        if palette is not None:
            start, _ = palette
            color_changed = any(data[start+i*2:start+i*2+2] != rebuilt[start+i*2:start+i*2+2]
                                for i in set(actual) if i != 0)
        if color_changed:
            result['palette_affected_assets'].append(item['id'])
        if actual != item['_indices'] or color_changed:
            result['affected_assets'].append(item['id'])
    if len(rebuilt) != len(data):
        raise ValueError('source size changed')
    result.update(status='imported',output_sha256=sha(rebuilt),
                  write_ranges=[list(r) for r in sorted(set(protected))])
    return rebuilt,result


def safe_path(root, relative):
    if not isinstance(relative,str) or not relative or '\\' in relative or ':' in relative:
        raise ValueError(f'invalid relative path: {relative!r}')
    rel = Path(relative)
    target = (root/rel).resolve()
    if rel.is_absolute() or '..' in rel.parts or not target.is_relative_to(root.resolve()):
        raise ValueError(f'path escapes package: {relative}')
    return target


_SKIPPABLE_IMPORT_PREFIXES = (
    'pixel exceeds bit depth or changes a tile palette bank',
    'pixel exceeds original palette:',
    'map palette bank changes are not supported',
    'palette/alpha changes are not supported:',
    'partial alpha is not supported by index-zero pages:',
    'page requires one transparent palette index inside its palette:',
    'palette edits are not supported for this resource:',
    'palette entry exceeds source capacity',
    'palette edit changes non-color high bit',
    'palette overlaps image storage or descriptors',
    'decoded tile capacity exceeded:',
    'tile index exceeds map encoding',
    'compressed capacity exceeded at ',
)


def is_skippable_import_error(error):
    """Return whether an image-specific edit may be skipped safely."""
    return isinstance(error, ImageImportError) or str(error).startswith(
        _SKIPPABLE_IMPORT_PREFIXES
    )


def rebuild_with_skips(data, items, edits, palettes):
    """Rebuild edits, dropping only resources with recoverable image errors."""
    active = set(edits) | set(palettes)
    skipped = []
    while True:
        active_edits = {identity: edits[identity] for identity in active if identity in edits}
        active_palettes = {
            identity: palettes[identity] for identity in active if identity in palettes
        }
        try:
            rebuilt, report = rebuild_source(data, items, active_edits, active_palettes)
            return rebuilt, report, skipped
        except ValueError as error:
            if not is_skippable_import_error(error) or not active:
                raise
            candidates = [
                identity for identity in getattr(error, 'identities', ())
                if identity in active
            ] or sorted(active)
            culprit = None
            for identity in candidates:
                trial = active - {identity}
                trial_edits = {key: edits[key] for key in trial if key in edits}
                trial_palettes = {
                    key: palettes[key] for key in trial if key in palettes
                }
                try:
                    rebuild_source(data, items, trial_edits, trial_palettes)
                except ValueError as trial_error:
                    if not is_skippable_import_error(trial_error):
                        continue
                else:
                    culprit = identity
                    break
            if culprit is None:
                culprit = candidates[0]
            skipped.append({
                'asset': culprit,
                'reason': str(error),
            })
            active.remove(culprit)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def package_records(package):
    package = package.resolve()
    manifest = read_json(package/'manifest.json')
    if manifest.get('format') != FORMAT:
        raise ValueError('re-export with scan_game_images v5 before importing')
    records, sources, paths = [], set(), set()
    for entry in manifest['files']:
        source = entry['source']; safe_path(package,source)
        if source in sources:
            raise ValueError('duplicate source in package')
        sources.add(source)
        report = read_json(safe_path(package,entry['report']))
        if report['source'] != source or report.get('source_sha256') != entry.get('source_sha256'):
            raise ValueError('package source identity mismatch')
        for item in report['resources']:
            if 'preview' not in item:
                continue
            variants = [item] + item.get('consumer_previews',[])
            for variant in variants:
                path = variant['preview']; safe_path(package,path)
                if path in paths:
                    raise ValueError('duplicate PNG path in package')
                paths.add(path)
                records.append((source,report,item,variant))
    return manifest,records,paths


def selected_edits(package, edited):
    manifest,records,known = package_records(package)
    found = {}
    if edited.is_dir():
        for path in edited.rglob('*'):
            if not path.is_file() or path.suffix.lower() != '.png':
                continue
            relative = path.relative_to(edited).as_posix()
            safe_path(edited,relative)
            if relative not in known:
                raise ValueError(f'unknown edited PNG: {relative}')
            found[relative] = path
    return manifest,records,found


def modified_sources(package, edited):
    _, records, found = selected_edits(package,edited)
    return {Path(source) for source,_,_,variant in records if variant['preview'] in found}, {
        'format':'dark-savior-generic-image-import-v1','edited_paths':sorted(found)}


def prepare(package, edited, source, allow_skips=True):
    from scan_game_images import scan_data, preview
    manifest,records,found = selected_edits(package,edited)
    by_source = defaultdict(list)
    for record in records:
        if record[3]['preview'] in found:
            by_source[record[0]].append(record)
    prepared = {}
    for relative, rows in sorted(by_source.items()):
        original = safe_path(source,relative).read_bytes()
        if sha(original) != rows[0][1]['source_sha256']:
            raise ValueError(f'source revision differs from export: {relative}')
        current = scan_data(original,include_native=False)
        canonical = {i['id']:i for i in current['resources']}
        edits, palettes = {}, {}
        skipped = []
        asset_paths = {}
        for _,_,record,variant in rows:
            item = canonical.get(record['id'])
            if item is None or not item.get('importable') or record.get('writeback') != item['writeback']:
                raise ValueError(f'read-only or changed writeback contract: {relative}/{record["id"]}')
            asset_paths[item['id']] = variant['preview']
            expected = preview(item,colors='_words' in item)
            if variant is not record:
                # Alternative colors do not change indices or authorize writing
                # the provider's shared palette. Use the exported view solely
                # as an editing display; canonical indices remain authoritative.
                with Image.open(safe_path(package,variant['preview'])) as view:
                    view.load()
                    if view.mode != 'P' or view.size != expected.size or view.tobytes() != item['_indices']:
                        raise ValueError('conditional preview lost canonical indices')
                    expected = view.copy()
            colors = {}
            try:
                if variant is record and local_palette(original, item) is not None:
                    pixels, colors = read_page_edit(
                        found[variant['preview']], expected, original, item
                    )
                else:
                    pixels = read_edit(found[variant['preview']], expected)
            except ValueError as error:
                if not allow_skips or not is_skippable_import_error(error):
                    raise
                skipped.append({
                    'asset': item['id'],
                    'path': variant['preview'],
                    'reason': str(error),
                })
                print(
                    f'[WARN] Skipped image {relative}/{variant["preview"]}: {error}'
                )
                continue
            if pixels == item['_indices'] and all(item['_words'][i] == w for i,w in colors.items()):
                continue
            if item['id'] in edits and edits[item['id']] != pixels:
                raise ValueError(f'conflicting edits to alternate views: {item["id"]}')
            edits[item['id']] = pixels
            if colors:
                palettes[item['id']] = colors
        if allow_skips:
            rebuilt, report, rebuild_skipped = rebuild_with_skips(
                original, list(canonical.values()), edits, palettes
            )
        else:
            rebuilt = report = None
            rebuilt, report = rebuild_source(
                original, list(canonical.values()), edits, palettes
            )
            rebuild_skipped = []
        for entry in rebuild_skipped:
            entry['path'] = asset_paths.get(entry['asset'], entry['asset'])
            skipped.append(entry)
            print(
                f'[WARN] Skipped image {relative}/{entry["path"]}: {entry["reason"]}'
            )
        report['skipped_assets'] = skipped
        prepared[relative] = original,rebuilt,report
    files = [{'source':name,**v[2]} for name,v in prepared.items()]
    warnings = [
        {'source':file['source'], **asset}
        for file in files
        for asset in file.get('skipped_assets', [])
    ]
    return prepared,{
        'format':'dark-savior-generic-image-import-v1',
        'package':str(package.resolve()),
        'edited':str(edited.resolve()),
        'edited_paths':sorted(found),
        'warnings':warnings,
        'files':files,
    }


def disjoint(*roots):
    resolved = [p.resolve() for p in roots]
    for n,a in enumerate(resolved):
        for b in resolved[n+1:]:
            if a == b or a in b.parents or b in a.parents:
                raise ValueError('source, package, edits and output must not overlap')


def apply(package, edited, source, output):
    """Overlay validated slots into a build tree, preserving unrelated edits."""
    disjoint(package,edited,source,output)
    prepared,report = prepare(package,edited,source)
    pending = {}
    # Preflight every target before mutating any output resource.
    for name,(original,rebuilt,detail) in prepared.items():
        if detail['status'] == 'unchanged':
            continue
        target = safe_path(output,name)
        current = target.read_bytes()
        if len(current) != len(original):
            raise ValueError(f'build changed source size before image import: {name}')
        merged = bytearray(current)
        for start,end in detail['write_ranges']:
            if current[start:end] not in (original[start:end],rebuilt[start:end]):
                raise ValueError(f'image slot conflicts with earlier build changes: {name} {start:#x}..{end:#x}')
            merged[start:end] = rebuilt[start:end]
        pending[target] = bytes(merged)
    # Replace files, rather than writing through possible build-tree hardlinks.
    for target,data in pending.items():
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix='.image-',delete=False) as file:
            temporary = Path(file.name); file.write(data)
        try:
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return report


def verify_tree(package, edited, source, rebuilt_tree, preview_output=None):
    """Re-export through the original validated contracts after recompression.

    A fresh blind scan may lose hash-guarded profiles once lengths/maps change.
    This check uses the export baseline and compares actual rebuilt storage to
    the independently prepared edits, including all known sharing consumers.
    """
    from scan_game_images import scan_data, preview
    disjoint(package,edited,source,rebuilt_tree)
    if preview_output is not None:
        disjoint(package,edited,source,rebuilt_tree,preview_output)
        if preview_output.exists():
            raise ValueError('verification preview output must be new')
    prepared,report = prepare(package,edited,source)
    _, package_items, _ = package_records(package)
    export_paths = {(name,item['id']): item['preview'] for name,_,item,_ in package_items}
    verified = []
    for name,(original,predicted,detail) in prepared.items():
        actual = safe_path(rebuilt_tree,name).read_bytes()
        if len(actual) != len(original):
            raise ValueError(f'rebuilt source size differs: {name}')
        for start,end in detail['write_ranges']:
            if actual[start:end] != predicted[start:end]:
                raise ValueError(f'rebuilt image storage differs from requested edits: {name} {start:#x}')
        items = scan_data(original,include_native=False)['resources']
        checked = 0
        for item in items:
            if not item.get('importable'):
                continue
            pixels = render(actual,item['writeback'])
            if pixels != render(predicted,item['writeback']):
                raise ValueError(f'rebuilt pixels differ from expected: {name}/{item["id"]}')
            palette = local_palette(original, item)
            if palette is not None:
                start, count = palette
                if actual[start:start+count*2] != predicted[start:start+count*2]:
                    raise ValueError(f'rebuilt palette differs from expected: {name}/{item["id"]}')
                item = {**item, '_words': [int.from_bytes(actual[p:p+2], 'big')
                                         for p in range(start, start+count*2, 2)]}
            checked += 1
            if preview_output is not None:
                image = preview({**item,'_indices':pixels},colors='_words' in item)
                path = safe_path(preview_output,export_paths[name,item['id']])
                path.parent.mkdir(parents=True,exist_ok=True)
                image.save(path)
        verified.append({'source':name,'verified_resources':checked,'source_size':len(actual),
                         'actual_sha256':sha(actual),'standalone_result_matches':actual==predicted})
    report['verification'] = verified
    report['verification_basis'] = 'original export contracts; exact rebuilt indices, local palettes and image storage, not runtime scene proof'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package',type=Path,default=Path(__file__).resolve().parents[1]/'work/imageori')
    parser.add_argument('--edited',type=Path,default=Path(__file__).resolve().parents[1]/'work/imageedit')
    parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--output-tree',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--check',action='store_true',help='validate and recompress without writing a resource tree')
    parser.add_argument('--verify-tree',type=Path,help='verify an already rebuilt tree against the requested edits')
    parser.add_argument('--verification-output',type=Path,help='optional re-exported PNGs from --verify-tree')
    args = parser.parse_args()
    try:
        for root in (args.package,args.edited,args.source_root):
            if args.report.resolve().is_relative_to(root.resolve()):
                raise ValueError('report must be outside package, edits and source trees')
        if args.verification_output and not args.verify_tree:
            raise ValueError('--verification-output requires --verify-tree')
        if args.verify_tree:
            if args.check or args.output_tree:
                raise ValueError('--verify-tree cannot be combined with --check or --output-tree')
            report = verify_tree(args.package,args.edited,args.source_root,args.verify_tree,args.verification_output)
        elif args.check:
            disjoint(args.package,args.edited,args.source_root)
            _,report = prepare(args.package,args.edited,args.source_root)
        else:
            if args.output_tree is None:
                raise ValueError('--output-tree is required without --check')
            disjoint(args.package,args.edited,args.source_root,args.output_tree)
            if args.output_tree.exists():
                raise ValueError('output tree must be new')
            # Recompression failures occur before copying a potentially large tree.
            prepared,report = prepare(args.package,args.edited,args.source_root)
            # Disc-extracted files can be read-only. Copy contents into new
            # writable files; never inherit their read-only attribute or links.
            shutil.copytree(args.source_root,args.output_tree,copy_function=shutil.copyfile)
            for name,(_,rebuilt,detail) in prepared.items():
                if detail['status'] != 'unchanged':
                    safe_path(args.output_tree,name).write_bytes(rebuilt)
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'checked_files':len(report['files']),
                          'status_counts':dict(Counter(r['status'] for r in report['files'])),
                          'report':str(args.report.resolve())},ensure_ascii=False,indent=2))
    except (ValueError,OSError,KeyError) as error:
        parser.exit(1,f'{error}\n')


if __name__ == '__main__':
    main()
