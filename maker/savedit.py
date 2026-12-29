#!/usr/bin/env python3
"""savedit.py IN.sav OUT.sav [--map=N] [--warp=N] [--x=N --y=N] [--dir=N] [--set=OFF:HEX ...] | --info IN.sav

Edits the general block of a Gen 4 Pokémon save so the game starts where a coverage scene needs it (docs/kzr-pipeline.md,
emulator only, start-of-game saves, our own tool from the public save layout). Edits the active copy (the one
with the higher save count) and fixes its CRC; the other copy is left alone, so the game loads the edited one.

--map with --warp puts the player at that warp (a door or stairs) of the map: no coordinates needed. --x/--y with warp -1
places the player at a tile. --set writes raw bytes at a general-block offset (flags, items, badges) for scenes that need
them. Prints what it changed. Nothing here is game data: offsets and the CRC are the public save layout."""
import struct, sys

ENGINES = {   # general block size (footer included), footer size, offset of the player's location record in the block
    'dp':   {'size': 0xC100, 'footer': 0x14, 'loc': 0x1238, 'obj': ((0x25F4, 0x25F8), (0x25FA, 0x25FE))},
    'pt':   {'size': 0xCF2C, 'footer': 0x14, 'loc': 0x1280, 'obj': ((0x2878, 0x287C), (0x287E, 0x2882))},
    'hgss': {'size': 0xF628, 'footer': 0x10, 'loc': 0x1234, 'obj': ((0x2368, 0x236C), (0x236E, 0x2372))},
}
COPY = 0x40000

def crc16(b, c=0xFFFF):
    for x in b:
        c ^= x << 8
        for _ in range(8): c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c

def footer(sav, base, e):
    E = ENGINES[e]; f = base + E['size'] - E['footer']
    if E['footer'] == 0x14: _, count, size, magic, _, crc = struct.unpack_from('<IIIIHH', sav, f)
    else: count, size, magic, _, crc = struct.unpack_from('<IIIHH', sav, f)
    return count, size, magic, crc, f + E['footer'] - 2

def detect(sav):
    """Engine and active copy: the block whose stored size and CRC agree."""
    for e, E in ENGINES.items():
        good = []
        for base in (0, COPY):
            count, size, _, crc, _ = footer(sav, base, e)
            if size == E['size'] and crc == crc16(sav[base:base + E['size'] - E['footer']]): good.append((count, base))
        if good: return e, max(good)[1]
    raise SystemExit('not a Gen 4 save this tool knows (no general block with a good CRC)')

def location(sav, base, e):
    return struct.unpack_from('<IiIII', sav, base + ENGINES[e]['loc'])

def main():
    a = sys.argv[1:]
    if a and a[0] == '--info':
        sav = open(a[1], 'rb').read(); e, base = detect(sav)
        m, w, x, y, d = location(sav, base, e)
        print('%s, active copy at 0x%X, save count %d: map %d warp %d x %d y %d facing %d' % (e, base, footer(sav, base, e)[0], m, w, x, y, d))
        return
    src, dst = [x for x in a if not x.startswith('--')]
    opt = {}; sets = []
    for x in a:
        if x.startswith('--set='): o, h = x[6:].split(':'); sets.append((int(o, 0), bytes.fromhex(h)))
        elif x.startswith('--') and '=' in x and x[2:6] not in ('door', 'rom='): k, v = x[2:].split('=', 1); opt[k] = int(v, 0)
    sav = bytearray(open(src, 'rb').read()); e, base = detect(sav); E = ENGINES[e]
    m, w, x, y, d = location(sav, base, e)
    ox, oy = E['obj'][1]                              # check the layout before writing anything
    if struct.unpack_from('<H', sav, base + ox)[0] != x or struct.unpack_from('<H', sav, base + oy)[0] != y:
        raise SystemExit('the player object is not where this tool expects it in a %s save: not edited' % e)
    m = opt.get('map', m); d = opt.get('dir', d)
    if 'warp' in opt: w = opt['warp']
    door = [x for x in a if x.startswith('--door=')]
    if door:                                          # --door=MAP[.K] --rom=GAME.nds: stand on warp K (default 0) of MAP (warps.py)
        rom = next(x[6:] for x in a if x.startswith('--rom=')); sys.path.insert(0, __import__('os').path.dirname(__file__)); import warps
        mm, _, k = door[0][7:].partition('.'); m = int(mm); W = warps.load(rom).get(m) or []
        if not W: raise SystemExit('map %d has no warps' % m)
        x, y = W[int(k or 0)][:2]; w = -1
    if 'x' in opt or 'y' in opt: x, y = opt.get('x', x), opt.get('y', y); w = opt.get('warp', -1)
    struct.pack_into('<IiIII', sav, base + E['loc'], m, w, x, y, d)
    for ox, oy in E.get('obj', ()):                    # the player's map object keeps its own position: the game restores it from there
        struct.pack_into('<H', sav, base + ox, x); struct.pack_into('<H', sav, base + oy, y)
    for o, h in sets:
        if not 0 <= o < E['size'] - E['footer'] - len(h) + 1: raise SystemExit('--set 0x%X is outside the general block' % o)
        sav[base + o:base + o + len(h)] = h
    _, _, _, _, at = footer(sav, base, e)
    struct.pack_into('<H', sav, at, crc16(sav[base:base + E['size'] - E['footer']]))
    open(dst, 'wb').write(sav)
    print('%s copy 0x%X: map %d warp %d x %d y %d facing %d%s' % (e, base, m, w, x, y, d, ''.join(' +set 0x%X' % o for o, _ in sets)))

if __name__ == '__main__':
    main()
