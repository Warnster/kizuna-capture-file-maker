#!/usr/bin/env python3
"""Find instructions that store to the DS graphics registers, by scanning code with no addresses given.

Usage: scan.py OUT.txt BASE:FILE [BASE:FILE ...]
Method: sweep every word as ARM and every half-word as Thumb, keep the constants a register is known to hold
(literal-pool loads, immediate moves, add/sub/orr/shift of a known value, register copies), and report each store
whose address falls in a graphics register range. A known value is forgotten when the register is overwritten,
at a return, or WINDOW instructions after it was set.
Output lines: ADDRESS MODE TARGET KIND
romscan.py uses scan_arm and scan_thumb.
"""
import struct, sys

WINDOW = 300

def kind(t):
    if 0x04000400 <= t < 0x04000440: return '3d-fifo'
    if 0x04000440 <= t < 0x040005CC: return '3d-port'
    if 0x04000240 <= t < 0x0400024A and t != 0x04000247: return 'vram-ctrl'
    if 0x04000064 <= t < 0x04000068: return 'capture'
    if 0x04000006 <= t < 0x04000008: return 'vcount'
    if 0x04000060 <= t < 0x04000064 or 0x04000320 <= t < 0x04000400 or 0x04000600 <= t < 0x040006A4: return '3d-reg'
    for b in (0x04000000, 0x04001000):
        o = t - b
        if 0x10 <= o < 0x48 or 0x4C <= o < 0x50 or 0x54 <= o < 0x58: return '2d-writeonly'
        if 0 <= o < 0x60 and o not in (4, 5, 6, 7): return '2d-readable'
    return None

def ror(v, n): n &= 31; return ((v >> n) | (v << (32 - n))) & 0xFFFFFFFF

def scan_arm(mem, base, out):
    n = len(mem) // 4
    words = struct.unpack('<%dI' % n, mem[:n * 4])
    reg = {}     # r -> (value, index set)
    def rd32(a):
        o = a - base
        return words[o // 4] if 0 <= o < n * 4 and not o & 3 else None
    for i, ins in enumerate(words):
        pc = base + i * 4
        for r in [r for r, (v, at) in reg.items() if i - at > WINDOW]: del reg[r]
        cond = ins >> 28
        if cond == 0xF: continue
        op = (ins >> 25) & 7
        rn, rd = (ins >> 16) & 15, (ins >> 12) & 15
        def known(r): return reg[r][0] if r in reg else None
        if op in (2, 3):                                   # ldr/str/ldrb/strb
            L, B, W, P, U = (ins >> 20) & 1, (ins >> 22) & 1, (ins >> 21) & 1, (ins >> 24) & 1, (ins >> 23) & 1
            if op == 2:
                off = ins & 0xFFF
            else:
                rm = ins & 15
                off = known(rm) if (ins & 0xFF0) == 0 else None
            if not U and off is not None: off = -off
            if L:
                val = None
                if rn == 15 and op == 2 and P and not W and not B:
                    val = rd32(pc + 8 + off)
                if val is not None: reg[rd] = (val, i)      # conditional loads too: the other path is not followed
                else: reg.pop(rd, None)
                if (not P or W) and rn != 15: reg.pop(rn, None)
            else:
                b = known(rn)
                if b is not None and off is not None:
                    t = (b + off) & 0xFFFFFFFF if P else b
                    k = kind(t)
                    if k: out.append((pc, 'arm', t, k))
                    if not P or W: reg[rn] = ((b + off) & 0xFFFFFFFF, reg[rn][1])
                elif not P or W: reg.pop(rn, None)
            continue
        if op == 0 and (ins & 0x90) == 0x90 and (ins & 0x60):   # ldrh/strh/ldrsb/ldrsh
            L, W, P, U, I = (ins >> 20) & 1, (ins >> 21) & 1, (ins >> 24) & 1, (ins >> 23) & 1, (ins >> 22) & 1
            off = (((ins >> 8) & 15) << 4 | (ins & 15)) if I else known(ins & 15)
            if not U and off is not None: off = -off
            if L: reg.pop(rd, None)
            elif (ins & 0x60) == 0x20:
                b = known(rn)
                if b is not None and off is not None:
                    t = (b + off) & 0xFFFFFFFF if P else b
                    k = kind(t)
                    if k: out.append((pc, 'arm', t, k))
                    if not P or W: reg[rn] = ((b + off) & 0xFFFFFFFF, reg[rn][1])
                    continue
            if not P or W: reg.pop(rn, None)
            continue
        if op == 0 and (ins & 0xF0) == 0x90:                # mul / mla / long multiplies / swp
            reg.pop(rn, None); reg.pop(rd, None); continue
        if op == 4:                                         # ldm / stm
            L, W, P, U = (ins >> 20) & 1, (ins >> 21) & 1, (ins >> 24) & 1, (ins >> 23) & 1
            cnt = bin(ins & 0xFFFF).count('1')
            b = known(rn)
            if not L and b is not None and rn != 13:
                start = b + (4 if P else 0) if U else b - 4 * cnt + (0 if P else 4)
                for j in range(cnt):
                    k = kind((start + 4 * j) & 0xFFFFFFFF)
                    if k: out.append((pc, 'arm', (start + 4 * j) & 0xFFFFFFFF, k)); break
            if L:
                for r in range(16):
                    if ins & (1 << r): reg.pop(r, None)
                if (ins & 0x8000) and cond == 0xE: reg.clear()       # return
            if W:
                if b is not None and rn in reg: reg[rn] = ((b + (4 * cnt if U else -4 * cnt)) & 0xFFFFFFFF, reg[rn][1])
                else: reg.pop(rn, None)
            continue
        if op == 5:                                         # b / bl
            if ins & 0x01000000:
                for r in (0, 1, 2, 3, 12, 14): reg.pop(r, None)
            continue
        if op in (0, 1):
            if (ins & 0x0FFFFFF0) == 0x012FFF10:            # bx
                if cond == 0xE and (ins & 15) == 14: reg.clear()
                continue
            if (ins & 0x0FFFFFF0) == 0x012FFF30:            # blx reg
                for r in (0, 1, 2, 3, 12, 14): reg.pop(r, None)
                continue
            opc, S = (ins >> 21) & 15, (ins >> 20) & 1
            if 8 <= opc <= 11:
                if not S: reg.pop(rd, None)                 # mrs/msr and friends: be safe
                continue
            if op == 1: b2 = ror(ins & 0xFF, ((ins >> 8) & 15) * 2)
            else:
                rm, sh = ins & 15, ins & 0xFF0
                v = known(rm)
                if v is None: b2 = None
                elif sh == 0: b2 = v
                elif not ins & 0x10:
                    amt, typ = (ins >> 7) & 31, (ins >> 5) & 3
                    b2 = (v << amt) & 0xFFFFFFFF if typ == 0 else (v >> amt if typ == 1 and amt else None)
                else: b2 = None
            a = known(rn)
            val = None
            if b2 is not None:
                if opc == 13: val = b2
                elif opc == 15: val = ~b2 & 0xFFFFFFFF
                elif a is not None:
                    if opc == 4: val = (a + b2) & 0xFFFFFFFF
                    elif opc == 2: val = (a - b2) & 0xFFFFFFFF
                    elif opc == 12: val = a | b2
                    elif opc == 14: val = a & ~b2
                    elif opc == 0: val = a & b2
                    elif opc == 1: val = a ^ b2
            if rd == 15:
                if cond == 0xE: reg.clear()
                continue
            if val is not None: reg[rd] = (val, i)
            elif cond == 0xE: reg.pop(rd, None)
            continue
        if op in (6, 7): reg.pop(rd, None)                  # coprocessor moves may write rd

def scan_thumb(mem, base, out):
    n = len(mem) // 2
    hw = struct.unpack('<%dH' % n, mem[:n * 2])
    reg = {}
    def rd32(a):
        o = a - base
        return struct.unpack_from('<I', mem, o)[0] if 0 <= o <= len(mem) - 4 else None
    def known(r): return reg[r][0] if r in reg else None
    for i, ins in enumerate(hw):
        pc = base + i * 2
        for r in [r for r, (v, at) in reg.items() if i - at > WINDOW]: del reg[r]
        top = ins >> 11
        def store(b, off):
            if b is None or off is None: return
            k = kind((b + off) & 0xFFFFFFFF)
            if k: out.append((pc, 'thumb', (b + off) & 0xFFFFFFFF, k))
        if top in (0, 1, 2):                                # shifts by immediate
            rs, rd, amt = (ins >> 3) & 7, ins & 7, (ins >> 6) & 31
            v = known(rs)
            if v is not None and top == 0: reg[rd] = ((v << amt) & 0xFFFFFFFF, i)
            elif v is not None and top == 1 and amt: reg[rd] = (v >> amt, i)
            else: reg.pop(rd, None)
        elif top == 3:                                      # add/sub
            rs, rd, x = (ins >> 3) & 7, ins & 7, (ins >> 6) & 7
            a = known(rs); b = x if ins & 0x400 else known(x)
            if a is not None and b is not None: reg[rd] = ((a - b if ins & 0x200 else a + b) & 0xFFFFFFFF, i)
            else: reg.pop(rd, None)
        elif top == 4: reg[(ins >> 8) & 7] = (ins & 0xFF, i)  # mov #imm
        elif top == 5: pass                                  # cmp
        elif top in (6, 7):
            rd = (ins >> 8) & 7; a = known(rd)
            if a is not None: reg[rd] = ((a + (ins & 0xFF) if top == 6 else a - (ins & 0xFF)) & 0xFFFFFFFF, i)
        elif (ins >> 10) == 0x10:                           # alu
            opc, rs, rd = (ins >> 6) & 15, (ins >> 3) & 7, ins & 7
            if opc not in (8, 10, 11): reg.pop(rd, None)
        elif (ins >> 10) == 0x11:                           # hi register ops / bx
            opc = (ins >> 8) & 3; rs = (ins >> 3) & 15; rd = (ins & 7) | ((ins >> 4) & 8)
            if opc == 3:
                if rs == 14: reg.clear()
                elif ins & 0x80:
                    for r in (0, 1, 2, 3, 12, 14): reg.pop(r, None)
            elif opc == 2:
                v = known(rs)
                if v is not None: reg[rd] = (v, i)
                else: reg.pop(rd, None)
            elif opc == 0:
                a, b = known(rd), known(rs)
                if a is not None and b is not None: reg[rd] = ((a + b) & 0xFFFFFFFF, i)
                else: reg.pop(rd, None)
        elif top == 9:                                      # ldr pc-relative
            v = rd32(((pc + 4) & ~3) + (ins & 0xFF) * 4)
            if v is not None: reg[(ins >> 8) & 7] = (v, i)
        elif (ins >> 12) == 5:                              # register offset load/store
            ro, rb, rd = (ins >> 6) & 7, (ins >> 3) & 7, ins & 7
            opc = (ins >> 9) & 7
            if opc in (0, 1, 2): store(known(rb), known(ro))
            else: reg.pop(rd, None)
        elif (ins >> 13) == 3:                              # str/ldr/strb/ldrb imm5
            L, B = ins & 0x800, ins & 0x1000
            rb, rd, off = (ins >> 3) & 7, ins & 7, (ins >> 6) & 31
            if L: reg.pop(rd, None)
            else: store(known(rb), off if B else off * 4)
        elif (ins >> 12) == 8:                              # strh/ldrh imm5
            rb, rd, off = (ins >> 3) & 7, ins & 7, (ins >> 6) & 31
            if ins & 0x800: reg.pop(rd, None)
            else: store(known(rb), off * 2)
        elif (ins >> 12) == 9:                              # sp-relative
            if ins & 0x800: reg.pop((ins >> 8) & 7, None)
        elif (ins >> 12) == 10: reg.pop((ins >> 8) & 7, None)   # add rd, pc/sp
        elif (ins >> 12) == 11:
            if (ins & 0x0600) == 0x0400 and ins & 0x800:    # pop
                for r in range(8):
                    if ins & (1 << r): reg.pop(r, None)
                if ins & 0x100: reg.clear()
        elif (ins >> 12) == 12:                             # stmia / ldmia
            rb = (ins >> 8) & 7; b = known(rb); cnt = bin(ins & 0xFF).count('1')
            if not ins & 0x800:
                if b is not None:
                    for j in range(cnt):
                        k = kind((b + 4 * j) & 0xFFFFFFFF)
                        if k: out.append((pc, 'thumb', (b + 4 * j) & 0xFFFFFFFF, k)); break
            else:
                for r in range(8):
                    if ins & (1 << r): reg.pop(r, None)
            if b is not None and rb in reg: reg[rb] = ((b + 4 * cnt) & 0xFFFFFFFF, reg[rb][1])
        elif top in (30, 31):                               # bl pair
            if top == 31:
                for r in (0, 1, 2, 3, 12, 14): reg.pop(r, None)

if __name__ == '__main__':
    out = []
    for spec in sys.argv[2:]:
        b, f = spec.split(':', 1)
        mem = open(f, 'rb').read()
        scan_arm(mem, int(b, 16), out); scan_thumb(mem, int(b, 16), out)
    seen = {}
    for pc, mode, t, k in out: seen.setdefault((pc, mode), (t, k))
    with open(sys.argv[1], 'w') as f:
        for (pc, mode), (t, k) in sorted(seen.items()): f.write('%08X %s %08X %s\n' % (pc, mode, t, k))
    from collections import Counter
    print(len(seen), 'sites', dict(Counter((m, k) for (pc, m), (t, k) in seen.items())))
