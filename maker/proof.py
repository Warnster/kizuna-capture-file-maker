#!/usr/bin/env python3
"""proof.py RECIPE.json BUILDDIR PLAY.txt OUTDIR: checks a capture file in the emulator, as a DSi with a DSpico in it.

Plays PLAY twice at the same time: once without a capture file and once with BUILDDIR/CODE.kzr, with a USB cable of 900 KB/s
connected. Then:
- started: the game drew pictures in both runs;
- crash: aborts in the run with the file;
- top, bottom: frames of the redrawn screens that match the game's own exactly (kzview);
- misses: graphics writers that ran in the game's own code, not in our trampolines or in an SDK routine we hook. The game
  is not affected by a miss; the redrawn screen lacks that write until the sender repairs it;
- save: which 256-byte blocks of the save were written, with and without the file.
Writes OUTDIR/proof.json. OUTDIR holds game pictures: never share it. This is an emulator: it does not show how the file
behaves on a console."""
import concurrent.futures as cf, gzip, json, os, re, struct, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
import emulator
from coverage import scenes_of
OURS = (0x03000000, 0x030C0000)                                   # NWRAM: sender, trampolines, veneers, moved functions
STATE = {k: int(v, 16) for k, v in re.findall(r'#define (KZ_\w+)\s+(0x\w+)', open(here + '/kzmap.h').read())}['KZ_ST']

def names():
    """The sender's state, word by word (struct st in kzr.c)."""
    t = open(here + '/kzr.c').read(); t = re.sub(r'/\*.*?\*/', '', t[t.index('struct st {') + 11:t.index('#define ST ((')], flags=re.S)
    return [n.strip() for g in re.findall(r'u32 ([^;]*);', t) for n in g.split(',')]

def ranges(build):
    hooked = []
    for f in os.listdir(build):
        if f.endswith('.hooked'):
            hooked += [(int(l.split()[0], 16), int(l.split()[1], 16)) for l in open(os.path.join(build, f)) if l.strip()]
    return hooked

def misses(writers_file, hooked):
    out = []
    if not os.path.exists(writers_file): return None
    for l in open(writers_file):
        p = l.split()
        if len(p) < 4: continue
        pc = int(p[0], 16)
        if OURS[0] <= pc < OURS[1] or any(lo <= pc < hi for lo, hi in hooked): continue
        out.append({'pc': p[0], 'mode': p[1], 'target': p[2], 'kind': p[3]})
    return out

def pictures(path):
    """Frames, and how many of them differ from the one before."""
    n = new = 0; last = None
    with gzip.open(path) as g:
        while len(b := g.read(196608)) == 196608: n += 1; new += hash(b) != last; last = hash(b)
    return n, new

def one(R, play, out, kzr):
    os.makedirs(out, exist_ok=True); code = R['code']; emulator.card(out, R['rom'], R.get('save'), code, kzr)
    count = STATE + 4 * names().index('frames')
    # Without a file, a DSi-enhanced game (Black to White 2) would start in DSi mode, which needs a real console's system
    # memory. With a file the loader starts it in DS mode. So the comparison run of such a game is on a DS.
    enhanced = open(R['rom'], 'rb').read(0x13)[0x12] & 2
    L = ['%s start.nds sd' % ('bootsd' if enhanced and not kzr else 'bootdsisd'), 'until 0x%X 3000' % (emulator.entry(R['rom']) + (8 if kzr else 0)), 'run 16']
    if kzr: L.append('pictures frames 0x%X' % count)
    L += ['framelog f.gz', 'idle start', 'writers start']
    for n, cmds in scenes_of(play): L += cmds + ['shot %s.png' % n]
    L += ['writers stop writers', 'idle stop', 'framelog stop'] + (['pictures stop', 'peek 0x%X 1024' % STATE] if kzr else [])
    log = emulator.run(out, L, {'KZ_EF_RATE': '900', 'KZ_CAP_OUT': '.'})
    r = {'crash': sum(log.count(c) for c in emulator.CRASH) + log.count('emulator stopped'), 'reached': 'NOT REACHED' not in log and 'reached' in log}
    r['frames'], r['new'] = pictures(out + '/f.gz') if os.path.exists(out + '/f.gz') else (0, 0)
    m = re.search(r'idle ARM9: halted ([\d.]+)%', log); r['idle'] = float(m[1]) if m else -1
    if kzr and os.path.exists(out + '/ef.stream'):
        e = subprocess.run([sys.executable, here + '/efwords.py', 'ef.stream', 's.kzs'], cwd=out, capture_output=True, text=True).stdout
        m = re.search(r'(\d+) packets, (\d+) bytes.*; (\d+) gaps, (\d+) bad', e)
        r['packets'], r['bytes'], r['gaps'], r['bad'] = map(int, m.groups()) if m else (0, 0, -1, -1)
        v = subprocess.run([emulator.KZVIEW, 's.kzs', 'view', 'frames'], cwd=out, capture_output=True, text=True); v = v.stdout + v.stderr
        open(out + '/view.log', 'w').write(v)
        for k in ('top', 'bottom'):
            m = re.search(k + r' screen +exact in (\d+) of (\d+)', v); r[k] = [int(m[1]), int(m[2])] if m else None
        b = bytes.fromhex(''.join(''.join(l.split()[1:17]) for l in log.split('\n') if re.match(r'0303(8[0-3])[0-9A-F]0:', l)))
        r['state'] = {k: struct.unpack_from('<I', b, 4 * i)[0] for i, k in enumerate(names()) if 4 * i + 4 <= len(b)}
    subprocess.run([sys.executable, here + '/save_from_image.py', 'sd.img'], cwd=out, capture_output=True)
    if os.path.exists(out + '/sd.sav'):
        s = open(out + '/sd.sav', 'rb').read(); r['save'] = [p for p in range(len(s) // 256) if set(s[p << 8:(p + 1) << 8]) != {255}]
    for f in ('sd.img', 'f.gz', 'frames', 'ef.stream', 's.kzs'):
        if os.path.exists(out + '/' + f): os.remove(out + '/' + f)
    return r

def check(rf, build, play, out):
    R = json.load(open(rf)); build, out = os.path.abspath(build), os.path.abspath(out); os.makedirs(out, exist_ok=True)
    kzr = '%s/%s.kzr' % (build, R['code'])
    with cf.ThreadPoolExecutor(2) as x:
        runs = [x.submit(one, R, play, out + '/' + n, k) for n, k in (('without', None), ('with', kzr))]; st, fi = (r.result() for r in runs)
    m = misses(out + '/with/writers', ranges(build)); started = all(r['reached'] and r['frames'] > 600 and r['new'] > 60 for r in (st, fi))
    res = {'file': kzr, 'sha256': json.load(open(build + '/build.json')).get('sha256'), 'started': started, 'crash': fi['crash'],
           'save_same': st.get('save') == fi.get('save'), 'misses': m, 'without': st, 'with': fi}
    res['pass'] = bool(started and not fi['crash'] and fi.get('top') and fi.get('bottom'))
    json.dump(res, open(out + '/proof.json', 'w'), indent=1)
    return res

def main():
    r = check(*sys.argv[1:5]); f = r['with']; share = lambda x: '%d of %d (%.1f%%)' % (x[0], x[1], 100 * x[0] / max(1, x[1])) if x else 'none'
    print('%s: game started %s, crashes %d' % ('PASS' if r['pass'] else 'FAIL', 'yes' if r['started'] else 'NO', r['crash']))
    print('  redrawn frames that match the game exactly: top %s, bottom %s' % (share(f.get('top')), share(f.get('bottom'))))
    print('  the game was idle %.0f%% of the time, %.0f%% without the file; save blocks written: %s' % (f['idle'], r['without']['idle'], 'the same' if r['save_same'] else 'different (random events can cause this)'))
    print('  graphics writers the file does not cover: %s; packets lost: %s' % (len(r['misses'] or []), f.get('gaps', '?')))
    sys.exit(0 if r['pass'] else 1)

if __name__ == '__main__':
    main()
