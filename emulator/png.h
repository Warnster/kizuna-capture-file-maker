// png.h: writes a picture (0x00RRGGBB words) as a PNG file. Copyright 2026 Kizuna. GPL-3.0-or-later.
#pragma once
#include <cstdio>
#include <string>
#include <vector>
#include <zlib.h>
static void PngChunk(FILE* f, const char* type, const std::vector<unsigned char>& d)
{
    auto word = [&](unsigned long n) { unsigned char b[4] = { (unsigned char)(n >> 24), (unsigned char)(n >> 16), (unsigned char)(n >> 8), (unsigned char)n }; fwrite(b, 1, 4, f); };
    word(d.size()); fwrite(type, 1, 4, f); if (!d.empty()) fwrite(d.data(), 1, d.size(), f);
    uLong crc = crc32(0, (const Bytef*)type, 4); if (!d.empty()) crc = crc32(crc, d.data(), (uInt)d.size());
    word(crc);
}
static bool WritePng(const std::string& path, int W, int H, const std::vector<unsigned>& px)
{
    std::vector<unsigned char> raw; raw.reserve((W * 3 + 1) * H);
    for (int y = 0; y < H; y++) { raw.push_back(0); for (int x = 0; x < W; x++) { unsigned p = px[y * W + x]; raw.push_back(p >> 16); raw.push_back(p >> 8); raw.push_back(p); } }
    uLongf n = compressBound(raw.size()); std::vector<unsigned char> packed(n); compress2(packed.data(), &n, raw.data(), raw.size(), 6); packed.resize(n);
    FILE* f = fopen(path.c_str(), "wb"); if (!f) return false;
    const unsigned char sig[8] = { 0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A }; fwrite(sig, 1, 8, f);
    auto b = [](int v, int s) { return (unsigned char)(v >> s); };
    PngChunk(f, "IHDR", { b(W, 24), b(W, 16), b(W, 8), b(W, 0), b(H, 24), b(H, 16), b(H, 8), b(H, 0), 8, 2, 0, 0, 0 });
    PngChunk(f, "IDAT", packed); PngChunk(f, "IEND", {}); fclose(f); return true;
}
