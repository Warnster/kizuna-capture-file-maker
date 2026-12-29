"""Where setup.sh puts what it builds, and how the tools run the emulator. Every run has its own folder and is started inside
it with short names, so a folder name with spaces does no harm."""
import os, shutil, struct, subprocess
here = os.path.dirname(os.path.abspath(__file__)); root = os.path.dirname(here)
BUILD = os.environ.get('KZ_BUILD', root + '/build')
KZRUN, KZVIEW, START, PICO = BUILD + '/kzrun', BUILD + '/kzview', BUILD + '/start.nds', BUILD + '/pico'
CRASH = ('data abort', 'prefetch abort', 'undefined ARM', 'undefined THUMB')

def entry(rom):
    """Where the game's ARM9 program starts: the emulator runs until the loader has jumped there."""
    with open(rom, 'rb') as f: return struct.unpack('<I', f.read(0x28)[0x24:])[0]

def card(out, rom, save=None, code=None, kzr=None):
    """OUT/sd: the SD card of the emulated DSpico, with the loader, the game, its save and, if given, its capture file."""
    shutil.rmtree(out + '/sd', ignore_errors=True); os.makedirs(out + '/sd/games')
    shutil.copytree(PICO, out + '/sd/_pico'); shutil.copy(START, out + '/start.nds')
    os.symlink(os.path.abspath(rom), out + '/sd/games/game.nds')
    if save: shutil.copy(save, out + '/sd/games/game.sav')
    if kzr: os.makedirs(out + '/sd/_pico/redraw'); shutil.copy(kzr, out + '/sd/_pico/redraw/%s.kzr' % code)

def run(out, lines, env=None):
    """Runs the commands in OUT; everything the emulator prints goes to OUT/log.txt, and is returned."""
    open(out + '/run.txt', 'w').write('\n'.join(lines) + '\n')
    with open(out + '/log.txt', 'w') as log:
        r = subprocess.run([KZRUN, 'run.txt'], cwd=out, stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, **(env or {})))
        if r.returncode: log.write('emulator stopped with code %d\n' % r.returncode)
    if os.path.exists(out + '/sd.img.idx'): os.remove(out + '/sd.img.idx')
    return open(out + '/log.txt', errors='replace').read()
