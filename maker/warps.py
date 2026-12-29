#!/usr/bin/env python3
"""warps.py GAME.nds [MAP ...]: where the doors are, so savedit.py can start the player in any room.

Reads the user's own ROM: the file system (GBATEK "DS Cartridge NitroROM and NitroARC File Systems"), the map headers in the
main program and each map's event file, and prints per map: header index, event file, warps (x, y, destination map, its
warp). Prints nothing of the game's own; the numbers are only used to write a save for the emulator. Gen 4 (DP, Pt, HGSS)."""
import struct, sys

def nitro_files(rom):
    """{path: bytes} for every file in the ROM's file system."""
    fnt_o, fnt_n, fat_o, fat_n = struct.unpack_from('<4I', rom, 0x40)
    fat = [struct.unpack_from('<2I', rom, fat_o + 8 * i) for i in range(fat_n // 8)]
    out = {}
    def walk(did, path):
        off, first, _ = struct.unpack_from('<IHH', rom, fnt_o + 8 * (did & 0xFFF))
        p = fnt_o + off; fid = first
        while True:
            t = rom[p]; p += 1
            if t == 0: break
            n = t & 0x7F; name = rom[p:p + n].decode('latin-1'); p += n
            if t & 0x80:
                sub, = struct.unpack_from('<H', rom, p); p += 2; walk(sub, path + name + '/')
            else:
                a, b = fat[fid]; out[path + name] = rom[a:b]; fid += 1
    walk(0xF000, '')
    return out

def narc(data):
    """Members of a NARC archive, in order."""
    assert data[:4] == b'NARC'
    p = struct.unpack_from('<H', data, 12)[0]
    assert data[p:p + 4] == b'BTAF'; n = struct.unpack_from('<H', data, p + 8)[0]
    ents = [struct.unpack_from('<2I', data, p + 12 + 8 * i) for i in range(n)]
    p += struct.unpack_from('<I', data, p + 4)[0]
    assert data[p:p + 4] == b'BTNF'; p += struct.unpack_from('<I', data, p + 4)[0]
    assert data[p:p + 4] == b'GMIF'; img = p + 8
    return [data[img + a:img + b] for a, b in ents]

EVENTS = ('fielddata/eventdata/zone_event_release.narc', 'fielddata/eventdata/zone_event.narc', 'a/0/3/2')

def events(ev):
    """Warps of one event file: [(x, y, dest map, dest warp)]. Layout: bg events (20 bytes), objects (32), warps (12), triggers."""
    p = 0; nbg, = struct.unpack_from('<I', ev, p); p += 4 + 20 * nbg
    nob, = struct.unpack_from('<I', ev, p); p += 4 + 32 * nob
    nw, = struct.unpack_from('<I', ev, p); p += 4
    return [struct.unpack_from('<4H', ev, p + 12 * i) for i in range(nw)]

def headers(arm9, ev):
    """The map header table: 24-byte entries, one u16 of which names the map's event file. Picked by the doors: a warp to
    map B's warp k should find there a warp back to the map it came from. Returns [event file per map]."""
    W = [events(e) for e in ev]; nev = len(ev); best = (-1, None)
    for f in range(0, 24, 2):
        for start in range(0, len(arm9) - 24 * 64, 4):
            n = 0
            while start + 24 * (n + 1) <= len(arm9) and struct.unpack_from('<H', arm9, start + 24 * n + f)[0] < nev: n += 1
            if n < 64: continue
            hd = [struct.unpack_from('<H', arm9, start + 24 * i + f)[0] for i in range(n)]
            if len(set(hd)) < n // 2: continue
            score = 0
            for m in range(n):
                for x, y, dm, dw in W[hd[m]]:
                    if dm < n and dw < len(W[hd[dm]]) and W[hd[dm]][dw][2] == m: score += 1
            if score > best[0]: best = (score, hd)
    return best[1]

def load(path):
    rom = open(path, 'rb').read()
    a9o, _, _, a9n = struct.unpack_from('<4I', rom, 0x20)
    sys.path.insert(0, __import__('os').path.dirname(__file__)); import ndsrom
    arm9 = rom[a9o:a9o + a9n]
    try: arm9 = ndsrom.unpack_backward(arm9)
    except Exception: pass
    files = nitro_files(rom)
    ev = next(narc(files[k]) for k in EVENTS if k in files)
    hd = headers(arm9, ev)
    return {m: events(ev[e]) for m, e in enumerate(hd)}

def main():
    W = load(sys.argv[1]); want = [int(x) for x in sys.argv[2:]] or sorted(W)
    for m in want:
        print(m, ' '.join('(%d,%d)->%d.%d' % w for w in W.get(m, [])))

if __name__ == '__main__':
    main()
