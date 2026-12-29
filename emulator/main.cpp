// kzrun: runs a DS game without a window, from a list of commands, for the capture file maker. One command per line:
//
//   boot GAME.nds [SAVE.sav]          start a game directly, as a DS
//   bootsd APP.nds FOLDER             start homebrew on a flashcart whose SD card holds FOLDER, as a DS
//   bootdsisd APP.nds FOLDER          the same as a DSi
//   until ADDRESS FRAMES              run until the ARM9 jumps to ADDRESS, at most FRAMES frames
//   run N | hold KEYS N | press KEYS | tap X Y [N] | lid 0|1      KEYS: A+UP, ...
//   shot FILE.png | dump ADDRESS SIZE FILE | dumpitcm FILE | peek ADDRESS SIZE | regs | writesav FILE | frame | echo TEXT
//   writers start | writers stop FILE every instruction of the game that writes the graphics hardware
//   trace start | trace stop FILE     every ARM9 jump target in main memory
//   framelog FILE | framelog stop     both screens of every frame, gzipped, 16 bits a pixel
//   pictures FILE ADDRESS | pictures stop   both screens of every frame for kzview; ADDRESS: the sender's frame count
//   idle start | idle stop            how much of the time each processor waited
//   loglevel N                        melonDS's messages: 0 all, 3 errors only
//
// Copyright 2026 Kizuna. GPL-3.0-or-later (it is linked with melonDS).
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <stdexcept>
#include <sstream>
#include <string>
#include <vector>
#include <zlib.h>
#include "NDS.h"
#include "DSi.h"
#include "GPU.h"
#include "GPU_Soft.h"
#include "NDSCart.h"
#include "SPI_Firmware.h"
#include "FreeBIOS.h"
#include "Platform.h"
#include "png.h"
using namespace melonDS;
namespace melonDS
{
extern void (*g_KzJumpHook)(u32); extern unsigned long long g_KzHaltCycles[2];
extern void (*g_KzGfxWriteHook)(u32); extern void (*g_KzGpuRegHook)(u32); extern bool g_KzInDma;
extern void (*g_Kz2DWriteHook)(GPU2D*, u32); extern void (*g_KzGxWriteHook)(GPU3D*, u32);
namespace Platform { extern int g_LogLevel; }
}

static NDS* nds = nullptr;
static unsigned long long frameNo = 0;

// ---- jumps ----
static bool tracing = false, untilHit = false; static u32 untilAddr = 0;
static std::map<u32, std::pair<unsigned long long, unsigned long long>> traceHits;      // address -> (times, first frame)
static void JumpHook(u32 addr)
{
    if (untilAddr && addr == untilAddr) untilHit = true;
    if (tracing && (addr >> 24) == 0x02) { auto& h = traceHits.try_emplace(addr, 0ull, frameNo).first->second; h.first++; }
}
static void UpdateJumpHook() { g_KzJumpHook = tracing || untilAddr ? JumpHook : nullptr; }

// ---- graphics writers: ADDRESS arm|thumb TARGET KIND INSTRUCTION, the form scan.py uses ----
struct Writer { u32 thumb, target; const char* kind; };
static std::map<std::pair<u32, u32>, Writer> writers;             // by address and instruction: overlays share addresses
static void AddWriter(u32 target, const char* kind)
{
    auto& c = nds->ARM9; u32 thumb = (c.CPSR >> 5) & 1, pc = c.R[15] - (thumb ? 4 : 8), ins = 0;
    if (pc < 0x02000000) memcpy(&ins, c.ITCM + (pc & 0x7FFC), 4); else ins = nds->ARM9Read32(pc & ~3u);
    writers.try_emplace({ pc, ins }, Writer { thumb, target, kind });
}
static void OnVideoMemory(u32 addr) { AddWriter(addr, "vmem"); }
static void OnGpuRegister(u32 addr) { AddWriter(addr, "2d-readable"); }
static void On2D(GPU2D* g, u32 addr)
{
    bool a = g == &nds->GPU.GPU2D_A; if ((!a && g != &nds->GPU.GPU2D_B) || g_KzInDma) return;
    u32 o = addr & 0xFFF; if (o >= 4 && o < 8) return;
    bool writeOnly = (o >= 0x10 && o < 0x48) || (o >= 0x4C && o < 0x50) || (o >= 0x54 && o < 0x58);
    AddWriter(0x04000000 | (a ? 0 : 0x1000) | o, writeOnly ? "2d-writeonly" : "2d-readable");
}
static void On3D(GPU3D* g, u32 addr)
{
    if (g_KzInDma) return;
    u32 o = addr & 0xFFF; AddWriter(0x04000000 | o, o >= 0x400 && o < 0x440 ? "3d-fifo" : o >= 0x440 && o < 0x5CC ? "3d-port" : "3d-reg");
}

// ---- frames ----
static FILE* frameLog = nullptr; static FILE* pictures = nullptr; static u32 pictureCount = 0;
static bool Screens(u32*& top, u32*& bottom) { void *t = nullptr, *b = nullptr; bool ok = nds->GPU.GetFramebuffers(&t, &b) && t && b; top = (u32*)t; bottom = (u32*)b; return ok; }
static void SavePicture()          // for kzview: 24-byte head (sender's frame count first), size, both screens packed with zlib
{
    u32 *t, *b; if (!Screens(t, b)) return;
    u32 head[6] = { nds->ARM9Read32(pictureCount), (u32)frameNo, 0, 0, 0, 0 };
    static std::vector<u8> raw(4 * 256 * 384), packed; memcpy(raw.data(), t, 4 * 49152); memcpy(raw.data() + 4 * 49152, b, 4 * 49152);
    uLongf n = compressBound(raw.size()); packed.resize(n); compress2(packed.data(), &n, raw.data(), raw.size(), 1);
    u32 size = (u32)n; fwrite(head, 1, 24, pictures); fwrite(&size, 4, 1, pictures); fwrite(packed.data(), 1, n, pictures);
}
static void RunFrames(u64 n, u32 mask = 0xFFF)
{
    nds->SetKeyMask(mask);
    for (u64 i = 0; i < n; i++)
    {
        nds->RunFrame(); frameNo++;
        u32 *t, *b;
        if (frameLog && Screens(t, b))
        {
            static u16 px[2][256 * 192]; u32* sc[2] = { t, b };
            for (int k = 0; k < 2; k++) for (int j = 0; j < 256 * 192; j++)
            { u32 v = sc[k][j]; px[k][j] = ((v >> 19) & 31) | (((v >> 10) & 63) << 5) | (((v >> 3) & 31) << 11); }
            fwrite(px, 1, sizeof px, frameLog);
        }
        if (pictures) SavePicture();
    }
}

// ---- starting a console ----
static bool LoadFile(const std::string& path, std::unique_ptr<u8[]>& data, u32& len)
{
    FILE* f = fopen(path.c_str(), "rb"); if (!f) return false;
    fseek(f, 0, SEEK_END); len = (u32)ftell(f); fseek(f, 0, SEEK_SET);
    data = std::make_unique<u8[]>(len); bool ok = fread(data.get(), 1, len, f) == len; fclose(f); return ok;
}
static Firmware MadeUpFirmware(int console)      // melonDS makes the settings memory; "tap X Y" must land on pixel X, Y
{
    Firmware fw(console); auto& u = fw.GetEffectiveUserData();
    u.TouchCalibrationADC1[0] = 0; u.TouchCalibrationADC1[1] = 0; u.TouchCalibrationPixel1[0] = 0; u.TouchCalibrationPixel1[1] = 0;
    u.TouchCalibrationADC2[0] = 255 << 4; u.TouchCalibrationADC2[1] = 191 << 4; u.TouchCalibrationPixel2[0] = 255; u.TouchCalibrationPixel2[1] = 191;
    fw.UpdateChecksums(); return fw;
}
static bool Insert(const std::string& path, const std::string& savPath, const std::string& sdDir)
{
    std::unique_ptr<u8[]> rom; u32 len = 0;
    if (!LoadFile(path, rom, len)) { printf("boot: cannot read %s\n", path.c_str()); return false; }
    nds->SetRenderer(std::make_unique<SoftRenderer>(*nds)); nds->Reset();
    NDSCart::NDSCartArgs args {};
    std::unique_ptr<u8[]> save; u32 saveLen = 0;
    if (!savPath.empty() && !LoadFile(savPath, save, saveLen)) { printf("boot: cannot read %s\n", savPath.c_str()); return false; }
    if (save) { args.SRAM = std::move(save); args.SRAMLength = saveLen; }
    if (!sdDir.empty()) args.SDCard = FATStorageArgs { sdDir + ".img", 512ull << 20, false, sdDir };     // the image is made from FOLDER
    auto cart = NDSCart::ParseROM(std::move(rom), len, nullptr, std::move(args));
    if (!cart) { printf("boot: %s is not a DS game\n", path.c_str()); return false; }
    nds->SetNDSCart(std::move(cart)); nds->Reset(); nds->SetupDirectBoot("game.nds"); nds->Start();
    printf("boot: %s, as a %s\n", path.c_str(), nds->ConsoleType ? "DSi" : "DS"); return true;
}
static bool Boot(const std::string& path, const std::string& savPath, const std::string& sdDir)
{
    NDSArgs args {}; args.Firmware = MadeUpFirmware(0); args.JIT = std::nullopt;      // no JIT: the hooks must see everything
    nds = new NDS(std::move(args), nullptr); return Insert(path, savPath, sdDir);
}
// A DSi with melonDS's own free start-up code and settings, and no system memory: enough to start the loader.
static bool BootDSi(const std::string& path, const std::string& sdDir)
{
    DSiArgs args {}; args.JIT = std::nullopt;
    args.ARM9iBIOS = std::make_unique<DSiBIOSImage>(FreeBIOSGetTwlArm9()); args.ARM7iBIOS = std::make_unique<DSiBIOSImage>(FreeBIOSGetTwlArm7());
    args.Firmware = MadeUpFirmware(1);
    nds = new DSi(std::move(args), nullptr); return Insert(path, "", sdDir);
}

// ---- commands ----
static u32 Num(const std::string& s) { return (u32)strtoul(s.c_str(), nullptr, 0); }
static u32 KeyMask(const std::string& keys)
{
    static const std::map<std::string, int> bit = { {"A",0},{"B",1},{"SELECT",2},{"START",3},{"RIGHT",4},{"LEFT",5},{"UP",6},{"DOWN",7},{"R",8},{"L",9},{"X",10},{"Y",11} };
    u32 mask = 0xFFF; std::stringstream ss(keys); std::string k;
    while (std::getline(ss, k, '+'))
    {
        for (auto& c : k) c = (char)toupper(c);
        auto it = bit.find(k); if (it == bit.end()) printf("unknown key %s\n", k.c_str()); else mask &= ~(1u << it->second);
    }
    return mask;
}
static FILE* Create(const std::string& path) { FILE* f = fopen(path.c_str(), "wb"); if (!f) throw std::runtime_error("cannot write " + path); return f; }
static unsigned long long idle0[4];
static void Exec(const std::string& line)
{
    std::stringstream ss(line); std::string cmd, t; ss >> cmd; if (cmd.empty() || cmd[0] == '#') return;
    std::vector<std::string> a; while (ss >> t) a.push_back(t);
    if (cmd == "echo") { printf("%s\n", line.c_str() + std::min<size_t>(5, line.size())); return; }
    if (cmd == "loglevel") { Platform::g_LogLevel = (int)Num(a.at(0)); return; }
    if (cmd == "boot" || cmd == "bootsd" || cmd == "bootdsisd")
    {
        bool ok = cmd == "boot" ? Boot(a.at(0), a.size() > 1 ? a[1] : "", "") : cmd == "bootsd" ? Boot(a.at(0), "", a.at(1)) : BootDSi(a.at(0), a.at(1));
        if (!ok) exit(1);
        return;
    }
    if (!nds) throw std::runtime_error("nothing is running yet");
    if (cmd == "run") RunFrames(Num(a.at(0)));
    else if (cmd == "hold") RunFrames(Num(a.at(1)), KeyMask(a.at(0)));
    else if (cmd == "press") { RunFrames(6, KeyMask(a.at(0))); RunFrames(6); }
    else if (cmd == "tap") { nds->TouchScreen((u16)Num(a.at(0)), (u16)Num(a.at(1))); RunFrames(a.size() > 2 ? Num(a[2]) : 20); nds->ReleaseScreen(); RunFrames(6); }
    else if (cmd == "lid") nds->SetLidClosed(Num(a.at(0)) != 0);
    else if (cmd == "until")
    {
        untilAddr = Num(a.at(0)); untilHit = false; UpdateJumpHook(); u32 max = Num(a.at(1)), i = 0;
        for (; i < max && !untilHit; i++) RunFrames(1);
        printf("until %08X: %s after %u frames\n", untilAddr, untilHit ? "reached" : "NOT REACHED", i); untilAddr = 0; UpdateJumpHook();
    }
    else if (cmd == "shot")
    {
        u32 *top, *bottom; if (!Screens(top, bottom)) throw std::runtime_error("no picture yet");
        std::vector<u32> px(256 * 384); memcpy(px.data(), top, 4 * 49152); memcpy(px.data() + 49152, bottom, 4 * 49152); WritePng(a.at(0), 256, 384, px);
    }
    else if (cmd == "dump")
    {
        u32 addr = Num(a.at(0)), len = Num(a.at(1)); std::vector<u8> d(len); for (u32 i = 0; i < len; i++) d[i] = nds->ARM9Read8(addr + i);
        FILE* f = Create(a.at(2)); fwrite(d.data(), 1, len, f); fclose(f);
    }
    else if (cmd == "dumpitcm") { FILE* f = Create(a.at(0)); fwrite(nds->ARM9.ITCM, 1, ITCMPhysicalSize, f); fclose(f); }
    else if (cmd == "peek")
    {
        u32 addr = Num(a.at(0)), len = Num(a.at(1));
        for (u32 i = 0; i < len; i++) { if (i % 16 == 0) printf("%s%08X:", i ? "\n" : "", addr + i); printf(" %02X", nds->ARM9Read8(addr + i)); }
        printf("\n");
    }
    else if (cmd == "regs") printf("ARM9 pc %08X lr %08X sp %08X cpsr %08X | ARM7 pc %08X lr %08X sp %08X cpsr %08X\n", nds->ARM9.R[15], nds->ARM9.R[14], nds->ARM9.R[13], nds->ARM9.CPSR,
        nds->ARM7.R[15], nds->ARM7.R[14], nds->ARM7.R[13], nds->ARM7.CPSR);
    else if (cmd == "writesav") { FILE* f = Create(a.at(0)); fwrite(nds->GetNDSSave(), 1, nds->GetNDSSaveLength(), f); fclose(f); }
    else if (cmd == "frame") printf("frame %llu\n", frameNo);
    else if (cmd == "writers")
    {
        bool on = a.at(0) == "start";
        g_KzGfxWriteHook = on ? OnVideoMemory : nullptr; g_KzGpuRegHook = on ? OnGpuRegister : nullptr; g_Kz2DWriteHook = on ? On2D : nullptr; g_KzGxWriteHook = on ? On3D : nullptr;
        if (on) { writers.clear(); return; }
        FILE* f = Create(a.at(1)); for (auto& [at, w] : writers) fprintf(f, "%08X %s %08X %s %08X\n", at.first, w.thumb ? "thumb" : "arm", w.target, w.kind, at.second);
        fclose(f); printf("writers: %zu\n", writers.size());
    }
    else if (cmd == "trace")
    {
        tracing = a.at(0) == "start"; UpdateJumpHook(); if (tracing) { traceHits.clear(); return; }
        FILE* f = Create(a.at(1)); for (auto& [addr, v] : traceHits) fprintf(f, "%08X %llu %llu\n", addr, v.first, v.second);
        fclose(f); printf("trace: %zu targets\n", traceHits.size());
    }
    else if (cmd == "framelog")
    {
        if (frameLog) { pclose(frameLog); frameLog = nullptr; }
        if (a.at(0) != "stop") frameLog = popen(("gzip -1 > '" + a[0] + "'").c_str(), "w");
    }
    else if (cmd == "pictures")
    {
        if (pictures) { fclose(pictures); pictures = nullptr; }
        if (a.at(0) != "stop") { pictureCount = Num(a.at(1)); pictures = Create(a[0]); }
    }
    else if (cmd == "idle")
    {
        unsigned long long now[4] = { g_KzHaltCycles[0], g_KzHaltCycles[1], nds->ARM9Timestamp, nds->ARM7Timestamp };
        if (a.at(0) == "start") memcpy(idle0, now, sizeof now);
        else for (int c = 0; c < 2; c++) printf("idle ARM%d: halted %.1f%% of time\n", c ? 7 : 9, 100.0 * (now[c] - idle0[c]) / (double)(now[2 + c] - idle0[2 + c]));
    }
    else printf("unknown command: %s\n", cmd.c_str());
}

int main(int argc, char** argv)
{
    setvbuf(stdout, nullptr, _IOLBF, 0);      // line by line, so a run that is stopped still shows how far it got
    std::ifstream file; std::istream* in = &std::cin; std::string line;
    if (argc > 1) { file.open(argv[1]); if (!file) { fprintf(stderr, "cannot open %s\n", argv[1]); return 1; } in = &file; }
    while (std::getline(*in, line))
        try { Exec(line); } catch (const std::exception& e) { printf("error in '%s': %s\n", line.c_str(), e.what()); return 1; }
    return 0;
}
