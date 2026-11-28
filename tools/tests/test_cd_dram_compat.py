"""Disc-ID preservation and byte-exact execution of the emitted FIFO loop."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import pycdlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_game_translation as build
import extend_program004 as ext
import rebuild_data_iso
import iso_to_raw


class CdDramCompatibilityTests(unittest.TestCase):
    def test_resident_517_redirect_preserves_images_and_other_program004_bytes(self):
        source = Path(__file__).resolve().parents[2] / 'work/extracted/original/D_SAVIOR'
        original = (source / 'PROGRAM.004').read_bytes()
        module = (source / 'PROGRAM.517').read_bytes()
        self.assertEqual(original[0x2E000:0x3E000], module)
        edited = bytearray(original)
        edited[0x2E000 + 0x8514] ^= 1  # Independent resident image edit.
        edited[0x200] ^= 1  # Unrelated PROGRAM.004 edit.
        result, report = build.redirect_resident_selector(
            bytes(edited), original, module, 0x2242E4F0)
        self.assertEqual(struct.unpack_from('>I', result, 0x2E004)[0], 0x2242E4F0)
        self.assertEqual(result[:0x2E004], edited[:0x2E004])
        self.assertEqual(result[0x2E008:], edited[0x2E008:])
        self.assertEqual(report['old'], '0x002C143C')
        self.assertEqual(report['runtime_address'], '0x002C0000')

    def test_resident_517_redirect_rejects_wrong_source_and_changed_header(self):
        source = Path(__file__).resolve().parents[2] / 'work/extracted/original/D_SAVIOR'
        original = (source / 'PROGRAM.004').read_bytes()
        module = (source / 'PROGRAM.517').read_bytes()
        with self.assertRaisesRegex(ValueError, 'does not match'):
            build.redirect_resident_selector(original, original,
                                             (source / 'PROGRAM.507').read_bytes(),
                                             0x2242E4F0)
        edited = bytearray(original)
        edited[0x2E004] ^= 1
        with self.assertRaisesRegex(ValueError, 'header changed'):
            build.redirect_resident_selector(bytes(edited), original, module,
                                             0x2242E4F0)

    def test_mode1_encoder_matches_original_edc_and_both_parity_fields(self):
        original = Path(__file__).resolve().parents[2] / 'input/original/Dark Savior (Japan) (Track 1).bin'
        with original.open('rb') as handle:
            for lba in (0, 16, 20, 21, 200, 32000, 50000):
                handle.seek(lba * 2352)
                raw = handle.read(2352)
                self.assertEqual(iso_to_raw.encode_sector(raw[16:2064], lba), raw, f'LBA {lba}')

    def hook(self, file_id=2, destination=0x22400000):
        return ext._build_cd_dram_hook(
            0x2BF36C, 0x0600C008, 6, file_id, 100, destination,
            0x22432000, 0x95E6A6C0, ext.TABLE_POINTER_SLOTS, 0x22412B5C,
            restore_directory_file_id=3)

    def test_emitted_sector_loop_preserves_all_bytes(self):
        code, labels = self.hook()
        base = 0x2BF36C
        pc = next(address for label, address in labels.items()
                  if label.startswith('sector_copy_loop_'))
        start = pc
        # Includes distinct halfwords and high bits, detecting lost words,
        # sign extension and unwanted byte/halfword swaps.
        sector = bytes((i * 37 + i // 256) & 255 for i in range(2048))
        out = bytearray(2052)
        out[-4:] = b'KEEP'
        regs = [0] * 16
        regs[2], regs[3], regs[5] = 512, 0x25818000, 0x22400000
        cursor = 0
        condition = False
        for _ in range(512 * 6):
            op = struct.unpack_from('>H', code, pc - base)[0]
            pc += 2
            if op == 0x6032:  # MOV.L @R3,R0, FIFO consumes four bytes.
                self.assertEqual(regs[3], 0x25818000)
                regs[0] = int.from_bytes(sector[cursor:cursor + 4], 'big')
                cursor += 4
            elif op == 0x2502:
                at = regs[5] - 0x22400000
                out[at:at + 4] = regs[0].to_bytes(4, 'big')
            elif op == 0x7504:
                regs[5] += 4
            elif op == 0x4210:
                regs[2] -= 1
                condition = regs[2] == 0
            elif op & 0xFF00 == 0x8F00:
                self.assertEqual(struct.unpack_from('>H', code, pc - base)[0], 9)
                disp = op & 255
                if disp & 128:
                    disp -= 256
                pc = pc + 2 if condition else pc + 2 + disp * 2
                if condition:
                    break
                self.assertEqual(pc, start)
            else:
                self.fail(f'Unexpected FIFO instruction: {op:04X}')
        self.assertTrue(condition)
        self.assertEqual(cursor, 2048)
        self.assertEqual(out, sector + b'KEEP')

    def test_unsupported_paging_and_unaligned_destination_fail_before_build(self):
        with self.assertRaisesRegex(ValueError, 'first directory page'):
            self.hook(file_id=538)
        with self.assertRaisesRegex(ValueError, 'longword aligned'):
            self.hook(destination=0x22400002)

    def test_outer_sector_branch_returns_to_arrival_wait(self):
        code, labels = self.hook()
        base = 0x2BF36C
        loop = next(address for label, address in labels.items()
                    if label.startswith('sector_loop_'))
        done = next(address for label, address in labels.items()
                    if label.startswith('sectors_done_'))
        dt, bt, bra, delay = struct.unpack_from('>4H', code, done - base - 8)
        self.assertEqual(dt, 0x4910)
        self.assertEqual(bt & 0xFF00, 0x8900)
        self.assertEqual(done - 2 + (bt & 255) * 2, done)
        self.assertEqual(bra & 0xF000, 0xA000)
        self.assertEqual(delay, 9)
        displacement = bra & 0xFFF
        if displacement & 0x800:
            displacement -= 0x1000
        self.assertLess(displacement, -128)
        self.assertEqual(done + displacement * 2, loop)

    def test_all_buffered_sectors_transfer_without_csct_arrival_events(self):
        code, labels = self.hook()
        base = 0x2BF36C
        pc = next(address for label, address in labels.items()
                  if label.startswith('sector_loop_'))
        done = next(address for label, address in labels.items()
                    if label.startswith('sectors_done_'))
        regs = [0] * 16
        regs[3:6] = [ext.CD_DATA_PORT, ext.CD_HIRQ, 0x22400000]
        regs[8:10] = [ext.CD_CR1, 100]
        payload = bytes((i * 37 + i // 2048) & 255 for i in range(204800))
        output = bytearray(len(payload))
        registers = [0] * 4
        hirq = 0
        condition = False
        position = 0
        remaining = 100
        count_queries = 0
        commands = []

        for _ in range(400000):
            if pc == done:
                break
            op = struct.unpack_from('>H', code, pc - base)[0]
            current = pc
            pc += 2
            n, m = op >> 8 & 15, op >> 4 & 15
            if op >> 12 == 0xE:
                regs[n] = (op & 255) - (256 if op & 128 else 0)
            elif op >> 12 == 7:
                regs[n] += (op & 255) - (256 if op & 128 else 0)
            elif op & 0xF00F == 0x600C:
                regs[n] = regs[m] & 255
            elif op & 0xF0FF in (0x4018, 0x4028):
                regs[n] <<= 8 if op & 255 == 0x18 else 16
            elif op & 0xF00F == 0x300C:
                regs[n] += regs[m]
            elif op == 0x2401:
                hirq &= regs[0] & 0xFFFF
            elif op == 0x2801:
                index = (regs[8] - ext.CD_CR1) // 4
                registers[index] = regs[0] & 0xFFFF
                if index == 3:
                    command = registers[0] >> 8
                    commands.append(command)
                    hirq = 1  # CSCT deliberately never set.
                    if command == 0x51:
                        count_queries += 1
                        registers[3] = 0 if count_queries <= 3 else remaining
                    elif command == 0x63:
                        self.assertGreater(remaining, 0)
                        self.assertEqual(registers[3], 1)
                        hirq |= 2
                    elif command == 6:
                        self.assertEqual(position % 2048, 0)
                        remaining -= 1
                        hirq |= 0x80
                    else:
                        self.fail(f'Unexpected sector command {command:02X}')
            elif op == 0x6041:
                regs[0] = hirq
            elif op == 0x8586:
                self.assertEqual(regs[8], ext.CD_CR1)
                regs[0] = registers[3]
            elif op == 0x6032:
                regs[0] = int.from_bytes(payload[position:position + 4], 'big')
                position += 4
            elif op == 0x2502:
                at = regs[5] - 0x22400000
                self.assertLessEqual(at + 4, len(output))
                output[at:at + 4] = regs[0].to_bytes(4, 'big')
            elif op & 0xFF00 == 0xC800:
                condition = regs[0] & (op & 255) == 0
            elif op == 0x2008:
                condition = regs[0] == 0
            elif op & 0xF0FF == 0x4010:
                regs[n] -= 1
                condition = regs[n] == 0
            elif op & 0xFF00 in (0x8900, 0x8B00, 0x8F00):
                take = condition if op & 0xFF00 == 0x8900 else not condition
                disp = (op & 255) - (256 if op & 128 else 0)
                if op & 0xFF00 == 0x8F00:
                    self.assertEqual(struct.unpack_from('>H', code, pc - base)[0], 9)
                    pc += 2
                if take:
                    pc = current + 4 + disp * 2
            elif op & 0xF000 == 0xA000:
                self.assertEqual(struct.unpack_from('>H', code, pc - base)[0], 9)
                disp = (op & 0xFFF) - (0x1000 if op & 0x800 else 0)
                pc = current + 4 + disp * 2
            elif op != 9:
                self.fail(f'Unexpected sector-loop instruction {op:04X} at {current:08X}')
        self.assertEqual(pc, done)
        self.assertEqual(remaining, 0)
        self.assertEqual(count_queries, 103)
        self.assertEqual(commands.count(0x63), 100)
        self.assertEqual(commands.count(6), 100)
        self.assertEqual(output, payload)

    def test_ids_match_written_iso_and_original_entries_stay_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'tree'
            (source / 'D_SAVIOR').mkdir(parents=True)
            for name in ('0BOOT.BIN', 'INDEX.HTM', 'README.TXT',
                         'D_SAVIOR/PROGRAM.004', 'D_SAVIOR/PROGRAM.507'):
                (source / name).write_bytes(b'original')
            predicted = build.iso_file_ids(source, Path('ZZCN/ZZCN.BIN'))
            baseline = root / 'baseline.iso'
            rebuild_data_iso.build(source, baseline, None, 'DARK_SAVIOR')
            (source / 'ZZCN').mkdir()
            (source / 'ZZCN/ZZCN.BIN').write_bytes(b'payload')
            candidate = root / 'candidate.iso'
            rebuild_data_iso.build(source, candidate, None, 'DARK_SAVIOR')

            def entries(image, directory):
                iso = pycdlib.PyCdlib()
                iso.open(str(image))
                try:
                    return [record.file_identifier() for record in
                            iso.list_children(iso_path=directory)]
                finally:
                    iso.close()

            original_root = entries(baseline, '/')
            new_root = entries(candidate, '/')
            self.assertEqual(new_root[:-1], original_root)
            self.assertEqual(entries(candidate, '/D_SAVIOR'),
                             entries(baseline, '/D_SAVIOR'))
            self.assertEqual(predicted, (new_root.index(b'ZZCN'),
                                         entries(candidate, '/ZZCN').index(b'ZZCN.BIN;1'),
                                         new_root.index(b'D_SAVIOR')))

    def test_directory_insertion_that_changes_original_ids_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / 'D_SAVIOR').mkdir()
            (source / 'D_SAVIOR/PROGRAM.004').write_bytes(b'original')
            with self.assertRaisesRegex(ValueError, 'after existing root entries'):
                build.iso_file_ids(source, Path('AAA/ZZCN.BIN'))

    def test_native_cdda_directory_and_all_original_root_ids_are_preserved(self):
        # Native PROGRAM.001 initializes its 16-entry audio table using root
        # ID 3. Omitting DS_CDDA made that lookup select the resource directory.
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'tree'
            for name in rebuild_data_iso.ORIGINAL_ROOT_NAMES:
                path = source / name
                if name in ('DS_CDDA', 'D_SAVIOR'):
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'original')
            (source / 'DS_CDDA/CDDA.001').write_bytes(b'audio is external')
            (source / 'D_SAVIOR/PROGRAM.001').write_bytes(b'program')
            predicted = build.iso_file_ids(source, Path('ZZCN/ZZCN.BIN'))
            (source / 'ZZCN').mkdir()
            (source / 'ZZCN/ZZCN.BIN').write_bytes(b'payload')
            image = Path(directory) / 'candidate.iso'
            rebuild_data_iso.build(source, image, None, 'DARK_SAVIOR')
            data = image.read_bytes()
            root_lba = struct.unpack_from('<I', data, 16 * 2048 + 158)[0]
            records = rebuild_data_iso.directory_records(data[root_lba * 2048:(root_lba + 1) * 2048])
            names = [r[33:33 + r[32]].decode('ascii').split(';')[0] for r in records[2:]]
            self.assertEqual(names, list(rebuild_data_iso.ORIGINAL_ROOT_NAMES) + ['ZZCN'])
            self.assertEqual(predicted, (10, 2, 4))
            cdda_lba = struct.unpack_from('<I', records[3], 2)[0]
            actual = rebuild_data_iso.directory_records(data[cdda_lba * 2048:(cdda_lba + 1) * 2048])
            self.assertEqual(actual[2:], rebuild_data_iso.original_cdda_records())
            # '.' points at the new directory; '..' points at the new root.
            self.assertEqual(struct.unpack_from('<I', actual[0], 2)[0], cdda_lba)
            self.assertEqual(struct.unpack_from('<I', actual[1], 2)[0], root_lba)
            self.assertLess(image.stat().st_size, 100 * 2048)


if __name__ == '__main__':
    unittest.main()
