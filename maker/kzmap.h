/* Where everything lives: the DSi's extra memory (NWRAM, 768 KB at 0x03000000). Nothing is taken from the game. */
#define KZ_CODE   0x03000000    /* sender code, up to 28 KB */
#define KZ_TRAMP  0x03007000    /* per-game trampolines and veneers, up to 68 KB (games use about 40) */
#define KZ_THUMB  0x03018000    /* return address -> veneer, 4096 words */
#define KZ_TAB    0x03020000    /* 3D lists the PC has: 2048 entries of 16 bytes */
#define KZ_DICT   0x03028000    /* 3D command words the PC has: 4096 words */
#define KZ_BLOCKS 0x0302C000    /* 256-byte pieces of pictures the PC has: 4096 check values */
#define KZ_VHASH  0x03030000    /* what the PC's video memory holds: a hash for every 256 bytes of the nine banks */
#define KZ_SHADOW 0x03034000    /* last palettes, sprite tables and display registers sent */
#define KZ_ST     0x03038000    /* state */
#define KZ_RUNS   0x03037F80    /* the open runs of single stores */
#define KZ_RUN    0x03039000    /* their contents */
#define KZ_STACK  0x0303FFF0    /* stack for the idle hook */
#define KZ_IRQSTACK 0x0303F800  /* stack for our work in interrupts: the game's interrupt stack may be as small as it needs */
#define KZ_RING   0x03040000    /* 404 packets of 1 KB, to 0x030A5000 */
#define KZ_SNDCODE2 0x030A5000  /* more of kzsnd.c's code (section .text.snd2), up to 4 KB: streamed sound  */
/* Game sound: the last three 32 KB slots of NWRAM-C. The loader puts the ARM7 sound logger and its trampolines in
 * slot 5 and gives it to the ARM7; slots 6 and 7 hold the sound log and are handed back and forth (kzsnd.c). */
#define KZ_SND9   0x030A6000    /* the ARM9's sound state, 4 KB (struct snd9 in kzsnd.c) */
#define KZ_SNDCODE 0x030A7000   /* kzsnd.c's code (section .text.snd), up to 4 KB: the sender's 28 KB are full */
#define KZ_SND7   0x030A8000    /* slot C5: ARM7 logger and trampolines (ARM9 address while the loader fills it) */
#define KZ_SNDLOG 0x030B0000    /* slots C6 and C7: the two halves of the sound log, 0x8000 apart */
#define KZ_SND7_ARM7   0x03128000   /* the same three slots where the ARM7 sees them (its NWRAM-C window, set by the loader) */
#define KZ_SNDLOG_ARM7 0x03130000
#define ST_ENABLE  0x24
#define ST_GAMEIRQ 0x44
#define ST_ENTRY   0x48
