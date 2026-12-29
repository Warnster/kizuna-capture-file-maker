// kzview: draws both screens from what the sender in a capture file sent, and compares them with the game's own pictures.
// It is an emulation of the DS's graphics hardware only: a melonDS console whose two processors are parked and never run
// game code. Nothing but the stream goes in.
//
//   kzview STREAM OUTPREFIX [PICTURES] [--png N] [--at F,F,...] [--video] [--sbs]
//
// STREAM: from efwords.py. With PICTURES (written by kzrun's "pictures"), every drawn frame is compared with the game's own
// and the results go to OUTPREFIX.csv; --png N saves a side-by-side picture every N frames, --at the named frames;
// --video writes OUTPREFIX.mp4 of the drawing, --sbs OUTPREFIX-side-by-side.mp4 (game | drawing | differences in red).
// Both need ffmpeg. The pictures show the game: they are for you alone.
// Copyright 2026 Kizuna. GPL-3.0-or-later (it is linked with melonDS).
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <set>
#include <string>
#include <vector>
#include <algorithm>
#include <zlib.h>
#include "NDS.h"
#include "GPU.h"
#include "GPU_Soft.h"
#include "SPI_Firmware.h"
#include "png.h"
using namespace melonDS;
namespace melonDS { extern GPU3D* g_KzGxNoRun; extern void (*g_KzLineHook)(GPU*, u32); }

struct Ev { u32 addr, val; u8 size; };
static NDS* ds = nullptr;
static std::deque<Ev> q;
static std::map<u32, std::vector<u32>> lists;
static unsigned long long nCatchUp = 0, nMissingList = 0, nBad = 0, nDma = 0, nIgnored = 0;

static bool Is3D(u32 a) { return (a >= 0x04000060 && a < 0x04000064) || (a >= 0x04000320 && a < 0x040006A4); }
static bool IsDisplayReg(u32 a)
{
    u32 o = a & 0x1FFF;
    if (o < 0x70 && !(o >= 4 && o < 6) && !(o >= 0x60 && o < 0x64)) return true;      // both engines' display registers, and the line counter
    if (o >= 0x1000 && o < 0x1070 && !(o >= 0x1004 && o < 0x1008)) return true;
    if (o >= 0x240 && o < 0x24A && o != 0x247) return true;                         // video memory bank control
    return o == 0x304 || o == 0x305;                                                // power control
}
static void Write(u32 a, u32 v, int size)
{
    if (size == 4) ds->ARM9Write32(a, v); else if (size == 2) ds->ARM9Write16(a, (u16)v); else ds->ARM9Write8(a, (u8)v);
}
static void Pump()
{
    auto& g = ds->GPU.GPU3D;
    for (;;)
    {
        while (!g.CmdPIPE.IsEmpty() && !g.FlushRequest) g.ExecuteCommand();
        if (q.empty() || g.FlushRequest || !g.CmdPIPE.IsEmpty()) break;
        Ev e = q.front(); q.pop_front();
        if (e.size == 4) g.Write32(e.addr, e.val); else if (e.size == 2) g.Write16(e.addr, (u16)e.val); else g.Write8(e.addr, (u8)e.val);
    }
}
// What the sender knows we have (kzr.c: dictat, hash2): 3D port writes and 256-byte pieces of pictures, each at the place
// its contents give. Before anything is kept, a place that suits the value 0 stands for a 0 written to that port.
struct Port { u32 port, val; };
static u32 PortAt(const Port& w) { u32 x = w.val + (w.val << 5); x += x >> 17 | x << 15; x += x << 9; return x >> 20 ^ w.port << 5; }
static std::vector<Port> ports = [] { std::vector<Port> v(4096); for (u32 i = 0; i < 4096; i++) v[i] = { i >> 5, 0 }; return v; }();
static std::vector<std::vector<u32>> pieces(4096, std::vector<u32>(64));
static void Keep(const u8* d)
{
    u32 w[64], a = 64, b = 0; memcpy(w, d, 256);
    for (u32 x : w) { a = x + (a << 1 | a >> 31); b += a; }
    pieces[(b * 0x85EBCA6Bu) >> 20].assign(w, w + 64);
}
// Writes the game made while its picture was being drawn wait here until the replay reaches the same line.
struct LineOp { u32 line; u8 kind; u32 a, b, c; std::vector<u32> data; };      // kind 0 register, 1 memory copy, 2 memory fill
static std::vector<LineOp> lineQ; static size_t lineNext = 0; static const int lineDelta = 1;
static unsigned long long nLineOps = 0;
static void Apply(const LineOp& o)
{
    if (o.kind == 0) Write(o.a, o.b, (int)o.c);
    else if (o.kind == 1) { for (u32 off = 0; off + 1 < o.c; off += 2) { u32 w = o.data[off >> 2]; ds->ARM9Write16(o.a + off, (u16)((off & 2) ? (w >> 16) : w)); } }
    else { u32 unit = o.data[0]; for (u32 off = 0; off < o.c; off += unit) { if (unit == 4) ds->ARM9Write32(o.a + off, o.b); else ds->ARM9Write16(o.a + off, (u16)o.b); } }
}
static void LineHook(GPU* g, u32 line)
{
    if (g != &ds->GPU) return;
    while (lineNext < lineQ.size() && (int)lineQ[lineNext].line + lineDelta <= (int)line) Apply(lineQ[lineNext++]);
}

int main(int argc, char** argv)
{
    if (argc < 3) { fprintf(stderr, "usage: kzview STREAM OUTPREFIX [PICTURES] [--png N] [--at F,F] [--video] [--sbs]\n"); return 1; }
    std::string streamPath = argv[1], out = argv[2], framesPath; int pngEvery = 0; bool video = false, sbs = false; std::set<u32> pngAt;
    for (int i = 3; i < argc; i++)
    {
        std::string s = argv[i];
        if (s == "--png" && i + 1 < argc) pngEvery = atoi(argv[++i]);
        else if (s == "--at" && i + 1 < argc) { std::string l = argv[++i]; size_t p0 = 0; while (p0 < l.size()) { size_t c = l.find(',', p0); pngAt.insert((u32)atoi(l.substr(p0, c - p0).c_str())); if (c == std::string::npos) break; p0 = c + 1; } }
        else if (s == "--video") video = true;
        else if (s == "--sbs") sbs = true;
        else framesPath = s;
    }
    std::vector<u32> st;
    {
        FILE* sf = fopen(streamPath.c_str(), "rb"); if (!sf) { fprintf(stderr, "cannot read %s\n", streamPath.c_str()); return 1; }
        fseek(sf, 0, SEEK_END); long sl = ftell(sf); fseek(sf, 0, SEEK_SET);
        st.resize(sl / 4); if (fread(st.data(), 4, st.size(), sf) != st.size()) return 1; fclose(sf);
    }
    FILE* gf = framesPath.empty() ? nullptr : fopen(framesPath.c_str(), "rb");
    // the game's pictures, indexed by the sender's frame count at the time
    std::map<u32, long> gameAt;
    if (gf)
    {
        u8 hdr[28]; long pos = 0;
        while (fseek(gf, pos, SEEK_SET) == 0 && fread(hdr, 1, 28, gf) == 28)
        { u32 fc, cl; memcpy(&fc, hdr, 4); memcpy(&cl, hdr + 24, 4); if (!gameAt.count(fc)) gameAt[fc] = pos; pos += 28 + cl; }
    }

    NDSArgs args {}; args.Firmware = Firmware(0); args.JIT = std::nullopt;
    ds = new NDS(std::move(args), nullptr);
    ds->SetRenderer(std::make_unique<SoftRenderer>(*ds));
    ds->Reset(); ds->Start();
    ds->ARM9Write32(0x02000000, 0xEAFFFFFE);                     // both processors parked in "b ."
    ds->ARM9.JumpTo(0x02000000); ds->ARM7.JumpTo(0x02000000);
    ds->IME[0] = ds->IME[1] = 0;
    melonDS::g_KzGxNoRun = &ds->GPU.GPU3D;                       // the 3D engine only moves when we feed it

    FILE* csv = fopen((out + ".csv").c_str(), "w");
    if (csv) fprintf(csv, "frame,top_diff,bottom_diff,top_prev,bottom_prev,top_next,bottom_next,stream_bytes_so_far\n");
    FILE* vid = nullptr; FILE* sv = nullptr;
    if (sbs)      // side by side: the game's own picture | the reconstruction | differences in red, 2x, 60 frames a second
    {
        std::string cmd = "ffmpeg -loglevel error -y -f rawvideo -pix_fmt rgb24 -s 768x384 -r 59.8261 -i - -vf scale=1536:768:flags=neighbor -c:v libx264 -crf 20 -preset fast -pix_fmt yuv420p '" + out + "-side-by-side.mp4'";
        sv = popen(cmd.c_str(), "w");
    }
    if (video)
    {
        std::string cmd = "ffmpeg -loglevel error -y -f rawvideo -pix_fmt rgb24 -s 256x384 -r 59.8261 -i - -vf scale=512:768:flags=neighbor -c:v libx264 -crf 18 -pix_fmt yuv420p '" + out + ".mp4'";
        vid = popen(cmd.c_str(), "w");
    }
    std::vector<u32> ref(256 * 384), refP(256 * 384), refN(256 * 384), rep(256 * 384);
    u32 frames = 0, exactTop = 0, exactBot = 0, compared = 0, bestOff[3] = {0, 0, 0};
    std::vector<u32> wrongT, wrongB;
    auto load = [&](u32 fc, std::vector<u32>& buf) -> bool {
        auto it = gameAt.find(fc); if (it == gameAt.end()) return false;
        u32 cl; fseek(gf, it->second + 24, SEEK_SET); if (fread(&cl, 4, 1, gf) != 1) return false;
        std::vector<u8> c(cl); if (fread(c.data(), 1, cl, gf) != cl) return false;
        uLongf dl = 4 * 256 * 384; return uncompress((Bytef*)buf.data(), &dl, c.data(), cl) == Z_OK && dl == 4 * 256 * 384; };
    auto diff = [&](const std::vector<u32>& a, const std::vector<u32>& b, u32 d[2]) {
        d[0] = d[1] = 0; for (int i = 0; i < 256 * 384; i++) if ((a[i] & 0xFFFFFF) != (b[i] & 0xFFFFFF)) d[i >= 49152]++; };

    melonDS::g_KzLineHook = LineHook;
    u32 curV = 0xFFFF; u32 curEarly = 0;
    struct Group { std::deque<Ev> q3d; std::vector<LineOp> vis, vbl, pre, rows; u32 fc = 0; bool complete = false; };
    Group cur, prev; bool havePrev = false;
    size_t i = 0;
    for (;;)
    {
        if (i >= st.size()) break;
        u32 h = st[i], k = h >> 24, need = 1;
        if (k == 0x4C) need = 2 + (h & 0xFFFF); else if (k == 0x52) need = 2; else if (k == 0x43) need = 1 + (h & 0xFFFF);
        else if (k == 0x4A || k == 0x4B) need = 1; else if (k == 0x4E || k == 0x42) need = 2;
        else if (k == 0x57) need = 2; else if (k == 0x4D || k == 0x51) need = 2 + (((h & 0xFFFF) + 3) >> 2); else if (k == 0x50) need = 4;
        else if (k == 0x46) need = 2; else if (k == 0x44) need = 4; else if (k == 0x48) need = 3 + (h & 0xFFFF); else if (k == 0x56) need = 1;
        else { nBad++; fprintf(stderr, "kzview: bad record %08X at word %zu\n", h, i); break; }
        if (i + need > st.size()) break;
        const u32* p = &st[i + 1];
        // Where an op goes: writes made while the game drew lines 0-191 wait for the same line of this frame; writes made
        // in the vertical blank (192 and up, or untagged just after a frame mark) belong to the previous frame's blank;
        // the frame comparison's results (tag 0x200) are applied just before this frame.
        auto place = [&](LineOp op) {
            if (curV < 192) { op.line = curV - curEarly; cur.vis.push_back(op); nLineOps++; }
            else if (curV == 0x200) cur.pre.push_back(op);
            // A blank after visible lines with no frame mark between: the game held interrupts off through it (loading).
            // Keep the order; bank changes and uploads depend on it. The line hook takes these after the ones before them.
            else if (curV != 0xFFFF && !cur.vis.empty()) { op.line = curV; cur.vis.push_back(op); nLineOps++; }
            else { op.line = curV == 0xFFFF ? 192 : curV; cur.vbl.push_back(op); nLineOps++; } };
        if (k == 0x4C) { auto& v = lists[p[0]]; v.assign(p + 1, p + 1 + (h & 0xFFFF)); for (u32 w : v) cur.q3d.push_back({ 0x04000400, w, 4 }); }
        else if (k == 0x52) { auto it = lists.find(p[0]); if (it == lists.end() || it->second.size() != (h & 0xFFFF)) nMissingList++; else for (u32 w : it->second) cur.q3d.push_back({ 0x04000400, w, 4 }); }
        else if (k == 0x43) { for (u32 n = 0; n < (h & 0xFFFF); n++) cur.q3d.push_back({ 0x04000400, p[n], 4 }); }
        else if (k == 0x4E)      // a word for a 3D command port; kept, so that K and J can name it
        {
            Port w = { h & 0x7F, p[0] }; ports[PortAt(w)] = w; cur.q3d.push_back({ 0x04000400 | w.port << 2, w.val, 4 });
        }
        else if (k == 0x4B || k == 0x4A)
        {
            for (int s = k == 0x4B ? 12 : 0; s >= 0; s -= 12) { const Port& w = ports[(h >> s) & 0xFFF]; cur.q3d.push_back({ 0x04000400 | w.port << 2, w.val, 4 }); }
        }
        else if (k == 0x57)
        {
            u32 size = (h >> 16) & 0xFF, a = 0x04000000 | (h & 0xFFFF), v = p[0];
            if (size == 2) v &= 0xFFFF; else if (size == 1) v &= 0xFF;
            if (Is3D(a)) cur.q3d.push_back({ a, v, (u8)size });
            else if (IsDisplayReg(a)) place({ curV, 0, a, v, size, {} });
            else nIgnored++;
        }
        else if (k == 0x42) place({ curV, 1, p[0], 0, 256, pieces[h & 0xFFF] });
        else if (k == 0x4D || k == 0x51)
        {
            u32 bytes = h & 0xFFFF, dst = p[0];
            if (k == 0x51) for (u32 o = -dst & 255; o + 256 <= bytes; o += 256) Keep((const u8*)(p + 1) + o);
            place({ curV, 1, dst, 0, bytes, std::vector<u32>(p + 1, p + 1 + ((bytes + 3) >> 2)) });
        }
        else if (k == 0x50)
        {
            u32 unit = (h >> 16) & 0xFF, dst = p[0], bytes = p[1], v = p[2];
            place({ curV, 2, dst, v, bytes, { unit } });
        }
        else if (k == 0x44) nDma++;
        else if (k == 0x48)
        {
            // one row per line's end from the line it was set up on; several transfers can run side by side
            u32 dst = p[0], ctrl = p[1], unit = (ctrl & (1u << 26)) ? 4 : 2, count = ctrl & 0x1FFFFF, dm = (ctrl >> 21) & 3, first = curV < 192 ? curV : 0;
            const u8* d8 = (const u8*)(p + 2);
            for (u32 l = first, n = 0; l < 192; l++) for (u32 c = 0; c < count; c++, n++)
            { u32 v = 0; memcpy(&v, d8 + n * unit, unit); cur.rows.push_back({ l, 0, dst + (dm == 2 ? 0 : c * unit), v, unit, {} }); }
        }
        else if (k == 0x56) { curV = h & 0x3FF; curEarly = (h >> 10) & 1; }
        else if (k == 0x46)
        {
            cur.fc = p[0]; cur.complete = true;
            if (!havePrev) { for (auto& o : cur.vbl) Apply(o); cur.vbl.clear(); prev = std::move(cur); havePrev = true; cur = Group(); curV = 0xFFFF; i += need; continue; }
            // run the previous frame now that its vertical-blank writes (in this group) are known
            Group g = std::move(prev); prev = std::move(cur); cur = Group(); curV = 0xFFFF;
            u32 fc = g.fc;
            for (auto& e : g.q3d) q.push_back(e);
            // The screen settings the sender reads at the vertical blank (tag 0x200) that no logged write explains were made
            // some time in this frame. If the game's logged writes also touched the register, the reading only says how
            // the frame ended; otherwise it held from the start, near enough (fades are written just after the blank).
            for (auto& o : g.pre)
            {
                bool logged = false;
                for (auto& w : g.vis) if ((w.kind == 0) == (o.kind == 0) && w.a < o.a + o.c && o.a < w.a + w.c) { logged = true; break; }     // palettes and sprite tables too
                if (!logged) Apply(o); else { LineOp e = o; e.line = 191; g.vis.push_back(e); }
            }
            Pump();
            if (!g.rows.empty())
            {
                // the hardware's rows come first at each line's end, then what the program wrote there
                std::vector<LineOp> m = std::move(g.rows); for (auto& o : g.vis) m.push_back(std::move(o));
                std::stable_sort(m.begin(), m.end(), [](const LineOp& x, const LineOp& y) { return (int)x.line < (int)y.line; });
                g.vis = std::move(m);
            }
            lineQ = std::move(g.vis); for (auto& o : prev.vbl) lineQ.push_back(o); prev.vbl.clear();
            lineNext = 0; ds->RunFrame();
            // The game's frame mark can be missed when interrupts were held off for over a frame: then this group holds
            // more than one frame swap. Run extra frames so the 3D engine does not stay a frame behind.
            for (int extra = 0; extra < 4; extra++)
            {
                bool more = false; for (auto& e : q) if (e.addr == 0x04000540) { more = true; break; }
                if (!more) break;
                Pump(); ds->RunFrame(); nCatchUp++;
            }
            while (lineNext < lineQ.size()) Apply(lineQ[lineNext++]);       // anything the frame did not reach
            lineQ.clear(); lineNext = 0;
            void* t = nullptr; void* b = nullptr;
            if (ds->GPU.GetFramebuffers(&t, &b) && t && b) { memcpy(rep.data(), t, 4 * 49152); memcpy(rep.data() + 49152, b, 4 * 49152); }
            frames++;
            if (vid) { std::vector<u8> line(256 * 3); for (int y = 0; y < 384; y++) { for (int x = 0; x < 256; x++) { u32 c = rep[y * 256 + x]; line[x*3] = (c >> 16) & 0xFF; line[x*3+1] = (c >> 8) & 0xFF; line[x*3+2] = c & 0xFF; } fwrite(line.data(), 1, line.size(), vid); } }
            bool haveRef = gf && load(fc, ref);
            if (sv)
            {
                std::vector<u8> line(768 * 3);
                for (int y = 0; y < 384; y++)
                {
                    for (int x = 0; x < 256; x++)
                    {
                        u32 a = haveRef ? ref[y * 256 + x] & 0xFFFFFF : 0, b = rep[y * 256 + x] & 0xFFFFFF;
                        u32 g = (((a >> 16) & 0xFF) + ((a >> 8) & 0xFF) + (a & 0xFF)) / 12, d = !haveRef ? 0 : a == b ? g * 0x010101 : 0xFF0000;
                        u32 px[3] = { a, b, d };
                        for (int k = 0; k < 3; k++) { u8* o = &line[(k * 256 + x) * 3]; o[0] = (px[k] >> 16) & 0xFF; o[1] = (px[k] >> 8) & 0xFF; o[2] = px[k] & 0xFF; }
                    }
                    fwrite(line.data(), 1, line.size(), sv);
                }
            }
            if (haveRef)
            {
                u32 d[2], dp[2] = {~0u, ~0u}, dn[2] = {~0u, ~0u};
                diff(ref, rep, d);
                if (load(fc - 1, refP)) diff(refP, rep, dp);
                if (load(fc + 1, refN)) diff(refN, rep, dn);
                compared++; exactTop += d[0] == 0; exactBot += d[1] == 0; wrongT.push_back(d[0]); wrongB.push_back(d[1]);
                u32 tot[3] = { dp[0] + dp[1], d[0] + d[1], dn[0] + dn[1] }; int best = 1; for (int o = 0; o < 3; o++) if (tot[o] < tot[best]) best = o; bestOff[best]++;
                if (csv) fprintf(csv, "%u,%u,%u,%d,%d,%d,%d,%zu\n", fc, d[0], d[1], (int)dp[0], (int)dp[1], (int)dn[0], (int)dn[1], i * 4);
                if ((pngEvery && fc % pngEvery == 0) || pngAt.count(fc))
                {
                    std::vector<u32> px(768 * 384);
                    for (int y = 0; y < 384; y++) for (int x = 0; x < 256; x++)
                    {
                        u32 a = ref[y * 256 + x] & 0xFFFFFF, bb = rep[y * 256 + x] & 0xFFFFFF, g = (((a >> 16) & 0xFF) + ((a >> 8) & 0xFF) + (a & 0xFF)) / 12;
                        px[y * 768 + x] = a; px[y * 768 + 256 + x] = bb; px[y * 768 + 512 + x] = a == bb ? g * 0x010101 : 0xFF0000;
                    }
                    char name[700]; snprintf(name, sizeof name, "%s-f%05u.png", out.c_str(), fc); WritePng(name, 768, 384, px);
                }
            }
            else if (pngEvery && fc % pngEvery == 0) { char name[700]; snprintf(name, sizeof name, "%s-f%05u.png", out.c_str(), fc); WritePng(name, 256, 384, rep); }
        }
        i += need;
    }
    if (csv) fclose(csv);
    if (vid) pclose(vid);
    if (sv) pclose(sv);
    printf("kzview: writes applied at their screen line %llu (line offset %d); extra frames run to catch up %llu\n", nLineOps, lineDelta, nCatchUp);
    printf("kzview: %zu bytes of stream, %u frames drawn; lists the stream referred to but never sent %llu; DMAs not reproduced %llu; register writes ignored %llu; bad records %llu\n",
        st.size() * 4, frames, nMissingList, nDma, nIgnored, nBad);
    if (compared)
    {
        auto stat = [&](const char* nm, std::vector<u32> v, u32 exact) {
            std::sort(v.begin(), v.end()); unsigned long long s = 0; for (u32 x : v) s += x;
            printf("kzview: %s exact in %u of %zu frames; wrong pixels of 49152: mean %.1f, median %u, p90 %u, max %u\n", nm, exact, v.size(), s / (double)v.size(), v[v.size() / 2], v[v.size() * 9 / 10], v.back()); };
        stat("top screen   ", wrongT, exactTop); stat("bottom screen", wrongB, exactBot);
        printf("kzview: closest game frame: the one before %u, the same %u, the one after %u\n", bestOff[0], bestOff[1], bestOff[2]);
    }
    return 0;
}
