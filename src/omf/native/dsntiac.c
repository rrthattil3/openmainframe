#include <string.h>
#include <stdio.h>
#include <stdint.h>

/*
 * Minimal DSNTIAC stub for OMF runtime.
 * IBM DSNTIAC formats SQLCA into text lines. This stub provides a safe,
 * non-fabricated diagnostic message so CICS programs don't abend on missing module.
 *
 * CALL 'DSNTIAC' USING DFHEIBLK, DFHCOMMAREA, SQLCA, FORMATTED, LRECL
 */
void DSNTIAC(void *dfheiblk, void *dfhcommarea, unsigned char *sqlca, unsigned char *formatted, short *lrecl) {
    (void)dfheiblk;
    (void)dfhcommarea;
    int line_len = 72;
    int lines = 10;
    if (lrecl && *lrecl > 0 && *lrecl < 200) line_len = *lrecl;
    if (formatted) {
        /* FORMATTED: S9(4) COMP length + 10 lines of 72 chars */
        short msg_len = (short)(line_len * lines);
        formatted[0] = (unsigned char)((msg_len >> 8) & 0xFF);
        formatted[1] = (unsigned char)(msg_len & 0xFF);
        memset(formatted + 2, ' ', (size_t)line_len * lines);
        char buf[73];
        int sqlcode = 0;
        char sqlstate[6] = "00000";
        if (sqlca) {
            /* SQLCODE at offset 12 in SQLCA (S9(9) COMP, big-endian) */
            sqlcode = (int)((int32_t)((sqlca[12] << 24) | (sqlca[13] << 16) | (sqlca[14] << 8) | sqlca[15]));
            for (int i = 0; i < 5; i++) sqlstate[i] = (char)(sqlca[131 + i] ? sqlca[131 + i] : '0');
            sqlstate[5] = '\0';
        }
        snprintf(buf, sizeof(buf), "DSNTIAC: SQLCODE=%d SQLSTATE=%.5s", sqlcode, sqlstate);
        size_t n = strlen(buf);
        if (n > (size_t)line_len) n = (size_t)line_len;
        memcpy(formatted + 2, buf, n);
        snprintf(buf, sizeof(buf), "OMF runtime: DB2 message formatter stub");
        n = strlen(buf);
        if (n > (size_t)line_len) n = (size_t)line_len;
        memcpy(formatted + 2 + line_len, buf, n);
    }
}
