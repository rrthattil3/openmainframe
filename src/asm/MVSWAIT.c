/*
 * OMF host assembler adapter: MVSWAIT
 *
 * Provenance/evidence (app-supplied routine, not IBM system service):
 * - apps/app-a/app/asm/MVSWAIT.asm  (HLASM source; STIMER WAIT,BINTVL= via ASMWAIT macro)
 * - apps/app-a/app/maclib/ASMWAIT.mac
 * - apps/app-a/app/cbl/COBSWAIT.cbl (CALL 'MVSWAIT' USING MVSWAIT-TIME)
 *
 * Contract (evidenced):
 * - Input: PIC S9(8) COMP (4-byte binary, big-endian) delay in hundredths of a second.
 * - Behavior: wait/delay for the requested interval (STIMER WAIT semantics).
 */

#include <stdint.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <unistd.h>
#endif

static int32_t omf_be_i32(const void *p) {
    const uint8_t *b = (const uint8_t *)p;
    return (int32_t)((uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | (uint32_t)b[3]);
}

void MVSWAIT(int32_t *delay_val) {
    if (!delay_val) return;
    int32_t val = omf_be_i32(delay_val);
    if (val <= 0) return;

    /* val is in hundredths of a second (1/100 sec = 10,000 microseconds) */
#ifdef _WIN32
    Sleep((DWORD)(val * 10));
#else
    usleep((useconds_t)(val * 10000));
#endif
}
