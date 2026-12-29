#!/usr/bin/env python3
"""coverage.py RECIPE.json PLAY.txt OUTDIR [--save=FILE] [--rom-scan=BUILDDIR]: one coverage play, scene by scene.

PLAY is a list of emulator commands (press, hold, tap, run, ...: see emulator/main.cpp) with scene marks: a line "# scene NAME"
starts a scene. RECIPE's "start" says how the game is started: "direct", or "loader" for a game whose code the loader
changes (then a capture file must be made from the changed code). For each scene the emulator lists every instruction that
wrote graphics and dumps main memory and ITCM at the scene's end. Writes OUTDIR/NAME.writers, NAME.ram, NAME.itcm, the jump
trace of the whole play (play.trace), all writers joined (play.writers), a shot per scene (NAME.png, for the person writing
the play only: game pictures, never share), and OUTDIR/growth.json: per scene, writers seen, new ones, and new ones the
ROM scan cannot know (not a scan site of BUILDDIR and not inside an SDK routine gen.py hooks).
Add the play to a recipe as {"writers": OUTDIR/play.writers, "targets": OUTDIR/play.trace, "scenes": [[NAME.ram, NAME.itcm, null], ...]}.
Everything in OUTDIR holds game data: never share it."""
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
import emulator
from emulator import CRASH
OURS = (0x03000000, 0x030C0000)

def scenes_of(play):
    cur, out = 'start', {'start': []}; order = ['start']
    for l in open(play):
        l = l.strip()
        m = re.match(r'#\s*scene\s+(\S+)', l)
        if m: cur = m[1]; order.append(cur); out[cur] = []; continue
        if l and not l.startswith('#'): out[cur].append(l)
    return [(n, out[n]) for n in order if out[n] or n != 'start']

def room_status(out):
    """'ok', or why a coverage run in OUT can't be used: stopped before the end, the game crashed, or it saw no
    writers at all (a black screen). rooms.py reruns only rooms that did not finish; addplays.py leaves out all but 'ok'."""
    if not os.path.exists(out + '/growth.json'): return 'not run'
    missing = [f for f in ('play.writers', 'play.trace', 'log.txt') if not os.path.exists('%s/%s' % (out, f))]
    if missing: return 'stopped (no %s)' % ', '.join(missing)
    log = open(out + '/log.txt', errors='replace').read()
    hit = next((c for c in CRASH if c in log), None)
    if hit: return 'crashed (%s)' % next(l for l in log.splitlines() if hit in l).strip()
    if not json.load(open(out + '/growth.json'))['scenes'][-1]['total']: return 'no writers (black screen?)'
    return 'ok'

def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--') and '=' in a)
    rf, play, out = args; R = json.load(open(rf)); out = os.path.abspath(out); os.makedirs(out, exist_ok=True)
    sav = opt.get('save', R.get('save'))
    if R.get('start') == 'direct':                            # the game alone, as a DS
        for link, target in (('game.nds', R['rom']), ('game.sav', sav)):
            if os.path.lexists(out + '/' + link): os.remove(out + '/' + link)
            if target: os.symlink(os.path.abspath(target), out + '/' + link)
        L = ['boot game.nds' + (' game.sav' if sav else '')]
    else:                                                     # through the loader, as a DS
        emulator.card(out, R['rom'], sav); L = ['bootsd start.nds sd', 'until 0x%X 3000' % emulator.entry(R['rom'])]
    L += ['run 16', 'trace start', 'writers start']
    names = []
    for n, cmds in scenes_of(play):
        names.append(n)
        L += cmds + ['writers stop %s.writers' % n, 'dump 0x02000000 0x400000 %s.ram' % n, 'dumpitcm %s.itcm' % n, 'shot %s.png' % n, 'writers start']
    L += ['writers stop /dev/null', 'trace stop play.trace']
    if '--recount' not in sys.argv: emulator.run(out, L)            # --recount: count again from the dumps already in OUTDIR
    if os.path.exists(out + '/sd.img'): os.remove(out + '/sd.img')
    known, hooked = set(), []
    import scan                       # what a static scan of each scene's own memory finds
    for n in names:
        if not os.path.exists('%s/%s.ram' % (out, n)): continue
        found = []
        for base, f in ((0x02000000, '%s/%s.ram' % (out, n)), (0x01FF8000, '%s/%s.itcm' % (out, n))):
            m = open(f, 'rb').read(); scan.scan_arm(m, base, found); scan.scan_thumb(m, base, found)
        known |= {pc for pc, _, _, _ in found}
    if opt.get('rom_scan') or opt.get('rom-scan'):
        b = opt.get('rom_scan') or opt.get('rom-scan')
        for d, _, fs in os.walk(b):
            for f in fs:
                p = os.path.join(d, f)
                if f.endswith('.scan'): known |= {int(l.split()[0], 16) for l in open(p) if l.strip()}
                if f.endswith('.hooked'): hooked += [(int(l.split()[0], 16), int(l.split()[1], 16)) for l in open(p) if l.strip()]
    seen, rows, joined = set(), [], {}
    for n in names:
        f = '%s/%s.writers' % (out, n)
        w = [l.split() for l in open(f)] if os.path.exists(f) else []
        for p in w: joined.setdefault(p[0], ' '.join(p))
        pcs = {int(p[0], 16) for p in w if not OURS[0] <= int(p[0], 16) < OURS[1]}
        new = pcs - seen; seen |= pcs
        unknown = {a for a in new if a not in known and not any(lo <= a < hi for lo, hi in hooked)}
        rows.append({'scene': n, 'writers': len(pcs), 'new': len(new), 'new_not_in_rom_scan': len(unknown), 'total': len(seen),
                     'unknown': ['%08X' % a for a in sorted(unknown)]})
        print('%-16s writers %4d new %4d not in ROM scan %3d total %4d' % (n, len(pcs), len(new), len(unknown), len(seen)))
    open(out + '/play.writers', 'w').writelines(joined[k] + '\n' for k in sorted(joined))
    json.dump({'play': os.path.abspath(play), 'rom_scan': bool(known), 'scenes': rows}, open(out + '/growth.json', 'w'), indent=1)

if __name__ == '__main__':
    main()
