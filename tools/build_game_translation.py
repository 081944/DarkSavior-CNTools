#!/usr/bin/env python3
"""Build a translated extraction tree from PROGRAM.5xx text manifests.

Unchanged files are hard-linked to avoid duplicating the CDDA extraction.
Every file that will be modified is copied first, so the original extraction
tree remains immutable. The resulting tree can be passed to rebuild.ps1.
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import font_routing
import rebuild_program439
import rebuild_data_iso


ROOT = Path(__file__).resolve().parents[1]
GLYPH_FIRST = 0x021
GLYPH_LAST = 0x309
EXTENDED_GLYPH_FIRST = 0x30B
TERMINATOR = 0x30A
EXTENDED_STATE_COUNT = 0x400
EXTENDED_GLYPH_LAST = 0x3FF
DEFAULT_CODEBOOK_MODE = "original_variable"
EXTENDED_CODEBOOK_MODE = "extended_variable"
ISO_SKIP_FILE = rebuild_data_iso.SKIP_FILE
# Reverse-engineering sidecars must never affect ISO ordering or numeric file
# IDs. IDA plugins can also leave Hook.log/IDAHook.log beside PROGRAM files.
ISO_SKIP_SIDECAR = re.compile(
    r"\.(?:imcp|i64|id0|id1|nam|til|idb|log)$", re.I
)


def redirect_resident_selector(program004: bytes, original_program004: bytes,
                               original_resource: bytes,
                               pointer: int) -> tuple[bytes, dict[str, Any]]:
    """Redirect the PROGRAM.517 copy loaded with PROGRAM.004 at 0x002C0000.

    Only change its selector pointer. The resident copy has its own image
    edits, and replacing it wholesale would discard those edits.
    """
    offset, size = 0x2E000, 0x10000
    if (len(original_resource) != size
            or original_program004[offset:offset + size] != original_resource):
        raise ValueError("PROGRAM.004 resident PROGRAM.517 does not match the source resource")
    old_pointer = struct.unpack_from('>I', original_resource, 4)[0]
    if (len(program004) < offset + size
            or program004[offset:offset + 8] != original_resource[:8]):
        raise ValueError("PROGRAM.004 resident PROGRAM.517 header changed before selector redirect")
    result = bytearray(program004)
    struct.pack_into('>I', result, offset + 4, pointer)
    return bytes(result), {
        "resource": "PROGRAM.517",
        "file_offset": offset,
        "runtime_address": "0x002C0000",
        "pointer_offset": offset + 4,
        "old": f"0x{old_pointer:08X}",
        "new": f"0x{pointer:08X}",
    }


def load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def clone_tree(source: Path, output: Path, copy_paths: set[Path]) -> None:
    if output.exists():
        raise SystemExit(f"output already exists; choose a new path: {output}")
    output.mkdir(parents=True)
    for item in source.rglob("*"):
        relative = item.relative_to(source)
        target = output / relative
        if item.is_dir():
            target.mkdir()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if relative in copy_paths:
            shutil.copy2(item, target)
            target.chmod(target.stat().st_mode | stat.S_IWRITE)
            continue
        try:
            os.link(item, target)
        except OSError:
            shutil.copy2(item, target)


def iso_file_ids(source: Path, target: Path,
                 restore_directory: str = "D_SAVIOR") -> tuple[int, int, int]:
    """Match rebuild_data_iso.py's insertion order for a two-level target."""
    if len(target.parts) != 2:
        raise ValueError("CD DRAM payload must be placed in a root-level directory")
    directory_name, file_name = (part.upper() for part in target.parts)
    relative_files: set[Path] = set()
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if ISO_SKIP_SIDECAR.search(relative.name):
            continue
        if len(relative.parts) == 1 and ISO_SKIP_FILE.match(relative.name):
            continue
        relative_files.add(Path(*[part.upper() for part in relative.parts]))
    normalized_target = Path(directory_name) / file_name
    existing_directory_files = sorted(
        relative.name.upper()
        for relative in relative_files
        if len(relative.parts) == 2 and relative.parts[0].upper() == directory_name
    )
    if file_name in existing_directory_files:
        raise ValueError(f"generated CD payload already exists in source tree: {target}")
    if existing_directory_files and file_name <= existing_directory_files[-1]:
        raise ValueError(
            "CD DRAM payload must sort after every existing file so numeric file IDs "
            f"remain stable; {file_name} sorts before {existing_directory_files[-1]}"
        )
    # A new root directory must append after all original root entries too.
    # Inserting one before D_SAVIOR would change the game's directory IDs.
    existing_root_names = {relative.parts[0].upper() for relative in relative_files}
    if (directory_name not in existing_root_names and existing_root_names
            and directory_name <= max(name for name in existing_root_names if not name.startswith("_"))):
        raise ValueError("CD payload directory must sort after existing root entries")
    relative_files.add(normalized_target)

    root_entries: list[tuple[str, str]] = []
    seen_directories: set[str] = set()
    for relative in sorted(relative_files, key=lambda item: str(item).upper()):
        if len(relative.parts) == 1:
            root_entries.append(("file", relative.name.upper()))
            continue
        root_directory = relative.parts[0].upper()
        if root_directory not in seen_directories:
            seen_directories.add(root_directory)
            root_entries.append(("directory", root_directory))
    root_entries.sort(key=lambda entry: rebuild_data_iso.root_entry_key(entry[1]))
    directory_entry = ("directory", directory_name)
    if directory_entry not in root_entries:
        raise ValueError(f"CD payload directory is not in the ISO tree: {directory_name}")
    directory_file_id = 2 + root_entries.index(directory_entry)

    directory_files = sorted(
        relative.name.upper()
        for relative in relative_files
        if len(relative.parts) == 2 and relative.parts[0].upper() == directory_name
    )
    if file_name not in directory_files:
        raise ValueError(f"CD payload file is not in the ISO tree: {target}")
    file_id = 2 + directory_files.index(file_name)
    restore_entry = ("directory", restore_directory.upper())
    if restore_entry not in root_entries:
        raise ValueError(f"CD return directory is not in the ISO tree: {restore_directory}")
    return directory_file_id, file_id, 2 + root_entries.index(restore_entry)


def remove_tree(path: Path) -> None:
    def on_remove_error(function: Any, item: str, _error: BaseException) -> None:
        os.chmod(item, stat.S_IREAD | stat.S_IWRITE)
        function(item)

    shutil.rmtree(path, onerror=on_remove_error)


def reencode_codebook_resources(source: Path, output: Path,
                                original_program004: bytes,
                                extended_program004: bytes,
                                state_count: int,
                                value_bits: int,
                                skip: set[Path],
                                rebuild: Any,
                                selector_relocation: bool = False,
                                allow_grow: bool = False) -> list[dict[str, Any]]:
    """Re-encode untouched selector resources after extending PROGRAM.004.

    The extension changes the initial ``0x30A`` state tree so that new glyph
    tokens are reachable.  Existing selector payloads were encoded with the
    original tree and must therefore be serialized with the new tree too,
    even when their logical token streams are unchanged.
    """
    original_codec = rebuild.Codebook(original_program004)
    extended_codec = rebuild.Codebook(extended_program004, state_count=state_count, value_bits=value_bits)
    records: list[dict[str, Any]] = []
    resource_root = source / "D_SAVIOR"
    for source_path in sorted(resource_root.glob("PROGRAM.*")):
        relative = source_path.relative_to(source)
        if relative in skip or source_path.name.upper() == "PROGRAM.004":
            continue
        try:
            resource = rebuild.resource_for_path(relative, source_path.read_bytes())
        except (OSError, ValueError):
            continue
        payloads: list[bytes] = []
        try:
            for item in resource.entries:
                if not item["payload"]:
                    continue
                decoded = original_codec.decode(item["payload"])
                encoded = extended_codec.encode(decoded["tokens"])
                payload = encoded["payload"]
                if len(payload) > 0xFF:
                    raise ValueError(
                        f"selector 0x{item['key']:02X} encoded payload is "
                        f"{len(payload)} bytes"
                    )
                payloads.append(payload)
        except (ValueError, IndexError, struct.error) as error:
            records.append({
                "path": str(relative),
                "status": "skipped",
                "reason": str(error),
            })
            continue
        capacity = resource.data_end - resource.data_start
        original_data = source_path.read_bytes()
        relocation = None
        if selector_relocation:
            result, relocation = rebuild.relocate_resource_bytes(
                original_data,
                payloads,
                allow_grow=allow_grow,
                record_layout=rebuild.resource_layout(relative),
            )
            block_size = int(relocation["selector_new_bytes"])
        else:
            block = rebuild.pack_selector_block(resource, payloads)
            if len(block) > capacity:
                records.append({
                    "path": str(relative),
                    "status": "skipped",
                    "reason": (
                        f"rewritten selector block is {len(block)} bytes, "
                        f"capacity is {capacity} bytes"
                    ),
                })
                continue
            result = bytearray(original_data)
            result[resource.data_start:resource.data_start + len(block)] = block
            block_size = len(block)
        output_path = output / relative
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # clone_tree hard-links untouched files, so the output path is usually
        # the *same* inode as the source.  Copying onto it would write through
        # the link into the immutable extraction tree, and Windows refuses the
        # same-file copy outright (WinError 32).  Unlink first to break the
        # link, then write a fresh output file.
        if output_path.exists():
            output_path.unlink()
        shutil.copy2(source_path, output_path)
        output_path.chmod(output_path.stat().st_mode | stat.S_IWRITE)
        output_path.write_bytes(result)
        records.append({
            "path": str(relative),
            "status": "reencoded",
            "source_bytes": len(original_data),
            "selector_bytes": block_size,
            "selector_relocation": selector_relocation,
            "relocation": relocation,
        })
    return records


def resolve_path(value: str | None, base: Path) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    return (base / path).resolve() if not path.is_absolute() else path.resolve()


def collect_font_paths(node, found: list[str]) -> list[str]:
    """Collect every manifest "font" string so missing faces fail before building."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "font" and isinstance(value, str) and value:
                found.append(value)
            else:
                collect_font_paths(value, found)
    elif isinstance(node, list):
        for item in node:
            collect_font_paths(item, found)
    return found


def require_fonts(manifest: dict, base: Path) -> None:
    missing: list[str] = []
    seen: set[Path] = set()
    for value in collect_font_paths(manifest, []):
        path = resolve_path(value, base)
        if path is None or path in seen:
            continue
        seen.add(path)
        if not path.is_file():
            missing.append(str(path))
    if missing:
        raise SystemExit(
            "missing font files required by the manifest "
            "(see docs/自备文件清单.md):\n"
            + "\n".join(f"  {path}" for path in missing)
        )


def run_font00_intermediates(
        base: Path, config: dict[str, Any],
        extra_translations: list[Path] | None = None,
        low_token_translations: list[Path] | None = None,
        required_local_characters: str | None = None) -> dict[str, Any]:
    """Regenerate the current font-00 mapping before a translation build."""
    generator = ROOT / "tools" / "generate_font00_intermediates.py"
    output_dir = resolve_path(config.get("output_dir"), base) or (base / "work/fonts")
    command = [
        sys.executable,
        str(generator),
        "--repo-root",
        str(base),
        "--output-dir",
        str(output_dir),
    ]
    if config.get("base_map") is not None:
        command.extend(["--base-map", str(resolve_path(config["base_map"], base))])
    if config.get("last_token") is not None:
        command.extend(["--last-token", str(config["last_token"])])
    if config.get("token_order") is not None:
        command.extend(["--token-order", str(config["token_order"])])
    translations = config.get("translations")
    if translations is not None:
        if not isinstance(translations, list) or not all(
                isinstance(item, str) for item in translations):
            raise ValueError("font00_intermediates.translations must be a string list")
        for item in translations:
            command.extend(["--translation", item])
    for path in extra_translations or []:
        command.extend(["--translation", str(path)])
    for path in low_token_translations or []:
        command.extend(["--low-token-translation", str(path)])
    low_token_translations = config.get("low_token_translations", [])
    if not isinstance(low_token_translations, list) or not all(
            isinstance(item, str) for item in low_token_translations):
        raise ValueError(
            "font00_intermediates.low_token_translations must be a string list"
        )
    for item in low_token_translations:
        command.extend(["--low-token-translation", item])
    for char in required_local_characters or ():
        command.extend(["--required-local-character", char])
    completed = subprocess.run(
        command,
        cwd=base,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stdout + completed.stderr).strip()
        raise RuntimeError(
            "font-00 intermediate generation failed"
            + (f":\n{detail}" if detail else "")
        )
    output = json.loads(completed.stdout)
    if not isinstance(output, dict):
        raise RuntimeError("font-00 intermediate generator returned invalid JSON")
    output["generator"] = str(generator)
    output["output_dir"] = str(output_dir)
    return output


def run_font01_intermediates(base: Path, config: dict[str, Any]) -> dict[str, Any]:
    """Regenerate the isolated font-01 map for PROGRAM.004 item text."""
    generator = ROOT / "tools" / "generate_font01_intermediates.py"
    output_dir = resolve_path(config.get("output_dir"), base) or (base / "work/fonts")
    command = [
        sys.executable,
        str(generator),
        "--repo-root",
        str(base),
        "--output-dir",
        str(output_dir),
    ]
    if config.get("base_map") is not None:
        command.extend(["--base-map", str(resolve_path(config["base_map"], base))])
    if config.get("translation") is not None:
        command.extend(["--translation", str(resolve_path(config["translation"], base))])
    extra_translations = config.get("extra_translations", [])
    if not isinstance(extra_translations, list) or not all(
            isinstance(item, str) for item in extra_translations):
        raise ValueError("font01_intermediates.extra_translations must be a string list")
    for item in extra_translations:
        command.extend(["--extra-translation", str(resolve_path(item, base))])
    if config.get("token_order") is not None:
        command.extend(["--token-order", str(config["token_order"])])
    completed = subprocess.run(
        command,
        cwd=base,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stdout + completed.stderr).strip()
        raise RuntimeError(
            "font-01 intermediate generation failed"
            + (f":\n{detail}" if detail else "")
        )
    output = json.loads(completed.stdout)
    if not isinstance(output, dict):
        raise RuntimeError("font-01 intermediate generator returned invalid JSON")
    output["generator"] = str(generator)
    output["output_dir"] = str(output_dir)
    return output


def prepare_catalog_with_fixed_map(
        catalog: dict[str, Any], translations: dict[int, str],
        glyph_map: dict[int, str], last_token: int,
        preserve_controls: bool, rebuild: Any,
        resource_path: Path | None = None,
        font01_glyph_map: dict[int, str] | None = None) -> dict[str, Any]:
    """Resolve a candidate using the generated char->token map.

    The font-00 intermediate generator has already assigned every character
    from the current translation snapshot.  The extension prepass must use
    those assignments verbatim so the final codebook and selector streams are
    built from the same token mapping; it must not run the legacy on-demand
    allocator a second time.
    """
    result = json.loads(json.dumps(catalog, ensure_ascii=False))
    compiled: list[dict[str, Any]] = []
    for entry in result.get("entries", []):
        key = int(entry["key"])
        original = rebuild.normalize_tokens(entry.get("original_tokens", []))
        if key in translations:
            text = translations[key]
            entry_map = glyph_map
            if (resource_path is not None and font01_glyph_map is not None and
                    font_routing.selector_uses_font01(resource_path, key, original)):
                entry_map = font01_glyph_map
            tokens = rebuild.parse_editable_text(
                text, entry_map, key, last_token
            )
            tokens = rebuild.preserve_parameterized_tokens(
                original, tokens, key
            )
        else:
            text = str(entry.get("editable_text", ""))
            tokens = original
        if preserve_controls:
            rebuild.assert_controls(original, tokens, key)
        entry["translation_text"] = text
        entry["translation_tokens"] = tokens
        entry["translation_consumed_bits"] = 0
        entry["translation_padding_bits"] = 0
        compiled.append({
            "key": key,
            "text_length": len(text),
            "token_count": len(tokens),
            "encoded_length": None,
            "changed": tokens != original,
        })
    result["translation"] = {
        "format": "dark-savior-program5xx-translation-v1",
        "preserve_controls": preserve_controls,
        "mapping_mode": "generated-fixed",
        "compiled_entries": compiled,
    }
    return result


def read_manifest(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("build manifest must be a JSON object")
    if value.get("format") not in (
            None, "dark-savior-translation-build-v1",
            "dark-savior-translation-build-v2"):
        raise ValueError(f"unsupported build manifest format: {value.get('format')}")
    resources = value.get("resources")
    if not isinstance(resources, list):
        raise ValueError("build manifest must contain a resources list")
    return value


def write_assignment_map(path: Path, assignments: dict[int, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["char", "token"])
        for token, char in sorted(assignments.items()):
            writer.writerow([char, f"0x{token:03X}"])


def write_glyph_map(path: Path, glyph_map: dict[int, str],
                    last_token: int = GLYPH_LAST) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["token", "char"])
        for token in range(GLYPH_FIRST, last_token + 1):
            if token == TERMINATOR:
                continue
            writer.writerow([f"0x{token:03X}", glyph_map.get(token, "")])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True,
                        help="JSON manifest describing PROGRAM.5xx builds")
    parser.add_argument("--source-tree", type=Path)
    parser.add_argument("--output-tree", type=Path)
    parser.add_argument("--replace-output", action="store_true",
                        help="replace an existing output tree after safety checks")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    manifest_path = args.manifest.resolve()
    manifest = read_manifest(manifest_path)
    base = ROOT
    source = (args.source_tree or resolve_path(manifest.get("source"), base)
              or (base / "work/extracted/original")).resolve()
    output = (args.output_tree or resolve_path(manifest.get("output"), base)
              or (base / "temp/extracted/translated")).resolve()
    if not source.is_dir():
        raise SystemExit(f"source tree does not exist: {source}")
    if output.exists():
        if not args.replace_output:
            raise SystemExit(
                f"output already exists; choose a new path or pass --replace-output: {output}"
            )
        source_resolved = source.resolve()
        output_resolved = output.resolve()
        if (output_resolved == source_resolved or
                output_resolved in source_resolved.parents or
                source_resolved in output_resolved.parents):
            raise SystemExit(
                "refusing to replace an output path that overlaps the source tree"
            )
        remove_tree(output)

    rebuild = load_module("program5xx_rebuild", ROOT / "tools" / "rebuild_program5xx.py")
    program506_rebuild = load_module(
        "program506_rebuild", ROOT / "tools" / "rebuild_program506.py"
    )
    static_image_rebuild = load_module(
        "static_image_rebuild", ROOT / "tools" / "rebuild_static_ui_images.py"
    )
    generic_image_rebuild = load_module(
        "generic_image_rebuild", ROOT / "tools" / "rebuild_game_images.py"
    )
    font_patcher = load_module("program004_font_patcher", ROOT / "tools" / "patch_program004_font.py")
    font01_patcher = load_module(
        "program004_font01_patcher", ROOT / "tools" / "patch_program004_font01.py"
    )
    name_rebuild = load_module(
        "program004_name_rebuild", ROOT / "tools" / "rebuild_program004_names.py"
    )
    item_rebuild = load_module(
        "program004_item_rebuild", ROOT / "tools" / "rebuild_program004_items.py"
    )
    direct_text_rebuild = load_module(
        "program004_direct_text_rebuild",
        ROOT / "tools" / "rebuild_program004_direct_text.py",
    )
    program004_relative = Path(manifest.get("program004", "D_SAVIOR/PROGRAM.004"))
    program004_source = source / program004_relative
    program004_data = program004_source.read_bytes()
    codebook_mode = manifest.get("program004_codec", DEFAULT_CODEBOOK_MODE)
    if codebook_mode not in (DEFAULT_CODEBOOK_MODE, EXTENDED_CODEBOOK_MODE):
        raise ValueError(
            "program004_codec must be original_variable or extended_variable"
        )
    extension_config = manifest.get("program004_extension", False)
    extension_enabled = bool(extension_config)
    dram_config = manifest.get("dram_font", False)
    dram_enabled = bool(dram_config)
    if dram_enabled and not isinstance(dram_config, dict):
        raise ValueError("dram_font must be an object")
    if manifest.get("payload_carrier"):
        raise ValueError("retired payload_carrier mode; use dram_font.source_mode=cd_file")
    relocation_config = manifest.get("selector_relocation", False)
    relocation_enabled = bool(
        relocation_config and (
            not isinstance(relocation_config, dict)
            or relocation_config.get("enabled", True)
        )
    )
    if relocation_enabled and not isinstance(relocation_config, dict):
        raise ValueError("selector_relocation must be an object")
    relocation_allow_grow = bool(
        relocation_config.get("allow_grow", False)
        if relocation_enabled else False
    )
    selector_dram_config = manifest.get("selector_dram", False)
    selector_dram_enabled = bool(
        selector_dram_config and (
            not isinstance(selector_dram_config, dict)
            or selector_dram_config.get("enabled", True)
        )
    )
    if selector_dram_enabled and not isinstance(selector_dram_config, dict):
        raise ValueError("selector_dram must be an object")
    if selector_dram_enabled and not dram_enabled:
        raise ValueError("selector_dram requires dram_font")
    if selector_dram_enabled and str(dram_config.get("source_mode", "")) != "cd_file":
        raise ValueError("selector_dram requires dram_font.source_mode=cd_file")
    if selector_dram_enabled and relocation_enabled:
        raise ValueError(
            "selector_dram cannot be combined with selector_relocation; "
            "the complete table is stored in DRAM instead"
        )
    if codebook_mode == EXTENDED_CODEBOOK_MODE and not extension_enabled:
        raise ValueError(
            "extended_variable requires program004_extension"
        )
    if codebook_mode == DEFAULT_CODEBOOK_MODE and extension_enabled:
        raise ValueError(
            "program004_extension requires program004_codec=extended_variable"
        )
    if extension_enabled and not isinstance(extension_config, dict):
        extension_config = {}
    state_count = rebuild.STATE_COUNT
    glyph_last = GLYPH_LAST
    effective_state_count = state_count
    effective_token_max = glyph_last
    value_bits = 11
    stage_font_externally = False
    if extension_enabled:
        state_value = extension_config.get("state_count", EXTENDED_STATE_COUNT)
        token_value = extension_config.get("last_token", EXTENDED_GLYPH_LAST)
        state_count = int(state_value, 0) if isinstance(state_value, str) else int(state_value)
        glyph_last = int(token_value, 0) if isinstance(token_value, str) else int(token_value)
        # Leaf values only need eleven bits once the token range passes 0x3FF.
        # Keeping the width explicit makes the proven ten-bit build reproducible
        # (it installs no decoder value-width hook at all).
        bits_value = extension_config.get("value_bits", 11)
        value_bits = int(bits_value, 0) if isinstance(bits_value, str) else int(bits_value)
        if value_bits not in (10, 11):
            raise ValueError("program004_extension.value_bits must be 10 or 11")
        if glyph_last >= (1 << value_bits):
            raise ValueError(
                f"last_token 0x{glyph_last:X} does not fit value_bits={value_bits}"
            )
    if extension_enabled:
        if state_count <= rebuild.STATE_COUNT or state_count > 0x800:
            raise ValueError(
                "the PROGRAM.004 extension requires state_count in 0x30C..0x800"
            )
        if glyph_last != state_count - 1 or glyph_last > 0x7FF:
            raise ValueError(
                "the PROGRAM.004 extension last_token must equal state_count - 1"
            )
    resources = manifest["resources"]
    selector_dram_paths: set[Path] = set()
    if selector_dram_enabled:
        configured_selector_paths = selector_dram_config.get("resources")
        if configured_selector_paths is None:
            configured_selector_paths = [item["path"] for item in resources]
        if (not isinstance(configured_selector_paths, list) or
                not all(isinstance(item, str) for item in configured_selector_paths)):
            raise ValueError("selector_dram.resources must be a list of paths")
        selector_dram_paths = {Path(item) for item in configured_selector_paths}
    auto_config = manifest.get("auto_glyphs", False)
    auto_enabled = bool(auto_config)
    if auto_enabled and not isinstance(auto_config, dict):
        auto_config = {}
    font00_config = manifest.get("font00_intermediates", False)
    font00_enabled = bool(font00_config)
    if font00_enabled and not isinstance(font00_config, dict):
        font00_config = {}
    items_config = manifest.get("program004_items", False)
    items_enabled = bool(items_config)
    if items_enabled and not isinstance(items_config, dict):
        raise ValueError("program004_items must be an object")
    direct_text_config = manifest.get("program004_direct_text", False)
    direct_text_enabled = bool(direct_text_config)
    if direct_text_enabled and not isinstance(direct_text_config, dict):
        raise ValueError("program004_direct_text must be an object")
    program506_config = manifest.get("program506", False)
    program506_enabled = bool(program506_config)
    if program506_enabled and not isinstance(program506_config, dict):
        raise ValueError("program506 must be an object")
    program506_relative = Path(
        program506_config.get("path", "D_SAVIOR/PROGRAM.506")
        if program506_enabled else "D_SAVIOR/PROGRAM.506"
    )
    program439_config = manifest.get("program439", False)
    program439_enabled = bool(program439_config)
    if program439_enabled and not isinstance(program439_config, dict):
        raise ValueError("program439 must be an object")
    program439_relative = Path(
        program439_config.get("path", "D_SAVIOR/PROGRAM.439")
        if program439_enabled else "D_SAVIOR/PROGRAM.439"
    )
    require_fonts(manifest, base)
    image_config = manifest.get("image_assets", False)
    image_enabled = bool(image_config)
    if image_enabled and not isinstance(image_config, dict):
        raise ValueError("image_assets must be an object")
    imageori = resolve_path(
        image_config.get("original", "work/imageori") if image_enabled else None,
        base,
    )
    imageedit = resolve_path(
        image_config.get("edited", "work/imageedit") if image_enabled else None,
        base,
    )
    image_preflight = None
    image_rebuild = static_image_rebuild
    image_source_paths: set[Path] = set()
    if image_enabled:
        if imageori is None or not imageori.is_dir():
            raise ValueError(f"image_assets.original does not exist: {imageori}")
        if imageedit is None:
            raise ValueError("image_assets.edited is invalid")
        root_image_manifest = imageori / "manifest.json"
        if root_image_manifest.is_file() and json.loads(root_image_manifest.read_text(encoding="utf-8-sig")).get("format") == generic_image_rebuild.FORMAT:
            image_rebuild = generic_image_rebuild
        image_source_paths, image_preflight = image_rebuild.modified_sources(
            imageori, imageedit
        )
    modified = {program004_relative}
    if program506_enabled:
        modified.add(program506_relative)
    if program439_enabled:
        modified.add(program439_relative)
    modified.update(image_source_paths)
    generic_image_config = manifest.get("generic_image_assets", False)
    generic_image_preflight = None
    if generic_image_config:
        if not isinstance(generic_image_config, dict):
            raise ValueError("generic_image_assets must be an object")
        generic_imageori = resolve_path(generic_image_config.get("original", "work/imageori"), base)
        generic_imageedit = resolve_path(generic_image_config.get("edited", "work/imageedit"), base)
        if generic_imageori is None or not generic_imageori.is_dir() or generic_imageedit is None:
            raise ValueError("invalid generic image package/edit directories")
        generic_sources, generic_image_preflight = generic_image_rebuild.modified_sources(generic_imageori, generic_imageedit)
        modified.update(generic_sources)
    if (isinstance(dram_config, dict) and
            str(dram_config.get("source_mode", "")) == "p004_old_plus_p352"):
        external_p352 = dram_config.get("external_p352", {})
        if not isinstance(external_p352, dict):
            raise ValueError("dram_font.external_p352 must be an object")
        modified.add(Path(external_p352.get(
            "file", "D_SAVIOR/PROGRAM.352"
        )))
    for resource in resources:
        if not isinstance(resource, dict) or "path" not in resource:
            raise ValueError("each resource must contain path and build inputs")
        if "candidate" not in resource and (
                "catalog" not in resource or "translations" not in resource):
            raise ValueError(
                f"{resource['path']}: provide candidate or catalog and translations"
            )
        modified.add(Path(resource["path"]))
    clone_tree(source, output, modified)

    program506_report = None
    if program506_enabled:
        program506_source = source / program506_relative
        program506_output = output / program506_relative
        program506_translation = resolve_path(
            program506_config.get("translation"), base
        )
        program506_proofread_map = resolve_path(
            program506_config.get(
                "proofread_map", "work/fonts/proofread/program-506/glyphs.csv"
            ), base
        )
        program506_font = resolve_path(
            program506_config.get(
                "font", "work/fonts/ZLabsRoundPix_16px_M_CN.ttf"
            ), base
        )
        if program506_translation is None:
            raise ValueError("program506.translation is required")
        program506_map_output = resolve_path(
            program506_config.get(
                "map_output", "work/fonts/program506-effective-glyph-map.csv"
            ), base
        )
        program506_assignments_output = resolve_path(
            program506_config.get(
                "assignments_output", "work/fonts/program506-assignments.csv"
            ), base
        )
        program506_report = program506_rebuild.rebuild(
            program506_source,
            program506_output,
            program506_translation,
            program506_proofread_map,
            program506_font,
            program506_map_output,
            program506_assignments_output,
            int(program506_config.get("font_size", 16)),
            int(program506_config.get("threshold", 1)),
            int(program506_config.get("baseline_y", 14)),
        )

    program439_report = None
    if program439_enabled:
        program439_source = source / program439_relative
        program439_output = output / program439_relative
        program439_translation = resolve_path(
            program439_config.get("translation"), base
        )
        program439_proofread_map = resolve_path(
            program439_config.get(
                "proofread_map", "work/fonts/proofread/program-439/glyphs.csv"
            ), base
        )
        if program439_translation is None or not program439_translation.is_file():
            raise ValueError(f"missing PROGRAM.439 translation: {program439_translation}")
        program439_font = resolve_path(
            program439_config.get("font", "work/fonts/ZLabsRoundPix_16px_M_CN.ttf"),
            base,
        )
        program439_assignments = resolve_path(
            program439_config.get("assignments_output", "work/fonts/program439-assignments.csv"),
            base,
        )
        program439_map = resolve_path(
            program439_config.get("map_output", "work/fonts/program439-effective-glyph-map.csv"),
            base,
        )
        program439_report = rebuild_program439.rebuild(
            program439_source, program439_output, program439_translation,
            program439_proofread_map, program439_font,
            int(program439_config.get("font_size", 16)),
            int(program439_config.get("threshold", 128)),
            int(program439_config.get("baseline_y", 14)),
            program439_assignments, program439_map,
        )

    extension_report = None
    extension = None
    # Keep the original image during glyph-allocation prepass.  The prepass
    # only needs original state legality plus a permissive continuation after
    # an extension token; serializing a full 0x800-state tree here wastes the
    # module's runtime-safe tail before the final transition set is known.
    codec_program004_data = program004_data
    if extension_enabled:
        extension = load_module("program004_extension", ROOT / "tools" / "extend_program004.py")

    base_glyph_map = resolve_path(
        auto_config.get("base_map") if auto_enabled else None, base
    ) or (base / "work/fonts/proofread/font-00/glyphs.csv")
    glyph_map = resolve_path(manifest.get("glyph_map"), base)
    if glyph_map is None:
        glyph_map = (base / "work/build/glyphs-with-cn.csv"
                     if auto_enabled else base_glyph_map)
    program004_output = output / program004_relative
    font_config = manifest.get("font")
    if font_config is not None and not isinstance(font_config, dict):
        raise ValueError("font must be an object")
    font_path = resolve_path(font_config.get("font"), base) if font_config else None
    assignment_path = (
        resolve_path(font_config.get("assignments"), base)
        if font_config and font_config.get("assignments") else None
    )
    if auto_enabled and assignment_path is None:
        assignment_path = resolve_path(
            auto_config.get("assignments"), base
        ) or (base / "work/build/chinese-assignments.csv")
    font00_intermediate_report = None
    if font00_enabled:
        font00_extra_translations = []
        if items_enabled:
            font00_item_translation = resolve_path(
                items_config.get("translation"), base
            )
            if font00_item_translation is None or not font00_item_translation.is_file():
                raise ValueError(
                    f"missing PROGRAM.004 item translation: {font00_item_translation}"
                )
            font00_extra_translations.append(font00_item_translation)
        font00_intermediate_report = run_font00_intermediates(
            base, font00_config, font00_extra_translations,
            font00_extra_translations if items_enabled else None,
            (extension.MISSING_DRAM_MESSAGE
             if dram_config.get("missing_dram_warning", False)
             and extension is not None else None),
        )
        generated_dir = Path(font00_intermediate_report["output_dir"])
        generated_map = generated_dir / "effective-glyph-map.csv"
        generated_assignments = generated_dir / "font00-assignments.csv"
        if not generated_map.is_file() or not generated_assignments.is_file():
            raise RuntimeError(
                "font-00 intermediate generator did not produce the required map files"
            )
        if font00_config.get("use_for_build", True):
            if not auto_enabled:
                raise ValueError(
                    "font00_intermediates.use_for_build requires auto_glyphs"
                )
            glyph_map = generated_map
            assignment_path = generated_assignments
    font01_intermediate_report = None
    item_translation_path = None
    item_metadata_path = None
    font01_font_config: dict[str, Any] | None = None
    font01_map_path = None
    font01_assignment_path = None
    font01_glyph_map: dict[int, str] | None = None
    direct_catalog_path = None
    direct_translation_path = None
    if direct_text_enabled:
        direct_catalog_path = resolve_path(direct_text_config.get("catalog"), base)
        direct_translation_path = resolve_path(
            direct_text_config.get("translation"), base
        )
        if (direct_catalog_path is None or not direct_catalog_path.is_file() or
                direct_translation_path is None or not direct_translation_path.is_file()):
            raise ValueError("missing PROGRAM.004 direct-text catalog or translation")
    if items_enabled:
        item_translation_path = resolve_path(items_config.get("translation"), base)
        item_metadata_path = resolve_path(items_config.get("metadata"), base)
        if item_translation_path is None or not item_translation_path.is_file():
            raise ValueError(f"missing PROGRAM.004 item translation: {item_translation_path}")
        intermediate_config = items_config.get("font01_intermediates", {})
        if not isinstance(intermediate_config, dict):
            raise ValueError("program004_items.font01_intermediates must be an object")
        intermediate_config = dict(intermediate_config)
        intermediate_config.setdefault("translation", str(item_translation_path))
        intermediate_config.setdefault(
            "extra_translations",
            [str(resolve_path(resource["candidate"], base))
             for resource in resources
             if isinstance(resource, dict) and resource.get("candidate")],
        )
        font01_intermediate_report = run_font01_intermediates(base, intermediate_config)
        generated_dir = Path(font01_intermediate_report["output_dir"])
        font01_map_path = generated_dir / "font01-effective-glyph-map.csv"
        font01_assignment_path = generated_dir / "font01-assignments.csv"
        if font00_intermediate_report is None:
            raise RuntimeError(
                "PROGRAM.004 items require font-00 intermediates for shared glyphs"
            )
        if not font01_map_path.is_file() or not font01_assignment_path.is_file():
            raise RuntimeError(
                "font-01 intermediate generator did not produce the required map files"
            )
        font00_inventory_path = (
            Path(font00_intermediate_report["output_dir"])
            / "translation-inventory.json"
        )
        font01_inventory_path = generated_dir / "font01-inventory.json"
        font00_inventory = json.loads(
            font00_inventory_path.read_text(encoding="utf-8")
        )
        font01_inventory = json.loads(
            font01_inventory_path.read_text(encoding="utf-8")
        )
        if font00_inventory.get("shared_assignments") != font01_inventory.get(
                "shared_assignments"):
            raise RuntimeError(
                "font-00/font-01 shared glyph token assignments differ; "
                "refusing to build PROGRAM.004 items"
            )
        font01_glyph_map = rebuild.load_glyph_map(font01_map_path)
        configured_font01 = items_config.get("font", {})
        if not isinstance(configured_font01, dict):
            raise ValueError("program004_items.font must be an object")
        font01_font_config = dict(configured_font01)
        font01_font_config.setdefault("assignments", str(font01_assignment_path))
        font01_font_config.setdefault("glyph_map", str(font01_map_path))
    font_report = None
    item_report = None
    direct_text_report = None
    font01_report = None
    name_report = None

    name_config = manifest.get("program004_names", False)
    if name_config and not isinstance(name_config, dict):
        raise ValueError("program004_names must be an object")
    name_translation_path = (
        resolve_path(name_config.get("translation"), base)
        if name_config else None
    )
    name_metadata_path = (
        resolve_path(name_config.get("metadata"), base)
        if name_config and name_config.get("metadata") else None
    )
    if name_translation_path is not None and not name_translation_path.is_file():
        raise ValueError(f"missing PROGRAM.004 name translation: {name_translation_path}")
    preserve_controls = bool(manifest.get("preserve_controls", True))
    reports = []
    prepared_catalogs: dict[str, dict[str, Any]] = {}
    assignment_rows: dict[int, str] = {}
    effective_glyph_map = rebuild.load_glyph_map(base_glyph_map)
    available: set[int] = set()
    source_used_glyphs: set[int] = set()
    if auto_enabled:
        assignment_rows = rebuild.load_assignment_map(assignment_path, glyph_last)
        for token, char in assignment_rows.items():
            effective_glyph_map[token] = char
        source_codec = rebuild.Codebook(program004_data)
        used_source_tokens: set[int] = set()
        for resource in resources:
            raw_resource = (source / Path(resource["path"])).read_bytes()
            for item in rebuild.resource_for_path(
                    Path(resource["path"]), raw_resource).entries:
                if not item["payload"]:
                    continue
                used_source_tokens.update(source_codec.decode(item["payload"])["tokens"])
        source_used_glyphs = {
            token for token in used_source_tokens
            if GLYPH_FIRST <= token <= glyph_last and token != TERMINATOR
        }
        # Extended builds allocate automatically from the new physical range.
        # The legacy codec keeps its historical allocator range. In either
        # mode, explicit assignments may intentionally replace an old glyph
        # slot with a translated glyph.
        allocation_first = (EXTENDED_GLYPH_FIRST if extension_enabled
                             else GLYPH_FIRST)
        available = set(range(allocation_first, glyph_last + 1))
        available -= used_source_tokens
        available -= set(assignment_rows)

    if extension_enabled:
        # Allocate first, then serialize the exact state->token transitions
        # that the translations require. This lets a new glyph follow any
        # original state without expanding every original tree in the image.
        if auto_enabled:
            for resource in resources:
                resource_relative = Path(resource["path"])
                candidate_path = resolve_path(resource.get("candidate"), base)
                if candidate_path is None:
                    continue
                source_path = source / resource_relative
                catalog = rebuild.extract_catalog(
                    source_path, program004_data, base_glyph_map,
                )
                translations = rebuild.load_text_candidate(
                    candidate_path,
                    catalog,
                )
                if font00_enabled and font00_config.get("use_for_build", True):
                    prepared = prepare_catalog_with_fixed_map(
                        catalog, translations, effective_glyph_map,
                        glyph_last, preserve_controls, rebuild,
                        resource_path=resource_relative,
                        font01_glyph_map=font01_glyph_map,
                    )
                    new_assignments = {}
                else:
                    prepared, new_assignments = rebuild.compile_catalog_auto(
                        catalog, translations, effective_glyph_map,
                        codec_program004_data, preserve_controls, available,
                        state_count=(rebuild.STATE_COUNT
                                     if codec_program004_data is program004_data
                                     else state_count),
                        # Missing original-state edges are rebuilt in the final
                        # tree, so a deterministic mapped-token choice avoids
                        # allocating needless alternate glyph slots.
                        greedy=True,
                        last_token=glyph_last,
                        allow_extension_tokens=True,
                        allocation_only=True,
                        # The allocation prepass reads the original 10-bit
                        # PROGRAM.004 tree. The widened 11-bit leaf width only
                        # applies after the final extension tree is serialized.
                        value_bits=(rebuild.Codebook(program004_data).value_bits
                                    if codec_program004_data is program004_data
                                    else value_bits),
                    )
                prepared_catalogs[str(resource_relative)] = prepared
                for char, tokens in new_assignments.items():
                    for token in tokens:
                        assignment_rows[token] = char

        transitions: dict[int, set[int]] = {}
        original_transition_codec = rebuild.Codebook(program004_data)

        def record_transition(state: int, token: int) -> None:
            # The final tree must add any edge that the original 10-bit tree
            # could not encode. This includes changed layout controls and the
            # implicit terminator after a translated final control token.
            if (state >= rebuild.STATE_COUNT or
                    token not in original_transition_codec.by_state.get(state, {})):
                transitions.setdefault(state, set()).add(token)

        for catalog in prepared_catalogs.values():
            for entry in catalog.get("entries", []):
                state = rebuild.TERMINATOR
                for token in list(entry.get("translation_tokens", [])) + [rebuild.TERMINATOR]:
                    token = int(token)
                    # Record both sides of an extension boundary. The first
                    # edge adds the glyph to an original state; later edges
                    # define the compact continuation tree used by extension
                    # states.
                    record_transition(state, token)
                    state = int(token)
        # Legacy catalog/translations resources do not go through the
        # candidate allocator above, but their translated token paths still
        # have to be present before the extended state table is emitted.
        manual_map = (effective_glyph_map if auto_enabled
                      else rebuild.load_glyph_map(glyph_map))
        for resource in resources:
            if resolve_path(resource.get("candidate"), base) is not None:
                continue
            resource_relative = Path(resource["path"])
            catalog_path = resolve_path(resource.get("catalog"), base)
            translations_path = resolve_path(resource.get("translations"), base)
            if catalog_path is None or translations_path is None:
                continue
            catalog = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
            translations = rebuild.translation_entries(
                json.loads(translations_path.read_text(encoding="utf-8-sig"))
            )
            for entry in catalog.get("entries", []):
                key = int(entry["key"])
                original = rebuild.normalize_tokens(entry.get("original_tokens", []))
                if key in translations:
                    entry_map = manual_map
                    if (font01_glyph_map is not None and
                            font_routing.selector_uses_font01(resource_relative, key,
                                                               original)):
                        entry_map = font01_glyph_map
                    tokens = rebuild.parse_editable_text(
                        translations[key], entry_map, key, glyph_last
                    )
                    tokens = rebuild.preserve_parameterized_tokens(
                        original, tokens, key
                    )
                    if preserve_controls and rebuild.protected_sequence(original) != \
                            rebuild.protected_sequence(tokens):
                        raise ValueError(
                            f"selector 0x{key:02X}: protected controls changed"
                        )
                else:
                    tokens = original
                state = rebuild.TERMINATOR
                for token in [*tokens, rebuild.TERMINATOR]:
                    token = int(token)
                    record_transition(state, token)
                    state = token
        # The manifest's 0x800/0x7FF values define the 11-bit capacity.  The
        # physical state table only needs entries through the highest token
        # used by this build; leaving unused high states out keeps the table
        # and continuation tree inside the signed-offset window.
        used_tokens = {
            int(token)
            for values in transitions.values()
            for token in values
        }
        used_tokens.update(int(state) for state in transitions)
        effective_token_max = max(
            rebuild.TERMINATOR, *used_tokens, *assignment_rows.keys()
        )
        effective_state_count = max(
            rebuild.STATE_COUNT + 1, effective_token_max + 1
        )
        if effective_state_count > state_count:
            raise ValueError(
                "translated token usage exceeds the configured 11-bit state capacity: "
                f"highest=0x{effective_token_max:03X}, capacity=0x{state_count - 1:03X}"
            )
        tree_limit = extension.TREE_VIRTUAL_END
        stage_font_externally = (
            isinstance(dram_config, dict)
            and str(dram_config.get("source_mode", "")) in (
                "p004_segments", "p004_old_plus_p352", "cd_file"
            )
        )
        physical_program004_data, extension_report = extension.extend_bytes(
            program004_data, transitions, state_count=effective_state_count,
            token_max=effective_token_max, value_bits=value_bits,
            tree_limit=tree_limit,
            copy_font=not stage_font_externally,
            external_codebook=(
                isinstance(dram_config, dict)
                and str(dram_config.get("source_mode", "")) == "cd_file"
            ),
        )
        codec_program004_data = extension.materialize_virtual_codebook(
            physical_program004_data, extension_report["tree"]
        )
        program004_output = output / program004_relative
        program004_output.write_bytes(physical_program004_data)

    if name_translation_path is not None:
        name_data = program004_output.read_bytes()
        name_data, name_report = name_rebuild.rewrite_name_table(
            name_data,
            name_translation_path,
            None,
            name_rebuild.load_glyph_map(glyph_map),
            name_metadata_path,
        )
        program004_output.write_bytes(name_data)

    if items_enabled:
        item_data = program004_output.read_bytes()
        font01_item_glyphs = item_rebuild.load_glyph_map(font01_map_path)
        font00_item_glyphs = item_rebuild.load_glyph_map(glyph_map)
        item_data, item_report = item_rebuild.rewrite_item_table(
            item_data,
            program004_data,
            item_translation_path,
            font01_item_glyphs,
            item_metadata_path,
            font00_glyphs=font00_item_glyphs,
            shared_glyphs=font01_item_glyphs,
        )
        program004_output.write_bytes(item_data)

    if direct_text_enabled:
        direct_data, direct_text_report = direct_text_rebuild.rewrite(
            program004_output.read_bytes(), program004_data,
            direct_catalog_path, direct_translation_path,
            direct_text_rebuild.load_glyph_map(glyph_map),
        )
        program004_output.write_bytes(direct_data)

    for resource in resources:
        resource_relative = Path(resource["path"])
        source_path = source / resource_relative
        output_path = output / resource_relative
        candidate_path = resolve_path(resource.get("candidate"), base)
        prepared_key = str(resource_relative)
        if prepared_key in prepared_catalogs:
            compiled = prepared_catalogs[prepared_key]
        elif auto_enabled and candidate_path is not None:
            catalog = rebuild.extract_catalog(
                source_path, program004_data, base_glyph_map,
            )
            translations = rebuild.load_text_candidate(
                candidate_path,
                catalog,
            )
            compiled, new_assignments = rebuild.compile_catalog_auto(
                catalog, translations, effective_glyph_map, codec_program004_data,
                preserve_controls, available,
                state_count=effective_state_count,
                last_token=glyph_last,
                value_bits=value_bits,
            )
            for char, tokens in new_assignments.items():
                for token in tokens:
                    assignment_rows[token] = char
        else:
            catalog_path = resolve_path(resource.get("catalog"), base)
            translations_path = resolve_path(resource.get("translations"), base)
            if catalog_path is None or translations_path is None:
                raise ValueError(f"{resource_relative}: catalog and translations are required")
            catalog = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
            translations = rebuild.translation_entries(
                json.loads(translations_path.read_text(encoding="utf-8-sig"))
            )
            compile_map = (effective_glyph_map if auto_enabled
                           else rebuild.load_glyph_map(glyph_map))
            compiled = rebuild.compile_catalog(
                catalog, translations, compile_map,
                codec_program004_data, preserve_controls, effective_state_count,
                value_bits=value_bits,
            )
        try:
            reports.append(rebuild.build_resource_catalog(
                source_path, compiled, output_path, codec_program004_data,
                preserve_controls, effective_state_count, value_bits=value_bits,
                selector_relocation=(
                    relocation_enabled and resource_relative not in selector_dram_paths
                ),
                allow_grow=relocation_allow_grow,
                selector_dram=(
                    selector_dram_enabled and resource_relative in selector_dram_paths
                ),
            ))
        except ValueError as error:
            raise ValueError(f"{resource_relative}: {error}") from error

    codebook_resource_reports: list[dict[str, Any]] = []
    if extension_enabled and manifest.get("reencode_codebook_resources", True):
        codebook_resource_reports.extend({
            "path": str(Path(resource["path"])),
            "status": "built",
            "via": "resource",
        } for resource in resources)
        reencode_skip = {Path(resource["path"]) for resource in resources}
        if program506_enabled:
            reencode_skip.add(program506_relative)
        codebook_resource_reports = reencode_codebook_resources(
            source, output, program004_data, codec_program004_data,
            effective_state_count, value_bits,
            reencode_skip | selector_dram_paths,
            rebuild,
            selector_relocation=relocation_enabled,
            allow_grow=relocation_allow_grow,
        ) + codebook_resource_reports

    image_report = None
    if image_enabled:
        image_report = image_rebuild.apply(
            imageori, imageedit, source, output
        )
    generic_image_report = None
    if generic_image_config:
        generic_image_report = generic_image_rebuild.apply(
            generic_imageori, generic_imageedit, source, output
        )

    if auto_enabled:
        if assignment_path is None:
            raise ValueError("automatic glyph allocation requires an assignment path")
        write_assignment_map(assignment_path, assignment_rows)
        write_glyph_map(glyph_map, effective_glyph_map, glyph_last)

    if font_config:
        if font_path is None or assignment_path is None:
            raise ValueError("font requires font and assignments")
        if auto_enabled and not assignment_rows:
            font_report = {"skipped": "no Chinese glyph assignments"}
        else:
            font_report = font_patcher.patch(
                program004_output, program004_output, font_path, assignment_path,
                int(font_config.get("font_size", 13)),
                int(font_config.get("threshold", 96)),
                bool(font_config.get("pixel_font", False)),
                glyph_last,
                external_extension=stage_font_externally,
            )
            if stage_font_externally:
                extension_payload = font_patcher.build_extension_payload(
                    program004_output,
                    font_path,
                    assignment_path,
                    int(font_config.get("font_size", 13)),
                    int(font_config.get("threshold", 96)),
                    bool(font_config.get("pixel_font", False)),
                    glyph_last,
                )
                font_report["extension_payload_hex"] = extension_payload[
                    "payload_hex"
                ]

                font_report["extension_payload_bytes"] = len(
                    extension_payload["payload"]
                )
                font_report["extension_bitmap_bytes"] = extension_payload[
                    "extension_bitmap_bytes"
                ]
                font_report["extension_count"] = extension_payload[
                    "extension_count"
                ]
                font_report["forced_right_crop_glyphs"] = [
                    *font_report.get("forced_right_crop_glyphs", []),
                    *extension_payload.get("forced_right_crop_glyphs", []),
                ]

    if items_enabled and font01_font_config:
        font01_last_value = font01_intermediate_report.get("last_token", "0x13B") \
            if font01_intermediate_report else "0x13B"
        font01_last_token = (
            int(font01_last_value, 0)
            if isinstance(font01_last_value, str) else int(font01_last_value)
        )
        font01_external = font01_last_token > font01_patcher.ORIGINAL_LAST_TOKEN
        if font01_external and not dram_enabled:
            raise ValueError(
                "expanded font-01 item glyphs require dram_font for runtime installation"
            )
        font01_report = font01_patcher.patch(
            program004_output,
            program004_output,
            resolve_path(font01_font_config.get("font"), base),
            resolve_path(font01_font_config.get("assignments"), base),
            int(font01_font_config.get("font_size", 10)),
            int(font01_font_config.get("threshold", 128)),
            bool(font01_font_config.get("pixel_font", True)),
            font01_last_token,
            external_extension=font01_external,
        )
        if font01_external:
            font01_payload = font01_patcher.build_extension_payload(
                program004_output,
                resolve_path(font01_font_config.get("font"), base),
                resolve_path(font01_font_config.get("assignments"), base),
                int(font01_font_config.get("font_size", 10)),
                int(font01_font_config.get("threshold", 128)),
                bool(font01_font_config.get("pixel_font", True)),
                font01_last_token,
            )
            font01_report["extension_payload_hex"] = font01_payload["payload_hex"]
            font01_report["extension_payload_bytes"] = len(font01_payload["payload"])
            font01_report["bitmap_bytes"] = font01_payload["bitmap_bytes"]
            font01_report["advance_bytes"] = font01_payload["advance_bytes"]
            font01_report["glyph_count"] = font01_payload["glyph_count"]
            font01_report["patched_glyphs"] = font01_payload["patched_glyphs"]
            font01_report["forced_right_crop_glyphs"] = [
                *font01_report.get("forced_right_crop_glyphs", []),
                *font01_payload.get("forced_right_crop_glyphs", []),
            ]

    font_crop_warnings = []
    for font_name, patch_report in (
            ("font00", font_report), ("font01", font01_report)):
        if not patch_report:
            continue
        for item in patch_report.get("forced_right_crop_glyphs", []):
            warning = {"font": font_name, **item}
            font_crop_warnings.append(warning)
            print(
                "[font-crop] forced right crop: "
                f"font={font_name} char={item['char']!r} "
                f"token={item['token']} native_width={item['native_width']}",
                file=sys.stderr,
            )

    dram_report = None
    if dram_enabled:
        if not extension_enabled or extension is None:
            raise ValueError("dram_font requires program004_codec=extended_variable")
        if not font_report or font_report.get("skipped"):
            raise ValueError("dram_font requires a patched extended dialogue font")
        install_report = dict(font_report)
        if font01_report is not None:
            install_report["font01"] = font01_report
        if extension_report and extension_report.get("tree"):
            tree_report = extension_report["tree"]
            install_report["tree_storage_end"] = tree_report["storage_end"]
            install_report["tree_staging_segments"] = extension_report["tree"].get(
                "staging_segments", []
            )
            install_report["tree_staging_end"] = extension_report["tree"].get(
                "staging_end", 0
            )
            if tree_report.get("_external_codebook") is not None:
                install_report["external_codebook"] = tree_report[
                    "_external_codebook"
                ]
                install_report["external_codebook_table_offset"] = tree_report[
                    "external_codebook_table_offset"
                ]
                install_report["external_codebook_blob_start"] = tree_report[
                    "external_codebook_blob_start"
                ]
                install_report["external_codebook_blob_end"] = tree_report[
                    "external_codebook_blob_end"
                ]
        final_program004 = program004_output.read_bytes()
        if dram_config.get('missing_dram_warning', False):
            install_report['missing_dram_warning'] = extension.prepare_dram_warning(
                final_program004, effective_glyph_map)
        dram_install_config = dict(dram_config)
        selector_tables: list[dict[str, Any]] = []
        for resource_report in reports:
            selector_block = resource_report.pop("_selector_block", None)
            if selector_block is None:
                continue
            if not isinstance(selector_block, bytes):
                raise ValueError("selector DRAM block is not raw bytes")
            selector_tables.append({
                "path": str(Path(resource_report["output"]).relative_to(output)),
                "resource_id": int(resource_report["resource_id"]),
                "record_count": int(resource_report["record_count"]),
                "sha256": str(resource_report["selector_table_sha256"]),
                "block": selector_block,
            })
        if selector_dram_enabled:
            built_paths = {Path(item["path"]) for item in selector_tables}
            if built_paths != selector_dram_paths:
                raise ValueError(
                    "selector_dram resources were not all built: "
                    f"expected={sorted(map(str, selector_dram_paths))}, "
                    f"built={sorted(map(str, built_paths))}"
                )
        cd_payload_relative = None
        if str(dram_config.get("source_mode", "")) == "cd_file":
            cd_payload_relative = Path(
                dram_config.get("cd_file", "ZZCN/ZZCN.BIN")
            )
            directory_file_id, payload_file_id, restore_directory_file_id = iso_file_ids(
                source, cd_payload_relative, program004_relative.parent.as_posix()
            )
            dram_install_config["cd_directory_file_id"] = directory_file_id
            dram_install_config["cd_file_id"] = payload_file_id
            dram_install_config["cd_restore_directory_file_id"] = restore_directory_file_id
        final_program004, dram_report = extension.install_dram_font(
            final_program004, install_report, dram_install_config,
            selector_tables=selector_tables,
        )
        program004_output.write_bytes(final_program004)
        if selector_dram_enabled:
            for selector_info in dram_report.get("selector_tables", []):
                selector_path = (output / Path(selector_info["path"])).resolve()
                if not selector_path.is_file():
                    raise ValueError(f"selector DRAM resource is missing: {selector_path}")
                resource_data = bytearray(selector_path.read_bytes())
                if len(resource_data) != 0x10000:
                    raise ValueError(
                        f"selector DRAM resource is not 64 KiB: {selector_path} "
                        f"({len(resource_data)} bytes)"
                    )
                old_pointer = struct.unpack_from(">I", resource_data, 4)[0]
                struct.pack_into(">I", resource_data, 4,
                                 int(selector_info["dram_address"]))
                selector_path.write_bytes(resource_data)
                if selector_path.name.upper() == 'PROGRAM.517':
                    final_program004, resident_report = redirect_resident_selector(
                        final_program004, program004_data,
                        (source / Path(selector_info['path'])).read_bytes(),
                        int(selector_info['dram_address']),
                    )
                    program004_output.write_bytes(final_program004)
                    dram_report['resident_selector_redirect'] = resident_report
                for resource_report in reports:
                    if Path(resource_report["output"]).resolve() == selector_path:
                        resource_report["selector_dram_pointer"] = {
                            "old": f"0x{old_pointer:08X}",
                            "new": f"0x{int(selector_info['dram_address']):08X}",
                            "payload_offset": int(selector_info["payload_offset"]),
                            "payload_size": int(selector_info["payload_size"]),
                        }
                        resource_report["output_size"] = len(resource_data)
                        break
        cd_payload = dram_report.pop("_cd_payload", None)
        if cd_payload is not None:
            if cd_payload_relative is None or not isinstance(cd_payload, bytes):
                raise ValueError("CD DRAM payload configuration is inconsistent")
            cd_payload_path = output / cd_payload_relative
            if (source / cd_payload_relative).exists():
                raise ValueError(
                    f"generated CD DRAM payload already exists in source tree: "
                    f"{source / cd_payload_relative}"
                )
            cd_payload_path.parent.mkdir(parents=True, exist_ok=True)
            cd_payload_path.write_bytes(cd_payload)
            dram_report["cd_payload_file"] = str(cd_payload_path)
            dram_report["cd_payload_iso_path"] = (
                "/" + "/".join(part.upper() for part in cd_payload_relative.parts)
                + ";1"
            )
        p352_payload = dram_report.pop("_p352_external_payload", None)
        if p352_payload is not None:
            if not isinstance(p352_payload, bytes):
                raise ValueError("P352 external payload is not raw bytes")
            external_p352 = dram_config.get("external_p352", {})
            if not isinstance(external_p352, dict):
                raise ValueError("dram_font.external_p352 must be an object")
            p352_relative = Path(external_p352.get(
                "file", "D_SAVIOR/PROGRAM.352"
            ))
            p352_path = output / p352_relative
            if not p352_path.is_file():
                raise ValueError(f"missing external P352 resource: {p352_path}")
            append_value = dram_config.get("p352_append_offset")
            if append_value is None:
                raise ValueError(
                    "p004_old_plus_p352 requires dram_font.p352_append_offset"
                )
            append_offset = (int(append_value, 0)
                             if isinstance(append_value, str)
                             else int(append_value))
            original_size = p352_path.stat().st_size
            if original_size != append_offset:
                raise ValueError(
                    "P352 append offset must equal the original file size: "
                    f"offset=0x{append_offset:X}, size=0x{original_size:X}"
                )
            with p352_path.open("ab") as handle:
                handle.write(p352_payload)
            final_size = p352_path.stat().st_size
            expected_size = append_offset + len(p352_payload)
            if final_size != expected_size:
                raise ValueError(
                    f"P352 append size mismatch: expected 0x{expected_size:X}, "
                    f"got 0x{final_size:X}"
                )
            dram_report["p352_file"] = str(p352_path)
            dram_report["p352_append_offset"] = append_offset
            dram_report["p352_file_end"] = final_size
            dram_report["p352_payload_size"] = len(p352_payload)
        if dram_report.get("code_storage") == "ip_high":
            code_hex = dram_report.get("code_blob")
            if not isinstance(code_hex, str):
                raise ValueError("high-memory DRAM hook did not return a code blob")
            bootstrap_hex = dram_report.get("bootstrap_blob")
            if not isinstance(bootstrap_hex, str):
                raise ValueError("high-memory DRAM hook did not return an IP bootstrap blob")
            try:
                code_blob = bytes.fromhex(code_hex)
                bootstrap_blob = bytes.fromhex(bootstrap_hex)
            except ValueError as error:
                raise ValueError("high-memory DRAM hook blob is not hexadecimal") from error
            ip_source = base / "work" / "staging" / "ip.bin"
            if not ip_source.is_file():
                raise ValueError(f"missing IP.BIN source for high-memory hook: {ip_source}")
            ip_data = bytearray(ip_source.read_bytes())
            code_address = int(dram_report["code_address"])
            source_address = int(dram_report["ip_code_source_address"])
            bootstrap_address = int(dram_report["ip_bootstrap_address"])
            ip_base_value = dram_report.get("ip_base", 0x06002000)
            ip_base = int(ip_base_value, 0) if isinstance(ip_base_value, str) else int(ip_base_value)
            ranges = [
                ("main hook source", source_address - ip_base, code_blob),
                ("bootstrap", bootstrap_address - ip_base, bootstrap_blob),
            ]
            # A seventeen-kilobyte relocated tree does not belong inside the
            # hook code, so the builder can stage it as its own IP.BIN block and
            # have the hook copy it straight into the cartridge.
            tree_address = dram_report.get("codebook_tree_source_address")
            if tree_address is not None:
                tree_address = int(tree_address)
                tree_start = int(extension_report["tree"]["storage_start"])
                tree_end = int(install_report["tree_storage_end"])
                tree_bytes = final_program004[tree_start:tree_end]
                if len(tree_bytes) != int(dram_report["codebook_tree_size"]):
                    raise ValueError(
                        "staged codebook tree size does not match the build report"
                    )
                ranges.append(("codebook tree", tree_address - ip_base, tree_bytes))
            for name, ip_offset, blob in ranges:
                if ip_offset < 0 or ip_offset + len(blob) > len(ip_data):
                    raise ValueError(f"high-memory DRAM {name} does not fit in IP.BIN")
                if ip_offset % 2:
                    raise ValueError(f"high-memory DRAM {name} offset is not word aligned")
            allow_nonzero_ip_overwrite = bool(
                dram_config.get("allow_nonzero_ip_overwrite", False)
            )
            for name, ip_offset, blob in ranges:
                existing = bytes(ip_data[ip_offset:ip_offset + len(blob)])
                if (not allow_nonzero_ip_overwrite and
                        existing not in (b"\0" * len(blob), blob)):
                    raise ValueError(
                        f"high-memory DRAM {name} would overwrite non-zero IP.BIN data"
                    )
                ip_data[ip_offset:ip_offset + len(blob)] = blob
            ip_output = base / "work" / "build" / "ip-high-hook.bin"
            ip_output.write_bytes(ip_data)
            dram_report["ip_source"] = str(ip_source)
            dram_report["ip_output"] = str(ip_output)
            dram_report["ip_base"] = ip_base
            dram_report["ip_code_source_offset"] = source_address - ip_base
            dram_report["ip_bootstrap_offset"] = bootstrap_address - ip_base
            dram_report["ip_code_source_capacity"] = len(ip_data) - (source_address - ip_base)
            dram_report["ip_bootstrap_capacity"] = len(ip_data) - (bootstrap_address - ip_base)
            dram_report["ip_ranges"] = [
                {"name": name, "ip_offset": ip_offset, "bytes": len(blob)}
                for name, ip_offset, blob in ranges
            ]
            dram_report["code_address"] = code_address
        if extension_report and extension_report.get("tree"):
            for private_key in (
                "_external_virtual_codebook",
                "_external_codebook",
            ):
                extension_report["tree"].pop(private_key, None)
        source_file = dram_config.get("source_file")
        source_offset = dram_config.get("source_file_offset")
        if source_file and source_offset is not None:
            source_path = output / source_file
            source_offset = int(source_offset, 0) if isinstance(source_offset, str) else int(source_offset)
            payload_start, payload_end = install_report["bitmap_file_range"]
            if dram_config.get("source_mode") in ("split", "split_embedded"):
                extension_count = int(dram_report.get("extension_glyph_count", 0))
                payload_hex = dram_report.get("extension_payload")
                if extension_count <= 0 or not payload_hex:
                    raise ValueError("split DRAM font source has no extension glyph payload")
                try:
                    payload = bytes.fromhex(payload_hex)
                except ValueError as error:
                    raise ValueError("split DRAM font source payload is not hexadecimal") from error
                extension_bitmap_bits = (
                    7 + extension.FONT_WIDTH * extension.FONT_HEIGHT
                    + extension_count * extension.FONT_WIDTH * extension.FONT_HEIGHT
                )
                extension_bitmap_bytes = (extension_bitmap_bits + 7) // 8
                # Keep the physical 0x30A terminator advance before the
                # extension glyph advances in the external DRAM payload.
                expected_payload_size = extension_bitmap_bytes + extension_count + 1
                if len(payload) != expected_payload_size:
                    raise ValueError(
                        "split DRAM font source payload size mismatch: "
                        f"expected {expected_payload_size}, got {len(payload)}"
                    )
            else:
                payload_end += install_report["glyph_count"]
                payload = final_program004[payload_start:payload_end]
            with source_path.open("r+b") as handle:
                handle.seek(source_offset)
                existing = handle.read(len(payload))
                if len(existing) != len(payload):
                    raise ValueError("DRAM font source range exceeds the source resource")
                if existing != b"\0" * len(payload):
                    raise ValueError("DRAM font source range is not zero-filled")
                handle.seek(source_offset)
                handle.write(payload)
            dram_report["source_file"] = str(source_path)
            dram_report["source_file_offset"] = source_offset
            dram_report["source_file_end"] = source_offset + len(payload)

    report = {
        "manifest": str(manifest_path),
        "source": str(source),
        "output": str(output),
        "glyph_map": str(glyph_map),
        "program004_codec": codebook_mode,
        "auto_glyphs": auto_enabled,
        "assignments": str(assignment_path) if assignment_path else None,
        "font00_intermediates": font00_intermediate_report,
        "font01_intermediates": font01_intermediate_report,
        "allocated_tokens": len(assignment_rows),
        "glyph_capacity": {
            "first_token": f"0x{GLYPH_FIRST:03X}",
            "last_token": f"0x{glyph_last:03X}",
            "terminator": f"0x{TERMINATOR:03X}",
            "physical_slots": glyph_last - GLYPH_FIRST + 1,
            "usable_slots": glyph_last - GLYPH_FIRST,
            "source_used_glyphs": len(source_used_glyphs) if auto_enabled else None,
            "available_before_translation": len(available) if auto_enabled else None,
        },
        "preserve_controls": preserve_controls,
        "reencode_codebook_resources": bool(
            extension_enabled and manifest.get("reencode_codebook_resources", True)
        ),
        "selector_relocation": {
            "enabled": relocation_enabled,
            "allow_grow": relocation_allow_grow,
        },
        "selector_dram": {
            "enabled": selector_dram_enabled,
            "resources": sorted(map(str, selector_dram_paths)),
        },
        "codebook_resources": codebook_resource_reports,
        "program004": str(program004_output),
        "program506": program506_report,
        "program439": program439_report,
        "image_assets": image_report or image_preflight,
        "generic_image_assets": generic_image_report or generic_image_preflight,
        "program004_names": name_report,
        "program004_items": item_report,
        "program004_direct_text": direct_text_report,
        "font": font_report,
        "font01": font01_report,
        "font_crop_warnings": font_crop_warnings,
        "dram_font": dram_report,
        "program004_extension": extension_report,
        "resources": reports,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
    print(json.dumps({
        "output": str(output),
        "program506_patched": bool(program506_report),
        "font_patched": bool(font_report and not font_report.get("skipped")),
        "font01_patched": bool(font01_report),
        "resources": len(reports),
        "changed_entries": sum(
            item["changed_entries"] for item in reports
        ),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
