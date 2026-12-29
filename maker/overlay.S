@ Overlay hook. FS_StartOverlay calls this instead of DC_FlushRange(r0 = start, r1 = bytes), after the
@ overlay is in memory and unpacked and before any of it runs. If the table names an overlay with this start and size, the
@ hash of what is in memory must be the table's (ndsrom.py's kzhash: FNV-1a over the words, then the length). Only then does
@ it fill that overlay's holes in our code from the overlay (the card file holds no game words) and write its
@ patches. Several overlays share addresses; one that is not in the table, or differs, is left as it is. Then it does the
@ flush it replaced and empties the instruction cache. KZ_FLUSH and KZ_OVLTAB come from pack.py.
@ Table: count, then per overlay: start, bytes, hash, P, H; P x (address | 1 for 4 bytes, new);
@ H x (destination | 1 for 4-byte units, source, units, mask): a word unit is game & mask | ours & ~mask, a halfword all game.
@ KZ_CHAIN (a file made from the whole ROM): the table may go on somewhere else. An entry with start -1 is not an
@ overlay and not counted: its second word is where the next entry is.
@ KZ_OVLCNT (the sender's ovl_loads, then ovl_unknown): every overlay loaded is counted, and one the table does not name with
@ these words (not listed, or changed since the ROM) is counted again: its graphics writers are not redirected.
    .arm
    .text
    .global _start
_start:    stmfd sp!, {r0-r11, lr}
#ifdef KZ_OVLCNT
           ldr r3, =KZ_OVLCNT
           ldr r2, [r3]
           add r2, r2, #1
           str r2, [r3]
#endif
           ldr r3, =KZ_OVLTAB
           ldr r4, [r3], #4             @ overlays left
           mov r9, #0                   @ the hash is worked out at most once, into r8
ovl:       subs r4, r4, #1
           blt done
           ldmia r3!, {r5, r6, r7, r10, r11}
#ifdef KZ_CHAIN
           cmn r5, #1                   @ the table goes on at r6
           moveq r3, r6
           addeq r4, r4, #1
           beq ovl
#endif
           add r12, r3, r10, lsl #3
           add r12, r12, r11, lsl #4    @ the next overlay
           ldmia sp, {r0, r1}
           cmp r5, r0
           cmpeq r6, r1
           bne next
           cmp r9, #0
           bne 2f
           ldr r8, =0x811C9DC5          @ hash of r1 bytes at r0
           ldr lr, =0x01000193
           bic r2, r1, #3
           add r2, r0, r2
1:         cmp r0, r2
           ldrlo r5, [r0], #4
           eorlo r8, r8, r5
           mullo r8, lr, r8
           blo 1b
           eor r8, r8, r1
           mul r8, lr, r8
           mov r9, #1
2:         cmp r8, r7
           bne next
#ifdef KZ_OVLCNT
           mov r9, #2                   @ found (r9 != 0 still says the hash is worked out)
#endif
           add r5, r3, r10, lsl #3      @ the hole runs follow the patches
hole:      subs r11, r11, #1
           blt patch
           ldmia r5!, {r0, r1, r2, r6}
           bic r7, r0, #1
           tst r0, #1
           beq half
word:      ldr r0, [r1], #4
           and r0, r0, r6
           ldr lr, [r7]
           bic lr, lr, r6
           orr r0, r0, lr
           str r0, [r7]
           mcr p15, 0, r7, c7, c14, 1   @ clean and invalidate the data cache line: it is code
           add r7, r7, #4
           subs r2, r2, #1
           bne word
           b hole
half:      ldrh r0, [r1], #2
           strh r0, [r7]
           mcr p15, 0, r7, c7, c14, 1
           add r7, r7, #2
           subs r2, r2, #1
           bne half
           b hole
patch:     subs r10, r10, #1
           blt next
           ldmia r3!, {r0, r1}
           bic r7, r0, #1
           tst r0, #1
           strne r1, [r7]
           streqh r1, [r7]
           b patch
next:      mov r3, r12
           b ovl
done:
#ifdef KZ_OVLCNT
           cmp r9, #2
           ldrne r3, =KZ_OVLCNT
           ldrne r2, [r3, #4]
           addne r2, r2, #1
           strne r2, [r3, #4]
#endif
           ldmfd sp, {r0, r1}
           ldr r12, =KZ_FLUSH
           blx r12
           mov r0, #0
           mcr p15, 0, r0, c7, c10, 4
           mcr p15, 0, r0, c7, c5, 0
           ldmfd sp!, {r0-r11, pc}
    .ltorg
#ifdef KZ_LOOPFN
@ HeartGold/SoulSilver: FS_StartOverlay's literal points here in place of the game's helper (see pack.py). Same work as the
@ helper: its routine, then each routine it returns until one returns 0 (it reads the overlay through r5), then the hook with r0 = start, r1 = bytes (the hook
@ does the flush), r4 = first static initialiser, and back past the literal.
    .global kz_glue
kz_glue:   stmfd sp!, {lr}
           ldr r0, =KZ_LOOPFN
1:         blx r0                       @ each call returns the next routine, 0 at the end
           cmp r0, #0
           bne 1b
           ldr r0, [r5, #4]
           ldr r1, [r5, #8]
           bl _start
           ldr r4, [r5, #16]
           ldmfd sp!, {lr}
           add lr, lr, #4
           bx lr
    .ltorg
#endif
