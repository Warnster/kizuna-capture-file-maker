/* Kizuna redraw sender for the DSi: sends what a DS game gives its graphics hardware to a DSpico's USB port.
 *
 * Two things matter most:
 * - code, tables and queue live in the DSi's extra memory (kzmap.h). Nothing is taken from the game's heap, and nothing
 *   the sender reads or writes for itself is in main memory;
 * - the ARM7 sends nothing: it only logs its sound-chip writes for us (kzsnd.c). The ARM9 sends each 1 KB packet as two 512-byte EF card commands moved by the DSi's own DMA
 *   controller: under the SDK's card lock, never waited for.
 *
 * Entered from entry hooks on SDK routines found by signature, one trampoline or veneer per store that writes a graphics
 * register, its own interrupt entry in front of the game's, and the game's idle point (OS_Halt).
 *
 * Packet: u32 magic "KZR1", u16 packet number, u16 words, then up to 254 words of the record stream.
 * Records (first word: letter << 24 | details):
 *   'L' len16, src, words        bulk 3D list sent in full            'R' len16, src     list unchanged since last sent
 *   'C' len16, words             3D command words written by the CPU
 *   'N' port, value              a word written to the 3D command port 0x04000400 + 4 * port. The PC keeps it, see dictat
 *   'K' place << 12 | place      two such writes, the same as the ones last kept at these places       'J' place   one
 *   'W' size << 16 | addr16, val register write at 0x0400xxxx
 *   'M' bytes16, dst, words      memory written (video memory)        'P' unit << 16, dst, bytes, value   memory filled
 *   'Q' bytes16, dst, words      as 'M', and the PC keeps every whole 256-byte piece (dst a multiple of 256), see piece
 *   'B' place, dst               256 bytes written to dst, the same as the piece last kept at this place
 *   'F' 0, frame                 a vertical blank began
 *   'H' words, dst, ctrl, data   a table fed to registers by DMA, one row at the end of each of the 192 lines
 *   'V' line                     the records that follow were made while the display was at this line
 *   'D' mode << 16 | ch, src, dst, ctrl   a DMA this sender does not copy (for the record only)
 *   'D' 0xFD << 16 | first << 15 | seq, 3 words   the game's sound (kzsnd.c), in 'D' records so that readers without sound
 *                                skip it; mode 0xFE is a sync mark and 0xFF the stats lines
 * Written from GBATEK. No SDK code is included. */
typedef unsigned int u32; typedef unsigned short u16; typedef unsigned char u8;
#include "kzmap.h"
#define R32(a) (*(volatile u32 *)(a))
#define R16(a) (*(volatile u16 *)(a))
#define R8(a) (*(volatile u8 *)(a))

#define SLOTS 404u                          /* packets of 1 KB (KZ_RING to KZ_SNDCODE2) */
#define PAYLOAD 254u
#define PKT_MAGIC 0x31525A4Bu               /* "KZR1" */
#define TAB_SIZE 2048u                      /* lists the PC is known to have */
#define TAB_WAYS 8u
#define CHUNK_BYTES 0x2000u
#define BIG_LIST 0x4000u
#ifndef VERIFY_EVERY
#define VERIFY_EVERY 8u
#endif

struct ent { u32 src; u16 len, uses; u32 sum, last; };   /* last: ST->lists when last wanted */
struct st {
    volatile u32 wp, tail;                                 /* 0x00: next word to write; slot being sent */
    u32 dropped, lists, reused, sumwords, runs, runwords;  /* 0x08 */
    u32 logs, enable, droppedwords, frames;                /* 0x20; enable: ST_ENABLE in kzmap.h */
    u32 stalls, stallspins, membytes, fills;               /* 0x30 */
    u32 irqs, game_irq, entry_cpsr, dmaother;              /* 0x40 */
    u32 maxfill, memchunks, palblocks, regw;               /* 0x50 */
    u32 lastv, vmarks, bigl, fillregs;                     /* 0x60 */
    u32 regdma, lastnopc, waitlines, waitmax;              /* 0x70 */
    u32 stuck, game_vbl, seq, busy_at;                     /* 0x80; busy_at: packets waiting before we also send while the game works */
    u32 piece, inflight, credit, exmem;                    /* 0x90 */
    u32 pkts, pieces, chained, polls;                      /* 0xA0 */
    u32 noroom, nopc, yields, yield_on;                    /* 0xB0 */
    u32 yield_at, skip_busy, skip_lock, skip_yield;        /* 0xC0 */
    u32 nirqs, busy_ends, late_ends, idles;                /* 0xD0 */
    u32 vblguard, skip_vbl, flushed, ie_fixes;             /* 0xE0; vblguard bit 0: start nothing in lines 186-262 and 0-7 */
    u32 cardlib, skip_lib, takes, take_waits;              /* 0xF0; cardlib: the SDK card library's state (gen.py), 0 = never send */
    u32 marked, late_marks;                                /* 0x100: this blank's frame mark is made */
    u32 looked, late_blocks, vruns, vrunbytes, linedma, asked, off, offs, bk0, bk1, bk2, bk3, bk4, bk5, bk6, bk7, bk8, bk9;                               /* 0x108: frame of the last idle-time comparison; asked: screen line + 1 at which the DSpico last said it is full; off: see switch_off; bk: bank registers written while off */
    u32 pollspin, endspin, takespin, idle_seen, idle_frames, idle_lines, idle_late, vb_game, vb_ours, vb_idle, stat_at, prof_n;  /* counters sent once a second: see send_stats */
    u32 storm_frame, storm_n, storm_drops, storm_frames;    /* see STORM_MAX */
    u32 away, probe_at, probes, joins, leaves, syncs, sync_bank, sync_off, sync_bytes, sync_zero, sync_frames;  /* see go_away, join, sync_step  */
    u32 gen, gens, off_until, backoff, resumed, ping, ping_gen, pings;   /* gen: ED bits 3-2 (firmware s14), see room(); the rest: see switch_off, kz_vblank */
    u32 aud_at, repairs, learned, ovl_loads, ovl_unknown;   /* repair (audit) and the overlay hook's counts; overlay.S writes ovl_* */
    u32 tick_ok, tick_at, missed, missed_marks;             /* see blanks_missed */
    u32 for_sound;                                          /* set while the sound log asks for room: see SND_KEEP */
};
/* KZ_HOOKS_ONLY (KZ_DEFS=-DKZ_HOOKS_ONLY for gen.py): a test build. Every hook and trampoline stays and is
 * entered, but returns at once; only frame marks and the counters are sent. Measures what the hooks alone cost the game. */
#ifdef KZ_HOOKS_ONLY
#define HOOKS_ONLY 1
#else
#define HOOKS_ONLY 0
#endif
#define ST ((struct st *)KZ_ST)
#define PROF ((u32 *)(KZ_ST + 0x800))        /* 12 places where a blank found the game not done with its frame  */
#define TAB ((struct ent *)KZ_TAB)
#define SHADOW_PAL ((u32 *)KZ_SHADOW)          /* palettes then sprite tables, 4 KB */
#define SHADOW_REG ((u16 *)(KZ_SHADOW + 0x1000))
/* Every display register the game wrote through our hooks, kept even while no page is listening, so that a page that joins
 * late gets the whole picture: many of them cannot be read back. Bytes: engine A 0x000-0x06F, engine B
 * 0x1000-0x106F, the 3D engine's 0x330-0x3BF; WREG says which were written. BKRAW: the bank registers 0x240-0x249, 0x100 |
 * value, 0 if never written. */
#define NFREG 0x170u
#define FREG ((u8 *)(KZ_SHADOW + 0x1100))
#define WREG ((u8 *)(KZ_SHADOW + 0x1280))
#define BKRAW ((u16 *)(KZ_SHADOW + 0x1400))
#define RING ((u32 *)KZ_RING)
#define SPIN_LIMIT 400000u
/* Display register writes the game's interrupt code makes while lines are drawn (a per-line effect, such as the wave at the
 * start of a battle in Pokemon Diamond: about 10 registers on every line). Each logged write costs our code far more than the
 * game's store, so past this many in one frame the rest of that frame's are not logged: the line effect is missing from that
 * frame's picture, but the game never falls behind its own interrupts (Diamond froze at its first battle). */
#ifndef STORM_MAX
#define STORM_MAX 48u
#endif
#define WAIT_LINES_IDLE 8000u                 /* half a second, where the game's interrupts and other threads' card reads go on meanwhile */
#define RESERVE (160u * 254u)
/* Where the game may wait, it waits once less than this is free: at most SLOTS - 300 = 104 packets queued, about 150 ms of a
 * DSi's cable. The more of the queue the game may fill, the longer the sound waits in it behind the pictures: a game that sends
 * more than the cable takes (White 2's title screen on a DSi) keeps it full, and each time the game turns from light to
 * heavy that wait grows from nothing to all the queue holds, and the page's sound runs dry. With 248 packets the wait was
 * 345 ms; with 108 it is 165 ms, and the cable is still never idle while packets wait (emulator, 740 KB/s). */
#ifndef WAIT_FREE
#define WAIT_FREE (300u * 254u)
#endif
/* Where we may not wait (interrupts), a picture write still leaves this much for the game's sound log, which never waits:
 * Black and White's opening filled the queue to the last packet from their interrupts, and about 2,500 of the sound log's
 * writes were thrown away. */
#define SND_KEEP (8u * 254u)
#define WAIT_LINES 100u                       /* about 6 ms without a packet leaving: give up */

#define MCCNT0 0x040001A0u
#define MCCNT1 0x040001A4u
#define MCCMD0 0x040001A8u
#define MCCMD1 0x040001ACu
#define MC_BUSY (1u << 31)
#define SET_WRITE512 0x61486000u
#define SET_READ4 0x27486000u
#define EXMEMCNT 0x04000204u
#define IE 0x04000210u
#define VCOUNT 0x04000006u
#define NDMA1 0x04004120u
#define NDMA_ON (1u << 31)
#define IRQ_NDMA1 (1u << 29)
#define CARD_LOCK 0x027FFFE0u                 /* OSLockWord: u32 lockFlag, u16 ownerID */
#define LOCK_ID 0x7Fu
#define YIELD_LINES 16u

extern void kz_irq(void);
extern void kz_words(const u32 *src, u32 n, u32 entry);
extern char kz_halt[], kz_halt_end[];
void kz_spin(void) __attribute__((noinline));
void kz_spin(void) { __asm__ volatile("nop"); }
static inline u32 cpsr(void) { u32 r; __asm__ volatile("mrs %0, cpsr" : "=r"(r)); return r; }
static inline void set_cpsr_c(u32 v) { __asm__ volatile("msr cpsr_c, %0" : : "r"(v) : "memory"); }
static inline u32 bswap(u32 v) { return (v >> 24) | ((v >> 8) & 0xFF00) | ((v << 8) & 0xFF0000) | (v << 24); }
static inline u32 swp(u32 v, volatile u32 *p) { u32 o; __asm__ volatile("swp %0, %1, [%2]" : "=&r"(o) : "r"(v), "r"(p) : "memory"); return o; }

/* ---- the queue: 1 KB packets, written in place ---- */
static inline u32 head(void) { return ST->wp >> 8; }
static inline u32 wrap(u32 s) { return s >= SLOTS ? s - SLOTS : s; }
static inline u32 waiting(void) { u32 h = head(), t = ST->tail; return h >= t ? h - t : h + SLOTS - t; }         /* finished packets */
static void close_pkt(u32 slot, u32 words)
    {
    u32 *p = &RING[slot * 256]; p[0] = PKT_MAGIC; p[1] = (ST->seq++ & 0xFFFF) | words << 16;
    ST->wp = (wrap(slot + 1) << 8) + 2;                                     /* the sender may take it from here */
    u32 u = waiting(); if (u > ST->maxfill) ST->maxfill = u;
}
static inline void put(u32 w) { u32 p = ST->wp; RING[p] = w; if ((p & 255) == 255) close_pkt(p >> 8, PAYLOAD); else ST->wp = p + 1; }
/* Many words at once: whole runs into the packet, eight at a time. The game waits for this, often in its vertical blank. */
static void putn(const u32 *src, u32 n)
    {
    while (n)
    {
        u32 p = ST->wp, k = 256 - (p & 255); if (k > n) k = n;
        u32 *d = &RING[p]; n -= k; u32 full = (p & 255) + k == 256, left = k;
    __asm__ volatile(
            "1: subs %2, %2, #8\n ldmhsia %0!, {r4-r11}\n stmhsia %1!, {r4-r11}\n bhi 1b\n"
            "addlo %2, %2, #8\n"
            "2: subs %2, %2, #1\n ldrhs r4, [%0], #4\n strhs r4, [%1], #4\n bhi 2b\n"
            : "+r"(src), "+r"(d), "+r"(left) : : "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "cc", "memory");
        if (full) close_pkt(p >> 8, PAYLOAD); else ST->wp = p + k;
}
}
/* A check value of n words (a multiple of 8 goes fast). b adds up every state of a, so where a word sits counts too. */
typedef struct { u32 sum, place; } hv;
static hv hash2(const u32 *src, u32 n)
    {
    u32 a = n, b = 0;
    __asm__ volatile(
        "1: subs %3, %3, #8\n blo 2f\n ldmia %2!, {r4-r11}\n"
        "add %0, r4, %0, ror #31\n add %1, %1, %0\n add %0, r5, %0, ror #31\n add %1, %1, %0\n"
        "add %0, r6, %0, ror #31\n add %1, %1, %0\n add %0, r7, %0, ror #31\n add %1, %1, %0\n"
        "add %0, r8, %0, ror #31\n add %1, %1, %0\n add %0, r9, %0, ror #31\n add %1, %1, %0\n"
        "add %0, r10, %0, ror #31\n add %1, %1, %0\n add %0, r11, %0, ror #31\n add %1, %1, %0\n b 1b\n"
        "2: adds %3, %3, #8\n beq 4f\n"
        "3: ldr r4, [%2], #4\n add %0, r4, %0, ror #31\n add %1, %1, %0\n subs %3, %3, #1\n bne 3b\n 4:\n"
        : "+r"(a), "+r"(b), "+r"(src), "+r"(n) : : "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "cc", "memory");
    /* sum: mix both halves down before joining them. a + b * odd kept a change in the top bits of the last words in the
     * top bits only, where two of them could cancel: Pokemon Black's text window (a glyph's last column moving one pixel)
     * hashed the same and the PC kept the old piece. place must stay as it is: kzview finds kept pieces by it. */
    u32 x = a ^ (a >> 16), y = b ^ (b >> 15);
    x *= 0x85EBCA6Bu; y *= 0xC2B2AE35u; x ^= x >> 13; y ^= y >> 16; x += y * 0x9E3779B1u; x ^= x >> 16;
    hv r; r.sum = x; r.place = (b * 0x85EBCA6Bu) >> 20; if (!r.sum) r.sum = 1; return r;
}
static u32 hash(const u32 *src, u32 n) { return hash2(src, n).sum; }
extern u32 kz_differ(const volatile u32 *x, const u32 *y);                             /* do 32 bytes differ? */
/* 3D command words the PC has (PORT in start.S). Where a pair is kept: a hash of the value mixed with the port. */
#define DICT ((u32 *)KZ_DICT)
#define BLOCKS ((u32 *)KZ_BLOCKS)
#define PEND (*(volatile u32 *)(KZ_ST - 4))                                             /* 0x1000 | the place that waits for a second, or 0 */
static inline u32 dictat(u32 port, u32 val) { u32 x = val + (val << 5); x += x >> 17 | x << 15; x += x << 9; return x >> 20 ^ port << 5; }
static __attribute__((noinline)) void pend_out(void) { u32 v = PEND; PEND = 0; put(0x4A000000u | (v & 0xFFF)); }
/* The PC knows nothing any more. The value written never belongs where it is put, so it can match nothing (0 belongs at
 * port << 5, 1 does not). */
static void forget_words(void) { for (u32 i = 0; i < 4096; i++) { DICT[i] = (i & 31) == 0; BLOCKS[i] = 0; } }
static void flush(void) { if (PEND && waiting() < SLOTS - 1) pend_out(); u32 n = (ST->wp & 255) - 2; if (n && waiting() < SLOTS - 1) { ST->flushed = ST->frames; close_pkt(head(), n); } }

/* ---- the card. Everything here runs with interrupts off. ---- */
static u32 pkt_len(u32 slot) { return 8 + (RING[slot * 256 + 1] >> 16) * 4; }
static int vbl_ok(void) { u32 v = R16(VCOUNT); return !(ST->vblguard & 1) || (v >= 8 && v < 186); }
/* The save chip is read and written by the ARM7 for the game, and the SDK does NOT take the card lock for that: the slot
 * is simply expected to be the ARM7's, as it is whenever the lock is free. Only the card library's own owner word tells
 * (-3: nobody). It is set with interrupts off, and kz_cardtake below is hooked in front of that store. */
static int game_has_card(void) { return !ST->cardlib || R32(ST->cardlib + 8) != (u32)-3; }
static void unlock(void)
    {
    if (R32(CARD_LOCK) != LOCK_ID) { ST->yield_on = 1; ST->yield_at = R16(VCOUNT); ST->yields++; }   /* the game is waiting */
    R16(EXMEMCNT) = (R16(EXMEMCNT) & ~0x0800) | (ST->exmem & 0x0800);                 /* the slot back to whoever had it */
    R16(CARD_LOCK + 4) = 0; R32(CARD_LOCK) = 0;
}
/* Room for a packet? Asks the DSpico (ED: bits 7-4 free packets, bit 1 a viewer is connected) when the last answer is used up. */
static void go_away(void);
static u32 ed(void)
    {
    R8(MCCNT0 + 1) = 0x80; R32(MCCMD0) = bswap(0xED000000u); R32(MCCMD1) = 0; R32(MCCNT1) = MC_BUSY | SET_READ4;
    u32 v = 0, n = 0, m;
    while (!(R32(MCCNT1) & (1u << 23)) && ++n < 4000) ;
    if (n < 4000) v = R32(0x04100010u);
    for (m = 0; m < 4000 && (R32(MCCNT1) & MC_BUSY); m++) ;
    ST->polls++; ST->pollspin += n + m;
    return v;
}
static void switch_off(void);
static int room(void)
    {
    if (ST->credit) return 1;
    u32 v = ed();
    if (v >> 24 != 0x4B) { ST->noroom++; return 0; }
    if (!(v & 2)) { ST->nopc++; go_away(); return 0; }                     /* nobody is watching: throw it away, and stop working until a page comes */
    if (((v >> 2) & 3) != ST->gen)               /* firmware s14: a new page (a reload), or it threw our packets away for a page that
                                                  * stopped reading. Either way the page lacks what we sent: stop, and resend all */
    {
        ST->gen = (v >> 2) & 3; ST->gens++;
        if (ST->enable) { switch_off(); ST->tail = head(); ST->piece = 0; ST->credit = 0; return 0; }
}
    ST->credit = (v >> 4) & 15;
    if (!ST->credit) { ST->noroom++; ST->asked = (ST->frames << 9 | R16(VCOUNT)) + 1; return 0; }
    return 1;
}
static void start_piece(void)                    /* lock held, card idle, a packet waiting, room for it */
    {
    u32 slot = ST->tail;
    if (!ST->piece) ST->credit--;
    R32(NDMA1 + 0x18) = 0;
    __asm__ volatile("mcr p15, 0, %0, c7, c10, 4" : : "r"(0) : "memory");  /* drain the write buffer: the DMA reads memory, not the cache */
    R32(NDMA1 + 0x00) = (u32)&RING[slot * 256 + ST->piece * 128];
    R32(NDMA1 + 0x04) = 0x04100010u;
    R32(NDMA1 + 0x08) = 128; R32(NDMA1 + 0x0C) = 1; R32(NDMA1 + 0x10) = 0;
    R32(NDMA1 + 0x18) = NDMA_ON | (1u << 30) | (4u << 24) | (2u << 10);     /* on, IRQ, card slot, src inc, dst fixed */
    if (!(R32(IE) & IRQ_NDMA1)) { R32(IE) |= IRQ_NDMA1; ST->ie_fixes++; }
    R8(MCCNT0 + 1) = 0x80;                                                   /* enable, ROM mode, no card IRQ */
    R32(MCCMD0) = bswap(0xEF000000u | (ST->pkts & 0xFFFF) << 8 | ST->piece);
    R32(MCCMD1) = bswap(pkt_len(slot) << 16);
    ST->inflight = 1;
    R32(MCCNT1) = MC_BUSY | SET_WRITE512;
}
/* The piece under way is finished. Ends it, then chains the next one under the same lock or lets the card go. */
static void end_piece(int go_on)
    {
    u32 n;
    for (n = 0; n < 4000 && (R32(MCCNT1) & MC_BUSY); n++) ;                 /* the last word may still be on the bus */
    ST->endspin += n; ST->inflight = 0; ST->pieces++;
    if (!ST->piece && pkt_len(ST->tail) > 512) ST->piece = 1;
    else { ST->piece = 0; ST->tail = wrap(ST->tail + 1); ST->pkts++; }
    if (go_on && !game_has_card() && R32(CARD_LOCK) == LOCK_ID && vbl_ok() && !(R32(MCCNT1) & MC_BUSY) && (ST->piece || (waiting() && room())))
    { ST->chained++; start_piece(); return; }
    unlock();
}
static void send(void)
    {
    if (ST->inflight)
    {
        if (!(R32(NDMA1 + 0x18) & NDMA_ON)) { ST->late_ends++; end_piece(1); }   /* its interrupt has not been let in yet */
        return;
}
    if (!waiting() && !ST->piece) return;
    if (ST->asked == (ST->frames << 9 | R16(VCOUNT)) + 1u) return;           /* full a moment ago, on this line of this frame: every question costs the game time, and a packet takes some 17 lines to leave */
    if (game_has_card()) { ST->skip_lib++; return; }
    if (R32(MCCNT1) & MC_BUSY) { ST->skip_busy++; return; }
    if (!vbl_ok()) { ST->skip_vbl++; return; }
    if (ST->yield_on)
    {
        if ((R16(VCOUNT) + 263u - ST->yield_at) % 263u < YIELD_LINES) { ST->skip_yield++; return; }
        ST->yield_on = 0;
}
    if (swp(LOCK_ID, (volatile u32 *)CARD_LOCK) != 0) { ST->skip_lock++; return; }   /* as OS_TryLockByWord */
    R16(CARD_LOCK + 4) = LOCK_ID;
    ST->exmem = R16(EXMEMCNT); R16(EXMEMCNT) = ST->exmem & ~0x0800;          /* the slot to the ARM9 */
    if (R32(MCCNT1) & MC_BUSY) { unlock(); ST->skip_busy++; return; }
    if (!ST->piece && !room()) { unlock(); return; }
    start_piece();
}
/* The game is about to take the card (interrupts are off): let the piece under way finish, about 0.15 ms at most. */
void kz_cardtake(void)
    {
    ST->takes++;
    if (!ST->inflight) return;
    ST->take_waits++;
    u32 n;
    for (n = 0; n < 100000 && (R32(NDMA1 + 0x18) & NDMA_ON); n++) ;
    ST->takespin += n; end_piece(0);
}
static void idle_compare(void);
static void audit(void);
/* In the game's idle time every packet goes at once. While the game works we send only when a backlog has built up. */
__attribute__((used)) void kz_ndma_irq(u32 pc)
    {
    ST->nirqs++;
    int idle = pc - (u32)kz_halt < (u32)(kz_halt_end - kz_halt); if (!idle) ST->busy_ends++;
    if (ST->inflight && !(R32(NDMA1 + 0x18) & NDMA_ON)) end_piece(idle || waiting() > ST->busy_at);
}
static __attribute__((noinline, optimize("Os"), section(".text.snd"))) void snd_idle(void);   /* kzsnd.c */
static __attribute__((noinline, optimize("Os"), section(".text.snd"))) void send_stats(u32 entry);
__attribute__((used)) void kz_idle(void)
    {
    if (ST->idle_seen != ST->frames)                        /* the game's work for this frame is done: how many lines after the blank */
    {
        u32 v = R16(VCOUNT), d = v >= 192 ? v - 192 : v + 71;
        ST->idle_seen = ST->frames; ST->idle_frames++; ST->idle_lines += d; if (d > ST->idle_late) ST->idle_late = d;
}
    if (!ST->enable) return;
    if (HOOKS_ONLY) { u32 f = cpsr(); set_cpsr_c(f | 0x80); send(); set_cpsr_c(f); return; }
    if (ST->looked != ST->frames) { ST->looked = ST->frames; idle_compare(); audit(); }
    u32 f = cpsr(); set_cpsr_c(f | 0x80); ST->idles++; snd_idle(); send();
    /* the counters once a second, here and not in the blank: their speed probe spins for two lines  */
    if (ST->frames - ST->stat_at >= 60 && R16(VCOUNT) < 160) send_stats(0x92);
        set_cpsr_c(f);
}

static inline u32 space(void) { return (SLOTS - 1 - waiting()) * PAYLOAD; }    /* not counting what is left of the open packet */
/* The computer has stopped reading and the queue is full. All our work would be for nothing and only slow the game, so do
 * none until packets leave again: kz_vblank tries once a frame, and goes on when half the queue is free. */
static void switch_off(void)
    {
    ST->enable = 0; ST->off = 1; ST->offs++; ST->ping = 0;
    /* A page that stops reading again soon after we came back (the firmware empties a stuck page's queue every 200 ms) would
     * have us resend everything again and again: wait twice as long each time, up to 10 s. */
    u32 b = ST->frames - ST->resumed < 600 ? (ST->backoff ? ST->backoff * 2 : 30) : 0;
    ST->backoff = b > 600 ? 600 : b; ST->off_until = ST->frames + ST->backoff;
    for (u32 i = 0; i < 10; i++) (&ST->bk0)[i] = 0;
}
/* Wait until n words fit, sending meanwhile. Interrupts are let in while waiting if they were allowed when the game
 * called us and we are not inside an interrupt handler (a nested interrupt in IRQ mode would overwrite its return
 * address). Gives up only when no packet has left for WAIT_LINES. */
static __attribute__((noinline, optimize("Os"), section(".text.snd"))) void snd_sample(int share);   /* kzsnd.c */
static __attribute__((noinline)) int need_more(u32 n, u32 entry)
    {
    int let = !(entry & 0x80) && (entry & 0x1F) != 0x12;
    u32 want = let ? n + WAIT_FREE : ST->for_sound ? n : n + SND_KEEP;   /* where we may wait, leave room for where we may not */
    if (space() >= want) return 1;
    if (space() >= n && ST->stuck == ST->pieces + 1) { send(); return 1; }
    if (ST->stuck == ST->pieces + 1) { send(); if (waiting() >= SLOTS - 8) switch_off(); ST->droppedwords += n; return 0; }
    ST->stalls++;
    u32 spins = 0, line = R16(VCOUNT), waited = 0, quiet = 0, sent = ST->pieces, shared = 0;
    while (space() < want)
    {
        u32 now = R16(VCOUNT);
        if (now != line) { u32 d = now >= line ? now - line : now + 263 - line; waited += d; quiet += d; line = now; }
        if (ST->pieces != sent) { sent = ST->pieces; quiet = 0; spins = 0; }
        if (quiet > (let ? WAIT_LINES_IDLE : WAIT_LINES) || ++spins > (let ? 20u * SPIN_LIMIT : SPIN_LIMIT))
    {
            ST->stuck = ST->pieces + 1; if (space() >= n) return 1;
            switch_off();
            ST->droppedwords += n; ST->waitlines += waited; ST->dropped++;
            if (waited > ST->waitmax) ST->waitmax = waited;
            return 0;
}
        send();
        if (!ST->enable) { ST->droppedwords += n; return 0; }   /* send saw the page go, or a new one (room) */
        if (let && !shared) { shared = 1; snd_sample(1); }       /* the game waits for the cable: a late sample's share goes now  */
        if (let) set_cpsr_c(cpsr() & ~0x80u);
        kz_spin(); ST->stallspins++;
        if (let) set_cpsr_c(cpsr() | 0x80u);
}
    ST->waitlines += waited; if (waited > ST->waitmax) ST->waitmax = waited;
    return 1;
}
/* Called before every record: room for it, and the 3D write that waits for a second one goes first. */
static inline int need(u32 n, u32 entry)
    {
    if (PEND) n++;
    if ((ST->wp & 255) + n >= 256 && !need_more(n, entry)) return 0;
    if (PEND) pend_out();
    return 1;
}
#include "kzsnd.c"                                          /* game sound: the ARM7's sound-chip writes, once a frame */
/* ---- what the PC's video memory holds ----
 * Games upload the same pictures again and again. One check value for every 256 bytes of the nine banks tells which pieces
 * the PC already has; those are not sent. It goes by bank, not by address: games swap banks behind an address, and what is
 * in a bank stays. The bank registers cannot be read back, but every write to them passes kz_w. Anything that may change
 * video memory some other way (single stores, fills, picture capture, the ARM7) makes the pieces unknown. */
#define VBLOCKS 2624u
#define VHASH ((u32 *)KZ_VHASH)
struct vb { u32 base[9], clean, cap[4], skipped, wiped, known; };       /* base: address (24 bits) the bank answers at, NOWHERE if none we handle; cap: frame until which a capture may write it */
#define VB ((struct vb *)(KZ_VHASH + 0x2C00))
#define NOWHERE 0xFF000000u                                 /* 0 (before the first write to its register) is not special: LCDC bases are not 0 and a wrong guess only costs a resend */
static const u32 vsize[9] = { 0x20000, 0x20000, 0x20000, 0x20000, 0x10000, 0x4000, 0x4000, 0x8000, 0x4000 };
static const u32 vstart[9] = { 0, 0x20000, 0x40000, 0x60000, 0x80000, 0x90000, 0x94000, 0x98000, 0xA0000 };   /* also the place in LCDC space */
static void vforget(u32 at, u32 bytes) { for (u32 b = at >> 8; b <= (at + bytes - 1) >> 8 && b < VBLOCKS; b++) VHASH[b] = 0; }
static void vclear(void) { if (VB->clean) return; VB->clean = 1; VB->wiped++; vforget(0, VBLOCKS * 256); }
static void vbank(u32 reg, u32 v)                           /* reg: 0-9 for 0x04000240-9 */
    {
    if (reg == 7 || reg > 9) return;
    u32 i = reg > 7 ? reg - 1 : reg, mst = v & (i == 0 || i == 1 || i > 6 ? 3 : 7), o = (v >> 3) & 3, b = NOWHERE;
    if (!(v & 0x80)) ;
    else if (!mst) b = 0x800000 + vstart[i];
    else if (i < 4)
    {
        if (mst == 1) b = o * 0x20000;
        else if (mst == 2 && i < 2) b = 0x400000 + (o & 1) * 0x20000;
        else if (mst == 2) vforget(vstart[i], vsize[i]);    /* the ARM7's */
        else if (mst == 4) b = i == 2 ? 0x200000 : 0x600000;
}
    else if (i == 4) { if (mst < 3) b = (mst - 1) * 0x400000; }
    else if (i < 7) { if (mst < 3) b = (mst - 1) * 0x400000 + (o & 1) * 0x4000 + (o >> 1) * 0x10000; }
    else if (i == 7) { if (mst == 1) b = 0x200000; }
    else if (mst < 3) b = mst == 1 ? 0x208000 : 0x600000;
    VB->base[i] = b;
}
/* Where in the banks an address of video memory lies, and how far that bank goes on; -1 if in none or more than one. */
static int vfind(u32 a, u32 *left)
    {
    a &= 0xFFFFFF;
    if (a >= 0x800000) a &= 0x8FFFFF; else { u32 g = a >> 21; a = g << 21 | (a & (g == 0 ? 0x7FFFF : g == 2 ? 0x3FFFF : 0x1FFFF)); }
    int at = -1;
    for (u32 i = 0; i < 9; i++)
    {
        u32 o = a - VB->base[i]; if (o >= vsize[i]) continue;
        if (at >= 0) return -1;
        at = vstart[i] + o; *left = vsize[i] - o;
}
    return at;
}
/* A capture into this bank may be under way or about to start. */
static inline int vcapture(u32 at) { return at < 0x80000 && ST->frames <= VB->cap[at >> 17]; }
static void vtouch(u32 a, u32 bytes)                        /* written, contents not looked at */
    {
    if (VB->clean) return;
    u32 left; int at = vfind(a, &left);
    if (at < 0 || left < bytes) vclear(); else vforget(at, bytes);
}
/* ---- repair  ----
 * A capture file can miss a graphics writer: the game still writes video memory, the viewer does not hear of it. Once a
 * frame, in the game's idle time, look at a few pieces of the banks the CPU can see and compare each with the check value of
 * what the viewer was sent (VHASH). One that differs was written by code the file does not know: send it again (repairs). A
 * piece with no check value (last written by single stores or a fill) is taken as the viewer has it (learned), so a later
 * miss in it is seen. Not while a DMA may be writing video memory, a capture may be writing the bank, or a resend runs. */
#ifndef AUDIT_PIECES
#define AUDIT_PIECES 16u
#endif
static __attribute__((noinline, optimize("Os"))) void audit(void)
    {
    if (ST->sync_bank || ST->off) return;
    for (u32 c = 0; c < 4; c++) if (R32(0x040000B8u + 12 * c) & 0x80000000u) return;
    for (u32 done = 0, tries = 0; done < AUDIT_PIECES && tries < VBLOCKS; tries++)
    {
        u32 b = ST->aud_at; ST->aud_at = b + 1 >= VBLOCKS ? 0 : b + 1;
        u32 at = b << 8, i = 0;
        while (i < 8 && at >= vstart[i] + vsize[i]) i++;
        if (VB->base[i] == NOWHERE || vcapture(at)) continue;
        u32 addr = 0x06000000u + VB->base[i] + (at - vstart[i]), left;
        if (vfind(addr, &left) != (int)at) continue;          /* two banks answer there */
        done++;
        u32 f = cpsr(); set_cpsr_c(f | 0x80);
        u32 *e = &VHASH[b]; u32 here = hash2((const u32 *)addr, 64).sum ^ at; if (!here) here = 1;
        if (!*e) { *e = here; VB->clean = 0; ST->learned++; }
        else if (*e != here && need(67, 0x92))
    {
            u32 v = R16(VCOUNT); if (v < 192) v = 0x200;
            if (ST->lastv != v) { put(0x56000000u | v); ST->lastv = v; }
            put(0x4D000000u | 256); put(addr); putn((const u32 *)addr, 64);
            *e = here; ST->repairs++;
}
        set_cpsr_c(f);
}
}
static void vcapset(u32 size, u32 addr, u32 val)            /* the capture register is written */
    {
    for (u32 b = 0; b < 4; b++) if (size != 4 || ((val >> 16) & 3) == b) { VB->cap[b] = ST->frames + 2; if (!VB->clean) vforget(vstart[b], 0x20000); }
}

/* Single stores to video memory from the game's own loops, one trampoline call each: collected into runs of neighbouring
 * addresses. Every other record first closes the run (vtag, frame_mark), so the order stays the game's. */
#define RUN_WORDS 62
#define RUNS 4u                                             /* a movie decoder writes two picture lines side by side */
/* A picture written this way is thousands of stores that each go on where a run ends. start.S adds those by itself:
 * `next` is the address that goes on with a run (0: not in use), `dst` where its value goes in the buffer, `lim` the
 * address the run must not go past: it is full there, or another open run starts there. The rest comes to run_store.
 * Open runs never overlap, so their order among themselves does not matter. */
struct runs { u32 next[RUNS]; struct { u32 dst, lim; } p[RUNS]; u32 at[RUNS], open, last; };
#define RUN ((struct runs *)KZ_RUNS)
#define RUN_BUF(i) ((u32 *)(KZ_RUN + 256 * (i)))
#define run_open (RUN->open)
static void run_put(u32 i, u32 entry)
    {
    u32 at = RUN->at[i], n = RUN->next[i] - at, nw = (n + 3) >> 2; RUN->next[i] = 0; run_open--; vtouch(at, n);
    if (!need(nw + 2, entry)) return;
    put(0x4D000000u | n); put(at); putn(RUN_BUF(i), nw); ST->vruns++; ST->vrunbytes += n;
}
static void run_close(u32 entry)
    {
    for (u32 i = 0; i < RUNS; i++) if (RUN->next[i]) run_put(i, entry);
}
/* The display line; 0x400 added while a visible line is still being drawn (before its horizontal blank): the screen
 * hardware takes a write made then for this line, one made in the blank for the next. */
static inline u32 vnow(void)
    {
    u32 x = R32(0x04000004), v = (x >> 16) & 0x1FF;
    return v < 192 && !(x & 2) ? v | 0x400 : v;
}
static inline void vtag(u32 entry)
    {
    if (run_open) run_close(entry);
    u32 v = vnow();
    if (v == ST->lastv) return;
    if (!need(1, entry)) return;
    put(0x56000000u | v); ST->lastv = v; ST->vmarks++;
}
static inline void fill_mark(void) { if (waiting() > ST->busy_at) send(); }

/* Our interrupt entry sits in front of the game's. Put it back whenever the game has replaced it. */
static void install(void)
    {
    u32 ic; __asm__ volatile("mrc p15, 0, %0, c2, c0, 1" : "=r"(ic));           /* let the instruction cache hold our code */
    if (!(ic & 1)) __asm__ volatile("mcr p15, 0, %0, c2, c0, 1" : : "r"(ic | 1) : "memory");
    u32 dtcm; __asm__ volatile("mrc p15, 0, %0, c9, c1, 0" : "=r"(dtcm));
    volatile u32 *vec = (volatile u32 *)((dtcm & ~0xFFFu) + 0x3FFC);
    u32 cur = *vec;
    if (cur != (u32)kz_irq && cur) { ST->game_irq = cur; *vec = (u32)kz_irq; }
}

/* ---- 3D command stream ---- */
void kz_run(const u32 *src, u32 len);
void kz_list(const u32 *src, u32 len)
    {
    u32 entry = ST->entry_cpsr;
    if (!ST->enable || !len) return;
    install();
    if (HOOKS_ONLY) return;
    ST->lists++;
    u32 h = (((u32)src >> 2) * 0x9E3779B1u) >> 21;
    struct ent *e = 0, *victim = &TAB[h];
    for (u32 k = 0; k < TAB_WAYS; k++)
    {
        struct ent *c = &TAB[(h + k) & (TAB_SIZE - 1)];
        if (c->src == (u32)src) { e = c; break; }
        if (!c->src) { victim = c; break; }
        if (c->last < victim->last) victim = c;           /* replace the one wanted longest ago */
}
    if (e) e->last = ST->lists;
    u32 sum = 0; int known = 0;
    if (e && e->len == len && VERIFY_EVERY > 1 && (++e->uses % VERIFY_EVERY) != 0) known = 1;
    else { sum = hash(src, len); ST->sumwords += len; known = e && e->len == len && e->sum == sum; }
    if (known) { if (!need(2, entry)) return; put(0x52000000u | (len & 0xFFFF)); put((u32)src); ST->reused++; fill_mark(); return; }
    if (len > BIG_LIST) { ST->bigl++; kz_run(src, len); return; }      /* too long to keep: send as plain words */
    if (!sum) sum = hash(src, len);
    if (!need(len + 2, entry)) return;
    put(0x4C000000u | len); put((u32)src);
    putn(src, len);
    if (!e) e = victim;
    e->src = (u32)src; e->len = len; e->sum = sum; e->uses = 1; e->last = ST->lists;
    fill_mark();
}
void kz_run(const u32 *src, u32 len)
    {
    u32 entry = ST->entry_cpsr;
    if (!ST->enable || !len) return;
    install();
    if (HOOKS_ONLY) return;
    if (len <= 64) { kz_words(src, len, entry); ST->runs++; ST->runwords += len; return; }
    for (u32 done = 0; done < len; )
    {
        u32 n = len - done; if (n > 0x800) n = 0x800;
        if (!need(n + 1, entry)) return;
        put(0x43000000u | n); putn(src + done, n);
        done += n;
}
    ST->runs++; ST->runwords += len; fill_mark();
}

/* ---- single register writes (from trampolines and veneers) ---- */
static const u16 regs[] = {
    0x000, 0x002, 0x008, 0x00A, 0x00C, 0x00E, 0x048, 0x04A, 0x050, 0x052, 0x06C,      /* not 0x064: the hardware clears capture's enable bit itself */
    0x1000, 0x1002, 0x1008, 0x100A, 0x100C, 0x100E, 0x1048, 0x104A, 0x1050, 0x1052, 0x106C, 0x304 };
#define NREGS (sizeof regs / sizeof regs[0])
/* regs[] index of engine A's register at offset 2 * n (add 11 for engine B), 0xFF: not watched */
#define X 0xFF
static const unsigned char REGIX[0x38] = {
    0, 1, X, X, 2, 3, 4, 5,  X, X, X, X, X, X, X, X,  X, X, X, X, X, X, X, X,  X, X, X, X, X, X, X, X,
    X, X, X, X, 6, 7, X, X,  8, 9, X, X, X, X, X, X,  X, X, X, X, X, X, 10, X };
#undef X
/* A logged write to one of the registers the frame comparison watches updates its copy, so the comparison does not
 * send it again at the start of the frame. */
static void shadow_reg(u32 size, u32 addr, u32 val)
    {
    u32 r = addr & 0xFFF; if (r >= 0x70 && r - 0x302 > 5) return;           /* most writes: the 3D engine's */
    for (u32 k = 0; k < size; k += 2)
    {
        u32 a = (addr + k) & 0xFFFE & 0x1FFF, i = a == 0x304 ? 22u : (a & 0xFFF) < 0x70 ? REGIX[(a & 0xFFF) >> 1] : 0xFFu;
        if (i == 0xFF) continue;
        if (a & 0x1000) i += 11;
        SHADOW_REG[i] = size == 1 ? ((SHADOW_REG[i] & ~(0xFFu << ((addr & 1) * 8))) | ((val & 0xFF) << ((addr & 1) * 8))) : (u16)(val >> (8 * k));
}
}
static void run_store(u32 size, u32 addr, u32 val, u32 entry)
    {
    if (size == 1) return;                                  /* the hardware ignores them */
    addr &= ~(size - 1);
    u32 end = addr + size, r = RUNS, f = RUNS, lim = addr + RUN_WORDS * 4;
    for (u32 i = 0; i < RUNS; i++)
    {
        u32 nx = RUN->next[i], at = RUN->at[i];
        if (!nx) { f = i; continue; }
        if (addr < nx && end > at) { run_close(entry); r = RUNS; f = 0; lim = addr + RUN_WORDS * 4; break; }    /* written again: keep the order */
        if (addr == nx && end <= at + RUN_WORDS * 4) r = i;
        else if (at >= end && at < lim) lim = at;
}
    if (r == RUNS)
    {
        if (!run_open) vtag(entry);                         /* the line the first of them starts on */
        else if (f == RUNS) { f = RUN->last++ % RUNS; run_put(f, entry); }
        for (u32 i = 0; i < RUNS; i++) if (RUN->next[i] && RUN->next[i] <= addr && RUN->p[i].lim > addr) RUN->p[i].lim = addr;
        r = f; RUN->at[r] = addr; run_open++; RUN->p[r].dst = (u32)RUN_BUF(r);
}
    else { u32 full = RUN->at[r] + RUN_WORDS * 4; if (full < lim) lim = full; }
    u32 d = RUN->p[r].dst;
    if (size == 2) R16(d) = val; else if (d & 2) { R16(d) = val; R16(d + 2) = val >> 16; } else R32(d) = val;
    RUN->p[r].dst = d + size; RUN->p[r].lim = lim; RUN->next[r] = end;
}
/* A 3D command port write that PORT could not place because the packet is nearly full: send that off, begin the next. */
__attribute__((used)) void port_store(u32 addr, u32 val, u32 entry)
    {
    if (!ST->enable) return;
    if (!need(8, entry)) return;
    u32 n = (ST->wp & 255) - 2, port = (addr & 0x1FC) >> 2, at = dictat(port, val);
    if (n > 249) { close_pkt(head(), n); fill_mark(); }
    if (DICT[at] == val) { PEND = 0x1000 | at; return; }
    DICT[at] = val; put(0x4E000000u | port); put(val);
}
/* Keeps FREG, WREG and BKRAW (above) for every register write we see, working or not. */
/* The registers track() keeps: display A, bank settings, 3D display, display B. Anything else (above all the 3D
 * command FIFO and ports, which a game writes thousands of times a frame) costs a compare and nothing more. */
static inline int tracked(u32 lo, u32 hi)                  /* does [lo, hi) touch one of them */
    {
    return (lo < 0x04000070u && hi > 0x04000000u) || (lo < 0x0400024Au && hi > 0x04000240u) ||
           (lo < 0x040003C0u && hi > 0x04000330u) || (lo < 0x04001070u && hi > 0x04001000u);
}
static __attribute__((noinline, optimize("Os"))) void track(u32 size, u32 addr, u32 val)
    {
    if (!tracked(addr, addr + size)) return;
    for (u32 k = 0; k < size; k++)
    {
        u32 o = addr + k - 0x04000000u, b = val >> (8 * k) & 0xFF, i;
        if (o - 0x240u < 10) { if (o != 0x247) BKRAW[o - 0x240] = 0x100 | b; continue; }
        if (o < 0x70) { if (o - 4 < 4 || o - 0x64 < 8) continue; i = o; }       /* not DISPSTAT, VCOUNT, the capture register or the FIFO */
        else if (o - 0x1000u < 0x70) i = 0x70 + o - 0x1000;
        else if (o - 0x330u < 0x90) i = 0xE0 + o - 0x330;
        else continue;
        FREG[i] = b; WREG[i] = 1;
}
}
static __attribute__((noinline, optimize("Os"))) void track_block(const u8 *src, u32 dst, u32 bytes, u32 unit, int fill, u32 val)
    {
    if ((dst >> 13) != (0x04000000u >> 13) || !tracked(dst, dst + bytes)) return;
    for (u32 i = 0; i < bytes; i += unit) track(unit, dst + i, fill ? val : unit == 4 ? *(const u32 *)(src + i) : *(const u16 *)(src + i));
}
void kz_w(u32 size, u32 addr, u32 val)
    {
    u32 entry = ST->entry_cpsr;
    track(size, addr, val);
    if (!ST->enable) { if ((addr >> 13) == (0x04000000u >> 13)) install(); return; }     /* keep our interrupt entry: it looks for a page */
    if (HOOKS_ONLY) { if (addr == ST->cardlib + 8 && val != (u32)-3) kz_cardtake(); install(); return; }
    if ((entry & 0x1F) == 0x12 && (addr & ~0x1000u) - 0x04000000u < 0x70 && R16(VCOUNT) < 192)
    {
        if (ST->storm_frame != ST->frames) { if (ST->storm_n > STORM_MAX) ST->storm_frames++; ST->storm_frame = ST->frames; ST->storm_n = 0; }
        if (++ST->storm_n > STORM_MAX) { ST->storm_drops++; return; }
}
    if (size == 4 && addr - 0x04000400u < 0x200) { port_store(addr, val, entry); return; }
    if ((addr >> 24) == 0x06) { install(); run_store(size, addr, val, entry); return; }
    if ((addr >> 13) != (0x04000000u >> 13)) { if (addr == ST->cardlib + 8 && val != (u32)-3) kz_cardtake(); return; }   /* a card library compiled as Thumb */
    install();
    u32 r = addr - 0x04000240u; if (r < 10) for (u32 k = 0; k < size; k++) vbank(r + k, val >> (8 * k) & 0xFF);
    if (addr - 0x04000064u < 4 && (val >> (8 * (3 - (addr & 3)))) & 0x80) vcapset(size, addr, val);
    vtag(entry); if (!need(2, entry)) return;
    put(0x57000000u | (size << 16) | (addr & 0xFFFF)); put(val); ST->logs++; shadow_reg(size, addr, val); fill_mark();
}

/* ---- memory ---- */
static inline int is_vram(u32 a);
/* The words of one block store, in order. */
void kz_stm(u32 addr, u32 list, const u32 *saved)
    {
    u32 w[16], n = 0;
    if (!ST->enable)
    {
        if ((addr >> 13) == (0x04000000u >> 13)) for (u32 i = 0; i < 15; i++) if (list & (1u << i)) { track(4, addr, saved[i == 14 ? 13 : i]); addr += 4; }
        return;
}
    if (HOOKS_ONLY) { install(); return; }
    for (u32 i = 0; i < 15; i++) if (list & (1u << i)) w[n++] = saved[i == 14 ? 13 : i];
    if ((addr & ~0x3Fu) == 0x04000400u) { kz_run(w, n); return; }
    if (is_vram(addr)) { install(); for (u32 i = 0; i < n; i++) run_store(4, addr + 4 * i, w[i], ST->entry_cpsr); return; }
    if ((addr >> 13) == (0x04000000u >> 13)) for (u32 i = 0; i < n; i++) kz_w(4, addr + 4 * i, w[i]);
}
static inline int is_vram(u32 a) { return (a >> 24) == 0x06; }
static int mem_send(u32 letter, const u8 *src, u32 dst, u32 bytes, u32 unit)            /* 0: some of it was lost */
    {
    u32 entry = ST->entry_cpsr;
    vtag(entry);
    for (u32 done = 0; done < bytes; )
    {
        u32 n = bytes - done, m = CHUNK_BYTES - ((dst + done) & 255); if (n > m) n = m;      /* never cuts a 256-byte piece */
        u32 nw = (n + 3) >> 2;
        if (!need(nw + 2, entry)) return 0;
        put(letter | n); put(dst + done);
        if (!(((u32)src + done) & 3))
        putn((const u32 *)(src + done), nw);
            else
    {
            const u16 *s = (const u16 *)(src + done);
            for (u32 i = 0; i < nw; i++) { u32 lo = s[2 * i], hi = (2 * i + 1) * 2 < n ? s[2 * i + 1] : 0; put(lo | (hi << 16)); }
}
        done += n; ST->memchunks++;
}
    ST->membytes += bytes; fill_mark(); return 1;
}
static inline void mem_copy(const u8 *src, u32 dst, u32 bytes, u32 unit) { mem_send(0x4D000000u, src, dst, bytes, unit); }
/* A copy to video memory. Whole 256-byte pieces that are already there are left out; those the PC has from another place
 * or time (games upload the same few pictures in turn) go as their place in BLOCKS. */
struct pending { const u8 *src; u32 dst, bytes, letter, unit; };
static void vsend(struct pending *p)
    {
    if (p->bytes && !mem_send(p->letter, p->src, p->dst, p->bytes, p->unit)) { VB->clean = 0; vclear(); forget_words(); }
    p->bytes = 0;
}
static void vadd(struct pending *p, u32 letter, const u8 *src, u32 dst, u32 n)
    {
    if (p->bytes && p->letter != letter) vsend(p);
    if (!p->bytes) { p->src = src; p->dst = dst; p->letter = letter; }
    p->bytes += n;
}
static void vmem_copy(const u8 *src, u32 dst, u32 bytes, u32 unit)
    {
    struct pending p; p.bytes = 0; p.unit = unit; u32 entry = ST->entry_cpsr;
    while (bytes)
    {
        u32 left; int at = vfind(dst, &left);
        if (at < 0) { vclear(); vadd(&p, 0x4D000000u, src, dst, bytes); break; }
        if (left > bytes) left = bytes;
        int look = !vcapture(at) && !((u32)src & 3); u32 letter = look ? 0x51000000u : 0x4D000000u; bytes -= left;
        while (left)
    {
            u32 n = 256 - (at & 255); if (n > left) n = left;
            u32 *e = &VHASH[(u32)at >> 8];
            if (n < 256 || !look) { *e = 0; vadd(&p, letter, src, dst, n); }
            else
    {
                hv h = hash2((const u32 *)src, 64); u32 here = h.sum ^ (u32)at; if (!here) here = 1;     /* by place in the bank, not address: games write a bank through one address and show it at another (repair) */
                if (*e == here) { vsend(&p); VB->skipped++; }
                else if (BLOCKS[h.place] == h.sum)
    {
                    vsend(&p); vtag(entry);
                    if (need(2, entry)) { put(0x42000000u | h.place); put(dst); *e = here; VB->clean = 0; VB->known++; } else *e = 0;
}
                else { BLOCKS[h.place] = h.sum; *e = here; VB->clean = 0; vadd(&p, letter, src, dst, n); }
}
            src += n; dst += n; at += n; left -= n;
}
}
    vsend(&p);
}
static void mem_fill(u32 val, u32 dst, u32 bytes, u32 unit)
    {
    u32 entry = ST->entry_cpsr; if (is_vram(dst)) vtouch(dst, bytes);
    vtag(entry);
    if (!need(4, entry)) return; put(0x50000000u | (unit << 16)); put(dst); put(bytes); put(val); ST->fills++; fill_mark();
}
static inline int is_palobj(u32 a) { return (a >> 24) == 0x05 || (a >> 24) == 0x07; }
static void palobj_update(const u8 *src, u32 dst, u32 bytes, u32 unit, int fill, u32 val)
    {
    /* send the data and keep the per-frame comparison's copy in step, so the frame comparison only catches the rest */
    u32 off = dst & 0x7FF, base = (dst >> 24) == 0x05 ? 0 : 2048;
    if ((dst & 0x00FFF800u) != 0 || off + bytes > 2048) return;                 /* only engine areas at 05000000/07000000 + 0..7FF and the B halves */
    u8 *sh = (u8 *)SHADOW_PAL + base + off;
    if (!fill && ST->frames > 1 && !(((u32)src | off | bytes) & 31))        /* the usual whole table: the 32-byte pieces that changed */
    {
        for (u32 i = 0, from = 0, on = 0; ; i += 32)
    {
            int d = i < bytes && kz_differ((const u32 *)(src + i), (const u32 *)(sh + i));
            if (d && !on) { from = i; on = 1; }
            if (!d && on) { on = 0; mem_copy(src + from, dst + from, i - from, unit); for (u32 k = from; k < i; k += 4) R32(sh + k) = R32(src + k); }
            if (i >= bytes) return;
}
}
    if (ST->frames > 1)                                     /* games copy whole sprite tables every frame, some in pieces of 6 bytes: skip what has not changed */
    {
        u32 diff = 0; const u16 *a = (const u16 *)src, *b = (const u16 *)sh;
        for (u32 i = 0; i < bytes >> 1 && !diff; i++) diff = (fill ? (u16)(val >> (unit == 4 && i & 1 ? 16 : 0)) : a[i]) ^ b[i];
        if (!diff) return;
}
    if (fill) mem_fill(val, dst, bytes, unit); else mem_copy(src, dst, bytes, unit);
    for (u32 i = 0; i < bytes; i++) sh[i] = fill ? (u8)(val >> (8 * (i & (unit - 1)))) : src[i];
}
static void regs_copy(const u8 *src, u32 dst, u32 bytes, u32 unit)
    {
    for (u32 i = 0; i < bytes; i += unit) kz_w(unit, dst + i, unit == 4 ? *(const u32 *)(src + i) : *(const u16 *)(src + i));
}

/* CPU copies and fills (SDK routines). What else changes palettes and sprite tables is found by the per-frame comparison. */
void kz_copy(const u8 *src, u32 dst, u32 bytes, u32 unit)
    {
    if (!ST->enable) { if (bytes) track_block(src, dst, bytes, unit, 0, 0); return; }
    if (!bytes) return;
    install();
    if (HOOKS_ONLY) return;
    if (is_vram(dst)) vmem_copy(src, dst, bytes, unit);
    else if (is_palobj(dst)) palobj_update(src, dst, bytes, unit, 0, 0);
    else if ((dst >> 13) == (0x04000000u >> 13)) regs_copy(src, dst, bytes, unit);
}
void kz_fill(u32 val, u32 dst, u32 bytes, u32 unit)
    {
    if (!ST->enable) { if (bytes) track_block(0, dst, bytes, unit, 1, val); return; }
    if (!bytes) return;
    install();
    if (HOOKS_ONLY) return;
    if (is_vram(dst)) mem_fill(val, dst, bytes, unit);
    else if (is_palobj(dst)) palobj_update(0, dst, bytes, unit, 1, val);
    else if ((dst >> 13) == (0x04000000u >> 13)) for (u32 i = 0; i < bytes; i += unit) kz_w(unit, dst + i, val);
}
void kz_copyfifo(const u32 *src, u32 dst, u32 bytes) { if ((dst & ~0x3Fu) == 0x04000400u) kz_run(src, bytes >> 2); }
void kz_send(const u32 *src, u32 dst, u32 words) { if ((dst & ~0x3Fu) == 0x04000400u) kz_run(src, words); }

/* DMA set-up (SDK): dmaNo, src, dst, control. Called before the transfer runs, so the source is still as sent. */
void kz_dma(u32 ch, u32 src, u32 dst, u32 ctrl)
    {
    u32 entry = ST->entry_cpsr;
    if (!(ctrl & 0x80000000u)) return;
    if (!ST->enable)                                        /* not working: only keep the registers it sets */
    {
    u32 unit = (ctrl & (1u << 26)) ? 4 : 2, count = ctrl & 0x1FFFFF, mode = (ctrl >> 27) & 7, srcmode = (ctrl >> 23) & 3;
        if ((dst >> 13) != (0x04000000u >> 13) || (mode != 0 && mode != 1) || (ctrl & (1u << 25)) || !count || count > 0x200) return;
        u32 dstep = ((ctrl >> 21) & 3) == 2 ? 0 : unit, sstep = srcmode == 1 ? (u32)-unit : (srcmode == 0 ? unit : 0);
        if (!tracked(dst, dst + (dstep ? count * unit : unit))) return;  /* the 3D FIFO and the like: nothing to keep */
        for (u32 i = 0; i < count; i++) track(unit, dst + i * dstep, unit == 4 ? R32(src + i * sstep) : R16(src + i * sstep));
        return;
}
    install();
    if (HOOKS_ONLY) return;
    u32 unit = (ctrl & (1u << 26)) ? 4 : 2, count = ctrl & 0x1FFFFF, mode = (ctrl >> 27) & 7, srcmode = (ctrl >> 23) & 3;
    if (!count) count = 0x200000;
    if ((dst & ~0x3Fu) == 0x04000400u && unit == 4 && srcmode == 0) { kz_list((const u32 *)src, count); return; }
    if ((src & ~0xFu) == 0x040000E0u && (mode == 0 || mode == 1) && !(ctrl & (1u << 25)))      /* from the DMA fill registers */
    {
        u32 val = unit == 4 ? R32(src) : R16(src); ST->fillregs++;
        if (is_vram(dst)) mem_fill(val, dst, count * unit, unit);
        else if (is_palobj(dst)) palobj_update(0, dst, count * unit, unit, 1, val);
        else if ((dst >> 13) == (0x04000000u >> 13)) for (u32 i = 0; i < count; i++) kz_w(unit, dst + (((ctrl >> 21) & 3) == 2 ? 0 : i * unit), val);
        return;
}
    if (is_palobj(dst) && srcmode != 2 && (mode == 0 || mode == 1) && !(ctrl & (1u << 25)))
    {   /* in the blank (or started by it): left to idle_compare, which tags it with the blank; the game's work right after
         * the blank must not wait for ours (about two lines for each 1 KB sprite table) */
        if (mode == 0 && R16(VCOUNT) < 192) palobj_update((const u8 *)src, dst, count * unit, unit, 0, 0);
        return;
}
    if ((dst >> 13) == (0x04000000u >> 13) && (mode == 0 || mode == 1) && !(ctrl & (1u << 25)) && srcmode != 2)   /* a block of registers */
    {
        u32 dstep = ((ctrl >> 21) & 3) == 2 ? 0 : unit, sstep = srcmode == 1 ? (u32)-unit : (srcmode == 0 ? unit : 0);
        for (u32 i = 0; i < count; i++) kz_w(unit, dst + i * dstep, unit == 4 ? R32(src + i * sstep) : R16(src + i * sstep));
        ST->regdma++; return;
}
    if (is_vram(dst) && (mode == 0 || mode == 1) && !(ctrl & (1u << 25)))
    {
        if (srcmode == 2) mem_fill(unit == 4 ? R32(src) : R16(src), dst, count * unit, unit);
        else vmem_copy((const u8 *)src, dst, count * unit, unit);
        return;
}
    if (mode == 2 && (dst >> 13) == (0x04000000u >> 13) && (ctrl & (1u << 25)) && srcmode == 0 && count * unit <= 32)    /* a table the hardware feeds to registers, a row at each line's end */
    {
        u32 rows = 192, w = (rows * count * unit + 3) >> 2; vtag(entry);
        if (!need(w + 3, entry)) return;
        put(0x48000000u | w); put(dst); put(ctrl);
        if (!(src & 3)) putn((const u32 *)src, w); else for (u32 i = 0; i < w; i++) put(R16(src + 4 * i) | R16(src + 4 * i + 2) << 16);
        ST->linedma++; fill_mark(); return;
}
    if (is_vram(dst)) vclear();
    if (!need(4, entry)) return; put(0x44000000u | (mode << 16) | ch); put(src); put(dst); put(ctrl); ST->dmaother++; fill_mark();
}

/* ---- a page that comes late, goes, or comes back  ----
 * The sender starts with no page (away): it does no work but keep FREG/BKRAW and, twice a second, ask the DSpico whether a
 * page has the USB port open (ED bit 1). When one has, it sends everything the page needs to draw from then on: the
 * registers the game wrote, then (sync_step) all video memory, a slice in each vertical blank, and the next frames send
 * palettes, sprite tables and 3D lists in full because forget_all made us forget that the page has them. When the page goes
 * (ED bit 1 clear) the sender is away again. A full queue that stops it (switch_off) ends the same way when room comes. */
#define PROBE_FRAMES 30u
#define SYNC_LAST_LINE 200u                 /* video memory is read only in the first lines of the blank: the 3D engine starts drawing the next frame at line 214 */
static __attribute__((noinline, optimize("Os"))) void forget_all(void)
    {
    ST->lastnopc = ST->nopc + ST->droppedwords; VB->clean = 0; vclear(); forget_words();
    for (u32 i = 0; i < TAB_SIZE; i++) TAB[i].src = 0;
    for (u32 i = 0; i < 4096 / 4; i++) SHADOW_PAL[i] ^= 0x80008000u;
    SHADOW_REG[NREGS] = 0;
    snd_forget();
}
static void sync_regs(void);
static __attribute__((noinline, optimize("Os"))) void sync_mark(u32 kind) { if (need(4, 0x92)) { put(0x44FE0000u | kind); put(ST->syncs); put(ST->frames); put(ST->sync_bytes); } }
static __attribute__((noinline, optimize("Os"))) void sync_begin(void)
    {
        forget_all();
    for (u32 i = 0; i < RUNS; i++) RUN->next[i] = 0;
    run_open = 0; PEND = 0;
    ST->syncs++; ST->sync_bank = 1; ST->sync_off = 0;
    if (!need(1, 0x92)) return;
    put(0x56000000u | 0x200); ST->lastv = 0x200;
    sync_mark(0);                                           /* 'D' mode 0xFE, 0: the page has nothing yet; 1 (sync_step): it has everything */
    sync_regs();
}
/* The registers, power control first: a receiver that starts with the engines off (as the DS does) ignores their
 * registers until then. Sent at the start of a resend and again at its end. */
static __attribute__((noinline, optimize("Os"))) void sync_regs(void)
    {
    if (need(2, 0x92)) { put(0x57020000u | 0x304); put(R16(0x04000304u)); }
    for (u32 r = 0; r < 10; r++) if (BKRAW[r] && need(2, 0x92)) { put(0x57010000u | (0x240 + r)); put(BKRAW[r] & 0xFF); }
    for (u32 i = 0; i < NFREG; i += 2)
    {
        u32 a = i < 0x70 ? 0x04000000u + i : i < 0xE0 ? 0x04001000u + i - 0x70 : 0x04000330u + i - 0xE0;
        if (WREG[i] && WREG[i + 1]) { if (need(2, 0x92)) { put(0x57020000u | (a & 0xFFFF)); put(FREG[i] | FREG[i + 1] << 8); } }
        else for (u32 k = 0; k < 2; k++) if (WREG[i + k] && need(2, 0x92)) { put(0x57010000u | ((a + k) & 0xFFFF)); put(FREG[i + k]); }
}
}
/* One slice of video memory: each bank in turn is shown to the CPU (LCDC) for a moment, read, and put back as it was. The
 * page sees the same: our records set the bank register to LCDC, write the memory there, and set it back. All-zero
 * pieces go as fills. Banks the game never set, and C/D while they are the ARM7's, are left out. */
static __attribute__((noinline, optimize("Os"))) void sync_step(void)
    {
    if (!ST->sync_bank) return;
    u32 v = R16(VCOUNT); if (v < 192 || v >= SYNC_LAST_LINE) return;
    vtag(0x92);
    while (ST->sync_bank)
    {
        u32 r = ST->sync_bank - 1;
        if (r >= 10) { ST->sync_bank = 0; sync_regs(); SHADOW_REG[NREGS] = 0; sync_mark(1); return; }
        u32 i = r > 7 ? r - 1 : r, raw = BKRAW[r];
        if (r == 7 || !raw || ((i == 2 || i == 3) && (raw & 0x87) == 0x82)) { ST->sync_bank++; ST->sync_off = 0; continue; }
        if (space() < RESERVE + 4 * PAYLOAD || R16(VCOUNT) >= SYNC_LAST_LINE) return;   /* on in a later blank */
        u32 old = raw & 0xFF, base = 0x06800000u + vstart[i], zeros = 0, zero_at = 0;
        ST->sync_frames++;
        need(2, 0x92); put(0x57010000u | (0x240 + r)); put(0x80); R8(0x04000240u + r) = 0x80;
        while (ST->sync_off < vsize[i] && R16(VCOUNT) < SYNC_LAST_LINE && space() >= RESERVE + 2 * PAYLOAD)
    {
            const u32 *src = (const u32 *)(base + ST->sync_off); u32 any = 0;
            for (u32 k = 0; k < 64; k++) any |= src[k];
            if (!any) { if (!zeros) zero_at = ST->sync_off; zeros += 256; ST->sync_zero += 256; }
            else
    {
                if (zeros) { need(4, 0x92); put(0x50040000u); put(base + zero_at); put(zeros); put(0); zeros = 0; }
                need(66, 0x92); put(0x4D000000u | 256); put(base + ST->sync_off); putn(src, 64); ST->sync_bytes += 256;
}
            ST->sync_off += 256;
}
        if (zeros) { need(4, 0x92); put(0x50040000u); put(base + zero_at); put(zeros); put(0); }
        R8(0x04000240u + r) = old; need(2, 0x92); put(0x57010000u | (0x240 + r)); put(old);
        if (ST->sync_off < vsize[i]) return;
        ST->sync_bank++; ST->sync_off = 0;
}
}
static __attribute__((noinline, optimize("Os"))) void go_away(void)
    {
        if (ST->away) return;
    ST->away = 1; ST->enable = 0; ST->off = 0; ST->leaves++; ST->sync_bank = 0;
    ST->tail = head(); ST->piece = 0; ST->credit = 0;
    ST->probe_at = ST->frames + PROBE_FRAMES;
}
static __attribute__((noinline, optimize("Os"))) void join(void)
    {
    ST->away = 0; ST->off = 0; ST->enable = 1; ST->entry_cpsr = 0x92; ST->stuck = 0; ST->joins++;
    ST->tail = head(); ST->piece = 0; ST->credit = 0; ST->resumed = ST->frames;
    sync_begin();
}
/* The DSpico's status, if the card is free now (else 0). */
static __attribute__((noinline, optimize("Os"))) u32 look(void)
    {
    if (ST->inflight || game_has_card() || (R32(MCCNT1) & MC_BUSY)) return 0;
    if (swp(LOCK_ID, (volatile u32 *)CARD_LOCK) != 0) return 0;
    R16(CARD_LOCK + 4) = LOCK_ID;
    ST->exmem = R16(EXMEMCNT); R16(EXMEMCNT) = ST->exmem & ~0x0800;
    u32 v = (R32(MCCNT1) & MC_BUSY) ? 0 : ed();
    unlock();
    return v >> 24 == 0x4B ? v : 0;
}
/* Away: is a page there now? Asks once, if the card is free; else tries again in the next blank. */
static __attribute__((noinline, optimize("Os"))) void probe(void)
    {
    ST->probe_at = ST->frames + 1;
    u32 v = look(); if (!v) return;
    ST->probes++; ST->probe_at = ST->frames + PROBE_FRAMES;
    if (v & 2) { ST->gen = (v >> 2) & 3; join(); }
}
/* Stopped (switch_off): go on only once the page shows it reads. One small packet goes out; if the DSpico's queue is
 * empty again (all 15 slots free) with the same page number, the page took it: resend everything. If the number
 * changed (firmware s14 threw it away: the page still is not reading) or the page went, wait longer and try again.
 * So a page that has the port open but reads nothing costs one 1 KB packet every few seconds, not a full resend. */
static __attribute__((noinline, optimize("Os"))) void ping(void)
    {
    if (waiting()) return;                                  /* still sending what was queued */
    if (!ST->ping)
    {
        if (!need(4, 0x92)) return;
        sync_mark(2); flush(); ST->ping = 1; ST->ping_gen = ST->gen; ST->pings++;
        return;
}
    if (ST->frames & 3) return;
    u32 v = look(); if (!v) return;
    if (!(v & 2) || ((v >> 2) & 3) != ST->ping_gen)
    {
        ST->gen = (v >> 2) & 3; ST->ping = 0;
        u32 b = ST->backoff ? ST->backoff * 2 : 30; ST->backoff = b > 600 ? 600 : b; ST->off_until = ST->frames + ST->backoff;
        return;
}
    if (((v >> 4) & 15) != 15) return;                      /* not read yet */
    ST->ping = 0; ST->off = 0; ST->enable = 1; ST->entry_cpsr = 0x92; ST->stuck = 0; ST->resumed = ST->frames;
    sync_begin();                                           /* records were dropped: the page needs everything again */
}

/* ---- once a frame ---- */
/* The vertical blank is short and the 3D engine starts on the top lines before it ends, so the game's own work goes
 * first: our interrupt entry only looks at the screen settings and writes the frame mark, and after the game's
 * vertical-blank function only the screen settings are looked at again. Palettes and sprite tables are compared in the
 * game's idle time (idle_compare), not in the blank: some games' main loops do work right after the blank that they
 * skip when the screen has gone past a line. Pokemon Black and White load a sprite's pictures and colours only while
 * the screen is on lines 192 to 200; reading 4 KB of palettes and sprite tables there, about five lines,
 * kept the professor and the Pokemon of their intro from ever loading. */
static void regs_compare(u32 entry)
    {
    for (u32 i = 0; i < NREGS; i++)
    {
        u16 v = R16(0x04000000u + regs[i]);
        if (v == SHADOW_REG[i] && SHADOW_REG[NREGS]) continue;
        if (!need(2, entry)) break; SHADOW_REG[i] = v; put(0x57020000u | regs[i]); put(v); ST->regw++;
}
}
/* Once a second, the counters as 'D' records with mode 0xFF (every reader already skips 'D'): group number, then three
 * running totals. tools/redraw_record.py prints what changed. Group 4's idle_late is the most of this second only. */
#define SO(f) (__builtin_offsetof(struct st, f) / 4)
static const unsigned char STAT_WORDS[36] = {
    SO(frames), SO(stalls), SO(waitlines), SO(waitmax), SO(stallspins), SO(noroom), SO(polls), SO(pollspin), SO(endspin),
    SO(takes), SO(take_waits), SO(takespin), SO(idle_frames), SO(idle_lines), SO(idle_late), SO(vb_game), SO(vb_ours), SO(vb_idle),
    SO(pkts), SO(droppedwords), SO(offs), SO(skip_lib), SO(skip_busy), SO(skip_vbl), SO(skip_yield), SO(skip_lock), SO(yields),
    SO(chained), SO(late_ends), SO(busy_ends), SO(sumwords), SO(membytes), SO(idles), SO(nopc), SO(late_marks), SO(dropped) };
/* How fast the ARM9 runs, without trusting a register: loops of 64 two-instruction steps (from the instruction cache)
 * counted over two whole scanlines. About 2 x 4,260 cycles at 67 MHz and twice that at 133 MHz. */
static __attribute__((noinline)) u32 speed_probe(void)
    {
    u32 v = R16(VCOUNT), n = 0, end;
    while (R16(VCOUNT) == v) {}
    v = R16(VCOUNT); end = v + 2 >= 263 ? v + 2 - 263 : v + 2;
    while (R16(VCOUNT) != end) { u32 k = 64; __asm__ volatile("1: subs %0, %0, #1\n bne 1b" : "+r"(k)); n++; }
    return n;
}
/* In the second code area (KZ_SNDCODE) with the sound code: the first is full, and this runs once a second. */
static __attribute__((noinline, optimize("Os"), section(".text.snd"))) void send_stats(u32 entry)
    {
    if (!need(88, entry)) return;
    ST->stat_at = ST->frames;
    for (u32 i = 0; i < 36; i++) { if (i % 3 == 0) put(0x44FF0000u | i / 3); put(((u32 *)ST)[STAT_WORDS[i]]); }
    for (u32 i = 0; i < 12; i++) { if (i % 3 == 0) put(0x44FF0000u | (12 + i / 3)); put(PROF[i]); PROF[i] = 0; }
    put(0x44FF0010u); put(R16(0x04004004u)); put(R32(0x04004008u)); put(speed_probe());   /* group 16: SCFG_CLK, SCFG_EXT9, speed */
    put(0x44FF0011u); put(ST->storm_drops); put(ST->storm_frames); put(0);                  /* group 17: line-effect writes not logged, in how many frames */
    put(0x44FF0012u); put(ST->joins); put(ST->leaves | ST->gens << 16); put(ST->syncs);                     /* group 18: pages that came, pages that went, full-state resends  */
    put(0x44FF0013u); put(ST->repairs); put(ST->ovl_unknown); put(ST->ovl_loads);                      /* group 19: pieces repaired, overlays loaded that the file does not know, all overlays loaded  */
    put(0x44FF0014u); put(SND9->recs); put(SND9->samples | SND9->sample_words << 8); put(SND9->lost | SND9->drops << 16);   /* group 20: game sound (kzsnd.c): writes sent, samples sent and their words, writes lost on the ARM7 | by us */
    put(0x44FF0015u); put(ST->missed); put(ST->missed_marks); put(ST->tick_ok);                         /* group 21: vertical blanks the game hid from us, how often, timer usable  */
    ST->idle_late = 0;
}
/* A game that keeps its interrupts off across a vertical blank hides that blank from us: its interrupt comes once for two
 * frames or more (Black's intro hid 157). The page makes one frame of sound for each frame mark, so its sound fell behind the
 * game, and its buffer ran dry every second or so. The game's tick timer (the SDK runs timer 0 at the CPU clock / 64,
 * 8753 counts a frame) still counts: from it and the screen line, how many blanks began since the last mark, beyond this one.
 * It wraps every 7.5 frames, so a longer hold counts short. A game that runs timer 0 another way is not counted. */
#define TICKS_FRAME 8753u
static u32 blanks_missed(void)
    {
    if ((R16(0x04000102u) & 0x87) != 0x81) { ST->tick_ok = 0; return 0; }   /* timer 0 on, at clock / 64, not counting overflows */
    u32 v = R16(VCOUNT), since = v >= 192 ? v - 192 : v + 71;                  /* lines since this blank began */
    u32 at = (R16(0x04000100u) - since * TICKS_FRAME / 263u) & 0xFFFF, last = ST->tick_at;
    ST->tick_at = at;
    if (!ST->tick_ok) { ST->tick_ok = 1; return 0; }
    u32 f = (((at - last) & 0xFFFF) + TICKS_FRAME / 2) / TICKS_FRAME;
    return f > 1 ? f - 1 : 0;
}
static void frame_mark(void)
    {
    u32 entry = 0x92;                                       /* IRQ mode, interrupts off: never let them in here */
    if (run_open) run_close(entry);
    for (u32 m = blanks_missed(); m; m--)                    /* the hidden blanks get marks of their own, with nothing between them */
    {
        if (!need(2, entry)) break;
        ST->frames++; put(0x46000000u); put(ST->frames); ST->missed++;
        if (m == 1) ST->missed_marks++;
}
        ST->frames++; ST->marked = 1;
    /* The screen settings stay ahead of the mark: they are few, so cheap, and the game's main loop writes some of them
     * (fades) just after the vertical blank, which a later look would report a frame late. */
    if (!need(1, entry)) return; put(0x56000000u | 0x200); ST->lastv = 0x200;
    regs_compare(entry);
    SHADOW_REG[NREGS] = 1;                                  /* after the first frame only changes are sent */
    if (!need(2, entry)) return; put(0x46000000u); put(ST->frames);
    ST->lastv = 0xFFFF;
    snd_frame(1);
    if (ST->frames - ST->flushed > 1) flush();              /* the comparison below did not run */
    fill_mark();
}
static void frame_compare(void)
    {
    u32 entry = 0x92;
    /* Packets were thrown away because no PC was listening, or records because it stopped reading: forget what we think
     * the PC has, so that lists, palettes and registers are sent again once it reads. Video memory already uploaded is NOT
     * sent again until the game uploads it. */
    if (ST->nopc + ST->droppedwords != ST->lastnopc && ST->stuck != ST->pieces + 1)     /* not again and again while nothing leaves */
        forget_all();
    vtag(entry);                                            /* the true line: the game may write the same data again later */
    regs_compare(entry);                                    /* what the game's vertical-blank function set */
    flush(); fill_mark();                                   /* palettes and sprite tables: idle_compare (see above) */
}
/* The first time the game goes idle in a frame, its work for that frame is done: look for palette and sprite changes,
 * whether made by plain stores or by copies in the blank. Found while lines are already being drawn, they are taken to
 * have been made in the blank before them (tag 0x200), which is when games write these. Interrupts stay on except to
 * write a record. */
static void idle_compare(void)
    {
    for (u32 b = 0; b < 4096 / 32; b++)
    {
        u32 base = b < 64 ? 0x05000000u + b * 32 : 0x07000000u + (b - 64) * 32;
        const volatile u32 *s = (const volatile u32 *)base; u32 *sh = &SHADOW_PAL[b * 8];
        if (!kz_differ(s, sh)) continue;
        u32 f = cpsr(); set_cpsr_c(f | 0x80);
        u32 v = R16(VCOUNT); if (v < 192) v = 0x200;                    /* idle: found, not logged as it happened */
        if (need(11, 0x92))
    {
            if (ST->lastv != v) { put(0x56000000u | v); ST->lastv = v; }
            put(0x4D000000u | 32); put(base);
            for (u32 i = 0; i < 8; i++) { u32 x = s[i]; sh[i] = x; put(x); }
            ST->late_blocks++;
}
        set_cpsr_c(f);
}
}
/* Stands in the game's interrupt table in place of its vertical-blank function. The SDK's handler switches threads on
 * the way out and expects its stack as it left it, which an ordinary call and return like this keeps. */
static void on_our_stack(void (*f)(void))
    {
    __asm__ volatile("mov r4, sp\n mov sp, %1\n mov lr, pc\n bx %0\n mov sp, r4\n" : : "r"(f), "r"(KZ_IRQSTACK) : "r0", "r1", "r2", "r3", "r4", "r12", "lr", "cc", "memory");
}
static void kz_vbl(void)
    {
    if (ST->enable && !ST->marked) { ST->late_marks++; on_our_stack(frame_mark); }   /* the blank came between our look and the game's */
    ST->marked = 0;
    ((void (*)(void))ST->game_vbl)();
    if (ST->enable) on_our_stack(frame_compare);
}
__attribute__((used)) void kz_vblank(u32 pc)             /* pc: where the blank interrupted (the BIOS's saved lr) */
    {
    ST->irqs++;
    if (!ST->enable || ST->away || ST->off || HOOKS_ONLY) { snd_frame(0); ST->tick_ok = 0; }   /* else frame_mark does it; frames counted here are not marked */
    if (pc - (u32)kz_halt < (u32)(kz_halt_end - kz_halt) + 4) ST->vb_idle++;
    else if (pc - KZ_CODE < 0x20000u) ST->vb_ours++;            /* our code, trampolines and veneers */
    else ST->vb_game++;
    if (ST->idle_seen != ST->frames && pc - (u32)kz_halt >= (u32)(kz_halt_end - kz_halt) + 4) { PROF[ST->prof_n % 12] = pc; ST->prof_n++; }
    if (ST->away)
    {
        ST->frames++;
        if ((int)(ST->frames - ST->probe_at) >= 0) probe();
        if (ST->away) return;
}
    if (ST->off)
    {
        ST->frames++; ST->marked = 1; send();               /* send may find the page gone: then we are away */
        if (ST->off && (int)(ST->frames - ST->off_until) >= 0) ping();
}
    if (!ST->enable) return;
    if (HOOKS_ONLY)
    {
        ST->frames++; ST->marked = 1;
        if (need(2, 0x92)) { put(0x46000000u); put(ST->frames); }
        if (ST->frames - ST->stat_at >= 60) { send_stats(0x92); flush(); }
        send(); return;
}
    /* The SDK's interrupt table: entry 0 is the vertical blank. Where it is differs between games (Diamond DTCM + 0, Mario
     * Kart DTCM + 8), so take the address from the SDK's handler. Wrap the entry again if the game changed it. */
    int wrapped = 0; u32 h = ST->game_irq;
    if (R32(h + 0x40) == 0xE59F1008u && R32(h + 0x44) == 0xE7910100u)          /* ldr r1, [pc, #8]; ldr r0, [r1, r0, lsl #2] */
    {
        volatile u32 *table = (volatile u32 *)R32(h + 0x50);
        u32 cur = table[0];
        if (cur != (u32)kz_vbl && cur) { ST->game_vbl = cur; table[0] = (u32)kz_vbl; }
        wrapped = 1;
}
    frame_mark();
    sync_step();
    if (!wrapped) frame_compare();
}
