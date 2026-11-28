#!/usr/bin/env python3
"""Generate the isolated font-01 map used by PROGRAM.004 item records."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import font_routing


# The original font-01 bitmap covers 0x021-0x0FD.  0x0FE is deliberately left
# unused as a conservative gap before the extension tail.
FIRST_TOKEN = 0x021
ORIGINAL_LAST_TOKEN = 0x0FD
SKIPPED_TOKEN = 0x0FE
FIRST_EXTENSION_TOKEN = 0x0FF
PROTECTED_RANGES = (
    (0x021, 0x02A, "digits"),
    (0x099, 0x0C2, "symbols-and-letters"),
)
BYTE_PRESERVED_SELECTORS = frozenset({227})
TOKEN_MARKER_RE = re.compile(r"<0x([0-9A-Fa-f]{1,3})>")
SPECIAL_MARKER_RE = re.compile(r"<END>")
LINE_RE = re.compile(
    r"^\[(\d+)\]\s+@0x([0-9A-Fa-f]+)\s+len=(\d+)\s+\|\s?(.*)$"
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def protected_tokens(base_map: dict[int, str]) -> dict[int, str]:
    result: dict[int, str] = {}
    for start, end, reason in PROTECTED_RANGES:
        del reason
        if start == 0x021:
            result.update({token: str(token - start) for token in range(start, end + 1)})
        else:
            for token in range(start, end + 1):
                char = base_map.get(token)
                if not char:
                    raise SystemExit(
                        f"font-01 protected token 0x{token:03X} has no base glyph"
                    )
                result[token] = char
    return result


def load_base_map(path: Path) -> dict[int, str]:
    """Read the manually checked map, preferring the last duplicate row.

    The current proofread CSV contains one stale duplicate row for 0x063.
    The later row is the one inside font-01's monotonic bitmap range, so
    retaining the last row keeps the generated map deterministic while the
    source CSV can be corrected independently.
    """
    result: dict[int, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            token_text = (row.get("token") or "").strip()
            char = (row.get("char") or "").rstrip("\t")
            if not token_text or len(char) != 1:
                continue
            token = int(token_text, 0)
            if FIRST_TOKEN <= token <= ORIGINAL_LAST_TOKEN:
                result[token] = char
    return result


def parse_translations(path: Path, routed_only: bool = False
                       ) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for line_number, raw in enumerate(
            path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE_RE.match(raw)
        if not match:
            raise ValueError(f"{path}:{line_number}: invalid item catalog line")
        columns = raw.split("|", 2)
        source = columns[1][1:] if columns[1].startswith(" ") else columns[1]
        selector = int(match.group(1))
        if routed_only and not font_routing.translation_record_uses_font01(
                path, selector, source):
            continue
        target = None
        if len(columns) == 3:
            target = columns[2][1:] if columns[2].startswith(" ") else columns[2]
        records.append({
            "selector": selector,
            "file_offset": int(match.group(2), 16),
            "length": int(match.group(3)),
            "source": source,
            "target": target,
            "path": str(path),
        })
    return records


def visible_text(value: str) -> str:
    value = TOKEN_MARKER_RE.sub("", value)
    value = SPECIAL_MARKER_RE.sub("", value)
    return value.replace(r"\n", "").replace(r"\t", "")


def write_csv(path: Path, fields: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(fields)
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    root_default = Path(__file__).resolve().parents[1]
    parser.add_argument("--repo-root", type=Path, default=root_default)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--base-map", type=Path)
    parser.add_argument("--translation", type=Path)
    parser.add_argument("--extra-translation", action="append", type=Path,
                        help="PROGRAM.5xx translations routed to font-01")
    parser.add_argument("--token-order", choices=("unicode", "frequency"),
                        default="frequency")
    args = parser.parse_args()

    root = args.repo_root.resolve()
    output_dir = (args.output_dir or root / "work/fonts").resolve()
    base_map_path = (args.base_map or
                     root / "work/fonts/proofread/font-01/glyphs.csv").resolve()
    translation_path = (args.translation or
                        root / "work/translation/program004-items.txt").resolve()
    for path in (base_map_path, translation_path):
        if not path.is_file():
            raise SystemExit(f"missing input: {path}")

    base_map = load_base_map(base_map_path)
    protected = protected_tokens(base_map)
    for token, expected in protected.items():
        actual = base_map.get(token)
        if actual != expected:
            raise SystemExit(
                f"font-01 protected token 0x{token:03X} must remain {expected!r}; "
                f"base map contains {actual!r}"
            )

    # The primary catalog remains a manifest input for compatibility. Item
    # records use font-01 by default; explicit font-00 exceptions are omitted.
    translations = parse_translations(translation_path, routed_only=True)
    shared_translation_paths = [translation_path]
    for extra_path in args.extra_translation or []:
        extra_path = extra_path if extra_path.is_absolute() else root / extra_path
        extra_path = extra_path.resolve()
        if not extra_path.is_file():
            raise SystemExit(f"missing input: {extra_path}")
        translations.extend(parse_translations(extra_path, routed_only=True))
        shared_translation_paths.append(extra_path)
    counts: Counter[str] = Counter()
    shared_counts: Counter[str] = Counter()
    unchanged_source_chars: set[str] = set()
    translated_records = 0
    for record in translations:
        source = str(record["source"])
        target = record["target"]
        selector = int(record["selector"])
        is_item_record = Path(str(record["path"])).name == "program004-items.txt"
        if (is_item_record and selector in BYTE_PRESERVED_SELECTORS and
                isinstance(target, str) and target != source):
            # The row may use an equivalent token spelling in the editable
            # catalog, but the record itself must remain byte-for-byte raw.
            # Do not collect or allocate glyphs from its target text.
            target = source
        if not isinstance(target, str) or target == source:
            for char in visible_text(source):
                if not char.isspace():
                    unchanged_source_chars.add(char)
            continue
        translated_records += 1
        visible_target = visible_text(target)
        for char in visible_target:
            if not char.isspace():
                counts[char] += 1

    shared_counts = font_routing.collect_shared_translation_counts(
        shared_translation_paths
    )

    reverse: dict[str, int] = {}
    for token in range(FIRST_TOKEN, ORIGINAL_LAST_TOKEN + 1):
        char = base_map.get(token)
        if char and char not in reverse:
            reverse[char] = token
    for token, char in protected.items():
        reverse[char] = token

    if args.token_order == "frequency":
        candidates = sorted(counts, key=lambda char: (-counts[char], ord(char), char))
    else:
        candidates = sorted(counts, key=lambda char: (ord(char), char))

    assigned: dict[str, int] = {}
    shared_candidates = sorted(
        shared_counts, key=lambda char: (-shared_counts[char], ord(char), char)
    )
    shared_assignments: dict[str, int] = {}
    for index, char in enumerate(shared_candidates):
        token = font_routing.SHARED_TOKEN_FIRST + index
        shared_assignments[char] = token
        assigned[char] = token
    # Keep protected slots and the conservative 0x0FE gap occupied. Other old
    # slots can be reused, but old glyphs still referenced by unchanged records
    # must retain their original token because those records are copied raw.
    used_tokens = set(protected) | {SKIPPED_TOKEN} | set(shared_assignments.values())
    reused: dict[str, int] = {}
    for char in candidates:
        if char in shared_assignments:
            continue
        if char in reverse:
            reused[char] = reverse[char]
            used_tokens.add(reverse[char])
    for char in unchanged_source_chars:
        token = reverse.get(char)
        if token is not None:
            used_tokens.add(token)

    required_new = sum(
        1 for char in candidates
        if char not in reverse and char not in shared_assignments
    )
    original_free_count = sum(
        1 for token in range(FIRST_TOKEN, ORIGINAL_LAST_TOKEN + 1)
        if token not in used_tokens
    )
    # Shared characters occupy the first extension slots even when one of
    # them already existed in the original font-01 map. Count those fixed
    # slots when sizing the generated extension.
    required_extension = max(
        0, required_new + len(shared_assignments) - original_free_count
    )
    last_token = max(
        ORIGINAL_LAST_TOKEN,
        (max(shared_assignments.values())
         if shared_assignments else ORIGINAL_LAST_TOKEN),
        (FIRST_EXTENSION_TOKEN + required_extension - 1
         if required_extension else ORIGINAL_LAST_TOKEN),
    )
    free_tokens = [
        token for token in range(FIRST_TOKEN, last_token + 1)
        if token not in used_tokens
    ]
    for char in candidates:
        if char in shared_assignments:
            continue
        if char in reverse:
            continue
        if not free_tokens:
            raise SystemExit(
                "font-01 token capacity exhausted: "
                f"{len(candidates)} item characters require more than "
                f"{len(range(FIRST_TOKEN, last_token + 1)) - len(protected)} "
                "non-protected slots"
            )
        assigned[char] = free_tokens.pop(0)

    effective = dict(base_map)
    for char, token in assigned.items():
        effective[token] = char

    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        output_dir / "font01-effective-glyph-map.csv",
        ["token", "char"],
        [[f"0x{token:03X}", effective.get(token, "")]
         for token in range(FIRST_TOKEN, last_token + 1)],
    )
    write_csv(
        output_dir / "font01-assignments.csv",
        ["char", "token"],
        [[char, f"0x{assigned[char]:03X}"] for char in candidates if char in assigned],
    )

    report = {
        "format": "dark-savior-font01-inventory-v1",
        "font": "font-01",
        "base_map": str(base_map_path),
        "translation": str(translation_path),
        "input_hashes": {
            str(base_map_path): sha256(base_map_path),
            str(translation_path): sha256(translation_path),
        },
        "first_token": f"0x{FIRST_TOKEN:03X}",
        "original_last_token": f"0x{ORIGINAL_LAST_TOKEN:03X}",
        "last_token": f"0x{last_token:03X}",
        "protected_ranges": [
            {"start": f"0x{start:03X}", "end": f"0x{end:03X}", "reason": reason}
            for start, end, reason in PROTECTED_RANGES
        ],
        "preserved_original_range": {
            "start": f"0x{FIRST_TOKEN:03X}",
            "end": f"0x{ORIGINAL_LAST_TOKEN:03X}",
        },
        "byte_preserved_selectors": sorted(BYTE_PRESERVED_SELECTORS),
        "translated_records": translated_records,
        "candidate_count": len(candidates),
        "shared_candidate_count": len(shared_candidates),
        "reused_count": len(reused),
        "assigned_count": len(assigned),
        "skipped_tokens": [f"0x{SKIPPED_TOKEN:03X}"],
        "assignments": {char: f"0x{token:03X}" for char, token in assigned.items()},
        "shared_assignments": {
            char: f"0x{token:03X}"
            for char, token in shared_assignments.items()
        },
        "reused": {char: f"0x{token:03X}" for char, token in reused.items()},
        "output_map": str(output_dir / "font01-effective-glyph-map.csv"),
        "output_assignments": str(output_dir / "font01-assignments.csv"),
    }
    (output_dir / "font01-inventory.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "output_dir": str(output_dir),
        "translated_records": translated_records,
        "candidate_count": len(candidates),
        "reused_count": len(reused),
        "assigned_count": len(assigned),
        "protected_count": len(protected),
        "last_token": f"0x{last_token:03X}",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
