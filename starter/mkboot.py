#!/usr/bin/env python3
"""mkboot.py LOADER_DIR GAME_PATH OUT.nds: a small program that starts the loader in the emulator, as Pico Launcher does on a
DSpico. LOADER_DIR holds picoLoader9.bin and picoLoader7.bin; GAME_PATH is the game on the card, such as /games/game.nds.
For the emulator only: it holds no console maker's logo, so a real console does not start it."""
import binascii, os, struct, subprocess, sys, tempfile
loader, game, out = sys.argv[1:4]; here = os.path.dirname(os.path.abspath(__file__)); b = {}
with tempfile.TemporaryDirectory() as t:
    for n, base in (('9', 0x02000800), ('7', 0x02380000)):
        subprocess.run(['arm-none-eabi-gcc', '-march=armv%s' % ('5te' if n == '9' else '4t'), '-nostdlib', '-DARM' + n, '-DGAME="%s"' % game,
            '-DLOADER9="%s/picoLoader9.bin"' % os.path.abspath(loader), '-DLOADER7="%s/picoLoader7.bin"' % os.path.abspath(loader),
            '-Wl,-Ttext=%#x' % base, here + '/boot.S', '-o', t + '/e'], check=True, stderr=subprocess.DEVNULL)
        subprocess.run(['arm-none-eabi-objcopy', '-O', 'binary', '-j', '.text', t + '/e', t + '/b'], check=True); b[n] = open(t + '/b', 'rb').read()
b['9'] = b'\0' * 0x800 + b['9']                             # the secure area: destroyed at start, as on a console
off7 = (0x4000 + len(b['9']) + 511) & ~511; end = (off7 + len(b['7']) + 511) & ~511
h = bytearray(0x4000)
h[0:0x12] = b'KZ STARTER\0\0####\0\0'; h[0x12] = 2; h[0x14] = 1        # runs on a DS and on a DSi
struct.pack_into('<8I', h, 0x20, 0x4000, 0x02000800, 0x02000000, len(b['9']), off7, 0x02380000, 0x02380000, len(b['7']))
struct.pack_into('<2I', h, 0x80, end, 0x4000)
# a DSi's extra memory (NWRAM) at start: all of it switched on, one part per processor, as homebrew usually asks for (GBATEK)
h[0x180:0x198] = bytes([0x81, 0x85, 0x89, 0x8D] + [0x80, 0x84, 0x88, 0x8C, 0x90, 0x94, 0x98, 0x9C] * 2 + [0] * 4)
struct.pack_into('<7I', h, 0x198, 0x07C03740, 0x07403700, 0x00403000, 0x07C03740, 0x07403700, 0x0300000F, 0)
struct.pack_into('<4I', h, 0x1B0, 0xFFFFFFFF, 0x138, 0x80040407, 0x01000000)
struct.pack_into('<8I', h, 0x1C0, end, 0, 0x02400000, 0, end, 0x02FFDC00, 0x02E80000, 0)
struct.pack_into('<H', h, 0x15E, binascii.crc_hqx(bytes(h[:0x15E]), 0xFFFF))
f = h + b['9']; f += b'\0' * (off7 - len(f)) + b['7']; f += b'\0' * (end - len(f)); open(out, 'wb').write(f)
