#!/usr/bin/env python3
"""Report whether the files the build needs but Git does not store are present.

Read-only: nothing is created, moved or rewritten. Exit status is 1 when a
required file is missing, so the check can gate a build.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_game_translation import ROOT, collect_font_paths, resolve_path  # noqa: E402

import json  # noqa: E402
import unicodedata  # noqa: E402

MANIFEST = ROOT / "work/manifests/translated-full-cd-dram.json"
CUE = ROOT / "input/original/Dark Savior (Japan).cue"
TRACKS = (
    ROOT / "input/original/Dark Savior (Japan) (Track 1).bin",
    ROOT / "input/original/Dark Savior (Japan) (Track 2).bin",
)
PATCHER = ROOT / "tools/debug/SegaSaturnPatcher/CLR/CLR.dll"
EXTRACTED = ROOT / "work/extracted/original/D_SAVIOR/PROGRAM.004"


def describe(path: Path) -> str:
    if path.is_dir():
        return "目录"
    return f"{path.stat().st_size:,} 字节" if path.is_file() else "缺失"


def pad(text: str, width: int) -> str:
    """Pad by terminal columns so CJK labels line up with ASCII paths."""
    used = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)
    return text + " " * max(0, width - used)


def main() -> int:
    missing: list[Path] = []

    def check(path: Path, label: str, required: bool = True) -> None:
        ok = path.exists()
        if not ok and required:
            missing.append(path)
        mark = "OK  " if ok else ("缺失" if required else "可选")
        rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        print(f"[{mark}] {pad(label, 24)} {pad(str(rel), 56)} {describe(path)}")

    if not MANIFEST.is_file():
        raise SystemExit(f"missing manifest: {MANIFEST}")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))

    print("原盘与提取结果")
    check(CUE, "日版 CUE")
    for track in TRACKS:
        check(track, track.stem.split("(")[-1].strip(")"))
    check(EXTRACTED, "已提取 PROGRAM.004")

    print("\n第三方工具")
    check(PATCHER, "Sega Saturn Patcher CLR")

    print("\n字体")
    for value in sorted(set(collect_font_paths(manifest, []))):
        check(resolve_path(value, ROOT), "字体")

    print("\n可选")
    check(ROOT / "tools/debug/profiles", "Ymir profile / BIOS", required=False)

    if missing:
        print(f"\n缺少 {len(missing)} 项必需文件，见 docs/自备文件清单.md")
        return 1
    print("\n必需文件齐全")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
