#!/usr/bin/env python3
"""Strictly validate edited generic image PNGs without writing a game tree."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import rebuild_game_images as image_rebuild


def write_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Strictly validate edited generic image PNGs."
    )
    parser.add_argument("--package", type=Path, default=ROOT / "work/imageori")
    parser.add_argument("--edited", type=Path, default=ROOT / "work/imageedit")
    parser.add_argument("--source-root", type=Path,
                        default=ROOT / "work/extracted/original")
    parser.add_argument("--report", type=Path,
                        default=ROOT / "temp/analysis/image-edit-check.json")
    args = parser.parse_args()

    try:
        prepared, report = image_rebuild.prepare(
            args.package, args.edited, args.source_root, allow_skips=False
        )
    except (ValueError, OSError, KeyError) as error:
        failed = {
            "format": "dark-savior-image-edit-check-v1",
            "status": "failed",
            "error": str(error),
            "assets": list(getattr(error, "identities", ())),
        }
        write_report(args.report, failed)
        print(f"[FAIL] Image edit validation failed: {error}")
        if failed["assets"]:
            print("[FAIL] Asset(s): " + ", ".join(failed["assets"]))
        print(f"[INFO] Report: {args.report.resolve()}")
        return 1

    report = {
        "format": "dark-savior-image-edit-check-v1",
        "status": "ok",
        "sources": sorted(prepared),
        "edited_paths": report.get("edited_paths", []),
        "checked_files": len(prepared),
        "image_import_report": report,
    }
    write_report(args.report, report)
    print(f"[OK] Image edit validation passed: {len(prepared)} source file(s), "
          f"{len(report['edited_paths'])} edited PNG(s)")
    print(f"[INFO] Report: {args.report.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
