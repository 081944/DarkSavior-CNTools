#!/usr/bin/env python3
"""Print image import results from a translation build report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8-sig"))
    images = [value for key in ('image_assets', 'generic_image_assets')
              if isinstance(value := report.get(key), dict)]
    if not images:
        print("[IMAGE] No static image report was generated.")
        return
    for image in images:
        print_image_report(image)


def print_image_report(image: dict) -> None:
    if image.get('format') == 'dark-savior-generic-image-import-v1':
        files = image.get('files', [])
        imported = [item for item in files if item.get('status') == 'imported']
        print(f"[IMAGE] Generic image sources imported: {len(imported)}")
        for item in imported:
            print(f"[IMAGE] {item['source']}: {len(item['edited_assets'])} edited images, "
                  f"{item.get('palette_updates', 0)} palette entries updated")
        for warning in image.get('warnings', []):
            print(
                f"[WARN] PNG skipped: {warning.get('source')}/"
                f"{warning.get('asset', warning.get('path'))}: {warning.get('reason')}"
            )
        if not files and image.get('edited_paths'):
            print('[IMAGE] Edited images were discovered; no import result is available.')
        return

    edited = image.get("edited_paths", [])
    applied = int(image.get("applied_count", 0))
    oversize = int(image.get("oversize_count", 0))
    decoded_growth = int(image.get("decoded_growth_count", 0))
    if oversize:
        print("[WARN] Static image edits were skipped because a stream exceeded its original length.")
    elif applied:
        print(f"[IMAGE] Static image sources imported: {applied}")
    elif edited:
        print("[IMAGE] Static image edits were found, but no source was imported.")
    else:
        print("[IMAGE] No static image edits were found.")
    if decoded_growth:
        print(
            "[WARN] Imported image streams grew after decoding; verify the "
            "runtime VRAM allocation before release."
        )

    for source in image.get("sources", []):
        if source.get("status") == "imported":
            for asset in source.get("assets", []):
                appended = int(asset.get("appended_bytes", 0))
                if appended:
                    print(
                        "[WARN] PNG decoded growth: {0} (+{1} bytes, {2} appended tiles)".format(
                            asset.get("path"), appended,
                            int(asset.get("appended_slots", 0)),
                        )
                    )
        if source.get("status") != "skipped_oversize":
            continue
        print(f"[WARN] Source skipped: {source.get('source')}")
        for stream in source.get("streams", []):
            print(
                "[WARN] Stream 0x{0:X}: {1} -> {2} bytes".format(
                    int(stream["stream_offset"]),
                    int(stream["old_bytes"]),
                    int(stream["new_bytes"]),
                )
            )
        for asset in source.get("assets", []):
            print(f"[WARN] PNG skipped: {asset.get('path')}")


if __name__ == "__main__":
    main()
