#!/usr/bin/env python3
"""Export supported text, fonts and images from original disc resources.

Only original catalogs are generated. Existing translations, proofread maps
and image edits are never output targets. Each selected output must be empty.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

import extract_fonts
import extract_static_ui
import rebuild_program004_direct_text as direct_text
import rebuild_program439
import rebuild_program5xx

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('507', '508', '509', '517')


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def export_text(source: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    program004 = source / 'D_SAVIOR/PROGRAM.004'
    data = program004.read_bytes()
    # Keep the established selector boundaries and metadata implementation.
    subprocess.run([
        sys.executable, str(ROOT / 'tools/extract_program004_name_streams.py'),
        '--program004', str(program004),
        '--proofread-map', str(ROOT / 'work/fonts/proofread/font-00/glyphs.csv'),
        '--output', str(output / 'program004-names.json'),
        '--names-text-output', str(output / 'program004-names.txt'),
        '--items-text-output', str(output / 'program004-items.txt'),
    ], check=True, cwd=ROOT)
    for number in MODULES:
        catalog = rebuild_program5xx.extract_catalog(
            source / f'D_SAVIOR/PROGRAM.{number}', data,
            ROOT / 'work/fonts/proofread/font-00/glyphs.csv',
        )
        write_json(output / f'program5xx/PROGRAM.{number}.json', catalog)
        (output / f'program5xx/PROGRAM.{number}.txt').write_text(
            rebuild_program5xx.text_candidate(catalog), encoding='utf-8')
    font, strings, text = extract_static_ui.save_load_text_exports(source)
    write_json(output / 'program5xx/PROGRAM.506.json', {
        'format': 'dark-savior-program506-string-catalog-v1',
        'source': font['source'], 'source_sha256': font['source_sha256'],
        'string_count': len(strings), 'strings': strings,
    })
    (output / 'program5xx/PROGRAM.506.txt').write_text(text, encoding='utf-8')
    lines = ['# PROGRAM.004 fixed font-00 strings; keep offsets and source text.']
    for key, offset, capacity, text, tokens in direct_text.ENTRIES:
        expected = b''.join(t.to_bytes(2, 'big') for t in tokens) + b'\xff\xff'
        if data[offset:offset + len(expected)] != expected:
            raise ValueError(f'unsupported direct text at 0x{offset:X}')
        lines.append(f'[{key}] @0x{offset:05X} len={capacity} | {text}')
    (output / 'program004-direct-text.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    program439 = source / 'D_SAVIOR/PROGRAM.439'
    program439_catalog = rebuild_program439.extract_catalog(
        program439, ROOT / 'work/fonts/proofread/program-439/glyphs.csv'
    )
    write_json(output / 'program439/PROGRAM.439.json', program439_catalog)
    (output / 'program439/PROGRAM.439.txt').write_text(
        rebuild_program439.text_candidate(program439_catalog), encoding='utf-8'
    )


def export_fonts(source: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    data = (source / 'D_SAVIOR/PROGRAM.004').read_bytes()
    results = [extract_fonts.extract_descriptor(data, descriptor, {}, output, 4)
               for descriptor in extract_fonts.read_descriptors(data)]
    write_json(output / 'manifest.json', {
        'source': str(source / 'D_SAVIOR/PROGRAM.004'),
        'base': extract_fonts.BASE, 'descriptor_offset': extract_fonts.DESCRIPTORS,
        'fonts': results,
    })
    font, _, _ = extract_static_ui.save_load_text_exports(source)
    write_json(output / 'PROGRAM.506.json', font)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'work/extracted/original')
    parser.add_argument('--only', choices=('all', 'text', 'fonts', 'images'), default='all')
    parser.add_argument('--text-output', type=Path, default=ROOT / 'work/text')
    parser.add_argument('--font-output', type=Path, default=ROOT / 'work/fonts/original')
    parser.add_argument('--image-output', type=Path, default=ROOT / 'work/imageori')
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    targets = {'text': args.text_output.resolve(), 'fonts': args.font_output.resolve(),
               'images': args.image_output.resolve()}
    selected = targets if args.only == 'all' else {args.only: targets[args.only]}
    protected = [source, ROOT / 'input', ROOT / 'work/translation',
                 ROOT / 'work/imageedit', ROOT / 'work/fonts/proofread']
    # Check every selected destination before starting any export.
    for kind, target in selected.items():
        for other in protected + [p for k, p in selected.items() if k != kind]:
            other = other.resolve()
            if target == other or target in other.parents or other in target.parents:
                parser.error(f'output overlaps source, user inputs or another output: {target}')
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            parser.error(f'output must be new or empty: {target}')
    if 'text' in selected:
        export_text(source, selected['text'])
    if 'fonts' in selected:
        export_fonts(source, selected['fonts'])
    if 'images' in selected:
        subprocess.run([sys.executable, str(ROOT / 'tools/scan_game_images.py'),
                        '--source-root', str(source), '--output', str(selected['images'])],
                       check=True, cwd=ROOT)
    print(json.dumps({'exported': {k: str(v) for k, v in selected.items()}}, indent=2))


if __name__ == '__main__':
    main()
