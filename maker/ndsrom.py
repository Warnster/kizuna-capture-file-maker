"""The parts of a DS game ROM that a card file depends on: the unpacked ARM9 program as the
loader holds it when it checks the file, where each run-time address of it comes from, and the overlays as the game has them
in memory when FS_StartOverlay runs. Written from GBATEK. Used by pack.py and nogamewords.py; reads the ROM, never writes."""
import struct

def kzhash(data, size=None):
    """The hash the loader and overlay.S compute: FNV-1a over the little-endian words, then the length. Changing it changes
    the card file format (kzRedrawFile.h)."""
    size = len(data) if size is None else size
    h = 0x811C9DC5
    for w in struct.unpack_from('<%dI' % (size // 4), data):
        h = ((h ^ w) * 0x01000193) & 0xFFFFFFFF
    return ((h ^ size) * 0x01000193) & 0xFFFFFFFF

def unpack_backward(data):
    """MIi_UncompressBackward on a whole buffer that ends where the packed part ends: LZ read from the end towards the start."""
    head, grow = struct.unpack_from('<2I', data, len(data) - 8)
    out = bytearray(data) + bytearray(grow)
    src, dst, low = len(data) - (head >> 24), len(out), len(data) - (head & 0xFFFFFF)
    while src > low:
        src -= 1; flags = out[src]
        for _ in range(8):
            if src <= low: break
            if flags & 0x80:
                src -= 2; b = out[src + 1] << 8 | out[src]
                n, disp = (b >> 12) + 3, (b & 0xFFF) + 3
                for _ in range(n):
                    dst -= 1; out[dst] = out[dst + disp]
            else:
                src -= 1; dst -= 1; out[dst] = out[src]
            flags = flags << 1 & 0xFF
    return out

class Rom:
    def __init__(self, path):
        r = self.raw = open(path, 'rb').read()
        self.code = struct.unpack_from('<I', r, 0x0C)[0]
        off, self.entry, self.load, size = struct.unpack_from('<4I', r, 0x20)
        a9 = bytearray(r[off:off + size])
        m = a9.find(struct.pack('<2I', 0xDEC00621, 0x2106C0DE))      # module params end with the SDK's magic words
        assert m >= 28, 'no module parameters: not an SDK game'
        self.params = m - 28
        self.alist, self.aend, self.astart, _, _, cend, self.sdk = struct.unpack_from('<7I', a9, self.params)
        if cend:                                                    # as Arm9Patcher: unpack, then mark it unpacked
            a9 = unpack_backward(a9[:cend - self.load]) + a9[cend - self.load:]
            size = cend + struct.unpack_from('<I', r, off + cend - self.load - 4)[0] - self.load
            struct.pack_into('<I', a9, self.params + 20, 0)
        self.arm9 = bytes(a9[:size]); self.size = size
        self.hash = kzhash(self.arm9)
        self.blocks = []                                            # (run-time address, size, offset in arm9)
        at = self.astart - self.load
        stride = 16 if self.sdk >> 24 == 5 else 12                  # TWL SDK (Pokemon Black): address, size, static init, bss size
        for e in range(self.alist, self.aend, stride):              # NTR SDK: address, size, bss size
            addr, n = struct.unpack_from('<2I', self.arm9, e - self.load)
            self.blocks.append((addr, n, at)); at += n
        fat = struct.unpack_from('<I', r, 0x48)[0]
        ovt, ovn = struct.unpack_from('<2I', r, 0x50)
        self.overlays = []                                          # (id, address, bytes as in memory)
        for i in range(ovn // 32):
            oid, addr, rsize, _, _, _, fid, comp = struct.unpack_from('<8I', r, ovt + 32 * i)
            s, e = struct.unpack_from('<2I', r, fat + 8 * fid)
            d = r[s:e]
            if comp >> 24 & 1: d = unpack_backward(d[:comp & 0xFFFFFF])
            self.overlays.append((oid, addr, bytes(d[:rsize])))

    def locate(self, a):
        """Offset in the unpacked ARM9 of the run-time address a (as kzRedraw.cpp's locate), or None: not part of it."""
        for addr, n, at in self.blocks:
            if addr <= a < addr + n: return a - addr + at
        return a - self.load if self.load <= a < self.astart else None

    def read(self, a, size, overlay=None):
        """The game's value of `size` bytes at run-time address a, from the ARM9 or from one overlay (id, address, data)."""
        if overlay is None:
            o = self.locate(a)
            return None if o is None or o + size > self.size else int.from_bytes(self.arm9[o:o + size], 'little')
        _, base, d = overlay
        return int.from_bytes(d[a - base:a - base + size], 'little') if base <= a and a + size <= base + len(d) else None
