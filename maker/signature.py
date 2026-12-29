"""Finds a known routine in memory without holding its instructions: a signature is the top byte of each instruction ("shape",
in hex, ".." for an instruction that may differ) and a hash of the whole instructions. size: 4 for ARM, 2 for Thumb."""
import hashlib, re, struct

def make(words, size=4):
    """(shape, digest) of a list of instructions, None for one that may differ."""
    top = 8 * (size - 1)
    return ''.join('..' if w is None else '%02X' % (w >> top) for w in words), digest(words, size)

def digest(words, size):
    return hashlib.blake2b(struct.pack('<%d%s' % (len(words), 'I' if size == 4 else 'H'), *[w or 0 for w in words]), digest_size=10).hexdigest()

def at(mem, offset, shape, want, size=4):
    """Is the routine at this offset of mem?"""
    kinds = [shape[k:k + 2] for k in range(0, len(shape), 2)]
    if offset < 0 or offset + size * len(kinds) > len(mem): return False
    w = struct.unpack_from('<%d%s' % (len(kinds), 'I' if size == 4 else 'H'), mem, offset); top = 8 * (size - 1)
    if any(k != '..' and x >> top != int(k, 16) for x, k in zip(w, kinds)): return False
    return digest([None if k == '..' else x for x, k in zip(w, kinds)], size) == want

def find(mem, shape, want, size=4):
    """Offsets of the routine in mem."""
    tops = mem[size - 1::size]
    pat = b''.join(b'.' if shape[k:k + 2] == '..' else re.escape(bytes.fromhex(shape[k:k + 2])) for k in range(0, len(shape), 2))
    return [size * m.start() for m in re.finditer(b'(?=' + pat + b')', tops, re.S) if at(mem, size * m.start(), shape, want, size)]

# The SDK's OS_Halt: waits for an interrupt, then returns
HALT = ('E3EEE1', 'e26bcc2e6251a18a5ef7')
