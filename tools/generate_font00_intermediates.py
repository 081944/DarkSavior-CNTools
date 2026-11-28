"""Regenerate the font-00 slot map and build intermediates.

The input text and original font map are read on every invocation.  The
resulting files intentionally overwrite the previous work/fonts intermediates
so later font, codebook, and text builders consume one consistent snapshot.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

import font_routing


FIRST_TOKEN = 0x021
TERMINATOR = 0x30A
DEFAULT_LAST_TOKEN = 0x7FF
TOKEN_MARKER_RE = re.compile(r"<0[xX][0-9A-Fa-f]{1,4}>")
NAME_MARKER_RE = re.compile(
    r"<NAME:0[xX][0-9A-Fa-f]{1,2}:[^<>\r\n]*>"
)
ESCAPED_CONTROL_RE = re.compile(r"\\[nrt]")
SPECIAL_MARKER_RE = re.compile(r"<END>")

RESERVED_RANGES = (
    (0x021, 0x02A, "digits"),
    (0x099, 0x0C2, "symbols-and-letters"),
    (0x1E0, 0x1E0, "special-symbol"),
    (0x2A2, 0x2A5, "kaomoji-and-special-symbols"),
    (0x2FF, 0x302, "kaomoji-and-special-symbols"),
)
REUSABLE_RANGES = (
    (0x02B, 0x098),
    (0x0C3, 0x1DF),
    (0x1E1, 0x2A1),
    (0x2A6, 0x2FE),
    (0x303, 0x309),
)
MANUAL_GLYPH_CANDIDATES = {"·"}
DEFAULT_TRANSLATIONS = (
    "work/translation/program5xx/PROGRAM.507.txt",
    "work/translation/program5xx/PROGRAM.508.txt",
    "work/translation/program5xx/PROGRAM.509.txt",
    "work/translation/program5xx/PROGRAM.517.txt",
    "work/translation/program004-names.txt",
    "work/translation/program004-items.txt",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_int(value: str) -> int:
    return int(value, 0)


def expand_ranges(ranges: tuple[tuple[int, int], ...]) -> list[int]:
    return [token for start, end, *_ in ranges for token in range(start, end + 1)]


def read_glyph_map(path: Path) -> dict[int, str]:
    result: dict[int, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            token_text = (row.get("token") or "").strip()
            char = (row.get("char") or "").rstrip("\t")
            if not token_text:
                continue
            token = parse_int(token_text)
            if FIRST_TOKEN <= token <= 0x7FF and token != TERMINATOR:
                if char and len(char) != 1:
                    raise ValueError(f"glyph map token 0x{token:03X} is not one character")
                result[token] = char
    return result


def is_candidate_character(char: str) -> bool:
    """Return whether a normal text character needs a generated glyph.

    Japanese characters are reported separately, but are allocated through the
    same path as Chinese characters. Control characters are still rejected
    here; whitespace is handled by the caller.
    """
    return unicodedata.category(char)[0] != "C" and char.isprintable()


def is_japanese_character(char: str) -> bool:
    """Return whether ``char`` is kana that needs a deferred Japanese pass."""
    codepoint = ord(char)
    return (0x3040 <= codepoint <= 0x30FF or
            0x31F0 <= codepoint <= 0x31FF or
            0xFF65 <= codepoint <= 0xFF9F)


def read_translation_chars(
    paths: list[Path], base_map: dict[int, str], reserved_tokens: set[int]
) -> tuple[
    Counter[str], dict[str, set[str]], dict[str, int], Counter[str],
    Counter[str], dict[str, set[str]], Counter[str]
]:
    counts: Counter[str] = Counter()
    files: dict[str, set[str]] = {}
    markers: Counter[str] = Counter()
    unhandled: Counter[str] = Counter()
    deferred_japanese: Counter[str] = Counter()
    deferred_files: dict[str, set[str]] = {}
    shared_counts: Counter[str] = Counter()
    reverse_base: dict[str, set[int]] = {}
    for token, char in base_map.items():
        if char:
            reverse_base.setdefault(char, set()).add(token)
    for path in paths:
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if line.lstrip().startswith("#") or "|" not in line:
                continue
            columns = line.split("|", 2)
            if len(columns) >= 2:
                match = re.match(r"^\[(\d+)\]", columns[0].strip())
                source = columns[1].lstrip()
                if (match is not None and
                        not font_routing.translation_record_uses_font00(
                            path, int(match.group(1)), source)):
                    continue
                target = columns[2].lstrip() if len(columns) == 3 else None
                shared_record = (
                    match is not None and
                    target is not None and target != source and
                    font_routing.selector_uses_shared_font(
                        path, int(match.group(1)))
                )
                # A source-only selector line is intentionally an untranslated
                # record. It must remain on the original token stream and
                # must not make its Japanese source characters look like new
                # glyphs needed by the Chinese font build. A line with an
                # explicit, unchanged target is still processed: PROGRAM.004
                # name records use that form to retain their original glyphs.
                if match is not None and target is None:
                    continue
            else:
                shared_record = False
            value = line.split("|", 2)[-1]
            for pattern, label in (
                (TOKEN_MARKER_RE, "token"),
                (NAME_MARKER_RE, "name"),
                (ESCAPED_CONTROL_RE, "escaped-control"),
                (SPECIAL_MARKER_RE, "special"),
            ):
                matches = list(pattern.finditer(value))
                markers[label] += len(matches)
            clean = TOKEN_MARKER_RE.sub("", value)
            clean = NAME_MARKER_RE.sub("", clean)
            clean = ESCAPED_CONTROL_RE.sub("", clean)
            clean = SPECIAL_MARKER_RE.sub("", clean)
            for char in clean:
                if char.isspace() or char in MANUAL_GLYPH_CANDIDATES:
                    if char == " ":
                        markers["space"] += 1
                    elif char in MANUAL_GLYPH_CANDIDATES:
                        counts[char] += 1
                        files.setdefault(char, set()).add(path.name)
                        if shared_record:
                            shared_counts[char] += 1
                    continue
                if char in reverse_base and reverse_base[char] & reserved_tokens:
                    markers["preserved-original"] += 1
                    continue
                if is_japanese_character(char):
                    deferred_japanese[char] += 1
                    deferred_files.setdefault(char, set()).add(path.name)
                if is_candidate_character(char):
                    counts[char] += 1
                    files.setdefault(char, set()).add(path.name)
                    if shared_record:
                        shared_counts[char] += 1
                    continue
                unhandled[char] += 1
    shared_counts = font_routing.collect_shared_translation_counts(paths)
    return (counts, files, dict(markers), unhandled,
            deferred_japanese, deferred_files, shared_counts)


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    root_default = Path(__file__).resolve().parents[1]
    parser.add_argument("--repo-root", type=Path, default=root_default)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--base-map", type=Path)
    parser.add_argument(
        "--previous-map", type=Path, help=argparse.SUPPRESS,
    )
    parser.add_argument("--last-token", type=parse_int, default=DEFAULT_LAST_TOKEN)
    parser.add_argument(
        "--token-order", choices=("unicode", "frequency"), default="unicode",
        help="order generated character assignments by Unicode or usage frequency",
    )
    parser.add_argument("--translation", action="append", type=Path,
                        help="translation input; may be repeated")
    parser.add_argument(
        "--low-token-translation", action="append", type=Path,
        help="translation input whose new glyphs must be allocated below 0x400",
    )
    parser.add_argument(
        "--required-local-character", action="append", default=[],
        help="character that must be assigned below the font-00 terminator",
    )
    args = parser.parse_args()

    root = args.repo_root.resolve()
    output_dir = (args.output_dir or root / "work/fonts").resolve()
    base_map_path = (args.base_map or root / "work/fonts/proofread/font-00/glyphs.csv").resolve()
    translation_paths = [
        (path if path.is_absolute() else root / path).resolve()
        for path in (args.translation or [Path(value) for value in DEFAULT_TRANSLATIONS])
    ]
    translation_paths = list(dict.fromkeys(translation_paths))
    low_token_paths = {
        (path if path.is_absolute() else root / path).resolve().name
        for path in (args.low_token_translation or [])
    }
    if args.last_token < TERMINATOR + 1 or args.last_token > DEFAULT_LAST_TOKEN:
        raise SystemExit("last-token must be in 0x30B..0x7FF")
    for path in [base_map_path, *translation_paths]:
        if not path.is_file():
            raise SystemExit(f"missing input: {path}")

    reserved_tokens = expand_ranges(RESERVED_RANGES)
    reusable_tokens = expand_ranges(REUSABLE_RANGES)
    if len(reserved_tokens) + len(reusable_tokens) != 0x309 - FIRST_TOKEN + 1:
        raise AssertionError("font-00 ranges do not cover 0x021..0x309")
    base_map = read_glyph_map(base_map_path)
    (counts, files, markers, unhandled,
     deferred_japanese, deferred_files, shared_counts) = read_translation_chars(
        translation_paths, base_map, set(reserved_tokens)
    )
    if args.token_order == "frequency":
        candidate_chars = sorted(
            counts, key=lambda char: (-counts[char], ord(char), char)
        )
    else:
        candidate_chars = sorted(counts, key=lambda char: (ord(char), char))

    required_local_chars = {
        char for char in args.required_local_character
        if len(char) == 1 and not char.isspace() and is_candidate_character(char)
    }
    invalid_required_chars = [
        char for char in args.required_local_character if len(char) != 1
    ]
    if invalid_required_chars:
        raise SystemExit(
            "required-local-character values must contain exactly one character"
        )
    for char in sorted(required_local_chars, key=lambda value: (ord(value), value)):
        if char not in counts:
            counts[char] = 0
            files[char] = set()
            candidate_chars.append(char)

    # The PROGRAM.004 name table stores its logical tokens in a separate
    # fixed-width stream. Keep name characters in the original font-00
    # range while dialogue uses the full extension range. The normal frequency
    # allocation runs first; only names that landed in the extension range are
    # swapped with the least-used non-name characters in the low range. This
    # preserves the high-frequency dialogue assignments and keeps the extended
    # codebook tree within the original runtime window.
    priority_chars: set[str] = set()
    if low_token_paths:
        priority_chars = {
            char for char, source_names in files.items()
            if any(Path(source_name).name in low_token_paths
                   for source_name in source_names)
        }
    priority_chars.update(required_local_chars)

    assigned: dict[str, int] = {}
    used_tokens: set[int] = set()
    extension_tokens = list(range(TERMINATOR + 1, args.last_token + 1))
    free_tokens = [token for token in reusable_tokens if token not in used_tokens]
    free_tokens += [token for token in extension_tokens if token not in used_tokens]
    shared_candidates = sorted(
        shared_counts, key=lambda char: (-shared_counts[char], ord(char), char)
    )
    shared_assignments: dict[str, int] = {}
    for index, char in enumerate(shared_candidates):
        token = font_routing.SHARED_TOKEN_FIRST + index
        if token > args.last_token or token == TERMINATOR:
            raise SystemExit(
                "font-00 shared token range exhausted: "
                f"{len(shared_candidates)} shared characters"
            )
        shared_assignments[char] = token
        assigned[char] = token
        used_tokens.add(token)
    free_tokens = [token for token in free_tokens if token not in used_tokens]
    for char in candidate_chars:
        if char in shared_assignments:
            continue
        if not free_tokens:
            raise SystemExit(
                f"font-00 token capacity exhausted: {len(candidate_chars)} candidates"
            )
        token = free_tokens.pop(0)
        assigned[char] = token
        used_tokens.add(token)

    if priority_chars:
        low_chars = [
            char for char in candidate_chars
            if char not in shared_assignments and
            assigned[char] in reusable_tokens
        ]
        extension_priority_chars = [
            char for char in candidate_chars
            if char not in shared_assignments and
            char in priority_chars and assigned[char] not in reusable_tokens
        ]
        swap_chars = [
            char for char in reversed(low_chars) if char not in priority_chars
        ]
        if len(extension_priority_chars) > len(swap_chars):
            raise SystemExit(
                "low-token translation characters exceed the shared name-table "
                f"capacity: {len(priority_chars)} > {len(reusable_tokens)}"
            )
        for priority_char, displaced_char in zip(
                extension_priority_chars, swap_chars):
            assigned[priority_char], assigned[displaced_char] = (
                assigned[displaced_char], assigned[priority_char]
            )

    effective_map = {
        token: base_map.get(token, "")
        for token in range(FIRST_TOKEN, args.last_token + 1)
        if token != TERMINATOR
    }
    for token in reusable_tokens:
        effective_map[token] = ""
    for char, token in assigned.items():
        effective_map[token] = char

    output_dir.mkdir(parents=True, exist_ok=True)
    input_hashes = {str(path): sha256(path) for path in [base_map_path, *translation_paths]}
    inventory = {
        "format": "dark-savior-font00-inventory-v1",
        "font": "font-00",
        "input_hashes": input_hashes,
        "translation_files": [str(path) for path in translation_paths],
        "candidate_count": len(candidate_chars),
        "shared_candidate_count": len(shared_candidates),
        "shared_assignments": {
            char: f"0x{token:03X}"
            for char, token in shared_assignments.items()
        },
        "token_order": args.token_order,
        "candidates": [
            {"char": char, "codepoint": f"U+{ord(char):04X}",
             "count": counts[char], "files": sorted(files[char])}
            for char in candidate_chars
        ],
        "markers": markers,
        "japanese_characters": [
            {
                "char": char,
                "codepoint": f"U+{ord(char):04X}",
                "count": deferred_japanese[char],
                "files": sorted(deferred_files[char]),
                "mapped_tokens": [
                    f"0x{token:03X}"
                    for token, mapped_char in sorted(base_map.items())
                    if mapped_char == char and token != TERMINATOR
                ],
                "status": "processed-as-candidate",
            }
            for char in sorted(deferred_japanese, key=lambda value: ord(value))
        ],
        "unhandled_characters": [
            {"char": char, "codepoint": f"U+{ord(char):04X}", "count": count}
            for char, count in sorted(unhandled.items(), key=lambda item: ord(item[0]))
        ],
    }
    reserved = {
        "format": "dark-savior-font00-reserved-v1",
        "font": "font-00",
        "ranges": [
            {"start": f"0x{start:03X}", "end": f"0x{end:03X}", "reason": reason}
            for start, end, reason in RESERVED_RANGES
        ],
        "tokens": [
            {"token": f"0x{token:03X}", "original_char": base_map.get(token, "")}
            for token in reserved_tokens
        ],
        "terminator": f"0x{TERMINATOR:03X}",
        "input_hashes": input_hashes,
    }
    codebook_input = {
        "format": "dark-savior-font00-codebook-input-v1",
        "font": "font-00",
        "last_token": f"0x{args.last_token:03X}",
        "token_order": args.token_order,
        "candidate_count": len(candidate_chars),
        "reusable_capacity": len(reusable_tokens),
        "extension_count": sum(token > 0x309 for token in assigned.values()),
        "reserved_tokens": [f"0x{token:03X}" for token in reserved_tokens],
        "assigned_tokens": {char: f"0x{token:03X}" for char, token in assigned.items()},
        "input_hashes": input_hashes,
    }
    (output_dir / "translation-inventory.json").write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    stale_deferred_report = output_dir / "deferred-japanese.csv"
    if stale_deferred_report.exists():
        stale_deferred_report.unlink()
    write_csv(
        output_dir / "japanese-character-report.csv",
        ["char", "codepoint", "count", "files", "mapped_tokens", "status"],
        [
            [
                char,
                f"U+{ord(char):04X}",
                str(deferred_japanese[char]),
                ";".join(sorted(deferred_files[char])),
                ";".join(
                    f"0x{token:03X}"
                    for token, mapped_char in sorted(base_map.items())
                    if mapped_char == char and token != TERMINATOR
                ),
                "processed-as-candidate",
            ]
            for char in sorted(deferred_japanese, key=lambda value: ord(value))
        ],
    )
    if unhandled:
        details = ", ".join(
            f"{char!r} x{count}" for char, count in sorted(unhandled.items())
        )
        for name in (
            "reserved-glyphs.json",
            "effective-glyph-map.csv",
            "font00-assignments.csv",
            "codebook-input.json",
        ):
            stale = output_dir / name
            if stale.exists():
                stale.unlink()
        raise SystemExit(
            "font-00 inventory contains characters outside the current policy: "
            + details
        )
    (output_dir / "reserved-glyphs.json").write_text(
        json.dumps(reserved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "codebook-input.json").write_text(
        json.dumps(codebook_input, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_csv(
        output_dir / "effective-glyph-map.csv",
        ["token", "char"],
        [[f"0x{token:03X}", effective_map[token]]
         for token in sorted(effective_map)],
    )
    write_csv(
        output_dir / "font00-assignments.csv",
        ["char", "token"],
        [[char, f"0x{assigned[char]:03X}"] for char in candidate_chars],
    )
    print(json.dumps({
        "output_dir": str(output_dir),
        "candidate_count": len(candidate_chars),
        "japanese_character_count": len(deferred_japanese),
        "japanese_character_occurrences": sum(deferred_japanese.values()),
        "reusable_capacity": len(reusable_tokens),
        "assigned_count": len(assigned),
        "token_order": args.token_order,
        "reused_slot_assignments": sum(token <= 0x309 for token in assigned.values()),
        "extension_assignments": sum(token > 0x309 for token in assigned.values()),
        "reserved_count": len(reserved_tokens),
        "terminator": f"0x{TERMINATOR:03X}",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
