"""Read-only family rules for the reviewed resident UI engine.

Reuse the dedicated exporter's decoding rules without invoking its file writer
or importer. Recognition uses code and structural bytes, never a filename.
Only image payloads and source palette words may vary under this profile.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from program004_image_assets import Exporter, expand_2bpp, read_json

CODE_END = 0x16000
CODE_SHA = '5875dbcfb92ca08f4f8a85f9b920ee8db8d1a7ccc1a0d7d4c1f25871663df2eb'
STRUCTURE_SHA = '10499937c8841f5ddff63d1c148be9e0c6e295d9eb66e3db17b378e380fe2a0b'
SOURCE_SIZE = 0x3E000
MUTABLE_KINDS = {'raw-image-payload', '2bpp-image-payload',
                 'compressed-image-payload', 'palette'}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FamilyReader(Exporter):
    """In-memory adapter; inherited methods may only emit through this sink."""

    def __init__(self, data: bytes):
        self.data = data
        self.rules = read_json(Path(__file__).with_name('program004_image_rules.json'))
        self.assets, self.unresolved, self.intervals = [], [], []
        self.streams, self.palettes, self.palette_rules, self.direct_tiles = {}, {}, {}, {}

    def path(self, relative: str) -> Path:
        raise RuntimeError('read-only profile cannot write dedicated exporter files')

    def run(self):
        raise RuntimeError('use read_families, not the dedicated export workflow')

    def emit(self, asset_id, pixels, size, palette_names, metadata,
             alpha='index-zero', state='code-derived'):
        width, height = size
        if len(pixels) != width * height:
            raise ValueError(f'pixel dimensions mismatch: {asset_id}')
        names = ([palette_names] * len(pixels) if isinstance(palette_names, str)
                 else palette_names)
        if len(names) != len(pixels):
            raise ValueError('palette groups do not cover pixels')
        palette_ids = list(dict.fromkeys(names))
        linear = metadata.get('pixel_format') == 'linear-2bpp-MSB-first'
        if linear:
            at, length = metadata['source_offset'], metadata['source_bytes']
            indices = expand_2bpp(self.data[at:at + length], width, height)
            words = [self.palettes[palette_ids[0]][i] for i in metadata['index_map']]
            alpha_values = [0 if i == 0 else 255 for i in metadata['index_map']]
        else:
            groups = {name: n for n, name in enumerate(palette_ids)}
            indices = bytes(groups[name] * 16 + i for name, i in zip(names, pixels))
            words = [w for name in palette_ids for w in self.palettes[name]]
            alpha_values = [0 if i % 16 == 0 else 255 for i in range(len(words))]
        if len(words) > 256:
            raise ValueError('palette exceeds indexed PNG capacity')
        if alpha == 'opaque-base':
            alpha_values = [255] * len(words)
        elif alpha == 'index-15':
            alpha_values = [0 if i % 16 == 15 else 255 for i in range(len(words))]
        if 'source_header' in metadata:
            at = metadata['source_header']
            header_size = metadata.get('header_bytes', 2)
            length = int.from_bytes(self.data[at + header_size - 2:at + header_size], 'big')
            spans = [[at, at + header_size + length]]
        else:
            at = metadata['source_offset']
            spans = [[at, at + metadata['source_bytes']]]
        rules = {name: self.palette_rules[name] for name in palette_ids}
        spans.extend([rule['source_offset'], rule['source_offset'] + 32]
                     for rule in rules.values() if rule['source_offset'] is not None)
        self.assets.append({
            'id': 'resident-' + asset_id.replace('/', '-'),
            'family': 'resident-' + asset_id.split('/')[0], 'state': 'decoded',
            'reference_asset_id': asset_id, 'pixel_dimensions': list(size),
            'indices_sha256': sha(indices), '_indices': indices, '_words': words,
            'bpp': 2 if linear else 4, 'source_ranges': spans,
            'interpretation': 'reviewed-engine-family-profile',
            'binding_state': state, 'reference_metadata': metadata,
            'tile_palette_groups': [groups[names[row * width + column]]
                                   for row in range(0, height, 8)
                                   for column in range(0, width, 8)] if not linear else [],
            'palette_resolution': {'mode': 'reviewed-engine-family-profile',
                'confidence': 'source rules; scene limitations retained',
                'palettes': rules, 'runtime_scene_verified': False},
            'transparency': {'mode': 'explicit-alpha', 'values': alpha_values,
                             'basis': 'reviewed family index map and palette banks'},
            'writeback': {'stream_header': metadata.get('source_header')},
        })

    def read_families(self):
        self.palettes_init()
        self.raw_family()
        self.labels()
        self.direct()
        self.indexed_images()
        self.resident()
        self.tail()
        self.pending()

    def structure_sha(self):
        masked = bytearray(self.data)
        for interval in self.intervals:
            if interval['kind'] in MUTABLE_KINDS:
                start, end = interval['start'], interval['end']
                if start < CODE_END or end > len(masked):
                    raise ValueError('mutable payload overlaps protected code or file boundary')
                masked[start:end] = bytes(end - start)
        return sha(masked)


def read_profile(data: bytes) -> dict | None:
    if len(data) != SOURCE_SIZE or sha(data[:CODE_END]) != CODE_SHA:
        return None
    reader = FamilyReader(data)
    reader.read_families()
    if reader.structure_sha() != STRUCTURE_SHA:
        raise ValueError('resident profile structure changed; retaining generic detectors only')
    # Internal compatibility metadata is not a promise of generic import support.
    for item in reader.assets:
        item.pop('writeback')
    return {'rule': 'reviewed-resident-families-v1',
            'code_sha256': CODE_SHA, 'structure_sha256': STRUCTURE_SHA,
            'recognition': 'code and non-payload bytes; filename independent',
            'resources': reader.assets, 'unresolved': reader.unresolved,
            'palette_policy': 'base/source colors, not all animation or scene states'}
