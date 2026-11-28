"""Small, explicit font routing rules for translated selector text.

The selector number is the value inside a catalog line such as ``[0003]``;
it is not the physical line number in the text file.  Entries not matched by
an explicit exception use the resource's default font.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Iterable


# Add or remove selector IDs per source text file here.  ``[0003]`` is
# selector 0x03 in that file, not a physical line number shared by all files.
FONT01_SELECTOR_IDS = {
    "PROGRAM.507": frozenset({0x003}),
    "PROGRAM.508": frozenset({0x003}),
    "PROGRAM.509": frozenset({0x003}),
    "PROGRAM.517": frozenset({0x003}),
}

# Match the original decoded token stream, not the translated characters.
# This keeps font routing stable when the Chinese text is edited.
FONT01_TOKEN_PREFIXES = (
    (0x00D,),
)

# PROGRAM.004 item records normally use font-01. These records are decoded by
# both the menu and dialogue renderers, so their logical tokens must be
# present in both font maps.
SHARED_SELECTOR_IDS = {
    "program004-items.txt": frozenset({0x041, 0x042, 0x043, 0x044, 0x045, 0x046, 0x047, 0x048, 0x049, 0x04A, 0x04B, 0x04D, 0x04E, 0x04F, 0x050, 0x051, 0x052, 0x053, 0x054,0x055,0x056,0x057,0x058,0x059,0x05A,0X05B,0X05C,0X05D,0X05E,0X05F, 0X060, 0X061, 0X062, 0X063, 0X064, 0X065, 0X066, 0X067, 0X068, 0X069, 0X06A, 0X070, 0X072, 0X073, 0X074}),
}

# Keep this separate for future item rows that are genuinely font-00-only.
FONT00_SELECTOR_IDS = {
    "program004-items.txt": frozenset({0x0DE, 0x0DF, 0x0E0, 0x0E1, 0x0E2}),
}

# Shared logical tokens start after the original font-01 range. This range is
# still below the fixed-width font-00 table limit and is allocated as part of
# both normal collection passes, not patched into either map afterwards.
SHARED_TOKEN_FIRST = 0x0FF



_PROGRAM5XX_NAME_RE = re.compile(r"^PROGRAM\.5\d{2}$", re.IGNORECASE)
_TOKEN_MARKER_RE = re.compile(r"<0[xX]([0-9A-Fa-f]{1,4})>")
_SHARED_TOKEN_MARKER_RE = re.compile(r"<0[xX][0-9A-Fa-f]{1,4}>")
_SHARED_SPECIAL_MARKER_RE = re.compile(r"<END>")
_SHARED_ESCAPE_RE = re.compile(r"\\[nrt]")


def is_program004_item_translation(path: Path) -> bool:
    """Return whether a catalog contains fixed-width PROGRAM.004 items."""
    return path.name.casefold() == "program004-items.txt"


def selector_uses_font00(path: Path, selector: int) -> bool:
    """Return whether a PROGRAM.004 item selector uses the font-00 map."""
    if not is_program004_item_translation(path):
        return False
    name = path.name.casefold()
    return (int(selector) in SHARED_SELECTOR_IDS.get(name, ()) or
            int(selector) in FONT00_SELECTOR_IDS.get(name, ()))


def selector_uses_shared_font(path: Path, selector: int) -> bool:
    """Return whether an item selector must use the shared token map."""
    if not is_program004_item_translation(path):
        return False
    return int(selector) in SHARED_SELECTOR_IDS.get(path.name.casefold(), ())


def _program5xx_name(path: Path) -> str | None:
    name = path.name.upper()
    if name.endswith(".TXT"):
        name = name[:-4]
    return name if _PROGRAM5XX_NAME_RE.fullmatch(name) else None


def is_program5xx_translation(path: Path) -> bool:
    return _program5xx_name(path) is not None


def text_token_prefix(text: str) -> tuple[int, ...]:
    """Extract consecutive token markers at the start of an editable field."""
    value = text.lstrip()
    tokens: list[int] = []
    cursor = 0
    while True:
        match = _TOKEN_MARKER_RE.match(value, cursor)
        if match is None:
            break
        tokens.append(int(match.group(1), 16))
        cursor = match.end()
    return tuple(tokens)


def _prefix_matches(tokens: Iterable[int]) -> bool:
    values = tuple(int(token) for token in tokens)
    return any(values[:len(prefix)] == prefix
               for prefix in FONT01_TOKEN_PREFIXES
               if prefix and len(values) >= len(prefix))


def selector_uses_font01(path: Path, selector: int,
                         original_tokens: Iterable[int]) -> bool:
    """Return whether one translated selector belongs to font-01."""
    if is_program004_item_translation(path):
        name = path.name.casefold()
        return (int(selector) in SHARED_SELECTOR_IDS.get(name, ()) or
                int(selector) not in FONT00_SELECTOR_IDS.get(name, ()))
    name = _program5xx_name(path)
    if name is None:
        return False
    return (int(selector) in FONT01_SELECTOR_IDS.get(name, ()) or
            _prefix_matches(original_tokens))


def translation_record_uses_font01(path: Path, selector: int,
                                   source_text: str) -> bool:
    """Route a text-catalog row while an intermediate map is being generated."""
    if is_program004_item_translation(path):
        name = path.name.casefold()
        return (int(selector) in SHARED_SELECTOR_IDS.get(name, ()) or
                int(selector) not in FONT00_SELECTOR_IDS.get(name, ()))
    name = _program5xx_name(path)
    if name is None:
        return False
    return (int(selector) in FONT01_SELECTOR_IDS.get(name, ()) or
            _prefix_matches(text_token_prefix(source_text)))


def translation_record_uses_font00(path: Path, selector: int,
                                   source_text: str) -> bool:
    """Return whether a translation row belongs in font-00 collection."""
    if is_program004_item_translation(path):
        return selector_uses_font00(path, selector)
    if is_program5xx_translation(path):
        return not translation_record_uses_font01(path, selector, source_text)
    return True


def collect_shared_translation_counts(paths: Iterable[Path]) -> Counter[str]:
    """Count visible translated characters from shared-selector rows.

    Both font generators use this same parser and filter so the ordering and
    token numbers of shared glyphs cannot drift between font maps.
    """
    counts: Counter[str] = Counter()
    for path in paths:
        for line in path.read_text(
                encoding="utf-8-sig", errors="replace").splitlines():
            if line.lstrip().startswith("#") or "|" not in line:
                continue
            columns = line.split("|", 2)
            match = re.match(r"^\[(\d+)\]", columns[0].strip())
            if match is None or len(columns) != 3:
                continue
            selector = int(match.group(1))
            source = columns[1].lstrip()
            target = columns[2].lstrip()
            if (target == source or
                    not selector_uses_shared_font(path, selector)):
                continue
            visible = _SHARED_TOKEN_MARKER_RE.sub("", target)
            visible = _SHARED_SPECIAL_MARKER_RE.sub("", visible)
            visible = _SHARED_ESCAPE_RE.sub("", visible)
            counts.update(
                char for char in visible
                if not char.isspace() and char.isprintable()
            )
    return counts
