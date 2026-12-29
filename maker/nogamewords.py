#!/usr/bin/env python3
"""nogamewords.py FILE.kzr GAME.nds [--layout=OTHER.kzr] : shows that a card file holds no words of the game. Prints what it finds and exits 1 if anything is found.

Why not simply "no 4-byte window of the file is anywhere in the game": the file is mostly ARM and Thumb code, and any
game has a million different 4-byte windows. Our own sender, built with no game at all, shares hundreds of them with every
game (bx lr, push {r4, lr}, ...), as do the addresses and branches we write. So each window is looked for where a copy of
the game would have come from:

1. our code (sender, hook stubs, trampolines, veneers, moved functions): every 4 bytes (at every halfword in the
   trampolines, which hold Thumb code; at every word elsewhere), except bytes of holes (zero in the file), are looked for
   in the game within REACH bytes of every source address of the holes near it (within NEAR bytes, NEAR_ARM for holes of
   whole ARM words). gen.py copies instructions, literals and whole functions from around the place it patches, and
   each piece of work has holes, so a copy that gen.py forgot to mark is found next to the ones it marked;
2. patches (ARM9 table and overlay table): the new value must differ from the game's word at that place (a patch that
   writes the game's own word would be a game word);
3. hole runs: within the program or overlay they name, so the loader can fill them (pack.py checks the values).
ALLOW: our instruction templates that can match by chance; kept short and listed below.

--layout=OTHER.kzr checks FILE (for example a version 1 file, which holds game words) with the holes and sections of
OTHER, a version 2 file built from the same gen.py output: that shows the check finds the words the old format carried.
Reads the ROM, writes nothing."""
import os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ndsrom import Rom
NEAR, NEAR_ARM, REACH = 96, 16, 1280                 # bytes; an ARM copy is one word with our code around it
OVLTAB, TRAMP = 0x0301C200, 0x03007000                    # pack.py, kzmap.h
ALLOW = {0x00000000, 0xE92D5006, 0xE8BD5006, 0xE92D5FFF, 0xE8BD5FFF, 0xE51FF004, 0x46C04778, 0x477846C0, 0x46C046C0,
         0xBD0046C0, 0x46C0BD00, 0x000046C0, 0x46C00000,   # zero; push/pop {r1, r2, r12, lr} and {r0-r12, lr}; ldr pc, [pc, #-4];
         0xE3A03002, 0xE3A03004, 0xE3A0200C, 0xE3A02010,   # nop, bx pc, pop {pc}, a nop next to padding; the hook stubs' set-up;
         0xE12FFF1C}                                       # bx r12: the Thumb DMA hook's way back (Pokemon White 2's ITCM has one)
# gen.py's ARM templates whose register or offset varies (word, mask): mov r1/r2, rX; ldr r1/r2, [sp, #n]; add r1, r1, #n;
# ldr r1, [pc, #n]. Inside the trampolines a window that straddles two of them is theirs too.
# The Thumb store log (gen.py's log_seq): ldr r2, [sp, #4 * (1 + rd)]; ldr r1, [sp, #4 * (1 + rb)], as one window (Pokemon Black
# has this pair in its own code).
# The Thumb veneer's way back (gen.py, thumb store with a jump back): ldr rN, [pc, #n]; bx rN, as one window (Pokemon Black
# has the same pair in its own code, a compiler's long-branch veneer).
TEMPLATES = [(0xE1A01000, 0xFFFFFFF0), (0xE1A02000, 0xFFFFFFF0), (0xE59D1000, 0xFFFFFFF0), (0xE59D2000, 0xFFFFFFF0),
             (0xE2811000, 0xFFFFF000), (0xE59F1000, 0xFFFFF000), (0x99009A00, 0xFFF0FFF0), (0x47004800, 0xFF87F800)]
def addr_half(h): return 0x0200 <= h < 0x0280 or 0x0300 <= h < 0x0400  # the high half of a main RAM or WRAM address
def ours(v):                                                # < 0x80: store offsets in literal pools
    if v in ALLOW or v < 0x80 or any(v & m == t for t, m in TEMPLATES): return True
    # Half of one of our addresses next to two zero bytes: the veneers of an overlay that pack.py left out keep their
    # return address, and their holes are zero in the file (White 2 KR: 021A07C1 then 0000). No game bytes in it.
    return (v >> 16 == 0 and addr_half(v)) or (v & 0xFFFF == 0 and addr_half(v >> 16))

def parse(path):
    f = open(path, 'rb').read(); h = struct.unpack_from('<14I', f, 0)
    assert h[0] == 0x47525A4B and h[1] == 2, '%s: not a version 2 card file' % path
    secs = [struct.unpack_from('<3I', f, h[8] + 12 * i) for i in range(h[7])]
    patches = [(a, n, None) for a, n in (struct.unpack_from('<2I', f, h[10] + 8 * i) for i in range(h[9]))]
    holes = [(d, s, c, m, None) for d, s, c, m in (struct.unpack_from('<4I', f, h[12] + 16 * i) for i in range(h[11]))]
    a, n, o = next(x for x in secs if x[0] == OVLTAB); t = f[o:o + n]; p = 4; ovl = []
    left = struct.unpack_from('<I', t, 0)[0]
    while left:
        base, size, hsh, np, nh = struct.unpack_from('<5I', t, p); p += 20; key = (base, size, hsh)
        if base == 0xFFFFFFFF:                              # the table goes on in another section (pack.py, KZ_CHAIN)
            a, n, o = next(x for x in secs if x[0] == size); t = f[o:o + n]; p = 0; continue
        left -= 1
        patches += [(a_, n_, key) for a_, n_ in (struct.unpack_from('<2I', t, p + 8 * i) for i in range(np))]; p += 8 * np
        holes += [(d, s, c, m, key) for d, s, c, m in (struct.unpack_from('<4I', t, p + 16 * i) for i in range(nh))]; p += 16 * nh
        ovl.append(key)
    return f, h, secs, patches, holes, ovl

def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]; opt = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--'))
    path, rom = args[0], Rom(args[1])
    lay = parse(opt.get('layout', path)); _, h, secs, patches, holes, ovl = lay
    f = open(path, 'rb').read()
    if 'layout' not in opt:
        assert h[2] == rom.code and h[5] == rom.hash, 'the file is for another game version'
    else:
        o_h = struct.unpack_from('<12I', f, 0)             # version 1: sections at word 6
        secs = [struct.unpack_from('<3I', f, o_h[6] + 12 * i) for i in range(o_h[5])]
    by_hash = {}
    for oid, base, d in rom.overlays:
        from ndsrom import kzhash
        by_hash[(base, len(d), kzhash(d))] = d
    def game_bytes(addr, n, key):
        """The game's bytes at [addr, addr + n) as far as they exist, and where they start."""
        if key is None:
            lo = addr
            while lo < addr + n and rom.locate(lo) is None: lo += 2
            hi = lo
            while hi < addr + n and rom.locate(hi) is not None and rom.locate(hi) - rom.locate(lo) == hi - lo: hi += 2
            o = rom.locate(lo) if lo < hi else None
            return (rom.arm9[o:o + hi - lo], lo) if o is not None else (b'', addr)
        base, size, _ = key; d = by_hash[key]; lo, hi = max(addr, base), min(addr + n, base + size)
        return (d[lo - base:hi - base], lo) if lo < hi else (b'', addr)

    found = []
    # 3: holes have a source
    for d, s, c, m, key in holes:
        unit = 4 if d & 1 else 2; g, _ = game_bytes(s, unit * c, key)
        if len(g) != unit * c and 'layout' not in opt: found.append(('hole without its source', d, s))
    # 2: patches
    for a, n, key in ([] if 'layout' in opt else patches):
        size = 4 if a & 1 else 2; g, _ = game_bytes(a & ~1, size, key)
        if len(g) == size and int.from_bytes(g, 'little') == n: found.append(('patch writes the game\'s own word', a, n))
    # 1: our code
    import bisect
    hole_bytes = set(); srcs = []
    for d, s, c, m, key in holes:
        unit = 4 if d & 1 else 2; dst = d & ~1
        for k in range(c):
            for b in range(unit):
                if unit == 2 or (m >> 8 * b) & 0xFF: hole_bytes.add(dst + unit * k + b)
        srcs.append((dst, dst + unit * c, s, game_bytes(s - REACH, 2 * REACH + unit * c, key)[0], NEAR if unit == 2 else NEAR_ARM))
    if 'layout' in opt: hole_bytes = set()                 # an old file holds the game's words there: look at them too
    srcs.sort(key=lambda x: x[0]); los = [x[0] for x in srcs]; longest = max([x[1] - x[0] for x in srcs] or [0])
    checked = 0
    for addr, size, off in secs:
        if addr == OVLTAB: continue                        # the table itself: patches and holes, checked above
        data = f[off:off + size]
        step = 2 if addr == TRAMP else 4                   # Thumb code is only in the trampolines; the rest is ARM and data
        for i in range(0, size - 3, step):
            q = addr + i
            if any(q + b in hole_bytes for b in range(4)): continue
            w = data[i:i + 4]
            if ours(int.from_bytes(w, 'little')): continue
            if i >= 4 and data[i - 4:i] == b'\x04\xf0\x1f\xe5' and 0x01FF8000 <= int.from_bytes(w, 'little') < 0x02400000:
                continue                                   # ldr pc, [pc, #-4]; .word target: our far call into the game (IREJ 0204573D)
            if i % 4 and (ours(int.from_bytes(data[i - 2:i + 2], 'little')) or ours(int.from_bytes(data[i + 2:i + 6], 'little'))): continue
            checked += 1
            k = bisect.bisect_right(los, q + NEAR)
            while k > 0 and los[k - 1] >= q - NEAR - longest:
                k -= 1; lo, hi, s, g, near = srcs[k]
                if lo - near <= q < hi + near and w in g:
                    found.append(('copy of the game near %08X' % s, q, int.from_bytes(w, 'little'))); break
    if 'layout' in opt:                                    # version 1: the old word of every patch
        o_h = struct.unpack_from('<12I', f, 0)
        for i in range(o_h[7]):
            a, n, o = struct.unpack_from('<3I', f, o_h[8] + 12 * i); a &= 0x7FFFFFFF
            size = 4 if a & 1 else 2; g, _ = game_bytes(a & ~1, size, None)
            if len(g) == size and int.from_bytes(g, 'little') == o: found.append(('old word of a patch', a, o))
    copies = [x for x in found if x[0].startswith('copy')]
    print('%s: %d windows of our code checked near %d hole runs; %d patches, %d hole runs checked; %d game words found%s' % (
        os.path.basename(path), checked, len(srcs), len(patches), len(holes), len(found),
        '' if not found else ' (%d copies in our code, %d others)' % (len(copies), len(found) - len(copies))))
    for x in found[:int(opt.get('show', 12))]:
        print('  %s: %08X %08X' % x)
    return 1 if found else 0

if __name__ == '__main__':
    sys.exit(main())
