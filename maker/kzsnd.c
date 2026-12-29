/* Game sound, the sender's part. Included by kzr.c. Written from GBATEK; no SDK code.
 *
 * The loader (kzSound.cpp in loader/loader.patch) hooks every store of the game's ARM7 code that writes the sound chip. The
 * ARM7 logs each write, with its time, in the NWRAM log slot it holds (kzSound7.s). Once a frame, in the vertical blank,
 * this swaps the two slots, keeps a copy of the sound chip as the game set it and sends the log. Each instrument sample goes
 * the first time a note uses it, read from main memory, a little at a time in the game's idle time (snd_idle): of the samples waiting,
 * the one with the fewest words sent goes first, so a new note's start does not wait behind the rest of a big sample.
 *
 * Everything goes out as 'D' records with mode 0xFD, which every reader of the stream already skips: a page that knows no
 * sound plays the picture as before. Record: 'D' << 24 | 0xFD << 16 | first << 15 | number (15 bits), three words.
 * The words of all such records, in order, are the sound stream; a message starts in a record with first set and its unused
 * words at the end are 0. A gap in the numbers means records were lost: skip to the next first. Messages:
 *   'S' << 24 | n, frame, line | handover << 16, lost; then n pairs:
 *        (lines << 12 | size << 10 | address - 0x04000400), value (size 0: byte, 1: halfword, 2: word)
 *        The write happened at line (frame * 263 + lines - 192) of the frame count the 'F' records carry. lost: writes the
 *        ARM7 could not log because its slot was full.
 *   'U' << 24 | 72, frame, line; then the 288 bytes of 0x04000400-0x0400051F as the game last set them (after a resend began or
 *        sound records were lost: the page sets its sound chip from it, silent channels and all). The state is the one at
 *        line (frame * 263 + line - 192), before the 'S' message that follows.
 *   'A' << 24 | words, address, bytes, offset, check; then words: part of an instrument sample, from main memory at
 *        address + offset. check: the sample's check value (address, size and 16 words of it), for a page's own cache.
 *   'R' << 24 | words, frame, line, address; then words: part of a streamed sound's ring, read from main memory at
 *        line (frame * 263 + line - 192). The page writes it into its memory at that same line, never sooner: the game
 *        rewrites the ring a few milliseconds after the sound chip has played each part.
 * Addresses of samples are as the game's sound chip uses them, 0x02000000 + (address & 0x3FFFFF) in main memory. */

#define SND_MAGIC      0x37535A4Bu             /* "KZS7", kzSound7.s */
#define SND_RECORDS    4092u
#define SND_MSG_PAIRS  240u                     /* records per 'S' message */
#define SND_CHUNK      240u                     /* words of sample per 'A' message */
#define SND_SENT       256u
#ifndef SND_PEND
#define SND_PEND       32u                      /* samples waiting to go: a scene change starts 5-8 new instruments at once, and with 8
                                                 * places White's opening never sent 17 of its 70 samples  */
#endif
#ifndef SND_ORDER
#define SND_ORDER      1u                       /* 1: the waiting sample with the fewest words sent goes first, so every new note's
                                                 * start goes before the rest of a big one; 0: oldest first, whole */
#endif
#define SND_MAX_SAMPLE 0x40000u
/* Streamed sound: the game plays a short looping sample (White 2's title music: two rings of 2 KB, 31 ms each at
 * 32728 Hz) and keeps writing the next music into it just after the sound chip has played each part, always 704-1023
 * samples ahead of where it plays. So a ring is sent as it plays, not once: in each vertical blank the part from
 * SND_RING_SKIP to SND_RING_AHEAD samples ahead of where the chip plays, which the game has written and will not touch
 * again before it is played. A looping 8- or 16-bit sample from its first word, of at most SND_RING_MAX bytes, is a
 * candidate when its note starts; it is a ring once its memory changes while it plays (SND_RING_JUDGE lines at most). */
#define SND_RINGS      4u
#define SND_RING_MAX   0x4000u
#define SND_RING_SKIP  16u                      /* the chip reads 8 words ahead */
#define SND_RING_AHEAD 640u
#define SND_RING_JUDGE (120u * 263u)
#define SND_FRAME_WORDS 1440u                   /* sample words sent in one frame at most (about 340 KB/s) */
#define SND_ROOM       (WAIT_FREE + 64u * 254u)  /* sample words go only while the queue has this much room besides: more than
                                                * the WAIT_FREE a game write waits for  */
#define SND_ROOM_LATE  (WAIT_FREE + 4u * 254u)   /* once the first sample has waited SND_LATE frames: enough that no game write waits */
#ifndef SND_LATE
#define SND_LATE       2u                       /* frames: a note is likely waiting for it already */
#endif
#define SND_SHARE      480u                     /* sample words a late sample may take in every frame, however full the game keeps the
                                                 * queue (about 115 KB/s): White 2's title screen fills a DSi's cable with new
                                                 * pictures every frame, and no sample waiting for room beyond the RESERVE ever went */
#define SND_SHARE_ROOM (RESERVE / 2u)           /* ... taken from the RESERVE, of which this much stays for interrupt-time writes */

struct snd_id { u32 sad, bytes, check; };
typedef int s32;
typedef unsigned long long u64;
struct snd_wait { u32 sad, bytes, check, off; };   /* a waiting sample and the words of it sent (| SND_AGAIN) */
struct snd_ring { u32 sad, bytes, info, check; s32 t0; u32 sent; };   /* info: channel | format << 4 | RING_* | timer << 16 */
#define RING_USED 0x100u
#define RING_ON   0x200u                        /* its memory changed: it is a ring, and goes as it plays */
#define SND_AGAIN 0x80000000u                   /* in off: its memory changed once while it waited, and it began again */
#define SNDF static __attribute__((noinline, optimize("Os"), section(".text.snd")))
#define SNDF2 static __attribute__((noinline, optimize("Os"), section(".text.snd2")))   /* KZ_SNDCODE2 */
struct snd9 {
    u32 on, have;                               /* set by the loader: have = the log slot we hold (0: C6, 1: C7) */
    u32 gen, seq, msgs, recs, lost, drops;      /* handovers, record number, messages, writes sent, lost by the ARM7, by us */
    u32 snap, nsent, npend, samples, sample_words, nsample_drops;
    u32 nchanged, unused1;                      /* waiting samples whose memory the game changed */
    u32 first, dn;                              /* the 'D' record being filled: first of a message, its words so far */
    u32 dbuf[3];
    struct snd_wait pend[SND_PEND];
    u32 regs[72];                               /* the sound chip as the game set it */
    struct snd_id sent[SND_SENT];               /* samples the page has been sent */
    u32 budget, budget_frame;                   /* sample words still allowed in frame budget_frame */
    u32 head_at;                                /* frame the first queued sample became first */
    u32 share;                                  /* SND_SHARE words still allowed in frame budget_frame */
    struct snd_ring ring[SND_RINGS];
    u32 ring_words, ring_missed;                /* ring words sent; ring samples the chip played before we could send them */
    s32 tnow;                                   /* the line of the write being applied */
    u32 forgetting;
};
_Static_assert(sizeof(struct snd9) <= 0x1000, "struct snd9 must fit its 4 KB at KZ_SND9 (kzmap.h)");
#define SND9 ((struct snd9 *)KZ_SND9)
#define SNDREG ((u8 *)SND9->regs)

SNDF void snd_dflush(int first)
    {
    put(0x44FD0000u | (first ? 0x8000u : 0) | (SND9->seq++ & 0x7FFF));
    put(SND9->dbuf[0]); put(SND9->dbuf[1]); put(SND9->dbuf[2]);
    SND9->dn = 0; SND9->dbuf[0] = SND9->dbuf[1] = SND9->dbuf[2] = 0;
}
SNDF void snd_w(u32 w) { SND9->dbuf[SND9->dn++] = w; if (SND9->dn == 3) { snd_dflush(SND9->first); SND9->first = 0; } }
SNDF void snd_end(void) { if (SND9->dn) snd_dflush(SND9->first); SND9->first = 0; SND9->msgs++; }
/* Room for a message of n words, without waiting: we are in the vertical blank. */
SNDF int snd_room(u32 n, u32 more)
    {
    u32 words = (n + 2) / 3 * 4;
    if (space() < words + more + 8) return 0;
    ST->for_sound = 1; int ok = need(words, 0x92); ST->for_sound = 0;
    if (!ok) return 0;
    SND9->first = 1; SND9->dn = 0; SND9->dbuf[0] = SND9->dbuf[1] = SND9->dbuf[2] = 0;
    return 1;
}

SNDF u32 snd_check(u32 sad, u32 bytes)
    {
    const u32 *p = (const u32 *)sad; u32 words = bytes >> 2, c = 0x811C9DC5u ^ sad;
    c = (c ^ bytes) * 0x01000193u;
    for (u32 i = 0; i < 16; i++) c = (c ^ p[words * i / 16]) * 0x01000193u;
    return c;
}
SNDF int snd_known(const struct snd_id *s)
    {
    u32 at = (s->sad >> 2 ^ s->bytes) & (SND_SENT - 1);
    for (u32 k = 0; k < 8; k++)
    {
        const struct snd_id *e = &SND9->sent[(at + k) & (SND_SENT - 1)];
        if (e->sad == s->sad && e->bytes == s->bytes && e->check == s->check) return 1;
        if (!e->sad) return 0;
}
    return 0;
}
SNDF void snd_remember(const struct snd_id *s)
    {
    u32 at = (s->sad >> 2 ^ s->bytes) & (SND_SENT - 1), k;
    for (k = 0; k < 8; k++) { struct snd_id *e = &SND9->sent[(at + k) & (SND_SENT - 1)]; if (!e->sad || e->sad == s->sad) break; }
    SND9->sent[(at + (k & 7)) & (SND_SENT - 1)] = *s;
    SND9->nsent++;
}
/* Channel ch's sample in main memory, as the ARM9 reads it: 0 if it has none there. */
SNDF u32 snd_chan(u32 ch, u32 *bytes)
    {
    const u8 *r = &SNDREG[ch * 16];
    u32 cnt = *(const u32 *)r, fmt = (cnt >> 29) & 3;
    if (fmt == 3) return 0;                                 /* square wave or noise: no sample */
    u32 sad = *(const u32 *)(r + 4) & 0x07FFFFFCu;
    if (sad < 0x02000000u || sad >= 0x03000000u) return 0;  /* not in main memory: the ARM9 cannot read it */
    sad = 0x02000000u | (sad & 0x3FFFFCu);
    *bytes = (*(const u16 *)(r + 10) + (*(const u32 *)(r + 12) & 0x3FFFFFu)) * 4;
    if (!*bytes || *bytes > SND_MAX_SAMPLE || sad + *bytes > 0x02400000u) return 0;
    return sad;
}
/* A note starts on channel ch: if its sample is new to the page, queue it. A sample already waiting at that place with other
 * bytes is the old one: the new one takes its entry and starts from its first word. */
SNDF void snd_keyon(u32 ch)
    {
    u32 bytes, sad = snd_chan(ch, &bytes);
    if (!sad) return;
    struct snd_id s = { sad, bytes, snd_check(sad, bytes) };
    const u8 *r = &SNDREG[ch * 16];
    u32 cnt = *(const u32 *)r, fmt = (cnt >> 29) & 3, free = SND_RINGS;
    for (u32 i = 0; i < SND_RINGS; i++)
    {
        struct snd_ring *g = &SND9->ring[i];
        if (!(g->info & RING_USED)) { free = i; continue; }
        if (g->sad == sad && (g->info & RING_ON)) return;   /* a ring: it goes as it plays, never as a sample */
        if ((g->info & 15) == ch) { if (SND9->forgetting && g->sad == sad) goto queue; free = i; }
}
    if (fmt < 2 && ((cnt >> 27) & 3) == 1 && !*(const u16 *)(r + 10) && bytes <= SND_RING_MAX && free < SND_RINGS && !SND9->forgetting)
    {
        struct snd_ring *g = &SND9->ring[free];
        g->sad = sad; g->bytes = bytes; g->check = s.check; g->t0 = SND9->tnow; g->sent = 0;
        g->info = ch | fmt << 4 | RING_USED | (u32)*(const u16 *)(r + 8) << 16;
}
queue:
    if (snd_known(&s)) return;
    for (u32 i = 0; i < SND9->npend; i++)
    {
        struct snd_wait *w = &SND9->pend[i];
        if (w->sad != sad || w->bytes != bytes) continue;
        if (w->check != s.check) { w->check = s.check; w->off = 0; }
        return;
}
    if (SND9->npend == SND_PEND) { SND9->nsample_drops++; return; }
    if (!SND9->npend) SND9->head_at = ST->frames;
    struct snd_wait *w = &SND9->pend[SND9->npend++]; w->sad = s.sad; w->bytes = s.bytes; w->check = s.check; w->off = 0;
}
SNDF void snd_apply(u32 off, u32 size, u32 val)
    {
    u8 *r = &SNDREG[off];
    if (size == 0) *r = val; else if (size == 1) *(u16 *)(r - (off & 1)) = val; else *(u32 *)(r - (off & 3)) = val;
    if (off >= 0x100) return;
    u32 in = off & 15, last = size == 0 ? in : size == 1 ? (in | 1) : (in | 3);
    if (in <= 3 && last >= 3 && (*(const u32 *)&SNDREG[off & ~15u] >> 31)) snd_keyon(off >> 4);
}
SNDF void snd_send_regs(u32 frame, u32 line)
    {
    if (!snd_room(75, 0)) { SND9->drops++; return; }
    snd_w(0x55000000u | 72); snd_w(frame); snd_w(line);
    for (u32 i = 0; i < 72; i++) snd_w(SND9->regs[i]);
    snd_end(); SND9->snap = 0;
}
/* After a resend began, or sound records were lost: the page's copy of the sound chip is gone or wrong, and so is our idea
 * of which samples it has. Playing channels' samples are queued again. */
SNDF void snd_forget(void)
    {
    for (u32 i = 0; i < SND_SENT; i++) SND9->sent[i].sad = 0;
    SND9->npend = 0; SND9->snap = 1; SND9->forgetting = 1;
    for (u32 ch = 0; ch < 16; ch++) if (SND9->regs[ch * 4] >> 31) snd_keyon(ch);
    SND9->forgetting = 0;
}
/* Sample words go out in the game's idle time, one message per call, while the queue has room to spare, never in the
 * vertical blank: that is when the game uploads its pictures and needs the queue (sent from the blank, a new scene's
 * samples made the game wait there, and Black's bottom screen was wrong for up to 107 frames), and some games do work there
 * that they skip once the screen is past a line. A game that sends more than the cable takes keeps the queue full and is
 * idle in few frames, and the music went without its instruments for seconds: so a sample that has waited SND_LATE
 * frames also takes its SND_SHARE of each frame while the game waits for the cable in need_more (share set), from the half of
 * the RESERVE that interrupt-time writes do not need. Interrupts are off. */
SNDF void snd_drop(u32 at)
    {
    SND9->npend--;
    for (u32 i = at; i < SND9->npend; i++) SND9->pend[i] = SND9->pend[i + 1];
    SND9->head_at = ST->frames;
}
/* The game changed waiting sample at's memory since its note started (it loads other samples there at scene changes): what
 * the page has of it is a mix, so it is not remembered as sent. If a playing channel still uses that place, it goes again
 * from its first word with its new bytes, once and after the other samples; else, or the second time, it is dropped. */
SNDF void snd_changed(u32 at, u32 now)
    {
    struct snd_wait *s = &SND9->pend[at];
    SND9->nchanged++;
    if (!(s->off & SND_AGAIN))
        for (u32 ch = 0, bytes; ch < 16; ch++)
            if ((SND9->regs[ch * 4] >> 31) && snd_chan(ch, &bytes) == s->sad && bytes == s->bytes) { s->check = now; s->off = SND_AGAIN; return; }
    snd_drop(at);
}
SNDF void snd_sample(int share)
    {
    if (!SND9->on || !SND9->npend) return;
    if (SND9->budget_frame != ST->frames) { SND9->budget_frame = ST->frames; SND9->budget = SND_FRAME_WORDS; SND9->share = SND_SHARE; }
    u32 at = 0;
#if SND_ORDER
    for (u32 i = 1; i < SND9->npend; i++) if (SND9->pend[i].off < SND9->pend[at].off) at = i;
#endif
    struct snd_wait *s = &SND9->pend[at];
    u32 off = s->off & ~SND_AGAIN, words = s->bytes >> 2, n = words - off, late = ST->frames - SND9->head_at > SND_LATE;
    if (n > SND_CHUNK) n = SND_CHUNK;
    if (n > SND9->budget) n = SND9->budget;
    if (!n) return;
    if (share || !snd_room(n + 5, late ? SND_ROOM_LATE : SND_ROOM))
    {
        if (!late || !SND9->share) return;
        if (n > SND9->share) n = SND9->share;
        if (!snd_room(n + 5, SND_SHARE_ROOM)) return;
        SND9->share -= n;
}
    u32 now = snd_check(s->sad, s->bytes);                  /* before each part, and after the last */
    if (now != s->check) { snd_changed(at, now); return; }
    const u32 *src = (const u32 *)s->sad + off;
    snd_w(0x41000000u | n); snd_w(s->sad); snd_w(s->bytes); snd_w(off * 4); snd_w(s->check);
    for (u32 i = 0; i < n; i++) snd_w(src[i]);
    snd_end();
    s->off += n; off += n; SND9->budget -= n; SND9->sample_words += n;
    if (off >= words)
    {
        if ((now = snd_check(s->sad, s->bytes)) != s->check) { snd_changed(at, now); return; }
        struct snd_id done = { s->sad, s->bytes, s->check };
        snd_remember(&done); SND9->samples++; snd_drop(at);
}
}
SNDF void snd_idle(void) { snd_sample(0); }
static inline void dc_invalidate(u32 a) { __asm__ volatile("mcr p15, 0, %0, c7, c6, 1" : : "r"(a) : "memory"); }
static inline void drain(void) { __asm__ volatile("mcr p15, 0, %0, c7, c10, 4" : : "r"(0) : "memory"); }
/* Once a frame, interrupts off. emit: a page is listening and records may go out. */
/* n / d, for n / d < 2^32: the ARM9 has no divide instruction, and the game may be using the divider */
SNDF2 u32 snd_div(u64 n, u32 d)
    {
    u32 q = 0;
    for (int b = 31; b >= 0; b--) if ((n >> b) >= d) { n -= (u64)d << b; q |= 1u << b; }
    return q;
}
/* A sound capture unit writes this ring (Platinum's reverb: channels 1 and 3 play what capture 0 and 1 wrote): the page's
 * sound chip makes it itself. */
/* The ARM9 is to read what is in main memory there now: write back and drop the data cache's lines over it. The ARM9
 * writes White 2's and Black 2's rings itself, so its cache holds the newest music; for a ring written by DMA or the ARM7
 * the cache could hold the last pass. Written back first, a line the game has changed is never lost. */
SNDF2 void snd_fresh(u32 a, u32 bytes)
    {
    for (u32 l = a & ~31u; l < a + bytes; l += 32) __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" : : "r"(l) : "memory");
    drain();
}
SNDF2 int snd_captured(const struct snd_ring *g)
    {
    for (u32 c = 0; c < 2; c++)
    {
        u32 dad = SND9->regs[(0x110 + 8 * c) >> 2] & 0x07FFFFFCu, len = (SND9->regs[(0x114 + 8 * c) >> 2] & 0xFFFF) * 4;
        if (!(SNDREG[0x108 + c] & 0x80)) continue;
        dad = 0x02000000u | (dad & 0x3FFFFCu);
        if (dad < g->sad + g->bytes && g->sad < dad + (len ? len : 4)) return 1;
}
    return 0;
}
SNDF2 void snd_rings(int emit)
    {
    u32 v = R16(VCOUNT), line = v >= 192 ? v : v + 263;
    s32 now = (s32)(ST->frames * 263u + line) - 192;
    for (u32 i = 0; i < SND_RINGS; i++)
    {
        struct snd_ring *g = &SND9->ring[i];
        if (!(g->info & RING_USED)) continue;
        u32 ch = g->info & 15, fmt = (g->info >> 4) & 3, bytes;
        if (!(SND9->regs[ch * 4] >> 31) || snd_chan(ch, &bytes) != g->sad || bytes != g->bytes || snd_captured(g)) { g->info = 0; continue; }
        if (!(g->info & RING_ON))
    {
            if (now - g->t0 > (s32)SND_RING_JUDGE) { g->info = 0; continue; }
            for (u32 k = 0, w = g->bytes >> 2; k < 16; k++) snd_fresh(g->sad + 4 * (w * k / 16), 4);   /* the words snd_check reads */
            if (snd_check(g->sad, g->bytes) == g->check) continue;
            g->info |= RING_ON;
            for (u32 k = SND9->npend; k--; ) if (SND9->pend[k].sad == g->sad) snd_drop(k);
}
        if (now - g->t0 < 0) continue;                      /* the note is later than this line: never, but not worth a silence */
        u32 per = 2 * (0x10000u - (g->info >> 16)), p = snd_div((u64)(u32)(now - g->t0) * 2130u, per);
        u32 spw = fmt ? 2 : 4, nsamp = fmt ? bytes >> 1 : bytes;
        u32 from = g->sent, lo = p + SND_RING_SKIP, to = (p + SND_RING_AHEAD) & ~(spw - 1);
        if ((s32)(from - lo) < 0) { if (g->sent) SND9->ring_missed += lo - from; from = (lo + spw - 1) & ~(spw - 1); }
        if (!emit) { g->sent = to; continue; }
        while ((s32)(to - from) > 0)
    {
            u32 off = from - snd_div(from, nsamp) * nsamp, n = to - from;
            if (n > nsamp - off) n = nsamp - off;
            u32 words = fmt ? n >> 1 : n >> 2, *src = (u32 *)(g->sad + off * (fmt ? 2 : 1));
            if (!words || !snd_room(words + 4, 0)) break;
            snd_fresh((u32)src, words * 4);
            snd_w(0x52000000u | words); snd_w(ST->frames); snd_w(line); snd_w((u32)src);
            for (u32 k = 0; k < words; k++) snd_w(src[k]);
            snd_end(); SND9->ring_words += words; from += words * spw;
}
        g->sent = from;
}
}
SNDF void snd_frame(int emit)
    {
    if (!SND9->on) return;
    u32 hold = SND9->have & 1, other = hold ^ 1, v = R16(VCOUNT);
    volatile u32 *mine = (volatile u32 *)(KZ_SNDLOG + hold * 0x8000u), *log = (volatile u32 *)(KZ_SNDLOG + other * 0x8000u);
    /* hand our slot over, empty, then take the other one */
    mine[1] = 0; mine[2] = v; mine[3] = 0; mine[4] = ST->frames; mine[5] = v; mine[6] = ++SND9->gen; mine[7] = 0; mine[0] = SND_MAGIC;
    drain();
    R8(0x04004052u + hold) = 0x80 | (6 + hold) << 2 | 1;
    R8(0x04004052u + other) = 0x80 | (6 + other) << 2;
    SND9->have = other;
    dc_invalidate((u32)log);
    if (log[0] != SND_MAGIC) return;                        /* not handed over yet (the first frame) */
    u32 n = log[1], lost = log[7], frame = log[4], line = log[5] | (log[6] & 0xFFFF) << 16;
    if (n > SND_RECORDS) n = SND_RECORDS;
    for (u32 a = (u32)log + 32; a < (u32)log + 32 + n * 8; a += 32) dc_invalidate(a);
    if (lost) { SND9->lost += lost; SND9->snap = 1; }
    if (emit && SND9->snap) snd_send_regs(frame, log[5]);  /* the sound chip as it was when this part of the log began */
    for (u32 i = 0; i < n; i++)
    {
        u32 k = log[8 + i * 2], val = log[9 + i * 2], off = k & 0x3FF, size = (k >> 10) & 3;
        SND9->tnow = (s32)(frame * 263u + (k >> 12)) - 192;
        if (off < 0x120) snd_apply(off, size, val);
}
    log[0] = 0;
    snd_rings(emit);
    if (!emit) { SND9->snap = 1; return; }
    for (u32 i = 0; i < n; i += SND_MSG_PAIRS)
    {
        u32 m = n - i > SND_MSG_PAIRS ? SND_MSG_PAIRS : n - i;
        if (!snd_room(4 + m * 2, 0)) { SND9->drops += n - i; SND9->snap = 1; break; }
        snd_w(0x53000000u | m); snd_w(frame); snd_w(line); snd_w(lost);
        for (u32 j = 0; j < m; j++) { snd_w(log[8 + (i + j) * 2]); snd_w(log[9 + (i + j) * 2]); }
        snd_end(); SND9->recs += m;
}
}
