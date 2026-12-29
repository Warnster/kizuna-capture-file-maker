#!/usr/bin/env python3
"""lists.py PICO_LOADER/data OUTDIR: Pico Loader's three game lists in the binary form it reads from the card (/_pico).

Pico Loader makes them with its own converter, which needs .NET; this writes the same bytes with Python alone.
  aplist.csv     -> aplist.bin      where the copy protection of a game is
  savelist.csv   -> savelist.bin    what kind of save chip a game has
  patchlist.json -> patchlist.bin   fixes for single games"""
import json, os, re, struct, sys

PROTECT = ('1.06 1.05 1.08 1.10 1.20 1.22 1.23 1.23Z 1.25 1.26 1.27 1.28 2.00 2.01 2.03 2.05 2.00s 2.01s 2.03s 2.05s 1.00_2').split()
SAVES = {'none': 0, 'eeprom': 1, 'flash': 2, 'nand': 3}

def code(s): return struct.unpack('<I', s.encode('ascii'))[0]

def rows(path):
    """The rows of a CSV file as dictionaries; its first line names the columns."""
    lines = [l.strip() for l in open(path, encoding='utf-8-sig') if l.strip()]
    head = lines[0].split(';')
    return [dict(zip(head, (c.strip() for c in l.split(';')))) for l in lines[1:]]

def aplist(path):
    out = []
    for r in rows(path):
        kind = int(r['gameVersion']) | PROTECT.index(r['dsprotVersion']) << 5 | int(r['dsprotFuncMask'], 2) << 10
        places = [int(r['regularOvlId']) & 0xFFFF, int(r['sOvlId']) & 0xFFFF]
        out.append((code(r['gameCode']), int(r['gameVersion']), kind, places, int(r['regularOffset'], 16), int(r['sOffset'], 16)))
    out.sort(key=lambda e: e[:2])
    return b''.join(struct.pack('<IH2H', c, k, *p) + a.to_bytes(3, 'little') + b.to_bytes(3, 'little') for c, _, k, p, a, b in out)

def savelist(path):
    out = []
    for r in rows(path):
        size = int(r['saveSize'], 16)
        assert size & (size - 1) == 0, 'save size of %s is not a power of two' % r['gameCode']
        out.append((code(r['gameCode']), SAVES[r['saveType'].lower()], size.bit_length() - 1 if size else 0))
    return b''.join(struct.pack('<IBBH', c, t, s, 0) for c, t, s in sorted(out, key=lambda e: e[0]))

def patchlist(path):
    text = re.sub(r'("(?:[^"\\]|\\.)*")|//[^\n]*', lambda m: m[1] or '', open(path, encoding='utf-8-sig').read())      # JSON with // comments
    text = re.sub(r',(\s*[\]}])', r'\1', text)                                                                       # and commas after the last item
    games = sorted(json.loads(text), key=lambda g: (code(g['gameCode']), g['gameVersion']))
    table = b''; body = b''; start = 4 + 8 * len(games)
    for g in games:
        e = b''
        for p in g['patches']:
            if p['type'].lower() == 'replace':
                d = bytes.fromhex(p['data']); e += struct.pack('<BBHI', 0, 0, len(d), int(p['address'], 16)) + d + bytes(-len(d) % 4)
            else:
                a = [int(x, 16) for x in p['addresses']]; e += struct.pack('<BBH%dI' % len(a), 1, 0, len(a), *a)
        table += struct.pack('<2I', code(g['gameCode']), (start + len(body)) << 8 | g['gameVersion'])
        body += struct.pack('<2H', 4 + len(e), len(g['patches'])) + e
    return struct.pack('<I', len(games)) + table + body

if __name__ == '__main__':
    data, out = sys.argv[1:3]; os.makedirs(out, exist_ok=True)
    for name, src, make in (('aplist', 'aplist.csv', aplist), ('savelist', 'savelist.csv', savelist), ('patchlist', 'patchlist.json', patchlist)):
        open('%s/%s.bin' % (out, name), 'wb').write(make('%s/%s' % (data, src)))
