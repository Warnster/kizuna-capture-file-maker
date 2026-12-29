#!/usr/bin/env python3
"""romscan.py GAME.nds BASE.ram BASE.itcm OUTDIR [--report=FILE]: store sites of every overlay in the ROM, played or not.

gen.py takes its store sites from scenes: a main memory and ITCM image each, with a scan of it. This makes extra scenes from
the ROM alone. Each one is BASE (a dump of the running game, which holds the ARM9 program as the game has it) with a set of
overlays laid over it, as the game would load them; overlays that share addresses go into different scenes. Only sites
inside the laid overlays are written to the scene's scan: the rest of memory is the play scenes' business.

Writes OUTDIR/oN.ram, oN.itcm, oN.scan for N = 0, 1, ... and OUTDIR/romscan.json (which overlays are in which scene, sites
per overlay). With --report, also how each overlay's ROM bytes compare with the same overlay in the play dumps given as
--played=RAM,RAM,...: an overlay the game changes after loading (HeartGold/SoulSilver fix some up) differs, and its sites
from the ROM image may not be the ones that run.

The scenes hold game code: never share OUTDIR."""
import json, os, struct, sys
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
from ndsrom import Rom
import scan

RAM, ITCM = 0x02000000, 0x01FF8000

def scenes_of(overlays):
    """Greedy packing: each overlay into the first scene where it overlaps none of the others."""
    scenes = []
    for ov in sorted(overlays, key=lambda o: (o[1], o[0])):
        _, base, d = ov
        for s in scenes:
            if all(base + len(d) <= b or b + len(e) <= base for _, b, e in s): s.append(ov); break
        else: scenes.append([ov])
    return scenes

# Readable display registers (scan.py's '2d-readable': display control, background control, windows, blending, brightness):
# the sender compares them with what it sent in every vertical blank and sends a change (kzr.c regs_compare), so a store
# to one that is not redirected still reaches the viewer, only placed at the frame instead of the line. In overlays no play
# reached they are left out (--all-kinds keeps them): there is no room for every one in the DSi's extra memory.
SELF_REPAIRED = ('2d-readable',)

def sites_in(mem, base, lo, hi):
    out = []
    scan.scan_arm(mem[lo - base:hi - base], lo, out); scan.scan_thumb(mem[lo - base:hi - base], lo, out)
    seen = {}
    for pc, mode, t, k in out: seen.setdefault((pc, mode), (t, k))
    return seen

def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--') and '=' in a)
    romf, ramf, itcmf, outdir = args
    rom = Rom(romf); ram0 = open(ramf, 'rb').read(); itcm0 = open(itcmf, 'rb').read()
    # DSi-mode games (Black/White, Black 2/White 2) load some overlays above the 4 MB the plays dump, up to the DSi's 16 MB:
    # lay those over zeros past the dump. Their code doesn't read the memory around it to find a site.
    top = max([b + len(d) for _, b, d in rom.overlays if RAM + len(ram0) < b + len(d) <= RAM + (16 << 20)] or [0])
    if top: ram0 = ram0 + bytes(top - RAM - len(ram0))
    os.makedirs(outdir, exist_ok=True)
    usable, skipped = [], []
    for ov in rom.overlays:
        oid, base, d = ov
        if RAM <= base and base + len(d) <= RAM + len(ram0) or ITCM <= base and base + len(d) <= ITCM + len(itcm0): usable.append(ov)
        else: skipped.append(oid)
    info = {'game': struct.pack('<I', rom.code).decode(), 'overlays': len(rom.overlays), 'outside_memory': skipped, 'scenes': [], 'sites': {}, 'left_out': {}}
    for n, group in enumerate(scenes_of(usable)):
        ram, itcm = bytearray(ram0), bytearray(itcm0); lines = {}
        for oid, base, d in group:
            mem, mb = (ram, RAM) if base >= RAM else (itcm, ITCM)
            mem[base - mb:base - mb + len(d)] = d
            s = sites_in(bytes(mem), mb, base, base + len(d) - len(d) % 4)
            keep = {k: v for k, v in s.items() if '--all-kinds' in sys.argv or v[1] not in SELF_REPAIRED}
            info['sites'][oid] = len(s); info['left_out'][oid] = len(s) - len(keep); lines.update(keep)
        open('%s/o%d.ram' % (outdir, n), 'wb').write(ram); open('%s/o%d.itcm' % (outdir, n), 'wb').write(itcm)
        with open('%s/o%d.scan' % (outdir, n), 'w') as f:
            for (pc, mode), (t, k) in sorted(lines.items()): f.write('%08X %s %08X %s\n' % (pc, mode, t, k))
        info['scenes'].append([oid for oid, _, _ in group])
    if 'played' in opt:                                                   # ROM bytes against what the game had in memory
        dumps = [open(p, 'rb').read() for p in opt['played'].split(',')]
        cmp = {}
        for oid, base, d in usable:
            if base < RAM: continue
            best = None
            for dm in dumps:
                m = dm[base - RAM:base - RAM + len(d)]
                diff = sum(1 for i in range(0, len(d) - 3, 4) if m[i:i + 4] != d[i:i + 4])
                best = diff if best is None else min(best, diff)
            if best is not None and best < len(d) // 16: cmp[oid] = best        # resident in a dump (a few words may differ)
        info['in_play_dumps'] = cmp
    json.dump(info, open('%s/romscan.json' % outdir, 'w'), indent=1)
    total = sum(info['sites'].values())
    print('%s: %d overlays in %d scenes, %d with store sites, %d sites (%d to readable registers left out); outside memory: %s%s' % (
        info['game'], len(usable), len(info['scenes']), sum(1 for v in info['sites'].values() if v), total, sum(info['left_out'].values()), skipped or 'none',
        '; resident in the play dumps: %s' % ' '.join('%d(%d words differ)' % kv if kv[1] else str(kv[0]) for kv in sorted(info['in_play_dumps'].items()))
        if 'played' in opt else ''))

if __name__ == '__main__':
    main()
