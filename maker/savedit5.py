#!/usr/bin/env python3
"""Gen 5 (Black/White, Black 2/White 2) start-save editor for room plays.

    savedit5.py IN.sav OUT.sav --door=ZONE --rom=GAME.nds   stand in ZONE on a door that another zone's warp leads to
    savedit5.py IN.sav OUT.sav --zone=Z --x=X --y=Y         stand in zone Z at tile (X, Y)
    savedit5.py IN.sav --info                               where the save stands
    savedit5.py --list --rom=GAME.nds                       zones that have a door, "ZONE DOORS" per line (like warps.py)

Save layout (found on our own start saves; two copies, BW at 0 and 0x24000, B2W2 at 0 and 0x26000): blocks, each followed by a footer
(u16 count, u16 CRC16-CCITT of the block), a table of the block CRCs at 0x23F00 (u16 each) with its own footer at
0x23F8C (u32 count, u32 size, u32 magic 0x31053527, u16 0, u16 CRC of 0x23F00..0x23F8C). The location block holds the
return point (+0x04 zone, +0x10 x, +0x18 y) and the place the player stands (+0x80 zone, +0x84 x, +0x8C y), as 16.16
fixed-point tiles (tile + 0.5). The map-object block holds the player record (id 0xFF at +8) with its start and current
tile (u16 x, u16 z, u16 y twice at +0x20). Positions are the zone's own (world) tiles, as in the zone's warp events
(zone header +22 = event file; events in a/1/2/5 (BW) or a/1/2/6 (B2W2); a warp is 20 bytes: dest zone, dest warp,
.., x, .., y in 1/16 tiles). Copy offset, table and blocks are found from the save itself (BW and B2W2 differ).
Edited only after every check passes; otherwise nothing is written.
"""
import binascii, struct, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from warps import nitro_files, narc

MAGIC = 0x31053527
COPY = TABLE = TFOOT = 0          # set by layout(): BW 0x24000/0x23F00/0x23F8C, B2W2 0x26000/0x25F00/0x25F94


def layout(s):
    """Copy offset, CRC table and its footer, from the two table footers (magic at footer + 8)."""
    global COPY, TABLE, TFOOT
    m = struct.pack('<I', MAGIC); a = s.find(m); b = s.find(m, a + 1)
    assert a > 0 and b > a, 'no save table footer (not a Gen 5 save?)'
    TFOOT = a - 8; TABLE = TFOOT & ~0xFF; COPY = b - a


def crc(b):
    return binascii.crc_hqx(bytes(b), 0xFFFF)


def blocks(s, base):
    """(start, length) of every block in the copy at base, found by its footer CRC matching the table."""
    tab = {struct.unpack_from('<H', s, base + TABLE + 2 * i)[0] for i in range((TFOOT - TABLE) // 2)}
    out, a = [], base
    while a < base + TABLE:
        for e in range(a + 4, min(a + 0x3000, base + TABLE), 4):
            v = struct.unpack_from('<H', s, e + 2)[0]
            if v in tab and crc(s[a:e]) == v:
                out.append((a, e - a)); break
        a += 0x100
    return out


def check(s, base, blk):
    a, n = blk
    assert struct.unpack_from('<I', s, base + TFOOT + 8)[0] == MAGIC, 'no save table footer (not a Gen 5 save?)'
    assert crc(s[base + TABLE:base + TFOOT]) == struct.unpack_from('<H', s, base + TFOOT + 14)[0], 'save table CRC wrong'
    assert crc(s[base + a:base + a + n]) == struct.unpack_from('<H', s, base + a + n + 2)[0], 'block %X CRC wrong' % a


def fix(s, base, blk):
    a, n = blk
    c = crc(s[base + a:base + a + n]); struct.pack_into('<H', s, base + a + n + 2, c)
    i = [x[0] - base for x in blocks_cache[base]].index(a)
    struct.pack_into('<H', s, base + TABLE + 2 * i, c)
    struct.pack_into('<H', s, base + TFOOT + 14, crc(s[base + TABLE:base + TFOOT]))


def fx(t):
    return (t << 16) | 0x8000


def player_rec(s, base, mo):
    a, n = mo
    for r in range(base + a, base + a + n - 0x30, 0x10):
        if struct.unpack_from('<H', s, r + 8)[0] == 0xFF:
            return r
    raise AssertionError('no player record in the map-object block')


def info(s, base, loc):
    a = base + loc[0]
    z, x, y = struct.unpack_from('<I', s, a + 0x80)[0], struct.unpack_from('<I', s, a + 0x84)[0], struct.unpack_from('<I', s, a + 0x8C)[0]
    return z, x >> 16, y >> 16


def zones(rom):
    ev_narc = 'a/1/2/6' if rom[12:15] in (b'IRD', b'IRE') else 'a/1/2/5'     # zone events: BW a/1/2/5, B2W2 a/1/2/6
    F = nitro_files(rom); Z = narc(F['a/0/1/2'])[0]; E = narc(F[ev_narc])
    n = len(Z) // 48; ev = [struct.unpack_from("<H", Z, 48 * i + 22)[0] for i in range(n)]
    W = {}
    for z in range(n):
        e = E[ev[z]] if ev[z] < len(E) else b''
        if len(e) < 8:
            W[z] = []; continue
        c = e[4:8]; o = 8 + c[0] * 0x14 + c[1] * 0x24
        if o + c[2] * 0x14 > len(e):
            W[z] = []; continue
        W[z] = [struct.unpack_from('<HHxxxxHxxH', e, o + k * 0x14) for k in range(c[2])]   # dest zone, dest warp, x, y
    doors = {}
    for z, ws in W.items():
        for dz, dw, _, _ in ws:
            if dz in W and dw < len(W[dz]):
                x, y = W[dz][dw][2] >> 4, W[dz][dw][3] >> 4
                doors.setdefault(dz, set()).add((x, y))
    return {z: sorted(d) for z, d in doors.items()}


blocks_cache = {}


def main():
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    o = dict(x[2:].split('=', 1) if '=' in x else (x[2:], '1') for x in sys.argv[1:] if x.startswith('--'))
    if 'list' in o:
        for z, d in sorted(zones(open(o['rom'], 'rb').read()).items()):
            print(z, len(d))
        return
    s = bytearray(open(a[0], 'rb').read())
    layout(s)
    for base in (0, COPY):
        blocks_cache[base] = blocks(s, base)
    B = blocks_cache[0]
    def loc_test(a, n):   # location block: at +0x80 the place the player stands: zone, x (16.16, tile + 0.5), 0, y
        if n < 0x90: return False
        z, x, h, y = struct.unpack_from('<4I', s, a + 0x80)
        return 0 < z < 1000 and x & 0xFFFF == 0x8000 and y & 0xFFFF == 0x8000 and h == 0 and 0 < x >> 16 < 4096
    def mo_test(a, n):    # map-object block: holds the record with id 0xFF (the player)
        return any(s[r + 8:r + 12] == b'\xff\x00\xff\xff' for r in range(a, a + n - 0x30, 0x10))
    L = [b for b in B if loc_test(*b)]; M = [b for b in B if mo_test(*b)]
    assert len(L) == 1 and len(M) == 1, 'save layout not recognised (location blocks %d, player records %d)' % (len(L), len(M))
    loc, mo = L[0], M[0]
    for base in (0, COPY):
        check(s, base, loc); check(s, base, mo)
    if 'info' in o:
        for base in (0, COPY):
            print('copy %X: zone %d tile %d,%d' % ((base,) + info(s, base, loc)))
        return
    if 'door' in o:
        z = int(o['door']); d = zones(open(o['rom'], 'rb').read()).get(z)
        assert d, 'zone %d has no door that a warp leads to' % z
        x, y = d[0]
    else:
        z, x, y = int(o['zone']), int(o['x']), int(o['y'])
    for base in (0, COPY):
        L = base + loc[0]
        for off in (0x04, 0x80):
            struct.pack_into('<I', s, L + off, z)
        for off in (0x10, 0x84):
            struct.pack_into('<I', s, L + off, fx(x))
        for off in (0x18, 0x8C):
            struct.pack_into('<I', s, L + off, fx(y))
        r = player_rec(s, base, mo)
        struct.pack_into('<HHHHHH', s, r + 0x20, x, 0, y, x, 0, y)
        fix(s, base, loc); fix(s, base, mo)
        check(s, base, loc); check(s, base, mo)
        assert info(s, base, loc) == (z, x, y)
    open(a[1], 'wb').write(s)
    print('%s: zone %d tile %d,%d' % (a[1], z, x, y))


if __name__ == '__main__':
    main()
