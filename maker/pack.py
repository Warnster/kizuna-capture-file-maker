#!/usr/bin/env python3
"""pack.py GAMECODE RAM.bin PREFIX HALT OUT.kzr --rom=GAME.nds [--no-boost] [--uncached] [--sender=FOLDER] : one card file for
the loader from gen.py's output.

Our 1 MB of NWRAM gets the game's protection region 3 (the GBA slot, which a DSi does not have) with both caches on,
data write-through, so it is never dirty and the NDMA always reads what was written (uncached, the sender was
slow on the DSi). --uncached leaves NWRAM behind region 0 as before.

RAM.bin is a main memory dump of the running game (the first image given to gen.py), used to find the start-up constant
of protection region 0 and the place in FS_StartOverlay where the overlay hook goes. HALT is the game's OS_Halt.
GAME.nds is the game version the file is for: the file names the hash of its unpacked ARM9 program, and the loader boots
the game stock if the hash differs. FOLDER: where the kzr.c and kzmap.h are that gen.py was run with, if not here.

The file holds no words of the game: wherever gen.py copied one (PREFIX.holes), the file has a hole, and the
loader (ARM9 program) or overlay.S (overlays) fills it from the game in memory, after checking the hash of the whole program
or overlay it comes from. Each hole is checked here against GAME.nds first. Old words of patches are not in the file at all:
the same hash stands for them. Format: common/kzRedrawFile.h in loader/loader.patch. The
inputs and PREFIX.* hold game words: never share them."""
import os, re, struct, subprocess, sys, tempfile
from collections import defaultdict
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
from ndsrom import Rom, kzhash
import signature
args = [a for a in sys.argv[1:] if not a.startswith('--')]; opt = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--') and '=' in a)
sender = opt.get('sender', here); code, ramf, pre, halt, out = args; halt = int(halt, 16)
assert 'rom' in opt, '--rom=GAME.nds is needed: the file is tied to one game version'
rom = Rom(opt['rom']); assert rom.code == struct.unpack('<I', code.encode())[0], 'the ROM is not %s' % code
ram = open(ramf, 'rb').read(); W = struct.unpack('<%dI' % (len(ram) // 4), ram)
MAP = {k: int(v, 16) for k, v in re.findall(r'#define (KZ_\w+)\s+(0x\w+)', open(sender + '/kzmap.h').read())}
sym = {l.split()[0]: int(l.split()[1], 16) for l in open(pre + '.syms')}
OVL, OVLTAB, OVLEND = 0x0301C000, 0x0301C200, 0x03020000
def one(what, l):
    assert len(l) == 1, '%s: %d places found, need exactly 1: %s' % (what, len(l), [hex(x) for x in l]); return l[0]
def branch(at, to, link): return (0xEB000000 if link else 0xEA000000) | (((to - at - 8) >> 2) & 0xFFFFFF)

# ---- patches and holes, by piece of work (gen.py: one piece = one hook, trampoline, veneer or moved function) ----
patches = []                                              # (address, size, new, old, piece)
for l in open(pre + '.patches'):
    a, s, n, o = l.split(); patches.append([int(a, 16), int(s), int(n, 16), int(o, 16), None])
holes = []                                                # (dst, size, src, mask, piece)
for l in open(pre + '.holes'):
    p = l.split()
    if p[0] == 'P': patches[int(p[1])][4] = int(p[2])
    else: holes.append((int(p[1], 16), int(p[2]), int(p[3], 16), int(p[4], 16), int(p[5])))
assert all(p[4] is not None for p in patches), 'PREFIX.holes does not match PREFIX.patches'
entry = one('entry relay', [a for a in (0x02000800, 0x02004800) if any(p[0] == a for p in patches)])
assert entry == rom.entry, 'the game starts at %08X, not %08X' % (rom.entry, entry)
region = one('region 0 constant', [0x02000000 + 4 * i for i, w in enumerate(W[:0x3000]) if w == 0x04000033])
sites = [[region, 4, 0x00000035, 0x04000033]]              # (address, size, new, old): one piece each, from here on
if '--uncached' not in sys.argv:
    r = (region - 0x02000000) >> 2
    # The NTR SDK's table holds region 0 to 7 in a row. The TWL SDK's start-up (Pokemon Black) sets the regions one way on a
    # DSi and another in DS mode, from one pool: region 3 (the GBA slot, the same in both) is elsewhere in it, and the
    # permissions are written twice. Region 3 has the same literal on both paths; the DSi path never runs in DS mode.
    r3 = r + 3 if W[r + 3] == 0x08000035 else one('region 3 literal', [i for i in range(r + 1, r + 16) if W[i] == 0x08000035])
    sites.append([0x02000000 + 4 * r3, 4, 0x03000027, 0x08000035])         # 0x03000000, 1 MB: code, tables and queue
    c = one('cache bits', [o // 4 for o in signature.find(ram[:0xC000], 'E3EEE3EE', 'f0917da90715705cec10')])
    sites.append([0x02000000 + 4 * c, 4, 0xE3A0004A, 0xE3A00042])         # instruction cache: + region 3
    sites.append([0x02000000 + 4 * c + 8, 4, 0xE3A0004A, 0xE3A00042])     # data cache: + region 3; write buffer stays off for it
    def literals(mcr, what):
        l = sorted({i - 1 + 2 + ((W[i - 1] & 0xFFF) >> 2) for i in range(1, 0x3000) if W[i] == mcr and W[i - 1] & 0xFFFFF000 == 0xE59F0000})
        assert l, '%s: none found' % what; return l
    ips, dps = literals(0xEE050F70, 'instruction permissions'), literals(0xEE050F50, 'data permissions')
    for lit in ips:
        ip = W[lit]
        assert (ip >> 12) & 15 in (0, 1) and all((W[d] >> 12) & 15 == 1 for d in dps), 'region 3 permissions %08X %s' % (ip, ['%08X' % W[d] for d in dps])
        if (ip >> 12) & 15 == 0: sites.append([0x02000000 + 4 * lit, 4, ip | 0x1000, ip])   # region 3: code may run there (as region 0 had it)
    # CTRDG_Enable(FALSE) makes region 3 read-only (data permission 5) to fence off the GBA slot; region 3 is ours now, so
    # "off" keeps it writable as "on" does. Pokemon Diamond calls it at start.
    for o in signature.find(ram, '1303E3', '13f51ae6b504e683fa95'): sites.append([0x02000000 + o + 4, 4, 0x03A01A01, 0x03A01A05])
# FS_StartOverlay's call of DC_FlushRange, in two forms (signature.py): both arguments loaded one by one, or in one load
# (Platinum, in the cartridge's own code: the loader does not touch it). The hook is the same.
fso = [0x02000000 + o + skip for shape, digest, skip in (('E5E5..E5E5', 'e9e50abe55faae922cd4', 8), ('E9..E5E5', 'c48af8a28172becda999', 4))
       for o in signature.find(ram, shape, digest) if ram[o + skip + 3] == 0xEB]
# HeartGold/SoulSilver: FS_StartOverlay calls a Thumb helper in the start-up area through a literal ("ldr r0,[pc]; blx r0;
# .word HELPER|1"). The helper calls a game routine until it returns 0 (it fixes up some overlays), then
# DC_FlushRange([r5+4], [r5+8]) at lr + a constant, loads r4 = [r5+16] and returns past the literal. Our glue (overlay.S,
# KZ_LOOPFN) does the same with the overlay hook in place of the flush; the literal is pointed at the glue.
# That form is the loader's own (Pico Loader's overlay hook for these games, written after it has taken the ARM9 hash), not
# the cartridge's: the glue patch is the one patch that is not checked against GAME.nds, and RAM.bin must come from a run
# through the loader. Pokemon Black's FS_StartOverlay has the same helper call, the helper in its start-up area at 0x02004664.
HELPER = (0x2004, 0x4486, 0x4A06, 0x4472, 0xB504, 0x4806, 0x4780, 0x2800, 0xD1FC, 0x6868, 0x68A9, 0xBC04, 0x4790, 0x692C, 0xBD00)
H16 = lambda a: struct.unpack_from('<H', ram, a - 0x02000000)[0]
hgss = [0x02000000 + 4 * i + 8 for i in range(len(W) - 4) if W[i] == 0xE59F0000 and W[i + 1] == 0xE12FFF30 and W[i + 2] & 1
    and 0x02000000 < W[i + 2] < 0x02004800 and W[i + 3] == 0xE5955014 and tuple(H16((W[i + 2] & ~1) + 2 * k) for k in range(15)) == HELPER]
# Pokemon White 2: FS_StartOverlay is Thumb, so the loader wrote the Thumb form: ldr r0,[pc,#4]; nop; blx r0; .word HELPER|1;
# ldr r5,[r5,#20]. The helper's lr then carries the Thumb bit, which its flush offset allows for; our glue returns the same way.
hgss_t = []
for i in range(0, len(ram) - 12, 2):
    if struct.unpack_from('<3H', ram, i) == (0x4801, 0x46C0, 0x4780) and (i + 6) % 4 == 0:
        lit, nxt = struct.unpack_from('<IH', ram, i + 6)
        if lit & 1 and 0x02000000 < lit < 0x02004800 and nxt == 0x696D and tuple(H16((lit & ~1) + 2 * k) for k in range(15)) == HELPER:
            hgss_t.append(0x02000000 + i + 6)
hgss += hgss_t
loopfn = None
if fso:
    at = one('FS_StartOverlay', fso + hgss)
    old = W[(at - 0x02000000) >> 2]; o = old & 0xFFFFFF; o -= (o & 0x800000) << 1; flush = at + 8 + 4 * o
else:
    at = one('FS_StartOverlay (HeartGold/SoulSilver form)', hgss); old = W[(at - 0x02000000) >> 2]; hp = (old & ~1) - 0x02000000
    lits = struct.unpack_from('<2I', ram, hp + 0x20)                         # the helper's literals: flush - lr, the routine
    flush = ((at | (1 if at in hgss_t else 0)) + 4 + lits[0]) & 0xFFFFFFFF; loopfn = lits[1]
h = (halt - 0x02000000) >> 2
assert signature.at(ram, 4 * h, *signature.HALT), 'HALT is not OS_Halt'
patches += [x + [-10 - k] for k, x in enumerate(sites)] + [[halt, 4, 0xE51FF004, W[h], -3], [halt + 4, 4, sym['kz_halt'], W[h + 1], -3]]
if not loopfn: patches.append([at, 4, branch(at, OVL, True), old, -2])
loader_patched = []                                       # patches of what the loader itself wrote: not in GAME.nds

# ---- what goes into NWRAM ----
src = re.sub(r'/\*.*?\*/', '', (s_ := open(sender + '/kzr.c').read())[s_.index('struct st {') + 11:s_.index('#define ST ((')], flags=re.S)
names = [n.strip() for g in re.findall(r'u32 ([^;]*);', src) for n in g.split(',')]
OVLCNT = MAP['KZ_ST'] + 4 * names.index('ovl_loads') if 'ovl_loads' in names else None     # the sender counts overlays 
def build_hook(ovltab, chain=False):
    """overlay.S for a table at ovltab; also returns the glue's address (HeartGold/SoulSilver form) or None."""
    with tempfile.TemporaryDirectory() as t:
        subprocess.run(['arm-none-eabi-gcc', '-x', 'assembler-with-cpp', '-march=armv5te', '-nostdlib', '-DKZ_FLUSH=%#x' % flush, '-DKZ_OVLTAB=%#x' % ovltab]
            + (['-DKZ_CHAIN'] if chain else []) + (['-DKZ_OVLCNT=%#x' % OVLCNT] if OVLCNT else [])
            + (['-DKZ_LOOPFN=%#x' % loopfn] if loopfn else []) + ['-Wl,-Ttext=%#x' % OVL, here + '/overlay.S', '-o', t + '/o.elf'], check=True)
        subprocess.run(['arm-none-eabi-objcopy', '-O', 'binary', '-j', '.text', t + '/o.elf', t + '/o.bin'], check=True)
        glue = None
        if loopfn:
            glue = int([l.split()[0] for l in subprocess.run(['arm-none-eabi-nm', t + '/o.elf'], capture_output=True, text=True).stdout.split('\n') if l.endswith(' kz_glue')][0], 16)
        return open(t + '/o.bin', 'rb').read(), glue
hook, glue = build_hook(OVLTAB)
if loopfn: loader_patched.append([at, 4, glue, old, -2])
assert len(hook) <= OVLTAB - OVL
state = bytearray(4 * len(names))
for k, v in dict(wp=2, busy_at=32, cardlib=sym['cardlib'], enable=0, away=1).items(): struct.pack_into('<I', state, 4 * names.index(k), v)
bins = [(MAP['KZ_CODE'], open(pre + '.bin', 'rb').read()), (MAP['KZ_TRAMP'], open(pre + '-tramp.bin', 'rb').read()),
        (MAP['KZ_THUMB'], open(pre + '-thumb.bin', 'rb').read()), (OVL, hook), (MAP['KZ_ST'], bytes(state))]
if os.path.exists(pre + '-snd.bin') and os.path.getsize(pre + '-snd.bin'):            # game sound (kzsnd.c)
    bins.append((MAP['KZ_SNDCODE'], open(pre + '-snd.bin', 'rb').read()))
if os.path.exists(pre + '-snd2.bin') and os.path.getsize(pre + '-snd2.bin'):          # streamed sound 
    bins.append((MAP['KZ_SNDCODE2'], open(pre + '-snd2.bin', 'rb').read()))
bins = [(a, bytearray(b + b'\0' * (-len(b) % 4))) for a, b in bins]
def section(dst, size):
    return next((b, dst - a) for a, b in bins if a <= dst and dst + size <= a + len(b))

# ---- each piece belongs to the ARM9 program or to the overlays that hold all of its words ----
pieces = defaultdict(lambda: ([], []))
for p in patches: pieces[p[4]][0].append(p)
for x in holes: pieces[x[4]][1].append(x)
def words(pp, hh):                                        # (address, size, value the game must have there, mask)
    l = [(a, s, o, (1 << 8 * s) - 1) for a, s, n, o, _ in pp]
    for dst, s, a, m, _ in hh:
        b, off = section(dst, s); l.append((a, s, int.from_bytes(b[off:off + s], 'little'), m))
    return l
def matches(a, s, v, m, ov=None): g = rom.read(a, s, ov); return g is not None and not (g ^ v) & m
arm9 = ([], []); ovl = defaultdict(lambda: ([], [])); dropped = []
for k, (pp, hh) in sorted(pieces.items()):
    w = words(pp, hh); inside = [rom.locate(a) is not None for a, _, _, _ in w]
    if all(inside):
        bad = [a for a, s, v, m in w if not matches(a, s, v, m)]
        assert not bad, 'piece %d: the ROM differs at %s' % (k, ['%08X' % a for a in bad])
        arm9[0].extend(pp); arm9[1].extend(hh); continue
    assert not any(inside), 'piece %d is partly in the ARM9 program' % k
    fit = [ov for ov in rom.overlays if all(matches(a, s, v, m, ov) for a, s, v, m in w)]
    if not fit: dropped.append(k); continue
    for ov in fit: ovl[ov[0]][0].extend(pp); ovl[ov[0]][1].extend(hh)
for dst, s, a, m, _ in holes:                             # the file keeps only our bits
    b, off = section(dst, s); b[off:off + s] = (int.from_bytes(b[off:off + s], 'little') & ~m & ((1 << 8 * s) - 1)).to_bytes(s, 'little')

def patch_list(pp): return [((a | (s == 4)), n) for a, s, n, _, _ in sorted(set(map(tuple, pp)))]
def hole_runs(hh):
    """(dst | 1 for 4-byte units, src, count, mask): neighbouring whole units become one run."""
    runs = []
    for dst, s, a, m in sorted(set((d, s, a, m) for d, s, a, m, _ in hh)):
        full = m == (1 << 8 * s) - 1; r = runs[-1] if runs else None
        if r and full and r[4] and r[1] == s and r[0] + s * r[3] == dst and r[2] + s * r[3] == a: r[3] += 1
        else: runs.append([dst, s, a, 1, full, m])
    return [((d | (s == 4)), a, n, m) for d, s, a, n, _, m in runs]
if '--all-overlays' in sys.argv:                          # every overlay known, so the hook counts only changed ones 
    for ov in rom.overlays: ovl[ov[0]]
entries = {}
for oid, (pp, hh) in sorted(ovl.items()):
    _, base, d = next(x for x in rom.overlays if x[0] == oid); P = patch_list(pp); H = hole_runs(hh)
    entries[oid] = struct.pack('<5I', base, len(d), kzhash(d), len(P), len(H)) + b''.join(struct.pack('<2I', *p) for p in P) + b''.join(struct.pack('<4I', *x) for x in H)
# Room for the table: its own and what the trampolines leave. Past that, first the overlays with nothing to patch go (the
# sender then counts them as unknown), then those with the fewest patches: their writers are left unredirected, counted by
# the sender (ovl_unknown) and their video memory repaired. Printed, so the file's gaps are known.
def fits(es):
    """Lays the table out as below: entries are not split, so the first part can end with room to spare."""
    es = [es[o] for o in sorted(es)]; n = 4 + sum(map(len, es))
    if OVLTAB + n <= OVLEND: return True
    more = (MAP['KZ_TRAMP'] + len(dict(bins)[MAP['KZ_TRAMP']]) + 31) & ~31; used = 4; k = 0
    while k < len(es) and OVLTAB + used + len(es[k]) + 20 <= OVLEND: used += len(es[k]); k += 1
    return more + sum(map(len, es[k:])) <= MAP['KZ_THUMB']
# Which overlays the plays ran stores in (the build's writers file: address, mode, target, kind, code there): those stay
# before ones with more patches that never ran. White 2's overlay 5 (top screen scroll and windows) went first otherwise.
ran = defaultdict(int); wf = os.path.join(os.path.dirname(pre), 'writers')
if os.path.exists(wf):
    seen = [(int(p[0], 16), int(p[4], 16)) for p in (l.split() for l in open(wf)) if len(p) > 4]
    for oid in entries:
        _, base, d = next(x for x in rom.overlays if x[0] == oid)
        ran[oid] = sum(1 for a, code in seen if base <= a and a - base + 4 <= len(d) and struct.unpack_from('<I', d, a - base)[0] == code)
left_out = []; cut_patches = 0
for oid in sorted(entries, key=lambda o: (len(ovl[o][0]) > 0, ran[o], len(ovl[o][0]), -o)):
    if fits(entries): break
    left_out.append(oid); cut_patches += len(patch_list(ovl[oid][0])); del entries[oid]; del ovl[oid]
if left_out: print('overlay table: %d overlays left out to fit, %d patches with them: %s' % (len(left_out), cut_patches, ' '.join(map(str, sorted(left_out)))))
entries = [entries[o] for o in sorted(entries)]
table = struct.pack('<I', len(ovl)) + b''.join(entries)
if OVLTAB + len(table) <= OVLEND: bins.append((OVLTAB, bytearray(table)))
else:
    # A file made from the whole ROM  patches many more overlays than their usual room holds: the table starts
    # there and goes on in what the trampolines leave free (overlay.S built with KZ_CHAIN). The loader only copies sections.
    tend = MAP['KZ_TRAMP'] + len(dict(bins)[MAP['KZ_TRAMP']]); more = (tend + 31) & ~31
    first = struct.pack('<I', len(ovl)); k = 0
    while k < len(entries) and OVLTAB + len(first) + len(entries[k]) + 20 <= OVLEND: first += entries[k]; k += 1
    first += struct.pack('<5I', 0xFFFFFFFF, more, 0, 0, 0); rest = b''.join(entries[k:])
    assert more + len(rest) <= MAP['KZ_THUMB'], 'overlay table too large: %d bytes, %d free' % (len(table), OVLEND - OVLTAB + MAP['KZ_THUMB'] - more)
    h2, g2 = build_hook(OVLTAB, chain=True); assert len(h2) <= OVLTAB - OVL
    bins = [(a, bytearray(h2 + b'\0' * (-len(h2) % 4))) if a == OVL else (a, b) for a, b in bins]
    bins += [(OVLTAB, bytearray(first)), (more, bytearray(rest))]
    for x in loader_patched:
        if x[4] == -2 and loopfn: x[2] = g2               # kz_glue moved with the longer hook
ovltab = OVLTAB
span = sorted((a, a + len(b)) for a, b in bins)
assert all(x[1] <= y[0] for x, y in zip(span, span[1:])), 'sections overlap'

P = patch_list(arm9[0] + loader_patched); H = hole_runs(arm9[1])
secoff = 56; patoff = secoff + 12 * len(bins); holeoff = patoff + 8 * len(P); dat = holeoff + 16 * len(H); body = bytearray(); secs = b''
for a, b in bins: secs += struct.pack('<3I', a, len(b), dat + len(body)); body += b
sound = 2 if MAP.get('KZ_SNDCODE') in dict(bins) else 0                  # KZR_FLAG_SOUND: this sender takes the game's sound 
f = bytearray(struct.pack('<4s13I', b'KZRG', 2, rom.code, (0 if '--no-boost' in sys.argv else 1) | sound, entry, rom.hash, rom.size, len(bins), secoff,
    len(P), patoff, len(H), holeoff, 0) + secs + b''.join(struct.pack('<2I', *p) for p in P) + b''.join(struct.pack('<4I', *x) for x in H) + body)
struct.pack_into('<I', f, 52, sum(struct.unpack('<%dI' % (len(f) // 4), f)) & 0xFFFFFFFF)
open(out, 'wb').write(f)
print('%s: %d bytes for ARM9 %08X (%d bytes); ARM9: %d patches, %d holes in %d runs; %d overlays: %d patches, %d holes in %d runs, table %d bytes; '
      '%d pieces fit no overlay of the ROM and are left out; overlay table at %08X; region constant %08X, overlay hook %08X (flush %08X), halt %08X' % (
    out, len(f), rom.hash, rom.size, len(P), len(arm9[1]), len(H), len(ovl), sum(len(patch_list(v[0])) for v in ovl.values()),
    sum(len(v[1]) for v in ovl.values()), sum(len(hole_runs(v[1])) for v in ovl.values()), len(table), len(dropped), ovltab, region, at, flush, halt))
