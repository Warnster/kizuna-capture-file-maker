#!/usr/bin/env python3
"""addplays.py RECIPE.json OUT.json PLAYDIR... : the recipe with coverage plays added, for build.py.

Each PLAYDIR is a coverage.py (or rooms.py) output folder. Every play adds its writers and jump trace; a play whose writers
include some not yet in the recipe also adds its last scene's memory dump, so gen.py has the code of those writers loaded.
Only folders coverage.py's room_status calls 'ok' are used: a stopped, crashed or black run is left out and named."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coverage import room_status

def main():
    rf, out, dirs = sys.argv[1], sys.argv[2], sys.argv[3:]
    R = json.load(open(rf)); seen = {l.split()[0] for l in open(R['writers']) if l.strip()}; plays = list(R.get('plays', []))
    for x in dirs:
        x = os.path.abspath(x)
        st = room_status(x)
        if st != 'ok':
            if st != 'not run': print('left out %s: %s' % (os.path.basename(x), st))
            continue
        w = [l.split()[0] for l in open(x + '/play.writers') if l.strip()]
        p = {'writers': x + '/play.writers', 'targets': x + '/play.trace'}
        if any(a not in seen and not a.startswith('030') for a in w):
            sc = json.load(open(x + '/growth.json'))['scenes'][-1]['scene']
            p['scenes'] = [[x + '/%s.ram' % sc, x + '/%s.itcm' % sc, None]]
        seen |= set(w); plays.append(p)
    R['plays'] = plays; json.dump(R, open(out, 'w'), indent=1)
    print('%s: %d plays, %d with a scene' % (out, len(plays), sum('scenes' in p for p in plays)))

if __name__ == '__main__':
    main()
