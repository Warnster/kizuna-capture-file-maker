#!/usr/bin/env python3
"""snd7find.py ROM [WRITERS]: the ARM7 store instructions that write the sound chip (0x04000400-0x0400051F), found by
code shape alone, as the loader finds them when a game starts. Prints each one at the address it runs from.
With WRITERS (a list of the stores that ran while the game played), also says which played writers it missed and how many
extra stores it found (an extra store is harmless: our code checks each write's address as it happens).

Shapes, from the SDK sound code of five games across the SDK generations (no game words here, only instruction forms):
a pre-indexed STR/STRB/STRH with no writeback whose base register was set, a few instructions before, by
  - LDR Rn,[pc,#x] of a literal L with L + offset in the sound chip, or
  - ADD Rn,Rx,#0x04000000 (the channel's offset in Rx), or ADD Rn,Rm,#0x400/#0x500 with Rm set that way, or
  - ADD Rn,Rs,Rx,LSL #4 with Rs a literal of the sound chip."""
import struct, sys

def arm7_blocks(rom):
    """(run address, bytes) of the ARM7 program and of each autoload block, as the start-up code copies them."""
    o, e, l, s = struct.unpack_from('<IIII', rom, 0x30); b = rom[o:o + s]; out = [(l, b)]
    w = [struct.unpack_from('<I', b, i)[0] for i in range(0, min(0x800, len(b) - 3), 4)]
    for i in range(len(w) - 2):
        ls, le, src = w[i], w[i + 1], w[i + 2]
        if not (l <= ls < le <= l + s and l <= src < l + s): continue
        for stride in (12, 16):                                         # 16: TWL SDK entries (dst, size, init, bss)
            if (le - ls) % stride or le - ls > stride * 8: continue
            blocks, p, sp = [], ls - l, src
            while p < le - l:
                d, sz = struct.unpack_from('<II', b, p)
                if sz > len(b) or sp - l + sz > len(b): blocks = None; break
                blocks.append((d, b[sp - l:sp - l + sz])); sp += sz; p += stride
            if blocks: return out + blocks
    return out

def ror(v, r): return ((v >> r) | (v << (32 - r))) & 0xFFFFFFFF if r else v
def dp_imm(ins): return ror(ins & 0xFF, ((ins >> 8) & 15) * 2)
SOUND = range(0x04000400, 0x04000520)

def store(ins):
    """(base, offset, size) of a pre-indexed store with no writeback, or None."""
    if (ins >> 28) == 15: return None
    if (ins & 0x0E500000) == 0x04000000 or (ins & 0x0E500000) == 0x04400000:          # STR / STRB, immediate offset
        if not (ins >> 24) & 1 or (ins >> 21) & 1: return None
        off = ins & 0xFFF; off = off if (ins >> 23) & 1 else -off
        return (ins >> 16) & 15, off, 1 if (ins >> 22) & 1 else 4
    if (ins & 0x0E5000F0) == 0x004000B0:                                               # STRH, immediate offset
        if not (ins >> 24) & 1 or (ins >> 21) & 1: return None
        off = ((ins >> 4) & 0xF0) | (ins & 15); off = off if (ins >> 23) & 1 else -off
        return (ins >> 16) & 15, off, 2
    return None

def base_kind(words, base_addr, i, reg, depth=0):
    """What register reg holds at word i: ('lit', value), ('io', add) for 0x04000000 + channel * 16 + add, ('part', add)
    for channel * 16 + add with the 0x04000000 still to come, or None. A wrong answer only costs a harmless patch."""
    far = 4 <= reg <= 11                                                              # kept across calls: back to the function's start
    for k in range(i - 1, max(-1, i - (200 if far else 14)), -1):
        ins = words[k]
        rd = (ins >> 12) & 15
        if (ins & 0x0F7F0000) == 0x051F0000 and rd == reg:                             # LDR rd,[pc,#x]
            off = ins & 0xFFF; off = off if (ins >> 23) & 1 else -off
            j = k + 2 + off // 4
            return ('lit', words[j]) if 0 <= j < len(words) and off % 4 == 0 else None
        if (ins & 0x0FE00000) in (0x02800000, 0x02400000) and rd == reg and dp_imm(ins) < 0x100:   # ADD/SUB rd,rn,#small
            kb = base_kind(words, base_addr, k, (ins >> 16) & 15, depth + 1) if depth < 3 else None
            if kb and kb[0] == 'lit': return ('lit', kb[1] + (dp_imm(ins) if (ins >> 22) & 1 == 0 else -dp_imm(ins)))
        if (ins & 0x0FE00000) == 0x02800000 and rd == reg:                             # ADD rd,rn,#imm
            imm, rn = dp_imm(ins), (ins >> 16) & 15
            if imm not in (0x400, 0x500, 0x04000000): return None
            kb = base_kind(words, base_addr, k, rn, depth + 1) if depth < 3 else None
            add = kb[1] if kb and kb[0] in ('io', 'part') else 0                     # else rn is channel * 16
            io = imm == 0x04000000 or (kb is not None and kb[0] == 'io')
            return ('io' if io else 'part', add + (0 if imm == 0x04000000 else imm))
        if (ins & 0x0FE00FF0) == 0x00800200 and rd == reg:                             # ADD rd,rn,rm,LSL #4
            kb = base_kind(words, base_addr, k, (ins >> 16) & 15, depth + 1) if depth < 2 else None
            if kb and kb[0] == 'lit' and kb[1] in SOUND: return ('io', kb[1] - 0x04000000)
            return None
        if rd == reg and (ins & 0x0C000000) in (0x00000000, 0x04000000) and not ((ins & 0x0E000090) == 0x00000090) \
                and not ((ins >> 20) & 1 == 0 and (ins & 0x0C000000) == 0x04000000) and (ins & 0x0D900000) != 0x01100000:
            return None                                                                # rd written by something else
        if (ins & 0x0FFFFFF0) == 0x012FFF10 or ((ins & 0x0F000000) == 0x0B000000 and not far): return None   # bx / bl: stop
        if far and ((ins & 0x0FFF0000) == 0x092D0000 or (ins & 0x0FFF8000) == 0x08BD8000): return None   # push: the function's start; pop pc
    return None

def find(rom):
    hits = []
    for addr, b in arm7_blocks(rom):
        words = [struct.unpack_from('<I', b, i)[0] for i in range(0, len(b) - 3, 4)]
        for i, ins in enumerate(words):
            st = store(ins)
            if not st: continue
            reg, off, size = st
            if reg == 15: continue
            kb = base_kind(words, addr, i, reg)
            if not kb: continue
            if kb[0] == 'lit' and (kb[1] + off) in SOUND: hits.append((addr + 4 * i, ins, size))
            elif kb[0] == 'io' and (kb[1] + off) in range(0x400, 0x520): hits.append((addr + 4 * i, ins, size))

    return sorted(set(hits))

if __name__ == '__main__':
    rom = open(sys.argv[1], 'rb').read(); hits = find(rom)
    if len(sys.argv) > 2:
        played = {}
        for line in open(sys.argv[2]):
            f = line.split()
            if f: played[int(f[0], 16)] = (f[1], int(f[2], 16))
        found = {h[0] for h in hits}
        missed = [a for a in played if a not in found]
        print('%s: %d stores found, %d of %d played writers, %d extra%s' % (rom[12:16].decode('ascii', 'replace'), len(hits),
              len(played) - len(missed), len(played), len(found - set(played)),
              '; MISSED ' + ' '.join('%08X(%s %08X)' % (a, *played[a]) for a in sorted(missed)) if missed else ''))
    else:
        for a, ins, size in hits: print('%08X %08X %d' % (a, ins, size))
