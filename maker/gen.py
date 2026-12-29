#!/usr/bin/env python3
"""gen.py SCAN.txt RAM.bin ITCM.bin OUT_PREFIX [RAM.bin ITCM.bin ...]

Builds the DSi redraw sender for one game, with no per-game input other than the scan and memory images:
- finds the SDK routines it hooks by signature (DMA set-up, CPU copies and fills, 3D sends, rotation/scale and
  brightness setters) in the memory images;
- generates the entry-hook stubs (hooks.S), one ARM trampoline per ARM store site and one Thumb veneer per Thumb store
  site, and links everything into the DSi's extra memory (kzmap.h);
- a Thumb BL cannot reach that far, so each patched Thumb site calls an 8-byte relay written over the first two words
  of the game's start-up code, which has done its work by then; OUT-thumb.bin is the table the relay's target uses;
- writes OUT.boost, in the form of OUT.patches: to be applied as well when the game runs at 133 MHz, not at 67;
- writes OUT.bin, OUT-tramp.bin, OUT.patches ("ADDRESS SIZE NEW OLD": NEW goes where OLD is),
  OUT.skipped (sites not redirected and why) and OUT.syms (kz_spin, kz_irq);
- writes OUT.holes: every word or halfword of the game that OUT.bin and OUT-tramp.bin hold ("H DST SIZE SRC
  MASK PIECE": the bits MASK of DST come from the game at SRC), and which piece of work each patch belongs to ("P INDEX
  PIECE", INDEX into OUT.patches). pack.py leaves holes in the card file and the loader fills them from the game.
SCAN may be a comma list, one per image pair (scenes with different overlays loaded): each scan's sites are then taken
with the instruction bytes of its own image. With one scan, the first image pair is used for every site.
"""
import random, re, struct, subprocess, sys, os
from collections import Counter
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signature

scan_files, out = sys.argv[1].split(','), sys.argv[4]
images = []
for ramf, itcmf in [(sys.argv[2], sys.argv[3])] + [(sys.argv[i], sys.argv[i + 1]) for i in range(5, len(sys.argv) - 1, 2)]:
    images.append((open(ramf, 'rb').read(), open(itcmf, 'rb').read()))
ram, itcm = images[0]
here = os.path.dirname(os.path.abspath(__file__))
MAP = {k: int(v, 16) for k, v in re.findall(r'#define (KZ_\w+)\s+(0x\w+)', open(here + '/kzmap.h').read())}
SITE_LO, SITE_HI = (int(x, 16) for x in os.environ.get('KZ_SITES', '0,FFFFFFFF').split(','))   # for finding a bad site by halves
keep_args = {}                                  # site -> thumb_keep_lr arguments, for the last try
island_args = {}                                # site -> thumb_island arguments, after that
dead_bodies = []                                # [entry, end of its entry patch, end, code halfwords, next free] of functions moved whole
ISLANDS = os.environ.get('KZ_ISLANDS', '1') == '1'   # lone Thumb stores through a 'b' to an island
BX_OUT = os.environ.get('KZ_BXOUT') == '1'    # keep-lr groups that end in a tail call: White 2's 3D stub at 02074C96 crashes 
KEEP_LO, KEEP_HI = (int(x, 16) for x in os.environ.get('KZ_KEEPLR', '0,FFFFFFFF').split(','))  # for finding a bad keep-lr site by halves
WRITERS = os.environ.get('KZ_WRITERS')                            # the emulator's list ('writers stop FILE'), same form as SCAN
ENTRY = next(a for a in (0x02000800, 0x02004800) if struct.unpack_from('<2I', ram, a - 0x02000000) == (0xE3A0C301, 0xE58CC208))   # the SDK's start-up code

class G(int):
    """A word or halfword copied from the game at `src`: it becomes a hole in the card file. Arithmetic on it gives a
    plain int, so only the copy itself is marked."""
    def __new__(cls, v, src): o = int.__new__(cls, v); o.src = src; return o
holes = []; piece = [0]; patch_piece = []                         # (dst, size, src, mask, piece); piece of each patch
def new_piece(): piece[0] += 1
def mark(base, items, size):
    """Records the game words among `items`, laid out from `base` in units of `size` bytes."""
    for i, c in enumerate(items):
        if isinstance(c, G): holes.append((base + size * i, size, c.src, 0xFFFF if size == 2 else 0xFFFFFFFF, piece[0]))
def w32(a, img=None):
    r, i = img or (ram, itcm)
    return struct.unpack_from('<I', i, a & 0x7FFF)[0] if a < 0x02000000 else struct.unpack_from('<I', r, a - 0x02000000)[0]
def use(n):
    global ram, itcm
    ram, itcm = images[n]
def h16(a):
    return struct.unpack_from('<H', itcm, a & 0x7FFF)[0] if a < 0x02000000 else struct.unpack_from('<H', ram, a - 0x02000000)[0]

# ---- SDK routines by signature (None = any word) ----
# The SDK routines the sender hooks, as signatures: the top byte of each instruction word (its kind; '..' for a word that differs
# from game to game) and a hash of all of them, in order. So this file names the routines without holding their instructions.
SIGS = {
    'dma_a':     ('dma',      'E9E2E3E0E5E2E5', '099f64ab6b7f0290ba96'),
    'dma_b':     ('dma',      'E9E2E1E1E1E1..E3E0E2E5E5', '16e14d9794be6f5dd80d'),
    'dma_c':     ('dma',      'E9E2E1E1E1E1..E3E0E5E2E5', 'd70981e6e29779277019'),
    'dma_d':     ('dma',      'E9E2E1E1E1E1....E3E0E5', '198695d67f453bb70e95'),
    'fill16':    ('fill16',   'E3E1B1B2BAE1', '3df3d53ffbb5955bba7b'),
    'copy16':    ('copy16',   'E3E1B1B1B2BAE1', '55be59434d2c96719fc2'),
    'fill32':    ('fill32',   'E0E1B8BAE1', 'bcb76fec9def3add7561'),
    'copy32':    ('copy32',   'E0E1B8B8BAE1', '0d85bbd19565d623fc20'),
    'send32':    ('copyfifo', 'E0E1B8B5BAE1', 'ac77d3812f7e1b5bc7f8'),
    'fillfast':  ('fill32',   'E9E0E1E0E1E1', '41e30db6d6b5f01061c3'),
    'copyfast':  ('copy32',   'E9E0E1E0E1B8', 'af3232c8ccb1c20d0950'),
    'send12':    ('send12',   'E8E8E8E8E8E8E8E8E1', 'ba350ebdbc0b58f15889'),
    'send16':    ('send16',   'E9E8E8E8E8E8E1', '43ec79ec9f17cccc9e0f'),
    # HeartGold/SoulSilver's SDK: the DMA set-ups read the register block address another way, and the CPU copies and fills have a
    # pair of branches around each conditional instruction
    'dma_e':     ('dma',      'E9E1E1E1E1..E3E0E2E2E5', '6261152cf6aa077dbd74'),
    'dma_f':     ('dma',      'E3E0E2E2E5', 'fbbb509dc74271d7f74f'),
    'dma_g':     ('dma',      'E9E3E0E2E2E5', '1ae837e2f1e29b068379'),
    'fill16_b':  ('fill16',   'E3E1BAEAE1BAEAE2BAE1', 'c3e98f7012ae7de99873'),
    'copy16_b':  ('copy16',   'E3E1BAEAE1BAEAE1', '9d5f517bffce62efe628'),
    'fill32_b':  ('fill32',   'E0E1BAEAE8BAE1', 'c3614e8ce9343b2efdc1'),
    'copy32_b':  ('copy32',   'E0E1BAEAE8BAEAE8', '63b903e23cb9c698e601'),
    'copyfast_b': ('copy32',   'E9E0E1E0E1BAEAE8', 'ab5b68b155a7c5d1e9f0'),
    'send32_b':  ('copyfifo', 'E0E1BAEAE8BAEAE5', 'fa9cebf9caf3810bbe6a'),
    # Pokemon Black's (TWL) SDK: the DMA set-up takes a fifth argument (flags, on the stack); for a fill, r1 is the value and
    # the routine first writes it to the DMA fill register and sends that register's address as the source. So the hook sits
    # where the three registers are written, with the final values in r4 (channel, saved by the stub), r9, r8 and r6
    'dma_twl':   ('dma_twl',  'E5E5E5E2', '6b482aeaf2e2ed13685b'),
}
# routines whose stores go through a pointer argument: the stores themselves are redirected (word offsets of stores)
BLOCK_SIGS = {
    'affine':     ('E5E1E1E1E1E1E1E1E1E1E5', '1a95a8ce370d6d19c534', -0x18, [0x40, 0x78, 0xB0, 0xB8]),
    # the SDK's blending and brightness setters: every store through r0 (the register address) in the block around the hit
    'brightness': ('E1E3A3E1A1A1A1', '52a2ccba9aa885afbd3e', -0x40, ('r0 stores', 0x120)),
}
ARM7_FROM = 0x02380000                                            # main memory from here holds the ARM7's program (Pokemon Black's SDK
                                                                  # copies and fills are found there too): never hooked
def find_all(shape, digest):
    hits = set()
    for r, i in images:
        for base, mem in ((0x02000000, r), (0x01FF8000, i)):
            hits |= {base + o for o in signature.find(mem, shape, digest) if not ARM7_FROM <= base + o < 0x02400000}
    return sorted(hits)
hooks = []; report = []; where = {}
def img_of(a, shape, digest):                                     # the image in which this routine is at this address
    for n, (r, i) in enumerate(images):
        mem, base = (r, 0x02000000) if a >= 0x02000000 else (i, 0x01FF8000)
        if signature.at(mem, a - base, shape, digest): return n
for name, (kind, shape, digest) in SIGS.items():
    hits = find_all(shape, digest)
    report.append('%s: %s' % (name, ' '.join('%08X' % h for h in hits) or 'not found'))
    for h in hits: hooks.append((h, kind, name)); where[h] = img_of(h, shape, digest)
# Pokemon White 2: the DMA set-up is Thumb (in ITCM): its entry, and 0x4C on the three register stores. Hooked at its entry
# (bx pc; nop; ldr pc,=stub over the first 12 bytes): the stub works out the source as the routine does (for a fill it writes
# the value to the channel's fill register, which the routine writes again, and sends that address), calls kz_dma, then runs
# the six moved Thumb instructions and goes on at entry + 12.
DMA_TWL_T, DMA_TWL_T_ENTRY = ('6060981C602040', 'd861409b3b956891fffb'), ('B5B09C', 'b96498adfd967ffca86b')
def find_dma_twl_thumb():
    hits = {}
    for n, (r, i) in enumerate(images):
        for base, mem in ((0x02000000, r), (0x01FF8000, i)):
            for o in signature.find(mem, *DMA_TWL_T, size=2):
                a = base + o - 0x4C
                if o >= 0x4C and a % 4 == 0 and signature.at(mem, o - 0x4C, *DMA_TWL_T_ENTRY, size=2) and not ARM7_FROM <= a < 0x02400000: hits.setdefault(a, n)
    return hits
for h, n in sorted(find_dma_twl_thumb().items()): hooks.append((h, 'dma_twl_t', 'dma_twl_t')); where[h] = n
report.append('dma_twl_t: %s' % (' '.join('%08X' % h for h, _, k in hooks if k == 'dma_twl_t') or 'not found'))
OWNER_OFFS = (0x08, 0x14)                                         # where the owner word sits in the library's state: Gen 4 SDK +8, Pokemon Black's +0x14
def find_cardtake():
    """CARDi_LockResource, where it stores the new owner with interrupts off, after it has waited until the state says
    'nobody' (-3): ldr rX,[rb,#N]; cmp; bne; str rn,[rb,#N], N one of OWNER_OFFS. Compiled as ARM or as Thumb. rb holds
    the library's state. Returns (store, 'arm'|'thumb', state, N)."""
    r = images[0][0]; found = []
    for a in range(0x02000040, 0x02300000, 4):
        x = w32(a); n = x & 0xFFF
        if (x & 0xFFF00000) != 0xE5800000 or n not in OWNER_OFFS or (w32(a - 4) >> 24) != 0x1A: continue
        rb = (x >> 16) & 15
        if (w32(a - 12) & 0xFFFF0FFF) != (0xE5900000 | rb << 16 | n) or (w32(a + 4) & 0xFFFF0F00) != (0xE5800000 | rb << 16): continue
        if not any((w32(b) & 0xFFFF0FFF) == 0xE3E00002 for b in range(a - 0x40, a, 4)): continue
        for b in range(a, a - 0x70, -4):
            if (w32(b) & 0xFFFFF000) == (0xE59F0000 | rb << 12): found.append((a, 'arm', w32(b + 8 + (w32(b) & 0xFFF)), n)); break
    for a in range(0x02000040, 0x02300000, 2):
        x = h16(a); n = ((x >> 6) & 31) * 4
        k = 2 if (h16(a - 2) & 0xF800) == 0x9800 else 0              # White 2: ldr rX, [sp, #N] between the bne and the store
        if (x & 0xF800) != 0x6000 or n not in OWNER_OFFS or (h16(a - 2 - k) >> 8) != 0xD1: continue
        rb = (x >> 3) & 7
        if all((h16(a - d - k) & 0xFFF8) != (0x6800 | (n >> 2) << 6 | rb << 3) for d in (6, 8)) or (h16(a - 4 - k) & 0xFF00) != 0x4200: continue
        if not any(h16(b) == 0x2602 or (h16(b) & 0xF8FF) == 0x2002 for b in range(a - 0x20, a, 2)): continue
        for b in range(a, a - 0x60, -2):
            if (h16(b) & 0xFF00) == (0x4800 | rb << 8): found.append((a, 'thumb', w32(((b + 4) & ~3) + (h16(b) & 0xFF) * 4), n)); break
    return found
take = find_cardtake()
assert len(take) == 1, 'card library lock: %s found' % [hex(t[0]) for t in take]
cardtake, how, libstate, owner_off = take[0]
# The sender reads the owner word at cardlib + 8 (kzr.c), so cardlib is the owner word's address minus 8: the library's state
# itself in the Gen 4 SDK, 12 bytes into it in Pokemon Black's. Same file format and sender for both.
cardlib = libstate + owner_off - 8
report.append('cardtake: %08X (%s), state %08X, owner at +%X' % take[0])
if how == 'arm': hooks.append((cardtake, 'cardtake', 'cardtake')); where[cardtake] = 0
assert 0x02000000 <= cardlib < 0x02400000
extra = []
for name, (shape, digest, back, offs) in BLOCK_SIGS.items():
    hits = find_all(shape, digest)
    report.append('%s: %s' % (name, ' '.join('%08X' % (h + back) for h in hits) or 'not found'))
    for h in hits:
        if isinstance(offs, tuple):
            use(img_of(h, shape, digest))
            for a in range(h + back, h + back + offs[1], 4):
                ins = w32(a); op = (ins >> 25) & 7; rn = (ins >> 16) & 15
                if rn != 0 or (ins >> 28) == 0xF or ins & 0x00100000 or (ins & 0x01200000) != 0x01000000: continue
                if op == 2 or (op == 0 and (ins & 0x0E5000F0) == 0x004000B0): extra.append(a)
        else: extra += [h + back + o for o in offs]

# ---- hook stubs ----
SETUP = {'dma': [], 'dma_twl': ['ldr r0, [r5, #16]', 'mov r1, r9', 'mov r2, r8', 'mov r3, r6'], 'copy16': ['mov r3, #2'], 'copy32': ['mov r3, #4'], 'fill16': ['mov r3, #2'], 'fill32': ['mov r3, #4'],
         'copyfifo': [], 'send12': ['mov r2, #12'], 'send16': ['mov r2, #16'], 'cardtake': []}
CFUNC = {'dma': 'kz_dma', 'dma_twl': 'kz_dma', 'copy16': 'kz_copy', 'copy32': 'kz_copy', 'fill16': 'kz_fill', 'fill32': 'kz_fill',
         'copyfifo': 'kz_copyfifo', 'send12': 'kz_send', 'send16': 'kz_send', 'cardtake': 'kz_cardtake'}
def pc_relative_arm(ins):
    if (ins >> 25) & 7 in (4, 5): return True                     # ldm/stm with pc? and branches
    if ((ins >> 16) & 15) == 15 or ((ins >> 12) & 15) == 15: return True
    return False
asm = ['    .arm', '    .section .text.hooks, "ax"']
use(0)
for k, (a, kind, name) in enumerate(hooks):
    orig = w32(a, images[where[a]])
    if kind == 'dma_twl_t':
        asm += ['    .global hook_%d' % k, 'hook_%d:' % k,
                '    stmfd sp!, {r0-r3, r4, r5, r12, lr}', '    mrs r4, cpsr', '    ldr r12, =0x%X' % (MAP['KZ_ST'] + 0x48), '    str r4, [r12]',
                '    orr r12, r4, #0x80', '    msr cpsr_c, r12', '    mov r5, sp', '    and r12, r4, #0x1F', '    cmp r12, #0x12',
                '    ldreq sp, =0x%X' % MAP['KZ_IRQSTACK'],
                '    ldr r12, [r5, #32]', '    tst r12, #0x30', '    beq 1f', '    ldr lr, =0x040000E0', '    add lr, lr, r0, lsl #2',
                '    tst r12, #0x10', '    strne r1, [lr]', '    streqh r1, [lr]', '    mov r1, lr', '1:',
                '    bl kz_dma', '    mov sp, r5', '    msr cpsr_cf, r4', '    ldmfd sp!, {r0-r3, r4, r5, r12, lr}',
                '    add r12, pc, #1', '    bx r12', '    .global hook_%d_orig' % k, 'hook_%d_orig:' % k,
                '    .word 0x%08x, 0x%08x, 0x%08x' % tuple(w32(a + o, images[where[a]]) for o in (0, 4, 8)), '    .word 0x46C04778', '    ldr pc, =0x%08x' % (a + 12 + 1), '    .ltorg']
        continue
    if pc_relative_arm(orig) and (orig >> 25) & 7 != 4: raise SystemExit('hook %s at %08X starts with a pc-relative instruction' % (name, a))
    asm += ['    .global hook_%d' % k, 'hook_%d:' % k,
            '    stmfd sp!, {r0-r3, r4, r5, r12, lr}', '    mrs r4, cpsr', '    ldr r12, =0x%X' % (MAP['KZ_ST'] + 0x48), '    str r4, [r12]',
            '    orr r12, r4, #0x80', '    msr cpsr_c, r12', '    mov r5, sp', '    and r12, r4, #0x1F', '    cmp r12, #0x12',
            '    ldreq sp, =0x%X' % MAP['KZ_IRQSTACK']] + ['    ' + s for s in SETUP[kind]] + \
           ['    bl %s' % CFUNC[kind], '    mov sp, r5', '    msr cpsr_cf, r4', '    ldmfd sp!, {r0-r3, r4, r5, r12, lr}',
            '    .global hook_%d_orig' % k, 'hook_%d_orig:' % k, '    .word 0x%08x' % orig, '    ldr pc, =0x%08x' % (a + 4), '    .ltorg']
open(out + '-hooks.S', 'w').write('\n'.join(asm) + '\n')
cc = ['arm-none-eabi-gcc', '-mcpu=arm946e-s', '-marm']
subprocess.check_call(cc + ['-c', out + '-hooks.S', '-o', out + '-hooks.o'])
subprocess.check_call(cc + ['-c', '-O2', '-ffreestanding', '-fno-builtin', '-fno-tree-loop-distribute-patterns',
                            '-DVERIFY_EVERY=%su' % os.environ.get('VERIFY_EVERY', '1'), *os.environ.get('KZ_DEFS', '').split(), here + '/kzr.c', '-o', out + '-kzr.o'])
ld = out + '.ld'
open(ld, 'w').write('SECTIONS { .snd 0x%X : { *(.text.snd) } .snd2 0x%X : { *(.text.snd2) } . = 0x%X; .text : { *(.text.start) *(.text.hooks) *(.text*) *(.rodata*) *(.data*) } '
                    '/DISCARD/ : { *(.bss*) *(.comment) *(.ARM.*) *(.note*) } }\n' % (MAP['KZ_SNDCODE'], MAP['KZ_SNDCODE2'], MAP['KZ_CODE']))   # .snd: game sound (kzsnd.c)
sym = {}
def find_main():
    """Where the start-up code goes when the program is unpacked and in place: 'ldr r1, =main ... bx r1'."""
    for a in range(ENTRY, ENTRY + 0x200, 4):
        if w32(a) == 0xE12FFF11:
            b = next(b for b in range(a, a - 32, -4) if w32(b) & 0xFFFFF000 == 0xE59F1000); return w32(b + 8 + (w32(b) & 0xFFF))
MAIN = find_main()
def link(mul):
    """The Thumb table's multiplier is only known once the veneers exist; it does not move anything."""
    subprocess.check_call(cc + ['-c', '-x', 'assembler-with-cpp', '-DKZ_MUL=0x%X' % mul, *os.environ.get('KZ_DEFS', '').split(), here + '/start.S', '-o', out + '-start.o'])
    subprocess.check_call(['arm-none-eabi-ld', '-T', ld, out + '-start.o', out + '-hooks.o', out + '-kzr.o', '-o', out + '.elf'])
    subprocess.check_call(['arm-none-eabi-objcopy', '-O', 'binary', '-R', '.snd', '-R', '.snd2', out + '.elf', out + '.bin'])
    subprocess.check_call(['arm-none-eabi-objcopy', '-O', 'binary', '-j', '.snd', out + '.elf', out + '-snd.bin'])
    subprocess.check_call(['arm-none-eabi-objcopy', '-O', 'binary', '-j', '.snd2', out + '.elf', out + '-snd2.bin'])
    assert os.path.getsize(out + '.bin') <= MAP['KZ_TRAMP'] - MAP['KZ_CODE'], 'code too large'
    assert os.path.getsize(out + '-snd.bin') <= 0x1000, 'sound code too large'
    assert os.path.getsize(out + '-snd2.bin') <= 0x1000, 'second sound code area too large'
    old = dict(sym)
    for l in subprocess.check_output(['arm-none-eabi-nm', out + '.elf']).decode().split('\n'):
        p = l.split()
        if len(p) == 3: sym[p[2]] = int(p[0], 16)
    assert not old or old == sym
link(0x12345679)
class Patches(list):
    """(address, size, new, old); remembers the piece of work each patch belongs to (patch_piece)."""
    def append(self, p): super().append(p); patch_piece.append(piece[0])
    def __delitem__(self, k): super().__delitem__(k); del patch_piece[k]
patches = Patches()
def arm_branch(frm, to, cond=0xE): return (cond << 28) | 0x0A000000 | (((to - (frm + 8)) >> 2) & 0xFFFFFF)
for k, (a, kind, name) in enumerate(hooks):
    new_piece()
    if kind == 'dma_twl_t':
        for o, v in ((0, 0x46C04778), (4, 0xE51FF004), (8, sym['hook_%d' % k])):
            patches.append((a + o, 4, v, w32(a + o, images[where[a]]))); holes.append((sym['hook_%d_orig' % k] + o, 4, a + o, 0xFFFFFFFF, piece[0]))
        continue
    patches.append((a, 4, arm_branch(a, sym['hook_%d' % k]), w32(a, images[where[a]])))
    holes.append((sym['hook_%d_orig' % k], 4, a, 0xFFFFFFFF, piece[0]))
def fn_end(a):
    """First unconditional return: small copy routines sit right behind the hooked ones and must not be taken for part of them."""
    for p in range(a, a + 0x100, 4):
        v = w32(p, images[where[a]])
        if v == 0xE12FFF1E or v & 0xFFFF8000 == 0xE8BD8000: return p + 4
    return a + 0x80
hooked_ranges = [(a, a + 0x94 if k == 'dma_twl_t' else fn_end(a)) for a, k, _ in hooks]
open(out + '.hooked', 'w').writelines('%08X %08X %s\n' % (lo, hi, n) for (lo, hi), (_, _, n) in zip(hooked_ranges, hooks))   # proof.py: writes inside these are covered

# ---- store sites ----
KINDS = ('3d-fifo', '3d-port', '3d-reg', '2d-writeonly', 'vram-ctrl', '2d-readable', 'capture', 'vcount', 'vmem')
sites = {}; arm7_left = set()
def load_sites(n):
    global sites
    use(n if len(scan_files) > 1 else 0); sites = {}
    seen_w = {int(l.split()[0], 16) for l in open(WRITERS)} if WRITERS else set()
    for l in open(scan_files[n]):
        p = l.split()
        # From 02380000 main memory holds the ARM7's program and the pieces it copies later (the wireless driver waits at
        # 023E00DC in Pokemon Diamond): a store the scan finds there, and play never ran on the ARM9, is ARM7 code. Patched,
        # the ARM7 would jump into ARM9 memory once it copies that piece (found by the port tool, 2026-12-22).
        if len(p) >= 4 and p[3] in KINDS and int(p[0], 16) >= 0x02380000 and int(p[0], 16) not in seen_w and int(p[0], 16) & ~1 not in SEEN:
            arm7_left.add(int(p[0], 16)); continue
        if len(p) >= 4 and p[3] in KINDS: sites[int(p[0], 16)] = p[1]
    for l in open(WRITERS) if WRITERS else ():                    # writers seen in play (addresses the scan cannot know)
        p = l.split()
        if p[1] == 'thumb' and p[3] in KINDS and w32(int(p[0], 16) & ~3) == int(p[4], 16): sites.setdefault(int(p[0], 16), 'thumb')
    for a in extra: sites[a] = 'arm'
    if how == 'thumb': sites[cardtake] = 'thumb'                  # goes through the register log, which knows this address
    sites = {a: m for a, m in sites.items() if not any(lo <= a < hi for lo, hi in hooked_ranges)}

targets = set(); static_targets = set(); calls = set(); literals = set(); jumps = {}; sw_jumps = {}          # jumps: Thumb branches, target -> where from
SEEN = {int(l.split()[0], 16) & ~1 for l in open(os.environ['KZ_TARGETS'])} if os.environ.get('KZ_TARGETS') else set()   # jumps seen in play
def switch_targets(hw, base):
    """Thumb jump tables: add pc, rN followed by halfword offsets from there. The table ends where its first case begins."""
    for j, h in enumerate(hw):
        if h & 0xFFC7 != 0x4487 or not any(hw[max(0, j - 5):j][k] & 0xF800 == 0x8800 for k in range(len(hw[max(0, j - 5):j]))): continue
        a = base + 2 * j; end = len(hw); k = j + 1
        while k < end and k < j + 257:
            o = (hw[k] ^ 0x8000) - 0x8000; t = a + 4 + o
            if o < -2 or o > 0x2000: break
            targets.add(t); sw_jumps.setdefault(t, []).append(a); end = min(end, (t - base) >> 1); k += 1
def branch_targets():
    targets.clear(); calls.clear(); literals.clear(); jumps.clear(); sw_jumps.clear()
    for base, mem in ((0x02000000, ram), (0x01FF8000, itcm)):
        n = len(mem) // 2; hw = struct.unpack('<%dH' % n, mem[:n * 2])
        switch_targets(hw, base)
        for j, h in enumerate(hw):
            a = base + 2 * j
            if (h & 0xF800) == 0x4800: la = ((a + 4) & ~3) + (h & 0xFF) * 4; literals.update((la, la + 2))
            if 0xD000 <= h < 0xDE00: t = a + 4 + (((h & 0xFF) ^ 0x80) - 0x80) * 2; targets.add(t); jumps.setdefault(t, []).append(a)
            elif 0xE000 <= h < 0xE800: t = a + 4 + (((h & 0x7FF) ^ 0x400) - 0x400) * 2; targets.add(t); jumps.setdefault(t, []).append(a)
            elif 0xF000 <= h < 0xF800 and j + 1 < n and hw[j + 1] >= 0xE800:
                off = ((((h & 0x7FF) ^ 0x400) - 0x400) << 12) + ((hw[j + 1] & 0x7FF) << 1)
                t = (a + 4 + off) & (~3 if hw[j + 1] < 0xF800 else ~0); targets.add(t); calls.add(t)
        nw = len(mem) // 4; ww = struct.unpack('<%dI' % nw, mem[:nw * 4])
        for j, x in enumerate(ww):
            a = base + 4 * j
            if (x & 0x0E000000) == 0x0A000000 and (x >> 28) != 0xF: targets.add(a + 8 + (((x & 0xFFFFFF) ^ 0x800000) - 0x800000) * 4)
            if (x >> 25) == 0x7D: t = a + 8 + (((x & 0xFFFFFF) ^ 0x800000) - 0x800000) * 4 + ((x >> 23) & 2); targets.add(t); calls.add(t)
            if (x & 1) and (0x02000000 <= x < 0x02400000 or 0x01FF8000 <= x < 0x02000000): targets.add(x & ~1); calls.add(x & ~1)
    static_targets.clear(); static_targets.update(targets); targets.update(SEEN)

def thumb_movable(h, first):
    if (h & 0xF800) in (0x4800, 0xA000): return False             # pc-relative load / add
    if 0xD000 <= h: return False                                   # branches, swi, bl halves
    if (h & 0xFF00) in (0x4700, 0xBE00): return False              # bx/blx register, bkpt
    if (h & 0xFC00) == 0x4400:
        rm, rd = (h >> 3) & 15, (h & 7) | ((h >> 4) & 8)
        if 15 in (rm, rd) or rm == 14: return False                # touches pc, or reads lr (our BL clobbers it)
    if first and (h & 0xFF00) == 0xBD00: return False              # pop pc before the store
    return True
def in_code_area(t): return 0x02000000 <= t < 0x02000000 + len(ram) or 0x01FF8000 <= t < 0x01FF8000 + len(itcm)
def thumb_flow(a):
    """Follow every path from the Thumb instruction at a, up to the calls, returns and jumps that leave it.
    Gives (code, live): code is False if a path meets something no compiled function holds, so `a` is data that only
    looks like a store; live is True if a path still uses lr, which the call that replaces a store would destroy."""
    todo = [(a, 0)]; seen = set(); live = False
    while todo:
        x, popped = todo.pop()
        while x not in seen:
            seen.add(x)
            if len(seen) > 6000 or not in_code_area(x) or not in_code_area(x + 2): return False, True
            h = h16(x); top = h >> 8
            if h == 0x4770: live = True; break                                        # bx lr
            if (h & 0xFF07) == 0x4700:                                                # bx rX: a return if rX was just popped,
                if not popped >> ((h >> 3) & 15) & 1 and not lr_saved_before(a): live = True    # else a jump table, or a
                break                                                                 # tail call, whose target returns by lr
            if (h & 0xFF07) == 0x4780: break                                          # blx rX: lr is set anew
            if top == 0xBD: break                                                     # pop {.., pc}
            if top == 0xB5: live = True; break                                        # push {.., lr}
            if 0xF000 <= h < 0xF800:                                                  # bl, blx
                lo = h16(x + 2)
                if lo < 0xE800 or lo >= 0xF000 and lo < 0xF800: return False, True
                t = (x + 4 + ((((h & 0x7FF) ^ 0x400) - 0x400) << 12) + ((lo & 0x7FF) << 1)) & (~3 if lo < 0xF800 else ~0)
                if not in_code_area(t): return False, True
                break
            if h >= 0xF800 or 0xE800 <= h < 0xF000 or top == 0xDE: return False, True  # half a call, undefined
            if top == 0xDF and h16(x + 2) != 0x4770: return False, True               # svc is only used in the SDK's stubs
            if top in (0xB1, 0xB2, 0xB3, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xBB, 0xBF): return False, True    # not in ARMv5
            if (h & 0xFC00) == 0x4400:
                rm, rd, op = (h >> 3) & 15, (h & 7) | ((h >> 4) & 8), (h >> 8) & 3
                if rm == 14 or rd == 14 and op != 2: live = True; break
                if rd == 14: break                                                    # mov lr, rX
                if rd == 15:                                                          # jump table or mov pc: its cases are not
                    if not lr_saved_before(a): live = True                            # followed, so look at how the function starts
                    break
            if 0xD000 <= h < 0xDE00: todo.append((x + 4 + (((h & 0xFF) ^ 0x80) - 0x80) * 2, 0))
            popped = h & 0xFF if top == 0xBC else 0
            x = x + 4 + (((h & 0x7FF) ^ 0x400) - 0x400) * 2 if 0xE000 <= h < 0xE800 else x + 2
    return True, live
def arm_is_code(a):
    """The words after an ARM store up to the first jump: compiled code has no undefined ones."""
    for x in range(a, a + 64, 4):
        if not in_code_area(x + 2): return False
        w = w32(x); c = w >> 28; op = (w >> 25) & 7
        if c == 0xF and op != 5 and (w & 0x0D70F000) != 0x0550F000: return False       # only blx label and pld
        if op == 3 and w & 0x10 or op == 6: return False                              # undefined; ldc/stc have no use here
        if op == 5 or w & 0x0FFFFFF0 == 0x012FFF10 or op == 4 and w & 0x00108000 == 0x00108000: return True
    return True
def lr_saved_before(a):
    """Does the code just before a start with push {.., lr}? Stops at constants: what is before them is another function."""
    x = a - 2
    for _ in range(4096):
        h = h16(x)
        if (h & 0xFF00) == 0xB500: return True
        if h == 0x4770 or (h & 0xFF87) == 0x4700 or x in calls or x in literals: return False
        x -= 2
    return False
def lr_dead(a): return not thumb_flow(a)[1]

TB = MAP['KZ_TRAMP']; relay = {}; quick = []; far = {}; tramp = bytearray(); skipped = []; islands = []
SLOT = {1: 0, 2: 4, 12: 8, 14: 12}
def fetch(dst, reg): return (0xE59D0000 | (dst << 12) | SLOT[reg]) if reg in SLOT else (0xE1A00000 | (dst << 12) | reg)
def arm_tramp(a, ins=None):
    """Any ARM store with its own address arithmetic: work the address out, log, then run the store itself unchanged."""
    if ins is None: ins = w32(a)
    cond = ins >> 28; op = (ins >> 25) & 7
    rn, rd, up = (ins >> 16) & 15, (ins >> 12) & 15, (ins >> 23) & 1
    pre = (ins >> 24) & 1; t = TB + len(tramp)
    if cond == 0xF or ins & 0x00100000: return 'ARM form %08x' % ins
    if op == 4:                                                    # stm
        lst = ins & 0xFFFF; n = bin(lst).count('1')
        if rn in (13, 15) or lst & 0xA000 or ins & 0x00400000 or not lst: return 'ARM form %08x' % ins
        start = (4 if pre else 0) if up else (-4 * n if pre else -4 * (n - 1))
        code = [0xE92D5FFF, 0xE1A00000 | rn]                       # push {r0-r12, lr}: rn still holds its value
        if start: code.append((0xE2800000 if start > 0 else 0xE2400000) | abs(start))
        code += [0xE59F1000 | 0, 0xE1A0200D, 0, 0xE8BD5FFF, (ins & 0x0FFFFFFF) | 0xE0000000, 0, lst]
        L = len(code); at = code.index(0xE59F1000)
        code[at] |= 4 * (L - 1) - (4 * at + 8)
        code[L - 5] = 0xEB000000 | (((sym['kz_logm'] - (t + 4 * (L - 5) + 8)) >> 2) & 0xFFFFFF)
        code[L - 2] = arm_branch(t + 4 * (L - 2), a + 4)
        game = [(L - 3, 0x0FFFFFFF), (L - 1, 0x0000FFFF)]               # the store (its condition made 'always'), its register list
    else:
        if op in (2, 3) and not (op == 3 and ins & 0x10):
            size = 1 if ins & 0x00400000 else 4
            off = ins & 0xFFF if op == 2 else None; regoff = ins & 0xFFF
        elif op == 0 and (ins & 0xF0) == 0xB0:
            size = 2; off = ((ins >> 8) & 15) << 4 | (ins & 15) if ins & 0x00400000 else None; regoff = ins & 15
        else: return 'ARM form %08x' % ins
        if 13 in (rn, rd) or 15 in (rn, rd) or (off is None and (regoff & 15) in (13, 15)): return 'uses sp or pc'
        code = [0xE92D5006]                                        # push {r1, r2, r12, lr}
        if pre and off is None:                                    # r1 = rn +/- shifted rm, before r2 is lost
            code.append((0xE0800000 if up else 0xE0400000) | (rn << 16) | (1 << 12) | regoff)
            code.append(fetch(2, rd) if rd in SLOT else 0xE1A02000 | rd)
        else:
            code += [fetch(2, rd), fetch(1, rn)]
            for part in ((off & 0xFF, off & 0xF00) if pre else ()):
                if part: code.append((0xE2811000 if up else 0xE2411000) | (part if part < 0x100 else (0xC00 | (part >> 8))))
        code += [0, 0xE8BD5006, (ins & 0x0FFFFFFF) | 0xE0000000, 0]; n = len(code)
        code[n - 4] = 0xEB000000 | (((sym['kz_log%d' % (size * 8)] - (t + 4 * (n - 4) + 8)) >> 2) & 0xFFFFFF)
        code[n - 1] = arm_branch(t + 4 * (n - 1), a + 4)
        game = [(n - 2, 0x0FFFFFFF)]
    new_piece()
    holes.extend((t + 4 * i, 4, a, m, piece[0]) for i, m in game)
    tramp.extend(struct.pack('<%dI' % len(code), *code))
    patches.append((a, 4, arm_branch(a, t, cond), ins)); return None
def thumb_writes(h):
    """Low registers a movable Thumb instruction changes, or None if it involves sp or lr."""
    if h < 0x4400: return {(h >> 8) & 7 if 0x2000 <= h < 0x4000 else h & 7}
    if h < 0x4700: rm, rd = (h >> 3) & 15, (h & 7) | ((h >> 4) & 8); return None if {rm, rd} & {13, 14} else {rd}
    if 0x5000 <= h < 0x6000: return set() if ((h >> 9) & 7) < 3 else {h & 7}
    if 0x6000 <= h < 0x9000: return {h & 7} if h & 0x800 else set()
    if 0xC000 <= h < 0xD000: return {(h >> 8) & 7} | {i for i in range(8) if h >> i & 1}
    return None
def jumped_to(t):
    """A place that something really jumps to. The play trace also holds the places interrupts returned to; one that only the
    trace has, after an ordinary instruction, is no return point, function start or case label, so it is one of those: in a
    patched game an interrupt returns into our code, never to the old place."""
    if t not in targets: return False
    p = h16(t - 2)                                          # ordinary code runs on into t: a pc-relative load does too (Black 2 US 02044D64)
    if t in SEEN and t not in static_targets and (thumb_movable(p, True) or (p & 0xF800) in (0x4800, 0xA000)) and not 0xF000 <= h16(t - 4) < 0xF800: return False
    return True
def thumb_veneer(a):
    s = G(h16(a), a)
    if (s >> 13) == 3: size = 1 if s & 0x1000 else 4; form = 'imm'; off = ((s >> 6) & 31) * size; rb, rd = (s >> 3) & 7, s & 7
    elif (s >> 12) == 8: size = 2; form = 'imm'; off = ((s >> 6) & 31) * 2; rb, rd = (s >> 3) & 7, s & 7
    elif (s >> 12) == 5 and ((s >> 9) & 7) in (0, 1, 2):
        size = {0: 4, 1: 2, 2: 1}[(s >> 9) & 7]; form = 'reg'; ro, rb, rd = (s >> 6) & 7, (s >> 3) & 7, s & 7
    else: return 'Thumb form %04x' % s
    island_args[a] = (a, s, size, form, off if form == 'imm' else None, rb, rd, ro if form == 'reg' else None)
    if not lr_dead(a):                                      # the keep-lr veneer is tried last, after moving the whole function
        keep_args[a] = (a, s, size, form, off if form == 'imm' else None, rb, rd, ro if form == 'reg' else None)
        return 'Thumb: lr may be live'
    pair = None
    n_ = G(h16(a + 2), a + 2)
    if not jumped_to(a + 2) and thumb_movable(n_, False) and (a + 2) not in sites: pair = 'SN'
    else:
        p_ = h16(a - 2)
        if not jumped_to(a) and thumb_movable(p_, True) and (a - 2) not in sites and (a - 2) not in taken: pair = 'PS'
    if not pair: return 'Thumb: no movable neighbour'
    at = a if pair == 'SN' else a - 2
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    v = TB + len(tramp); o = ENTRY - ((at + 4) & ~3)
    assert -0x400000 <= o < 0x400000, 'relay out of BLX range'
    if (at + 4) | 1 in relay: return 'Thumb site: two overlays with a site at the same address'
    nb = G(h16(a + 2), a + 2) if pair == 'SN' else G(h16(a - 2), a - 2); wr = thumb_writes(nb)
    lr_set = (nb & 0xFF87) == 0x4686                        # mov lr, rX
    early = pair == 'PS' and (wr is None or wr & ({rb, rd} | ({ro} if form == 'reg' else set())))   # the store uses what the neighbour makes
    if not lr_set and (pair == 'PS' or wr is not None):
        # Quick form: record in ARM code, then run the two instructions as Thumb and return through lr, kept on the stack
        head = [nb, 0x46C0, 0x4778, 0x46C0] if early else []       # nb; nop; bx pc; nop
        w = [0xE92D5006]                                    # push {r1, r2, r12, lr}
        if form == 'reg': w += [0xE0801000 | rb << 16 | ro, fetch(2, rd) if rd in SLOT else 0xE1A02000 | rd]
        else:
            w += [fetch(2, rd), fetch(1, rb)]
            if off: w.append(0xE2811000 | off)
        w.append(0xEB000000 | (((sym['kz_log%d' % (size * 8)] - (v + 2 * len(head) + 4 * len(w) + 8)) >> 2) & 0xFFFFFF))
        w += [0xE8BD1006, 0xFAFFFFFF]                       # pop {r1, r2, r12}; blx to the Thumb code that follows
        tail = [s] if early else [s, nb] if pair == 'SN' else [nb, s]
        tail.append(0xBD00)                                 # pop {pc}
        if len(tail) % 2: tail.append(0x46C0)
        new_piece(); mark(v, head, 2); mark(v + 2 * len(head) + 4 * len(w), tail, 2)
        tramp.extend(struct.pack('<%dH' % len(head), *head) + struct.pack('<%dI' % len(w), *w) + struct.pack('<%dH' % len(tail), *tail))
        relay[(at + 4) | 1] = v | (1 if early else 0); quick.append(a)
        patches.append((at, 2, 0xF000 | ((o >> 12) & 0x7FF), h16(at))); patches.append((at + 2, 2, 0xE800 | ((o >> 1) & 0x7FF), h16(at + 2)))
        return None
    code = []                                               # halfwords
    lits = []                                               # (index of ldr, value)
    if pair == 'PS': code.append(G(h16(a - 2), a - 2))
    code += [s, 0xB4FF, 0x4660, 0xB401, 0x9800 | (2 << 8) | (1 + rd), 0x9800 | (1 << 8) | (1 + rb)]
    if form == 'imm': lits.append((len(code), off)); code.append(0x4800)
    else: code.append(0x9800 | (1 + ro))
    target = sym['kz_logT%d' % (size * 8)]
    blx_at = v + 2 * len(code); o = target - ((blx_at + 4) & ~3)
    code += [0xF000 | ((o >> 12) & 0x7FF), 0xE800 | ((o >> 1) & 0x7FF)]
    code += [0xBC01, 0x4684, 0xBCFF]
    if pair == 'SN': code.append(n_)
    code += [0xB403]; lits.append((len(code), (at + 4) | 1)); code += [0x4800, 0x9001, 0xBD01]
    if len(code) % 2: code.append(0x46C0)                  # nop, so the pool is word aligned
    pool = v + 2 * len(code); words = []
    for idx, val in lits:
        if val not in words: words.append(val)
        lit_at = pool + 4 * words.index(val); pc = (v + 2 * idx + 4) & ~3
        assert lit_at >= pc and (lit_at - pc) < 1024
        code[idx] |= (lit_at - pc) >> 2
    new_piece(); mark(v, code, 2)
    tramp.extend(struct.pack('<%dH' % len(code), *code)); tramp.extend(struct.pack('<%dI' % len(words), *words))
    o = ENTRY - ((at + 4) & ~3)
    assert -0x400000 <= o < 0x400000, 'relay out of BLX range'
    if (at + 4) | 1 in relay: return 'Thumb site: two overlays with a site at the same address'
    relay[(at + 4) | 1] = v | 1
    patches.append((at, 2, 0xF000 | ((o >> 12) & 0x7FF), h16(at))); patches.append((at + 2, 2, 0xE800 | ((o >> 1) & 0x7FF), h16(at + 2)))
    return None

def overlaps(halfwords, pats):
    """Does any of these halfword addresses lie under one of these patches? Two patches on one place: the later wins and
    the earlier jumps into the middle of it."""
    hw = set(halfwords)                                     # a patch for another overlay (other old bytes) is no clash
    return any(x in hw and (old >> 8 * (x - a)) & 0xFFFF == h16(x) for a, size, _, old in pats for x in range(a, a + size, 2))

def is_bx_out(h):
    """bx rM to somewhere else (a tail call), M not sp, lr or pc."""
    return (h & 0xFF87) == 0x4700 and ((h >> 3) & 15) not in (13, 14, 15)

def keep_movable(h):
    """Movable into a veneer that runs with lr lost and sp 8 bytes down: thumb_movable, and nothing that uses sp or lr."""
    if not thumb_movable(h, False): return False
    if (h & 0xF000) == 0x9000 or (h & 0xF800) == 0xA800 or (h & 0xFF00) == 0xB000 or (h & 0xF600) == 0xB400: return False
    if (h & 0xFC00) == 0x4400 and {13, 14} & {(h >> 3) & 15, (h & 7) | ((h >> 4) & 8)}: return False
    return True

def thumb_keep_lr(a, s, size, form, off, rb, rd, ro):
    """a Thumb store where lr is still live, so a plain BL would destroy it. Three halfwords holding the store
    (the store and the two after it, one before and one after, or the two before it) become 'push {lr}; bl relay'. The
    veneer runs the ones before the store in Thumb, logs in ARM (kz_log keeps the flags), runs the store and the ones
    after it in Thumb, then in ARM takes the game's lr back from the stack and returns, dropping both words:
    ldr lr, [sp, #4]; ldr pc, [sp], #8. None if done, else why not."""
    if 13 in (rb, rd) or ro == 13: return 'keep-lr: store uses sp'
    if not KEEP_LO <= a < KEEP_HI: return 'keep-lr: outside KZ_KEEPLR'
    if a in literals or not thumb_flow(a)[0]: return 'keep-lr: data, not code'     # a constant a load reads (White 2 02074F4C)
    why = 'keep-lr: no three movable halfwords around it'
    for k in (0, 1, 2):                                     # index of the store in the group
        g = a - 2 * k; grp = [g, g + 2, g + 4]
        others = [t for t in grp if t != a]
        if any(t in sites or t in taken or t in literals for t in others) or any(jumped_to(t) for t in grp[1:]): continue
        ok_ = lambda t, last: keep_movable(h16(t)) or (h16(t) & 0xF800) == 0x4800 or (last and BX_OUT and is_bx_out(h16(t)))
        if not all(ok_(t, t == grp[2] and t != a) for t in others): continue
        break
    else: return why
    if overlaps(grp, patches): return 'keep-lr: a neighbour is patched already'
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    v = TB + len(tramp); o = ENTRY - ((g + 2 + 4) & ~3)
    assert -0x400000 <= o < 0x400000, 'relay out of BLX range'
    if (g + 6) | 1 in relay: return 'keep-lr: two overlays with a site at the same address'
    lits = []                                               # (index in its list, list name, game literal address)
    def take(t, where, idx):
        h = h16(t)
        if (h & 0xF800) == 0x4800:                          # ldr rd, [pc, #n]: from our pool, the literal a hole
            lits.append((where, idx, ((t + 4) & ~3) + (h & 0xFF) * 4, (h >> 8) & 7)); return 0x4800 | (h & 0x0700)
        return G(h, t)
    bx_out = BX_OUT and is_bx_out(h16(grp[2])) and grp[2] != a
    head = [take(t, 'head', i) for i, t in enumerate(grp[:k])]
    if head: head = (head + [0x46C0] if len(head) == 1 else head) + [0x4778, 0x46C0]   # ...; bx pc (word aligned); nop
    hb = 2 * len(head)
    w = [0xE92D5006]                                        # push {r1, r2, r12, lr}
    if form == 'reg': w += [0xE0801000 | rb << 16 | ro, fetch(2, rd) if rd in SLOT else 0xE1A02000 | rd]
    else:
        w += [fetch(2, rd), fetch(1, rb)]
        if off: w.append(0xE2811000 | off)
    w.append(0xEB000000 | (((sym['kz_log%d' % (size * 8)] - (v + hb + 4 * len(w) + 8)) >> 2) & 0xFFFFFF))
    w += [0xE8BD1006, 0xFAFFFFFF]                           # pop {r1, r2, r12}; blx to the Thumb code that follows
    tail = [take(t, 'tail', i) for i, t in enumerate(grp[k:2 if bx_out else 3])]
    if len(tail) % 2: tail.append(0x46C0)
    tail += [0x4778, 0x46C0]                                # bx pc (word aligned); nop
    if bx_out:                                              # the group ends in bx rM (a tail call): lr back, then go there
        back = [0xE59DE004, 0xE28DD008, 0xE12FFF10 | ((h16(grp[2]) >> 3) & 15)]   # ldr lr, [sp, #4]; add sp, sp, #8; bx rM
    else: back = [0xE59DE004, 0xE49DF008]                   # ldr lr, [sp, #4]; ldr pc, [sp], #8
    tb = v + hb + 4 * len(w); pool = tb + 2 * len(tail) + 4 * len(back); words = []
    for where, idx, la, r in lits:                          # fill in each moved load's offset to its pool word
        if la not in [x[1] for x in words]: words.append((G(w32(la), la), la))
        at = (v if where == 'head' else tb) + 2 * idx; d = pool + 4 * [x[1] for x in words].index(la) - ((at + 4) & ~3)
        assert 0 <= d < 1024 and d % 4 == 0
        (head if where == 'head' else tail)[idx] = 0x4800 | (r << 8) | (d >> 2)
    new_piece(); mark(v, head, 2); mark(tb, tail, 2); mark(pool, [x[0] for x in words], 4)
    tramp.extend(struct.pack('<%dH' % len(head), *head) + struct.pack('<%dI' % len(w), *w) + struct.pack('<%dH' % len(tail), *tail)
                 + struct.pack('<%dI' % len(back), *back) + struct.pack('<%dI' % len(words), *[x[0] for x in words]))
    relay[(g + 6) | 1] = v | (1 if head else 0); quick.append(a); taken.update(others)
    patches.append((g, 2, 0xB500, h16(g)))                  # push {lr}
    patches.append((g + 2, 2, 0xF000 | ((o >> 12) & 0x7FF), h16(g + 2))); patches.append((g + 4, 2, 0xE800 | ((o >> 1) & 0x7FF), h16(g + 4)))
    return None

def thumb_island(a, s, size, form, off, rb, rd, ro):
    """a Thumb store with jump targets on both sides (White 2's bank routine: every case ends in one shared
    'strb r1, [r0]', then a tail call), so no other form has room. The store becomes 'b' to an island of 12 bytes in the old
    body of a function moved whole within 2 KB: 'bx pc; nop; ldr pc, =veneer'. The ARM veneer logs, runs the store and goes
    back to the next halfword with 'ldr pc': no register, lr or flag changes. The loader fills the holes before it patches,
    so the moved copy has its words before the island covers them. An island starts where the entry patch ends and stops
    before the first place that something outside the function may jump to (or a constant): nothing can run into it."""
    if not ISLANDS: return 'island: off'
    if 13 in (rb, rd) or ro == 13: return 'island: store uses sp'
    if a in literals or not thumb_flow(a)[0]: return 'island: data, not code'     # White 2 02074F4C: a constant a load reads
    if overlaps([a], patches): return 'island: the store is patched already'
    def outside(t, E, end):                                 # may something outside [E, end) jump to t?
        if t in calls or t in literals: return True
        src = jumps.get(t, []) + sw_jumps.get(t, [])
        if src: return any(not E <= x < end for x in src)
        if t in static_targets: return True
        # only the play trace has it: where an interrupt returned to, unless no code runs on into it (a branch or a return
        # just before), where only a jump from somewhere unknown can lead
        p_ = h16(t - 2)
        return t in SEEN and (0xE000 <= p_ < 0xE800 or (p_ & 0xFF00) in (0x4700, 0xBD00))
    for b in dead_bodies:
        E, pend, end, code_hw, nxt, body = b
        if body is None or ram[E - 0x02000000:end - 0x02000000] != body: continue   # another overlay there in this scene
        X = (nxt + 3) & ~3
        d = X - (a + 4)
        if not -2048 <= d < 2048: continue
        hw = range(nxt, X + 12, 2)
        if any(t not in code_hw or outside(t, E, end) for t in hw) or X + 12 > end: continue
        if overlaps(list(hw), patches): continue
        break
    else: return 'island: no moved function within 2 KB with room'
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    v = TB + len(tramp)
    w = [0xE92D5006]                                        # push {r1, r2, r12, lr}
    if form == 'reg': w += [0xE0801000 | rb << 16 | ro, fetch(2, rd) if rd in SLOT else 0xE1A02000 | rd]
    else:
        w += [fetch(2, rd), fetch(1, rb)]
        if off: w.append(0xE2811000 | off)
    w.append(0xEB000000 | (((sym['kz_log%d' % (size * 8)] - (v + 4 * len(w) + 8)) >> 2) & 0xFFFFFF))
    w.append(0xE8BD5006)                                    # pop {r1, r2, r12, lr}
    if form == 'reg': w.append({4: 0xE7800000, 1: 0xE7C00000, 2: 0xE18000B0}[size] | rb << 16 | rd << 12 | ro)
    elif size == 2: w.append(0xE1C000B0 | rb << 16 | rd << 12 | (off >> 4) << 8 | (off & 15))
    else: w.append((0xE5800000 if size == 4 else 0xE5C00000) | rb << 16 | rd << 12 | off)
    w += [0xE51FF004, (a + 2) | 1]                          # ldr pc, [pc, #-4]: back to the Thumb halfword after the store
    new_piece(); tramp.extend(struct.pack('<%dI' % len(w), *w))
    for x, n, val in ((X, 2, 0x4778), (X + 2, 2, 0x46C0), (X + 4, 4, 0xE51FF004), (X + 8, 4, v)):
        patches.append((x, n, val, h16(x) if n == 2 else (h16(x) | (h16(x + 2) << 16))))
    patches.append((a, 2, 0xE000 | ((d >> 1) & 0x7FF), h16(a)))
    b[4] = X + 12; islands.append(a)
    return None

def thumb_store(s):
    """(size, form, off, rb, rd, ro) for a Thumb store, or None."""
    if (s >> 13) == 3 and not s & 0x800: size = 1 if s & 0x1000 else 4; return (size, 'imm', ((s >> 6) & 31) * size, (s >> 3) & 7, s & 7, None)
    if (s >> 12) == 8 and not s & 0x800: return (2, 'imm', ((s >> 6) & 31) * 2, (s >> 3) & 7, s & 7, None)
    if (s >> 12) == 5 and ((s >> 9) & 7) in (0, 1, 2): return ({0: 4, 1: 2, 2: 1}[(s >> 9) & 7], 'reg', 0, (s >> 3) & 7, s & 7, (s >> 6) & 7)
    return None
def log_seq(st, keep_lr):
    """Thumb halfwords that record the store just made; ('LIT', value) and ('BLX', target) are filled in later."""
    size, form, off, rb, rd, ro = st; sh = 1 if keep_lr else 0
    seq = [0xB5FF if keep_lr else 0xB4FF, 0x4660, 0xB401, 0x9800 | (2 << 8) | (1 + rd), 0x9800 | (1 << 8) | (1 + rb)]
    seq += [('LIT', off)] if form == 'imm' else [0x9800 | (1 + ro)]
    seq += [('BLX', sym['kz_logT%d' % (size * 8)]), 'BLX2', 0xBC01, 0x4684]
    if keep_lr: seq += [0x9808, 0x4686, 0xBCFF, 0xB001]          # ldr r0,[sp,#32]; mov lr,r0; pop {r0-r7}; add sp,#4
    else: seq += [0xBCFF]
    return seq
def thumb_pair(a):
    """The store and a neighbour that thumb_veneer cannot move: a pc-relative load (its value goes into the stub's pool)
    or another graphics store (logged too)."""
    if not lr_dead(a): return 'lr may be live'
    def item(x):
        h = h16(x)
        if (h & 0xF800) == 0x4800: la = ((x + 4) & ~3) + (h & 0xFF) * 4; return [('LDRLIT', (h >> 8) & 7, G(w32(la), la))]
        if (h & 0xF800) == 0xA000: return [('LDRLIT', (h >> 8) & 7, ((x + 4) & ~3) + (h & 0xFF) * 4)]
        if not thumb_movable(h, x < a): return None
        return [G(h, x)] + (log_seq(thumb_store(h), False) if x in sites and thumb_store(h) else [])
    for at in (a, a - 2):
        if jumped_to(at + 2) or at in taken: continue
        i1, i2 = item(at), item(at + 2)
        if i1 is None or i2 is None: continue
        end = at + 4; more = []
        while end in sites and not jumped_to(end) and end not in taken and item(end) is not None: more += item(end); end += 2   # stores in a row
        flat = i1 + i2 + more + [0xB403, ('LIT', end | 1), 0x9001, 0xBD01]
        while len(tramp) % 4: tramp.extend(b'\x00\x00')
        v = TB + len(tramp); n = len(flat) + len(flat) % 2; pool = []; code = []
        for i, it in enumerate(flat):
            pc = (v + 2 * i + 4) & ~3
            if isinstance(it, int): code.append(it)
            elif it == 'BLX2': continue
            elif it[0] == 'BLX': o = it[1] - pc; code += [0xF000 | ((o >> 12) & 0x7FF), 0xE800 | ((o >> 1) & 0x7FF)]
            else:
                val = it[-1]; r = it[1] if it[0] == 'LDRLIT' else 0
                if val not in pool: pool.append(val)
                code.append(0x4800 | (r << 8) | ((v + 2 * n + 4 * pool.index(val) - pc) >> 2))
        if len(code) % 2: code.append(0x46C0)
        assert len(code) == n
        o = ENTRY - ((at + 4) & ~3)
        if (at + 4) | 1 in relay: return 'two overlays with a site at the same address'
        new_piece(); mark(v, code, 2); mark(v + 2 * n, pool, 4)
        tramp.extend(struct.pack('<%dH' % n, *code)); tramp.extend(struct.pack('<%dI' % len(pool), *pool)); relay[(at + 4) | 1] = v | 1
        patches.append((at, 2, 0xF000 | ((o >> 12) & 0x7FF), h16(at))); patches.append((at + 2, 2, 0xE800 | ((o >> 1) & 0x7FF), h16(at + 2)))
        taken.update(range(at, end, 2)); done.update(site_key(x) for x in range(at, end, 2) if x in sites)
        return None
    return 'no usable neighbour'
def thumb_tail(a):
    """store; ...; ldr r3, [pc]; bx r3 (a tail call): the address loaded becomes that of a stub which logs and goes on."""
    st = thumb_store(h16(a)); x = a + 2; rb, rd, ro = st[3], st[4], st[5]
    while x < a + 12:                                       # no code changes here, so a jump into the middle does no harm
        h = h16(x)
        if (h & 0xFF87) == 0x4700: break
        if (h & 0xF800) not in (0x4800, 0x2000) or (h >> 8) & 7 in (rb, rd, ro): return 'no tail call'
        x += 2
    else: return 'no tail call'
    r = (h16(x) >> 3) & 15; h = h16(x - 2)
    if r > 7 or r in (rb, rd, ro) or x - 2 == a or (h & 0xFF00) != (0x4800 | r << 8): return 'no tail call'
    lit = ((x + 2) & ~3) + (h & 0xFF) * 4; tgt = G(w32(lit), lit)
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    v = TB + len(tramp); flat = log_seq(st, True) + [('LDRLIT', r, tgt), 0x4700 | r << 3]; n = len(flat) + len(flat) % 2; pool = []; code = []
    for i, it in enumerate(flat):
        pc = (v + 2 * i + 4) & ~3
        if isinstance(it, int): code.append(it)
        elif it == 'BLX2': continue
        elif it[0] == 'BLX': o = it[1] - pc; code += [0xF000 | ((o >> 12) & 0x7FF), 0xE800 | ((o >> 1) & 0x7FF)]
        else:
            if it[-1] not in pool: pool.append(it[-1])
            code.append(0x4800 | ((it[1] if it[0] == 'LDRLIT' else 0) << 8) | ((v + 2 * n + 4 * pool.index(it[-1]) - pc) >> 2))
    if len(code) % 2: code.append(0x46C0)
    new_piece(); mark(v, code, 2); mark(v + 2 * n, pool, 4)
    tramp.extend(struct.pack('<%dH' % n, *code)); tramp.extend(struct.pack('<%dI' % len(pool), *pool))
    patches.append((lit, 4, v | 1, tgt)); taken.add(a); return None
def function_from(E, site):
    """The instructions of the Thumb function at E up to its last return, if `site` is one of them."""
    x = E; reach = site; insns = []
    while True:
        h = h16(x); insns.append(x)
        if 0xD000 <= h < 0xDE00: t = x + 4 + (((h & 0xFF) ^ 0x80) - 0x80) * 2; reach = max(reach, t)
        elif 0xE000 <= h < 0xE800: t = x + 4 + (((h & 0x7FF) ^ 0x400) - 0x400) * 2; reach = max(reach, t) if E <= t < E + 2048 else reach
        elif (h & 0xF800) == 0x4800 and ((x + 4) & ~3) + (h & 0xFF) * 4 < site: return None, 'the function ends before the store'   # its constants
        ends = h == 0x4770 or (h & 0xFF00) == 0xBD00 or (h & 0xFF87) == 0x4700 or 0xE000 <= h < 0xE800
        if ends and x >= reach: break
        x += 2
        if x - E > 1024: return None, 'function too long'
    if any(c in calls for c in range(E + 2, E + 14, 2)): return None, 'entry bytes are a call target'
    if E not in calls and any(j not in insns for c in range(E + 2, E + 14, 2) for j in jumps.get(c, ())): return None, 'jumps into the entry bytes'
    return insns, None
def relocate_function(site, far_branches=False, islands=False):
    """Copy the whole Thumb function holding `site` into the trampoline area with logging after each graphics store,
    and enter it from the original entry through 'bx pc' + 'ldr pc' (no register or lr is changed). With `islands`, constants
    also go into small pools inside the copy ('b' over them), for a copy too long for one pool at its end (Pokemon Black's 3D
    sprite routine: 40 stores). Only tried when the plain layout fails, so files that built before build the same."""
    # The entry is the nearest call target before the site that really starts a function: the halfword before it ends
    # the previous code (a return, an unconditional branch, padding) or belongs to a literal pool. A 'call target'
    # decoded from data can sit in the middle of a function, and patching there would break the real entry.
    def starts_function(c):
        if c in literals: return False                      # inside a data word that code loads (half of a constant)
        p = h16(c - 2)
        return p == 0x4770 or (p & 0xFF00) == 0xBD00 or p == 0x46C0 or 0xE000 <= p < 0xE800 or (c - 2) in literals or p == 0
    # First the known call targets, then any place where a new stretch of code begins: the caller may be in an overlay that
    # this memory image does not hold. Copying from there is right too, as long as nothing jumps into the entry patch.
    near = [c for c in range(site & ~1, site - 1024, -2) if starts_function(c)]
    why = 'no function entry found'
    for E in [c for c in near if c in calls] + [c for c in near if c not in calls]:
        insns, w = function_from(E, site)
        if insns: break
        why = w
    else: return why, None
    end = insns[-1] + 2
    # translate
    out_ = []; addr_of = {}; fix = []; lits = []
    for x in insns:
        h = h16(x); addr_of[x] = len(out_)
        if 0xF000 <= h < 0xF800:                                    # bl / blx pair: keep the absolute target
            lo = h16(x + 2); off = ((((h & 0x7FF) ^ 0x400) - 0x400) << 12) + ((lo & 0x7FF) << 1)
            tgt = x + 4 + off if lo >= 0xF800 else ((x + 4) & ~3) + off
            out_ += [('CALL', tgt, lo >= 0xF800), 'CALL2']; continue
        if 0xF800 <= h or (0xE800 <= h < 0xF000): continue           # second half, handled above
        if (h & 0xF800) == 0x4800:                                   # ldr rX, [pc, #imm]
            la = ((x + 4) & ~3) + (h & 0xFF) * 4; lits.append(G(w32(la), la)); out_.append(('LDRLIT', (h >> 8) & 7, lits[-1])); continue
        if (h & 0xF800) == 0xA000:                                   # adr rX: value as a literal
            out_.append(('LDRLIT', (h >> 8) & 7, ((x + 4) & ~3) + (h & 0xFF) * 4)); continue
        if 0xD000 <= h < 0xDE00:
            t = x + 4 + (((h & 0xFF) ^ 0x80) - 0x80) * 2
            if far_branches and not (E <= t < end): return 'branch out of the function', None
            out_ += [h & 0xFF00 ^ 0x0100, ('B', t)] if far_branches else [('BCOND', h & 0x0F00, t, x)]; continue    # the opposite one jumps over a 'b'
        if 0xE000 <= h < 0xE800:
            t = x + 4 + (((h & 0x7FF) ^ 0x400) - 0x400) * 2
            if not (E <= t < end): return 'branch out of the function', None
            out_.append(('B', t, x)); continue
        if (h & 0xFC00) == 0x4400 and 15 in ((h >> 3) & 15, (h & 7) | ((h >> 4) & 8)): return 'uses pc', None
        if (h & 0xFF00) == 0xDF00 or (h & 0xFF00) == 0xBE00: return 'swi/bkpt', None
        out_.append(G(h, x))
        if x in sites and thumb_store(h): out_ += log_seq(thumb_store(h), True)
    for it in out_:
        if isinstance(it, tuple) and it[0] == 'CALL' and it[1] | (1 if it[2] else 0) not in far:
            while len(tramp) % 4: tramp.extend(b'\x00\x00')
            far[it[1] | (1 if it[2] else 0)] = TB + len(tramp)
            tramp.extend(struct.pack('<2I', 0xE51FF004, it[1] | (1 if it[2] else 0)))
    # lay out: sizes are known (each item is one halfword except CALL/BLX which are two)
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    v = TB + len(tramp)
    flat = []
    if not islands: flat = list(out_)
    else:
        # one halfword per item; a pool goes in before any constant would be 900 bytes from its first load
        where = {}; pend = []; isl = []                             # out_ index -> flat index; (flat index, value) waiting
        def island():
            vals = []
            for _, val in pend:
                if val not in vals: vals.append(val)
            at = len(flat); flat.append(None)                       # 'b' over the pool, filled below
            if (len(flat)) % 2: flat.append(0x46C0)                 # the pool is word aligned (v is)
            base = len(flat)
            for val in vals: flat.extend([('POOLW', val), 'POOLW2'])
            flat[at] = ('BIDX', len(flat)); isl.append((base, vals))
            for k, val in pend: flat[k] = flat[k] + (base + 2 * vals.index(val),)
            pend.clear()
        for i, it in enumerate(out_):
            # never between a call's halves, nor between the opposite branch of a far one and its 'b'
            if pend and len(flat) - pend[0][0] > 450 and it not in ('CALL2', 'BLX2') and not (isinstance(it, tuple) and it[0] == 'B'): island()
            where[i] = len(flat); flat.append(it)
            if isinstance(it, tuple) and it[0] in ('LIT', 'LDRLIT'): pend.append((len(flat) - 1, it[1] if it[0] == 'LIT' else it[2]))
        for x in addr_of: addr_of[x] = where[addr_of[x]]
    def hw_at(i): return v + 2 * i
    # pool after code, word aligned
    n = len(flat) + (len(flat) % 2)
    pool_vals = []
    def pool_addr(val):
        if val not in pool_vals: pool_vals.append(val)
        return v + 2 * n + 4 * pool_vals.index(val)
    code = []
    # a branch that comes out as the game's own halfword (the stretch around it moved unchanged) is a game word: a hole
    def same(val, x): return G(val, x) if x is not None and val == h16(x) else val
    x_at = {fi: x for x, fi in addr_of.items()}                     # flat index -> the game instruction it came from
    for i, it in enumerate(flat):
        a = hw_at(i)
        if isinstance(it, int): code.append(it); continue
        if it in ('CALL2', 'BLX2'): continue
        if it == 'POOLW2': continue
        k = it[0]
        if k == 'POOLW': code += [it[1] & 0xFFFF, it[1] >> 16]; continue
        if k == 'BIDX': code.append(0xE000 | ((((v + 2 * it[1]) - (a + 4)) >> 1) & 0x7FF)); continue
        if k in ('LIT', 'LDRLIT') and len(it) == (3 if k == 'LIT' else 4):    # constant in an island
            r = 0 if k == 'LIT' else it[1]; d = v + 2 * it[-1] - ((a + 4) & ~3)
            if not (0 <= d < 1024): return 'literal out of range', None
            code.append(same(0x4800 | (r << 8) | (d >> 2), x_at.get(i) if k == 'LDRLIT' else None)); continue
        if k == 'CALL':
            tgt, thumb = it[1], it[2]
            o = far[tgt | (1 if thumb else 0)] - ((a + 4) & ~3)      # the game is out of BL range: by way of 'ldr pc'
            code += [0xF000 | ((o >> 12) & 0x7FF), 0xE800 | ((o >> 1) & 0x7FF)]
        elif k == 'BLX':
            o = it[1] - ((a + 4) & ~3); code += [0xF000 | ((o >> 12) & 0x7FF), 0xE800 | ((o >> 1) & 0x7FF)]
        elif k in ('LIT', 'LDRLIT'):
            r = 0 if k == 'LIT' else it[1]; val = it[1] if k == 'LIT' else it[2]
            d = pool_addr(val) - ((a + 4) & ~3)
            if not (0 <= d < 1024): return 'literal out of range', None
            code.append(same(0x4800 | (r << 8) | (d >> 2), x_at.get(i) if k == 'LDRLIT' else None))   # White 2: can equal the game's load
        elif k == 'BCOND':
            d = (v + 2 * idx_of(it[2], addr_of, flat)) - (a + 4) if E <= it[2] < end else None
            if d is None or not (-256 <= d < 256): return relocate_function(site, True, islands)     # nothing has been written yet
            code.append(same(0xD000 | it[1] | ((d >> 1) & 0xFF), it[3]))
        elif k == 'B':
            d = (v + 2 * idx_of(it[1], addr_of, flat)) - (a + 4)
            if not (-2048 <= d < 2048): return 'branch out of range', None
            code.append(same(0xE000 | ((d >> 1) & 0x7FF), it[2] if len(it) > 2 else None))
    if len(code) % 2: code.append(0x46C0)
    assert len(code) == n, (len(code), n)
    body = struct.pack('<%dH' % len(code), *code) + struct.pack('<%dI' % len(pool_vals), *pool_vals)
    patch = []
    if E % 4 == 0: patch = [(E, 2, 0x4778), (E + 2, 2, 0x46C0), (E + 4, 4, 0xE51FF004), (E + 8, 4, v | 1)]
    else: patch = [(E, 2, 0x46C0), (E + 2, 2, 0x4778), (E + 4, 2, 0x46C0), (E + 6, 4, 0xE51FF004), (E + 10, 4, v | 1)]   # 'bx pc' must sit on a word boundary
    if (patch[-1][0] + 4) > end: return 'function shorter than the entry patch', None
    new_piece(); mark(v, code, 2); mark(v + 2 * n, pool_vals, 4)
    if islands:
        for base, vals in isl: mark(v + 2 * base, vals, 4)
    tramp.extend(body)
    for a, size, new in patch:
        old = h16(a) if size == 2 else (h16(a) | (h16(a + 2) << 16))
        if new != old: patches.append((a, size, new, old))   # the game's own value there (a nop at the entry): no patch, no game word
    code_hw = set(insns) | {x + 2 for x in insns if 0xF000 <= h16(x) < 0xF800}
    dead_bodies.append([E, patch[-1][0] + 4, end, code_hw, patch[-1][0] + 4, ram[E - 0x02000000:end - 0x02000000] if E >= 0x02000000 else None])   # the old body: no one runs it now (islands)
    return None, insns
def idx_of(addr, addr_of, flat):
    if addr not in addr_of: raise KeyError
    return addr_of[addr]
def site_key(a): return a, itcm[(a & 0x7FFF) - 8:(a & 0x7FFF) + 8] if a < 0x02000000 else ram[a - 0x02000008:a - 0x01FFFFF8]
in_play = {int(l.split()[0], 16) for l in open(WRITERS)} if WRITERS else set()
if cardtake: in_play.add(cardtake)
relocated = 0; data = []; doubt = []; done = set(); arm_done = set()
def relay_at(a): return patches[-2][0] if patches[-1][0] in (a, a + 2) and patches[-1][1] == 2 else a
for l in open(WRITERS) if WRITERS else ():                        # ARM writers seen in play carry their instruction: no image needed
    p = l.split(); a = int(p[0], 16)
    if p[1] != 'arm' or p[3] not in KINDS or any(lo <= a < hi for lo, hi in hooked_ranges) or not SITE_LO <= a < SITE_HI: continue
    why = arm_tramp(a, int(p[4], 16)); arm_done.add((a, int(p[4], 16)))
    if why: skipped.append((a, 'arm', why + ' (seen in play)'))
for scene in range(len(scan_files)):
    load_sites(scene); branch_targets(); taken = set()
    for a in sorted(sites):
        if a in taken: continue
        if site_key(a) in done: continue                          # the same code as in an earlier scene
        done.add(site_key(a))
        if not (arm_is_code(a) if sites[a] == 'arm' else thumb_flow(a)[0]):
            if a in in_play: doubt.append(a)                      # it ran, so the check above is wrong about it
            else: data.append(a); continue                              # data that looks like a store: a patch would spoil it
        if a < SITE_LO or a >= SITE_HI: continue
        if sites[a] == 'arm' and (a, w32(a)) in arm_done: continue
        if sites[a] == 'thumb' and thumb_store(h16(a)) and (a + 2 in sites or a + 4 in sites) and thumb_pair(a) is None: continue
        why = arm_tramp(a) if sites[a] == 'arm' else thumb_veneer(a)
        if why and sites[a] == 'thumb' and why.startswith('Thumb:'):
            why2 = thumb_pair(a)
            if why2 is None or (thumb_store(h16(a)) and thumb_tail(a) is None): continue
            why += '; pair: ' + why2
            mark_ = len(tramp); npat = len(patches); nhole = len(holes)
            farw = dict(far)
            try:
                why2, insns = relocate_function(a)
                if why2 == 'literal out of range': del tramp[mark_:]; del patches[npat:]; del holes[nhole:]; far.clear(); far.update(farw); why2, insns = relocate_function(a, islands=True)
            except (KeyError, struct.error) as e: why2, insns = 'relocation failed (%s)' % e.__class__.__name__, None
            if not why2 and overlaps([x for q in patches[npat:] for x in range(q[0], q[0] + q[1], 2)], patches[:npat]):
                why2 = 'its entry jump lies on an earlier patch'    # White 2 02074EA4 over a keep-lr group 
            if why2:
                del tramp[mark_:]; del patches[npat:]; del holes[nhole:]; far.clear(); far.update(farw); why = why + '; whole function: ' + why2
                if a in keep_args:
                    why3 = thumb_keep_lr(*keep_args[a])
                    why = why3 and why + '; ' + why3
                if why and a in island_args:
                    why4 = thumb_island(*island_args[a])
                    why = why4 and why + '; ' + why4
            else:
                why = None; relocated += 1; taken.update(insns); done.update(site_key(x) for x in insns if x in sites)
        if why: skipped.append((a, sites[a], why))
        else:
            if sites[a] == 'thumb': taken.update({relay_at(a), relay_at(a) + 2})
            else: taken.add(a)
# the Thumb table: the multiplier under which the fewest sites share an entry
def entry(lr, m): return ((lr * m) & 0xFFFFFFFF) >> 20
rnd = random.Random(1); mul = 0x12345679; best = len({entry(lr, mul) for lr in relay})
for _ in range(20000):
    if best == len(relay): break
    m = rnd.getrandbits(32) | 1; n = len({entry(lr, m) for lr in relay})
    if n > best: mul, best = m, n
table = [0] * 4096; shared = {}
for lr, v in relay.items(): shared.setdefault(entry(lr, mul), []).append((lr, v))
for e, l in shared.items():
    if len(l) == 1: table[e] = l[0][1]; continue
    # ARM stub that picks by lr and changes nothing: sub sp,#4; push {r0,r1}; mrs r1,cpsr; for each: ldr r0,=lr; cmp lr,r0;
    # ldreq r0,=veneer; streq r0,[sp,#8]; then msr cpsr_f,r1; pop {r0,r1,pc}
    while len(tramp) % 4: tramp.extend(b'\x00\x00')
    code = [0xE24DD004, 0xE92D0003, 0xE10F1000]; end = 3 + 4 * len(l) + 2
    for i, _ in enumerate(l):
        n = len(code); code += [0xE59F0000 | 4 * (end + 2 * i - n - 2), 0xE15E0000, 0x059F0000 | 4 * (end + 2 * i + 1 - n - 4), 0x058D0008]
    code += [0xE128F001, 0xE8BD8003] + [x for p in l for x in p]
    table[e] = TB + len(tramp); tramp.extend(struct.pack('<%dI' % len(code), *code))
assert len(tramp) <= MAP['KZ_THUMB'] - TB, len(tramp)
open(out + '-thumb.bin', 'wb').write(struct.pack('<4096I', *table))
link(mul)
assert w32(ENTRY) == 0xE3A0C301 and w32(ENTRY + 4) == 0xE58CC208, 'not the SDK start-up code'
patches[:0] = [(ENTRY, 4, 0xE51FF004, w32(ENTRY)), (ENTRY + 4, 4, sym['kz_thumb'], w32(ENTRY + 4))]; patch_piece[:0] = [0, 0]
assert TB + len(tramp) <= MAP['KZ_THUMB'], 'trampolines too large'
open(out + '-tramp.bin', 'wb').write(tramp)
with open(out + '.patches', 'w') as f:
    for a, size, new, old in patches: f.write('%08X %d %08X %08X\n' % (a, size, new, old))
assert len(patch_piece) == len(patches)
seen_hw = {}
for a, size, new, old in patches:                               # two patches on one place: the game jumps into half of one
    for x in range(a, a + size, 2):                             # keyed by the old halfword: overlays share addresses
        k = (x, (old >> 8 * (x - a)) & 0xFFFF); assert k not in seen_hw, 'patches overlap at %08X (%08X and %08X)' % (x, seen_hw[k], a); seen_hw[k] = a
with open(out + '.holes', 'w') as f:
    for i, p in enumerate(patch_piece): f.write('P %d %d\n' % (i, p))
    for dst, size, src, mask, p in holes: f.write('H %08X %d %08X %08X %d\n' % (dst, size, src, mask, p))
with open(out + '.skipped', 'w') as f:
    for a, mode, why in skipped: f.write('%08X %s %s\n' % (a, mode, why))
# The SDK's counting wait (OS_SpinWait) is timed for 67 MHz. At 133 MHz it ends in half the time;
# Clubhouse Games then finds the 3D hardware still busy and never changes screens. Counting by 2 gives the old time back.
SPIN = ('E22AE1', '99c567c24908666d9a92')
with open(out + '.boost', 'w') as f:
    for img, base in ((images[0][0], 0x02000000), (images[0][1], 0x01FF8000)):
        for o in signature.find(img, *SPIN): f.write('%08X 4 E2500002 E2500004\n' % (base + o))
with open(out + '.syms', 'w') as f:
    for k in ('kz_spin', 'kz_irq', 'kz_halt'): f.write('%s %08X\n' % (k, sym[k]))
    f.write('cardlib %08X\n' % cardlib)
    f.write('main %08X\n' % MAIN)                                   # patch when the start-up code jumps here, not before
nt = sum(1 for p in patches if p[1] == 2) // 2
with open(out + '.data', 'w') as f: f.writelines('%08X\n' % a for a in data)
print('\n'.join('  ' + r for r in report))
print('Thumb stores through an island in a moved function: %d%s' % (len(islands), ''.join(' %08X' % x for x in islands)))
print('Thumb functions relocated whole: %d; veneers of the quick form: %d; %d sites share an entry of the Thumb table with another' % (relocated, len(quick), sum(len(l) for l in shared.values() if len(l) > 1)))
print('%d scan sites left out as ARM7 code: %s' % (len(arm7_left), ' '.join('%08X' % a for a in sorted(arm7_left))))
print('%d addresses left out as data; %d seen in play that the check took for data: %s' % (len(data), len(doubt), ' '.join('%08X' % a for a in doubt)))
print('code %d bytes; %d entry hooks; %d ARM trampolines and %d Thumb veneers (%d bytes); %d sites not redirected: %s' % (
    os.path.getsize(out + '.bin'), len(hooks), len([p for p in patches if p[1] == 4]) - len(hooks), nt, len(tramp), len(skipped),
    dict(Counter(w.split(':')[0] if ':' in w else w.split(' ')[0] + ' ' + w.split(' ')[1] for _, _, w in skipped))))
