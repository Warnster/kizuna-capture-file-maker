#!/usr/bin/env python3
"""rooms.py RECIPE.json TITLE.txt START.sav OUTDIR [EVERY] [JOBS]: more coverage plays, in many rooms of one game.

Reads the game's own map data for its doors, makes a copy of the start save at a door of every EVERY-th map (default 16:
20 to 30 rooms), and in each one walks, opens the menu and takes 60 random steps pressing A (the same steps in every room).
JOBS (default 2) emulators at a time. Rooms that ran are skipped, so it can go on after a stop. addplays.py leaves out rooms
that crashed or showed nothing: a door the story has not opened yet can do that."""
import concurrent.futures as cf, json, os, random, shutil, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
from coverage import room_status

def steps(title):
    r = random.Random(4)
    L = ['# scene title'] + open(title).read().split('\n') + ['run 60', '# scene walk', 'hold UP 32', 'hold LEFT 32', 'hold DOWN 32', 'hold RIGHT 32',
         'press X', 'run 60', 'press B', 'run 40', '# scene mash']
    for _ in range(60):
        L += ['hold %s %d' % (r.choice(['UP', 'DOWN', 'LEFT', 'RIGHT']), r.choice([8, 16, 32]))] + ['press A', 'run 30'] * r.choice([1, 3, 6])
        if r.random() < 0.2: L += ['press DOWN', 'run 10', 'press A', 'run 40']
        if r.random() < 0.15: L += ['press B', 'run 20', 'press B', 'run 20']
    return '\n'.join(x for x in L if x) + '\n'

def rooms(recipe, title, start, out, every=16, jobs=2):
    """Runs the room plays; returns the folders of the rooms, whatever became of them."""
    os.makedirs(out, exist_ok=True); rom = json.load(open(recipe))['rom']; py = [sys.executable]
    open(out + '/rooms.txt', 'w').write(steps(title))
    gen5 = open(rom, 'rb').read(14)[12:14] == b'IR'                  # Black, White, Black 2, White 2
    edit = here + ('/savedit5.py' if gen5 else '/savedit.py')
    listing = subprocess.run(py + ([edit, '--list', '--rom=' + rom] if gen5 else [here + '/warps.py', rom]), capture_output=True, text=True, check=True).stdout
    maps = [l.split()[0] for l in listing.split('\n') if len(l.split()) > 1][::every]
    def one(m):
        d = '%s/m%s' % (out, m); st = room_status(d)
        if st == 'not run' or st.startswith('stopped'):
            shutil.rmtree(d, ignore_errors=True); sav = '%s/%s.sav' % (out, m)
            subprocess.run(py + [edit, start, sav, '--door=' + m, '--rom=' + rom], capture_output=True)
            if not os.path.exists(sav): return d, 'no start save'
            subprocess.run(py + [here + '/coverage.py', recipe, out + '/rooms.txt', d, '--save=' + sav], capture_output=True); st = room_status(d)
        print('  room %s: %s' % (m, st), flush=True); return d, st
    with cf.ThreadPoolExecutor(jobs) as x: done = list(x.map(one, maps))
    print('%d of %d rooms ran to the end' % (sum(s == 'ok' for _, s in done), len(done))); return [d for d, _ in done]

if __name__ == '__main__':
    a = sys.argv[1:]; rooms(*[os.path.abspath(x) for x in a[:4]], *[int(x) for x in a[4:6]])
