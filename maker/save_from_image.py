"""save_from_image.py SD.img... : takes the game's save (/games/*.sav) out of the emulator's SD images and prints its size and hash.
Compare with a run of the stock loader: a 256-byte block that is all FF only with the sender on was never written."""
import sys,hashlib,struct
for n in sys.argv[1:]:
    f=open(n,'rb'); b=f.read(512); off=0 if b[0] in(0xEB,0xE9) else struct.unpack_from('<I',b,454)[0]*512
    f.seek(off); b=f.read(512); bps,spc,res,nf=struct.unpack_from('<HBHB',b,11); rde,=struct.unpack_from('<H',b,17); fz=struct.unpack_from('<H',b,22)[0] or struct.unpack_from('<I',b,36)[0]
    root=off+(res+nf*fz)*bps; data=root+rde*32; f32=rde==0; f.seek(off+res*bps); FAT=f.read(fz*bps)
    def nxt(c): return struct.unpack_from('<I',FAT,4*c)[0]&0xFFFFFFF if f32 else struct.unpack_from('<H',FAT,2*c)[0]
    def chain(c):
        o=b''
        while 2<=c<(0xFFFFFF8 if f32 else 0xFFF8): f.seek(data+(c-2)*spc*bps); o+=f.read(spc*bps); c=nxt(c)
        return o
    def ls(d): return [(d[i:i+11],struct.unpack_from('<H',d,i+26)[0]|struct.unpack_from('<H',d,i+20)[0]<<16,struct.unpack_from('<I',d,i+28)[0]) for i in range(0,len(d),32) if d[i] not in(0,0xE5) and d[i+11]!=15]
    if f32: r=chain(struct.unpack_from('<I',b,44)[0])
    else: f.seek(root); r=f.read(rde*32)
    g=[e for e in ls(r) if e[0].startswith(b'GAMES')][0]; s=[e for e in ls(chain(g[1])) if e[0].endswith(b'SAV')]
    print(n,'saves:',[(e[2],hashlib.md5(chain(e[1])[:e[2]]).hexdigest()[:8],sum(x!=255 for x in chain(e[1])[:e[2]])) for e in s])
    if s: open(n.replace('.img','.sav'),'wb').write(chain(s[0][1])[:s[0][2]])
