"""efwords.py EF.stream OUT.kzs: the record stream inside the KZR1 packets, checking packet numbers."""
import struct, sys
d = open(sys.argv[1], 'rb').read(); pos = n = gaps = bad = 0; want = None; out = bytearray(); size = 0
while pos + 2 <= len(d):
    ln, = struct.unpack_from('<H', d, pos); p = d[pos + 2:pos + 2 + ln]; pos += 2 + ln; size += ln
    magic, seq, words = struct.unpack_from('<IHH', p, 0)
    if magic != 0x31525A4B or ln != 8 + 4 * words: bad += 1; continue
    if want is not None and seq != want: gaps += 1
    want = (seq + 1) & 0xFFFF; out += p[8:]; n += 1
open(sys.argv[2], 'wb').write(out)
print('%d packets, %d bytes sent, %d of them records; %d gaps, %d bad' % (n, size, len(out), gaps, bad))
