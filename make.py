#!/usr/bin/env python3
"""make.py GAME.nds [SAVE.sav] [options]: makes a Kizuna capture file for your own copy of a DS game.

  --check           afterwards, play the game with the file in the emulator and compare the pictures
  --move            put the player in the place the button presses are written for (in a copy: your save is not changed)
  --rooms           also play in 20 to 30 other rooms of the game: slower, finds a little more
  --jobs=N          emulators at the same time (default 2)
  --out=FOLDER      where to work (default: work/ and the game's code)
  --play=FILE       your own button presses, for a game this tool does not know (see README.md)
  --pack=SCENE      with --play: the scene in which you walk around (default: the one named "overworld")
  --direct          with --play: start the game without the loader

The file is FOLDER/CODE.kzr. Everything else in FOLDER is part of your game (memory, pictures, your save): never share it."""
import json, os, re, shutil, struct, subprocess, sys, time
root = os.path.dirname(os.path.abspath(__file__)); T = root + '/maker'; sys.path.insert(0, T)
import emulator, signature
from coverage import room_status

# The games this tool knows, by the first three letters of the game code. place: map (or zone), x, y, and the way the player
# looks; direct: made without the loader, which does not change the code of these games.
ENGINES = {
    'dp':   {'codes': ('ADA', 'APA'), 'games': 'Diamond and Pearl', 'place': (342, 117, 853, 3), 'where': 'on Route 201, next to the tall grass near Twinleaf Town,', 'direct': True},
    'pt':   {'codes': ('CPU',), 'games': 'Platinum', 'place': (311, 47, 48, 3), 'where': 'at Lake Verity, just below the tall grass,', 'direct': True},
    'hgss': {'codes': ('IPK', 'IPG'), 'games': 'HeartGold and SoulSilver', 'place': (35, 537, 277, 1), 'where': 'on Route 29, at the edge of the tall grass,'},
    'bw':   {'codes': ('IRB', 'IRA'), 'games': 'Black and White', 'place': (389, 783, 750, 0), 'where': 'outside in Nuvema Town'},
    'b2w2': {'codes': ('IRE', 'IRD'), 'games': 'Black 2 and White 2', 'place': (435, 9, 16, 0), 'where': 'in the Pokemon Center of Aspertia City, the first town,'},
}

def stop(text): sys.exit('make.py: ' + text)

def tool(name, *args, log=None):
    """Runs one of the tools; its output, or the end of its log and a stop if it failed."""
    r = subprocess.run([sys.executable, '%s/%s.py' % (T, name)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if log: open(log, 'w').write(r.stdout)
    if r.returncode: stop('%s failed:\n%s' % (name, r.stdout[-2500:]))
    return r.stdout

def link_rom(src, dst):
    """The game under a plain name: a link, or for a file over 256 MB a copy of the part the game uses."""
    if os.path.lexists(dst): os.remove(dst)
    if os.path.getsize(src) <= 256 << 20: os.symlink(os.path.abspath(src), dst); return
    h = open(src, 'rb').read(0x220); left = struct.unpack_from('<I', h, 0x210)[0] if h[0x12] & 2 else struct.unpack_from('<I', h, 0x80)[0]
    with open(src, 'rb') as f, open(dst, 'wb') as o:
        while left:
            b = f.read(min(left, 1 << 24))
            if not b: break
            o.write(b); left -= len(b)

def place_of(save, engine):
    """(map, x, y) where the player stands, or None if this is not a save of these games."""
    gen5 = engine in ('bw', 'b2w2')
    r = subprocess.run([sys.executable, T + ('/savedit5.py' if gen5 else '/savedit.py'), '--info', save], capture_output=True, text=True)
    m = re.search(r'copy %s: zone (\d+) tile (\d+),(\d+)' % ('24000' if engine == 'bw' else '26000'), r.stdout) if gen5 else re.search(r'^%s,.*: map (\d+) warp -?\d+ x (\d+) y (\d+)' % engine, r.stdout)
    return tuple(map(int, m.groups())) if m else None

def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = dict((a[2:].split('=', 1) + [''])[:2] for a in sys.argv[1:] if a.startswith('--'))
    known = {'check', 'move', 'rooms', 'jobs', 'out', 'play', 'pack', 'direct'}
    if not 1 <= len(args) <= 2 or set(opt) - known: print(__doc__); sys.exit(2)
    rom = args[0]; save = args[1] if len(args) > 1 else None; jobs = int(opt.get('jobs') or 2)
    for f in args:
        if not os.path.isfile(f): stop('there is no file %s' % f)
    head = open(rom, 'rb').read(0x200); code = head[12:16].decode('ascii', 'replace')
    if len(head) < 0x200 or not re.fullmatch('[A-Z0-9]{4}', code): stop('%s is not a DS game' % rom)
    engine = next((k for k, e in ENGINES.items() if code[:3] in e['codes']), None); E = ENGINES.get(engine, {})
    if not engine and 'play' not in opt:
        stop('%s is not one of the games this tool knows (the nine Pokemon DS games from Diamond to White 2).\n'
             'For another game, write your own button presses and give them with --play: see "Other games" in README.md.' % code)
    direct = 'direct' in opt or ('play' not in opt and E.get('direct', False))
    if not os.path.exists(emulator.KZRUN): stop('nothing is built yet: run ./setup.sh first')
    if not (direct and 'check' not in opt) and not os.path.exists(emulator.START):
        stop('this needs the loader, which setup.sh could not build: see "What you need" in README.md')
    out = os.path.abspath(opt.get('out') or root + '/work/' + code); os.makedirs(out, exist_ok=True); began = time.time()

    print('1. %s (%s)' % (code, E.get('games', 'a game this tool does not know: experimental')), flush=True)
    link_rom(rom, out + '/game.nds'); start = out + '/start.sav'
    if os.path.exists(start): os.remove(start)
    if save: shutil.copy(save, start)
    elif engine: stop('give a save too: the player must stand %s' % E['where'])
    if engine:
        gen5 = engine in ('bw', 'b2w2'); at = place_of(start, engine); m, x, y, way = E['place']
        if not at: stop('this is not a save of Pokemon %s that this tool can read.\nIt must be a plain save (512 KB), as a flashcart writes it.' % E['games'])
        if 'move' in opt:
            os.rename(start, out + '/yours.sav')
            tool(*(['savedit5', out + '/yours.sav', start, '--zone=%d' % m] if gen5 else ['savedit', out + '/yours.sav', start, '--map=%d' % m, '--dir=%d' % way]), '--x=%d' % x, '--y=%d' % y)
        elif at[0] != m and 'play' not in opt:
            stop('the player does not stand in the right place (map %d, not %d). Stand %s and save,\nor add --move to put the player there in a copy of your save.' % (at[0], m, E['where']))
    R = {'code': code, 'rom': out + '/game.nds', 'save': start if save else None, 'start': 'direct' if direct else 'loader', 'scenes': [], 'gen_env': {'VERIFY_EVERY': '8'}}
    recipe = out + '/recipe.json'; json.dump(R, open(recipe, 'w'), indent=1)

    play = os.path.abspath(opt['play']) if 'play' in opt else '%s/plays/%s-scenes.txt' % (T, engine)
    print('2. playing the game and listing what draws', flush=True)
    scenes = out + '/scenes'; shutil.rmtree(scenes, ignore_errors=True); tool('coverage', recipe, play, scenes, log=out + '/scenes.log')
    st = room_status(scenes)
    if st != 'ok': stop('the game did not run to the end: %s. See %s/log.txt and the pictures next to it.' % (st, scenes))
    growth = json.load(open(scenes + '/growth.json'))['scenes']; names = [g['scene'] for g in growth]; pack = opt.get('pack') or 'overworld'
    if pack not in names: stop('no scene named "%s" in the button presses: name the one in which you walk around with --pack' % pack)
    R['scenes'] = [['%s/%s.ram' % (scenes, n), '%s/%s.itcm' % (scenes, n), None] for n in names]; R['pack_scene'] = names.index(pack)
    halt = signature.find(open('%s/%s.ram' % (scenes, pack), 'rb').read(), *signature.HALT)
    if not halt: stop('the game waits for the screen in a way this tool does not know')
    R['halt'] = '%08X' % (0x02000000 + halt[0]); R['writers'] = scenes + '/play.writers'; R['targets'] = scenes + '/play.trace'
    json.dump(R, open(recipe, 'w'), indent=1)
    print('   %d scenes, %d places in the game that draw. Look at the pictures in %s:' % (len(names), growth[-1]['total'], scenes))
    print('   each should show the screen it is named after.')
    flat = [g['scene'] for g in growth[1:] if not g['new'] and g['scene'] not in (pack, 'walk')]
    if flat: print('   Nothing new was drawn in: %s. The button presses may not have reached that screen.' % ', '.join(flat))
    if 'rooms' in opt:
        if not engine: stop('--rooms works only for the games this tool knows')
        print('   more rooms (about 15 minutes with 2 emulators, less with more: --jobs=N)', flush=True); import rooms
        dirs = rooms.rooms(recipe, '%s/plays/%s-title.txt' % (T, engine), start, out + '/rooms', 16, jobs)
        more = out + '/recipe-rooms.json'; print('  ' + tool('addplays', recipe, more, *dirs).strip().replace('\n', '\n  ')); recipe = more

    print('3. building the file', flush=True)
    tool('build', recipe, out + '/build', log=out + '/build.log'); kzr = '%s/%s.kzr' % (out, code); shutil.copy('%s/build/%s.kzr' % (out, code), kzr)
    info = json.load(open(out + '/build/build.json'))
    print('   %s\n   sha256 %s\n   %s' % (kzr, info['sha256'], info.get('nogamewords', '')))
    if 'check' in opt:
        print('4. checking it in the emulator', flush=True)
        r = subprocess.run([sys.executable, T + '/proof.py', recipe, out + '/build', play, out + '/check'], capture_output=True, text=True)
        print('   ' + (r.stdout + r.stderr[-1500:]).strip().replace('\n', '\n   '))
        if r.returncode: stop('the check failed: do not use this file. See %s/check' % out)
    else: print('4. not checked. --check plays the game with the file in the emulator first.')
    print('Done in %.1f minutes. Put %s.kzr in the folder /_pico/redraw on the SD card.' % ((time.time() - began) / 60, code))

if __name__ == '__main__':
    main()
