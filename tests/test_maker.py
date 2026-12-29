#!/usr/bin/env python3
"""Tests that need no game and no emulator: python3 -m unittest discover tests"""
import json, os, struct, subprocess, sys, tempfile, unittest
here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'maker'); sys.path[:0] = [here, os.path.join(os.path.dirname(here), 'loader')]
import scan, romscan, coverage, proof, nogamewords, savedit, savedit5, warps, signature, lists, rooms

def arm_store_to(reg_addr):
    """ldr r0, [pc, #4]; str r1, [r0]; b .; .word reg_addr: one ARM store to a graphics register."""
    return struct.pack('<4I', 0xE59F0004, 0xE5801000, 0xEAFFFFFE, reg_addr)

class Scan(unittest.TestCase):
    def test_finds_a_register_store(self):
        out = []; scan.scan_arm(arm_store_to(0x04000008) + bytes(16), 0x02100000, out)
        self.assertIn((0x02100004, 'arm', 0x04000008, '2d-readable'), out)
    def test_kinds(self):
        self.assertEqual(scan.kind(0x04000400), '3d-fifo'); self.assertEqual(scan.kind(0x04000010), '2d-writeonly')
        self.assertEqual(scan.kind(0x04001050), '2d-readable'); self.assertIsNone(scan.kind(0x04000130))

class RomScan(unittest.TestCase):
    def test_overlays_sharing_addresses_go_to_different_scenes(self):
        ovs = [(0, 0x02200000, bytes(0x100)), (1, 0x02200080, bytes(0x100)), (2, 0x02300000, bytes(0x40))]
        sc = romscan.scenes_of(ovs)
        self.assertEqual(len(sc), 2)
        for s in sc:
            for a in s:
                for b in s:
                    if a is not b: self.assertTrue(a[1] + len(a[2]) <= b[1] or b[1] + len(b[2]) <= a[1])
    def test_readable_registers_left_out_unless_asked(self):
        mem = arm_store_to(0x04000008) + arm_store_to(0x04000010)
        s = romscan.sites_in(mem, 0x02100000, 0x02100000, 0x02100000 + len(mem))
        self.assertEqual(s[(0x02100004, 'arm')][1], '2d-readable')            # data words that decode as stores are found too:
        self.assertEqual(s[(0x02100014, 'arm')][1], '2d-writeonly')           # gen.py's code checks sort those out
        self.assertIn('2d-readable', romscan.SELF_REPAIRED)

class Coverage(unittest.TestCase):
    def test_scene_marks(self):
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as f:
            f.write('press A\n# scene menu\npress X\nrun 10\n#scene bag\n# a comment\npress A\n')
        self.assertEqual(coverage.scenes_of(f.name), [('start', ['press A']), ('menu', ['press X', 'run 10']), ('bag', ['press A'])])
        os.remove(f.name)

class Proof(unittest.TestCase):
    def test_misses_leave_out_our_code_and_hooked_routines(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('03007010 arm 04000400 3d-fifo E5801000\n020C0010 arm 06000000 vmem E8A10001\n02017000 thumb 04000008 2d-readable 6008\n')
        m = proof.misses(f.name, [(0x020C0000, 0x020C0040)])
        self.assertEqual([x['pc'] for x in m], ['02017000']); os.remove(f.name)

class OurWords(unittest.TestCase):
    def test_address_half_next_to_zeros_is_ours(self):
        """A left-out overlay's veneer: our return address 021A07C1, then its zeroed hole (White 2 KR)."""
        self.assertTrue(nogamewords.ours(0x0000021A)); self.assertTrue(nogamewords.ours(0x03010000))
        self.assertFalse(nogamewords.ours(0x8010021A)); self.assertFalse(nogamewords.ours(0x0000E59F))

class ChainedTable(unittest.TestCase):
    def test_nogamewords_follows_the_chain(self):
        """A version 2 file whose overlay table goes on in a second section (pack.py KZ_CHAIN)."""
        OVLTAB, MORE = nogamewords.OVLTAB, 0x03010000
        e1 = struct.pack('<5I', 0x02200000, 0x100, 0x11, 1, 0) + struct.pack('<2I', 0x02200011, 0xEAFFFFFE)
        e2 = struct.pack('<5I', 0x02300000, 0x40, 0x22, 0, 0)
        first = struct.pack('<I', 2) + e1 + struct.pack('<5I', 0xFFFFFFFF, MORE, 0, 0, 0)
        secs = [(OVLTAB, first), (MORE, e2)]
        secoff = 56; dat = secoff + 12 * len(secs); body = b''; st = b''
        for a, b in secs: st += struct.pack('<3I', a, len(b), dat + len(body)); body += b
        f = struct.pack('<4s13I', b'KZRG', 2, 0, 1, 0x02000800, 0, 0, len(secs), secoff, 0, dat, 0, dat, 0) + st + body
        with tempfile.NamedTemporaryFile(delete=False) as t: t.write(f)
        _, _, _, patches, _, ovl = nogamewords.parse(t.name); os.remove(t.name)
        self.assertEqual([k[0] for k in ovl], [0x02200000, 0x02300000])
        self.assertEqual(len(patches), 1)

class SaveEdit(unittest.TestCase):
    def fake(self):
        """A DP-shaped save: location (map 342, x 117, y 853), the player object, a good footer in copy 0 only."""
        E = savedit.ENGINES['dp']; b = bytearray(0x80000)
        struct.pack_into('<IiIII', b, E['loc'], 342, -1, 117, 853, 3)
        for (ox, oy) in E['obj']: struct.pack_into('<HH', b, ox, 117, 0); struct.pack_into('<H', b, oy, 853)
        f = E['size'] - E['footer']; struct.pack_into('<IIIIHH', b, f, 0, 6, E['size'], 0x20060623, 0, savedit.crc16(b[:f]))
        return b
    def test_move_and_crc(self):
        with tempfile.TemporaryDirectory() as d:
            open(d + '/a.sav', 'wb').write(self.fake())
            sys.argv = ['savedit', d + '/a.sav', d + '/b.sav', '--map=414', '--x=6', '--y=10']; savedit.main()
            b = open(d + '/b.sav', 'rb').read(); e, base = savedit.detect(b)
            self.assertEqual((e, base), ('dp', 0)); self.assertEqual(savedit.location(b, base, e), (414, -1, 6, 10, 3))
            self.assertEqual(struct.unpack_from('<H', b, savedit.ENGINES['dp']['obj'][1][1])[0], 10)
    def test_refuses_unknown_layout(self):
        b = self.fake(); struct.pack_into('<H', b, savedit.ENGINES['dp']['obj'][1][0], 1)
        f = 0xC100 - 0x14; struct.pack_into('<H', b, f + 0x12, savedit.crc16(b[:f]))
        with tempfile.TemporaryDirectory() as d:
            open(d + '/a.sav', 'wb').write(b); sys.argv = ['savedit', d + '/a.sav', d + '/b.sav', '--map=1']
            with self.assertRaises(SystemExit): savedit.main()
            self.assertFalse(os.path.exists(d + '/b.sav'))

class SaveEdit5(unittest.TestCase):
    """A made-up Gen 5 save (B2W2 sizes): two copies, a location block, a map-object block, the CRC table."""
    def save(self):
        import binascii
        crc = lambda b: binascii.crc_hqx(bytes(b), 0xFFFF)
        COPY, TABLE, TFOOT = 0x26000, 0x25F00, 0x25F94
        s = bytearray(b'\xff' * 2 * COPY)
        for base in (0, COPY):
            s[base:base + TABLE] = bytes(TABLE)
            loc, mo = (0x19500, 0x9C), (0x1E400, 0x100)
            struct.pack_into('<4I', s, base + loc[0] + 0x80, 435, (9 << 16) | 0x8000, 0, (16 << 16) | 0x8000)
            s[base + mo[0] + 0x88:base + mo[0] + 0x8C] = b'\xff\x00\xff\xff'
            struct.pack_into('<6H', s, base + mo[0] + 0xA0, 9, 0, 16, 9, 0, 16)
            s[base + TABLE:base + TFOOT] = b'\x33\xeb' * ((TFOOT - TABLE) // 2)
            for i, (a, n) in enumerate((loc, mo)):
                c = crc(s[base + a:base + a + n]); struct.pack_into('<HH', s, base + a + n, 1, c)
                struct.pack_into('<H', s, base + TABLE + 2 * i, c)
            struct.pack_into('<IIIHH', s, base + TFOOT, 2, 0x25FA4, 0x31053527, 0, crc(s[base + TABLE:base + TFOOT]))
        return s

    def test_move_and_crc(self):
        with tempfile.TemporaryDirectory() as d:
            open(d + '/in.sav', 'wb').write(self.save())
            r = subprocess.run([sys.executable, here + '/savedit5.py', d + '/in.sav', d + '/out.sav', '--zone=52', '--x=4', '--y=14'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([sys.executable, here + '/savedit5.py', d + '/out.sav', '--info'], capture_output=True, text=True).stdout
            self.assertEqual(out.split('\n')[:2], ['copy 0: zone 52 tile 4,14', 'copy 26000: zone 52 tile 4,14'])

    def test_refuses_a_broken_crc(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.save(); s[0x19500] ^= 1; open(d + '/in.sav', 'wb').write(s)
            r = subprocess.run([sys.executable, here + '/savedit5.py', d + '/in.sav', d + '/out.sav', '--zone=52', '--x=4', '--y=14'], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0); self.assertFalse(os.path.exists(d + '/out.sav'))


class Signature(unittest.TestCase):
    words = [0xE92D4000, 0xEB001234, 0xE12FFF1E]
    def test_finds_only_the_whole_routine(self):
        shape, digest = signature.make([self.words[0], None, self.words[2]]); self.assertEqual(shape, 'E9..E1')
        mem = struct.pack('<8I', 0, *self.words, 0xE92D4000, 0xEB005678, 0xE12FFF1F, 0)
        self.assertEqual(signature.find(mem, shape, digest), [4])                       # the second differs in its last word
    def test_thumb(self):
        shape, digest = signature.make([0xB5F8, 0xB082], 2)
        self.assertEqual(signature.find(struct.pack('<5H', 0, 0xB5F8, 0xB082, 0xB5F8, 0xB083), shape, digest, 2), [2])


class Lists(unittest.TestCase):
    def test_binary_forms(self):
        with tempfile.TemporaryDirectory() as d:
            open(d + '/a', 'w').write('gameCode;gameVersion;dsprotVersion;dsprotFuncMask;regularOvlId;regularOffset;sOvlId;sOffset\nABCE;1;1.05;101;-2;0x123456;3;0x0\n')
            self.assertEqual(lists.aplist(d + '/a'), b'ABCE' + struct.pack('<3H', 1 | 1 << 5 | 5 << 10, 0xFFFE, 3) + b'\x56\x34\x12\0\0\0')
            open(d + '/s', 'w').write('gameCode;saveType;saveSize\nBBBB;flash;0x40000\nAAAA;none;0x0\n')
            self.assertEqual(lists.savelist(d + '/s'), b'AAAA\0\0\0\0BBBB\2\x12\0\0')
            open(d + '/p', 'w').write('[ // a comment\n {"gameCode": "ABCE", "gameVersion": 2, "patches": [{"type": "replace", "address": "02000010", "data": "01 02"},]},]')
            self.assertEqual(lists.patchlist(d + '/p'), struct.pack('<I4sI2HBBHI', 1, b'ABCE', 12 << 8 | 2, 16, 1, 0, 0, 2, 0x02000010) + b'\1\2\0\0')


class Rooms(unittest.TestCase):
    def test_steps_are_the_same_every_time(self):
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as f: f.write('press A\nrun 30\n')
        a = rooms.steps(f.name); self.assertEqual(a, rooms.steps(f.name)); os.remove(f.name)
        self.assertEqual([l for l in a.split('\n') if l.startswith('#')], ['# scene title', '# scene walk', '# scene mash'])


class RoomStatus(unittest.TestCase):
    def test_stopped_crashed_black_ok(self):
        with tempfile.TemporaryDirectory() as d:
            def room(name, log='', total=5, files=('play.writers', 'play.trace', 'log.txt')):
                r = os.path.join(d, name); os.makedirs(r)
                json.dump({'scenes': [{'scene': 'mash', 'total': total}]}, open(r + '/growth.json', 'w'))
                for f in files: open(os.path.join(r, f), 'w').write(log if f == 'log.txt' else '')
                return coverage.room_status(r)
            self.assertEqual(room('ok'), 'ok')
            self.assertTrue(room('stopped', files=('play.writers', 'log.txt')).startswith('stopped'))
            self.assertTrue(room('crash', log='ARM9: data abort (0205B3A6)\n').startswith('crashed'))
            self.assertTrue(room('black', total=0).startswith('no writers'))
            self.assertEqual(coverage.room_status(os.path.join(d, 'none')), 'not run')


class Warps(unittest.TestCase):
    def test_narc_and_events(self):
        ev = struct.pack('<I', 0) + struct.pack('<I', 0) + struct.pack('<I', 1) + struct.pack('<4HI', 6, 10, 411, 1, 0) + struct.pack('<I', 0)
        img = ev; fat = struct.pack('<2I', 0, len(img))
        btaf = b'BTAF' + struct.pack('<IHH', 12 + len(fat), 1, 0) + fat
        btnf = b'BTNF' + struct.pack('<I', 16) + struct.pack('<IHH', 4, 0, 1)
        gmif = b'GMIF' + struct.pack('<I', 8 + len(img)) + img
        n = b'NARC' + struct.pack('<HHIHH', 0xFFFE, 0x0100, 16 + len(btaf + btnf + gmif), 16, 3) + btaf + btnf + gmif
        self.assertEqual([warps.events(m) for m in warps.narc(n)], [[(6, 10, 411, 1)]])

if __name__ == '__main__':
    unittest.main()
