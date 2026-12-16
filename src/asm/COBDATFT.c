/*
 * OMF host assembler adapter: COBDATFT
 *
 * Provenance/evidence (app-supplied routine, not IBM system service):
 * - apps/app-a/app/asm/COBDATFT.asm (HLASM source; date format conversion)
 * - apps/app-a/app/maclib/COCDATFT.mac (CODATECN-REC DSECT/layout)
 * - apps/app-a/app/cpy/CODATECN.cpy (COBOL copybook layout)
 * - apps/app-a/app/cbl/CBACT01C.cbl (CALL 'COBDATFT' USING CODATECN-REC)
 *
 * Contract (evidenced from DSECT/copybook):
 * - Offset 0:  CODATECN-TYPE     PIC X(1)   ('1' = YYYYMMDD, '2' = YYYY-MM-DD)
 * - Offset 1:  CODATECN-INP-DATE PIC X(20)
 * - Offset 21: CODATECN-OUTTYPE  PIC X(1)   ('1' = YYYY-MM-DD, '2' = YYYYMMDD)
 * - Offset 22: CODATECN-OUT-DATE PIC X(20)
 * - Offset 42: CODATECN-ERROR-MSG PIC X(38)
 */

#include <stdio.h>
#include <string.h>

void COBDATFT(char *rec) {
    if (!rec) return;

    char in_type = rec[0];
    char in_date[21];
    memcpy(in_date, &rec[1], 20);
    in_date[20] = '\0';

    char out_type = rec[21];
    char out_date[21];
    memset(out_date, ' ', 20);
    out_date[20] = '\0';

    char err_msg[39];
    memset(err_msg, ' ', 38);
    err_msg[38] = '\0';

    if (in_type == '1') {
        /* Input: YYYYMMDD */
        char yyyy[5] = {0}, mm[3] = {0}, dd[3] = {0};
        memcpy(yyyy, &in_date[0], 4);
        memcpy(mm, &in_date[4], 2);
        memcpy(dd, &in_date[6], 2);

        if (out_type == '1') {
            /* Output: YYYY-MM-DD */
            snprintf(out_date, 21, "%s-%s-%s", yyyy, mm, dd);
            size_t len = strlen(out_date);
            while (len < 20) {
                out_date[len++] = ' ';
            }
        } else if (out_type == '2') {
            /* Output: YYYYMMDD */
            snprintf(out_date, 21, "%s%s%s", yyyy, mm, dd);
            size_t len = strlen(out_date);
            while (len < 20) {
                out_date[len++] = ' ';
            }
        }
    } else if (in_type == '2') {
        /* Input: YYYY-MM-DD */
        char yyyy[5] = {0}, mm[3] = {0}, dd[3] = {0};
        memcpy(yyyy, &in_date[0], 4);
        memcpy(mm, &in_date[5], 2);
        memcpy(dd, &in_date[8], 2);

        if (out_type == '2') {
            /* Output: YYYYMMDD */
            snprintf(out_date, 21, "%s%s%s", yyyy, mm, dd);
            size_t len = strlen(out_date);
            while (len < 20) {
                out_date[len++] = ' ';
            }
        } else if (out_type == '1') {
            /* Output: YYYY-MM-DD */
            snprintf(out_date, 21, "%s-%s-%s", yyyy, mm, dd);
            size_t len = strlen(out_date);
            while (len < 20) {
                out_date[len++] = ' ';
            }
        }
    } else {
        memcpy(err_msg, "INVALID DATE TYPE                     ", 38);
    }

    memcpy(&rec[22], out_date, 20);
    memcpy(&rec[42], err_msg, 38);
}
