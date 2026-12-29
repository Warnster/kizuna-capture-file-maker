@ Stands in for Pico Launcher in the emulator: puts the two loader programs where the launcher puts them, sets the game's
@ path and starts them. Built by mkboot.py.
    .arm
    .text
    .global _start
#ifdef ARM9
_start:    mov r12, #0x04000000
           str r12, [r12, #0x208]
           ldr r0, =0x04000240
           mov r1, #0x80
           strb r1, [r0]                @ A, C, D to the ARM9
           strb r1, [r0, #2]
           strb r1, [r0, #3]
           ldr r0, =bin9
           mov r1, #0x06800000
           ldr r2, len9
           bl copy
           ldr r0, =bin7
           ldr r1, =0x06840000
           ldr r2, len7
           bl copy
           ldr r0, =path
           ldr r1, =0x06840000 + 12
           mov r2, #64
           bl copy
           ldr r0, =0x04000240
           mov r1, #0x82
           strb r1, [r0, #2]            @ C and D to the ARM7 at 0x06000000
           mov r1, #0x8A
           strb r1, [r0, #3]
           ldr r0, =0x04000180
           mov r1, #0x100               @ tell the ARM7
           strh r1, [r0]
           mov r0, #0x06800000
           bx r0
copy:      ldr r3, [r0], #4
           str r3, [r1], #4
           subs r2, r2, #4
           bgt copy
           bx lr
    .ltorg
    .align 2
len9:      .word bin9_end - bin9
len7:      .word bin7_end - bin7
path:      .asciz GAME
           .align 2
           .space 64
bin9:      .incbin LOADER9
           .align 2
bin9_end:
bin7:      .incbin LOADER7
           .align 2
bin7_end:
#else
_start:    mov r12, #0x04000000
           str r12, [r12, #0x208]
           msr cpsr_c, #0xD3            @ the stacks a program normally sets: system calls, interrupts, the rest
           ldr sp, =0x0380FFDC
           msr cpsr_c, #0xD2
           ldr sp, =0x0380FFB0
           msr cpsr_c, #0xDF
           ldr sp, =0x0380FF00
1:         add r1, r12, #0x180
           ldrh r0, [r1]
           and r0, r0, #0xF
           cmp r0, #1
           bne 1b
           mov r0, #0x06000000
           ldr r0, [r0]
           bx r0
    .ltorg
#endif
