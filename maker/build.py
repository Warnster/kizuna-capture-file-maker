#!/usr/bin/env python3
"""build.py RECIPE.json OUTDIR [--no-rom-scan] [--sender=FOLDER]: one capture file from a recipe.

RECIPE is the port tool's format (port-recipe.example.json) with optional extra keys:
  "plays": [{"writers": FILE, "targets": FILE, "scenes": [[RAM, ITCM, SCAN|null], ...]}, ...]  more coverage plays; their
           writers and jump targets are joined with the recipe's own, their scenes added after its scenes. A scene whose
           SCAN is null is scanned here.
  "rom_scan": false        leave the overlays nobody played out (default true: scan them)
Steps: scan any scene without a scan, romscan.py (every overlay of the ROM, laid over the pack scene), gen.py over all
scenes, pack.py, nogamewords.py. Writes OUTDIR/CODE.kzr and OUTDIR/build.json (inputs, counts, sha256), and returns
non-zero if a step fails. Everything in OUTDIR holds game words except CODE.kzr: never share it."""
import hashlib, json, os, re, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__))

def run(cmd, log, env=None):
    with open(log, 'w') as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=dict(os.environ, **(env or {})))
    if r.returncode: sys.exit('%s failed, see %s:\n%s' % (os.path.basename(cmd[1]), log, open(log).read()[-2000:]))
    return open(log).read()

def join_lines(files, out):
    """Writers or traces of several plays: one line per address (the first play's line wins)."""
    seen = {}
    for f in files:
        for l in open(f):
            if l.strip(): seen.setdefault(l.split()[0], l if l.endswith('\n') else l + '\n')
    open(out, 'w').writelines(seen[k] for k in sorted(seen))
    return len(seen)

def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--') and '=' in a)
    rf, out = args; os.makedirs(out, exist_ok=True); out = os.path.abspath(out)
    R = json.load(open(rf)); sender = os.path.abspath(opt.get('sender', here)); code = R['code']
    scenes = [list(s) for s in R['scenes']]; writers = [R['writers']]; targets = [R['targets']] if R.get('targets') else []
    for p in R.get('plays', []):
        scenes += [list(s) for s in p.get('scenes', [])]; writers.append(p['writers'])
        if p.get('targets'): targets.append(p['targets'])
    for n, s in enumerate(scenes):                                      # scan what has no scan yet
        if len(s) < 3 or not s[2]:
            s[2:] = ['%s/p%d.scan' % (out, n)]
            run([sys.executable, here + '/scan.py', s[2], '02000000:' + s[0], '01FF8000:' + s[1]], '%s/p%d.scan.log' % (out, n))
    info = {'code': code, 'recipe': os.path.abspath(rf), 'sender': sender, 'play_scenes': len(scenes)}
    info['writers'] = join_lines(writers, out + '/writers'); info['targets'] = join_lines(targets, out + '/targets') if targets else 0
    pack_scene = R.get('pack_scene', 0)
    if R.get('rom_scan', True) and '--no-rom-scan' not in sys.argv:
        log = run([sys.executable, here + '/romscan.py', R['rom'], scenes[pack_scene][0], scenes[pack_scene][1], out + '/rom',
                   '--played=' + ','.join(s[0] for s in scenes)], out + '/romscan.log')
        rs = json.load(open(out + '/rom/romscan.json'))
        scenes += [['%s/rom/o%d.ram' % (out, n), '%s/rom/o%d.itcm' % (out, n), '%s/rom/o%d.scan' % (out, n)] for n in range(len(rs['scenes']))]
        info['rom_scan'] = log.strip()
    pre = out + '/' + R.get('prefix', 's')
    gargs = [','.join(s[2] for s in scenes), scenes[0][0], scenes[0][1], pre] + [x for s in scenes[1:] for x in s[:2]]
    env = dict(R.get('gen_env', {}), KZ_WRITERS=out + '/writers')
    if targets: env['KZ_TARGETS'] = out + '/targets'
    g = run([sys.executable, sender + '/gen.py'] + gargs, out + '/gen.log', env)
    info['gen'] = [l.strip() for l in g.split('\n') if re.match(r'(code |\d+ addresses|\d+ scan sites|Thumb functions)', l.strip())]
    pa = [a.format(rom=R['rom']) for a in R.get('pack_args', ['--rom={rom}'])] + ['--sender=' + sender] + (['--all-overlays'] if 'rom_scan' in info else [])
    kzr = '%s/%s.kzr' % (out, code)
    p = run([sys.executable, sender + '/pack.py', code, scenes[pack_scene][0], pre, R['halt'], kzr] + pa, out + '/pack.log')
    info['pack'] = p.strip().split('\n')[-1]
    ng = os.path.join(sender, 'nogamewords.py')
    if os.path.exists(ng): info['nogamewords'] = run([sys.executable, ng, kzr, R['rom']], out + '/nogamewords.log').strip().split('\n')[-1]
    info['sha256'] = hashlib.sha256(open(kzr, 'rb').read()).hexdigest()
    json.dump(info, open(out + '/build.json', 'w'), indent=1)
    print('%s %s\n  %s\n  %s' % (kzr, info['sha256'], '\n  '.join(info['gen']), info['pack']))

if __name__ == '__main__':
    main()
