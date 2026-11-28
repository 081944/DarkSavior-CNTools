"""Bounded SH-2 wrapper analysis for scene calls into image exports.

This reports code references, not scene reachability or loaded-module identity.
It never scans arbitrary script bytes to assert an executed call.
"""
from __future__ import annotations

import struct


def u16(data: bytes, at: int) -> int:
    return struct.unpack_from('>H', data, at)[0]


def u32(data: bytes, at: int) -> int:
    return struct.unpack_from('>I', data, at)[0]


def constant(data: bytes, pc: int) -> tuple[int, int] | None:
    op = u16(data, pc)
    reg = (op >> 8) & 15
    if op >> 12 == 13:
        return reg, u32(data, ((pc + 4) & ~3) + (op & 255) * 4)
    if op >> 12 == 9:
        return reg, struct.unpack_from('>h', data, pc + 4 + (op & 255) * 2)[0]
    if op >> 12 == 14:
        return reg, (op & 255) - (256 if op & 128 else 0)
    return None


def dispatch_tables(data: bytes) -> list[dict]:
    """Recognize header +4 -> SH-2 r0-indexed native function table.

    The self-relation supplies the module base; pointer closure supplies the
    table end. No module filename or fixed native-operation ID is required.
    """
    if len(data) < 16:
        return []
    signature = bytes.fromhex('d1024008001e402b00090009')
    result, search = [], 0
    while (entry := data.find(signature, search)) >= 0:
        search = entry + 2
        base = u32(data, 4) - entry
        if entry % 4 or base % 4 or not (0x200000 <= base < 0x300000
                                      or 0x6000000 <= base < 0x6100000):
            continue
        if entry + 16 > len(data) or u32(data, entry + 12) != base + entry + 16:
            continue
        table, end, targets = entry + 16, len(data), []
        cursor = table
        while cursor + 4 <= end:
            target = u32(data, cursor) - base
            if target % 2 or not cursor + 4 <= target < len(data):
                break
            end = min(end, target)
            targets.append(target)
            cursor += 4
        if targets and cursor == end:
            result.append({'module_base': base, 'entry_offset': entry,
                           'table_offset': table, 'table_end': end, 'targets': targets})
    return result


def follow_wrapper(data: bytes, start: int, export_addresses: set[int]) -> dict | None:
    """Interpret a small, acyclic constant-argument subset, including delays.

    Unknown data instructions or conditional branches stop analysis. An opaque
    call kills all registers; later fresh assignments can establish arguments
    conditional on that call returning. Indirect reads only tag a known export.
    """
    regs: dict[int, int | tuple] = {}
    pc, visited, preceding_calls = start, set(), []

    def assign(at: int) -> bool:
        item = constant(data, at)
        op = u16(data, at)
        if item:
            regs[item[0]] = item[1]
        elif op & 0xF00F == 0x6003:  # mov Rm,Rn
            dst, src = (op >> 8) & 15, (op >> 4) & 15
            regs.pop(dst, None) if src not in regs else regs.update({dst: regs[src]})
        elif op & 0xF00F == 0x6002:  # mov.l @Rm,Rn (an export pointer)
            dst, src = (op >> 8) & 15, (op >> 4) & 15
            address = regs.get(src)
            regs.pop(dst, None)
            if isinstance(address, int) and address in export_addresses:
                regs[dst] = ('export', address)
        elif op in (0x0009, 0x4F22, 0x4F26):  # nop, save/restore PR
            pass
        else:
            return False
        return True

    try:
        for _ in range(96):
            if pc in visited or not 0 <= pc <= len(data) - 4:
                return None
            visited.add(pc)
            op = u16(data, pc)
            if op >> 12 == 10:  # BRA, with executed delay slot
                disp = op & 0xFFF
                if disp & 0x800:
                    disp -= 0x1000
                if not assign(pc + 2):
                    return None
                pc += 4 + disp * 2
                continue
            if op & 0xF0FF == 0x400B:  # JSR, target sampled before delay
                target = regs.get((op >> 8) & 15)
                if not assign(pc + 2):
                    return None
                if isinstance(target, tuple) and target[0] == 'export':
                    if not isinstance(regs.get(4), int) or not isinstance(regs.get(5), int):
                        return None
                    if not 0 <= regs[4] <= 0xFFFF:
                        return None
                    return {'wrapper_offset': start, 'call_offset': pc,
                            'export_pointer_address': target[1], 'slot': regs[4],
                            'duration_argument': regs[5], 'preceding_opaque_calls': preceding_calls,
                            'instruction_offsets': sorted(visited | {pc + 2}),
                            'confidence': 'constant arguments on bounded native wrapper path'}
                preceding_calls.append(pc)
                regs.clear()
                pc += 4
                continue
            if not assign(pc):
                return None
            pc += 2
    except (struct.error, IndexError):
        return None
    return None


def native_image_calls(data: bytes, export_addresses: set[int]) -> list[dict]:
    result = []
    for dispatch in dispatch_tables(data):
        for index, target in enumerate(dispatch['targets']):
            call = follow_wrapper(data, target, export_addresses)
            if call:
                result.append({**call, 'native_operation': index,
                               'dispatcher_offset': dispatch['entry_offset'],
                               'function_pointer_offset': dispatch['table_offset'] + index * 4,
                               'module_base': dispatch['module_base'],
                               'resource_module_binding': 'requires scene load context'})
    return result
