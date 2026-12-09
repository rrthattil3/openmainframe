/*
 * Generic IBM Language Environment (LE) callable service stubs for OMF.
 * Provides deterministic, portable behavior for common LE services used by
 * mainframe COBOL programs. Not application-specific.
 */
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <stdint.h>

#ifdef _WIN32
#define OMF_LE_EXPORT __declspec(dllexport)
#else
#define OMF_LE_EXPORT
#endif

/* LE feedback code is 12 bytes: condition token (8) + optional case/severity.
 * We treat it as 12-byte opaque and set to CEE000 (success) when present. */
static void omf_fc_success(void *fc) {
    if (fc) memset(fc, 0, 12);
}

/* Seconds from 1582-10-14 00:00:00 (LE Lilian epoch) to 1970-01-01 00:00:00.
 * LE Lilian date is days since 1582-10-15; Lilian seconds are seconds since
 * 1582-10-14 00:00:00. The commonly used constant is 12,219,292,800 seconds
 * difference? Actually: days from 1582-10-14 to 1970-01-01 = 141427 days.
 * 141427 * 86400 = 12219292800. */
static const long long OMF_LILIAN_UNIX_EPOCH = 12219292800LL;

/*
 * CEEGMT - Get Current Greenwich Mean Time
 * COBOL: CALL 'CEEGMT' USING output_Lilian, output_seconds, fc
 * Some callers pass (output_seconds, fc) only.
 * output_seconds: Lilian seconds (seconds since 1582-10-14 00:00:00)
 * output_Lilian:  Lilian date (days since 1582-10-14) when provided
 */
OMF_LE_EXPORT void CEEGMT(void *a, void *b, void *c) {
    time_t now = time(NULL);
    long long lilian_seconds = (long long)now + OMF_LILIAN_UNIX_EPOCH;
    int32_t lilian_days = (int32_t)(lilian_seconds / 86400LL);

    if (c != NULL) {
        /* 3-arg form: (lilian_date, lilian_seconds, fc) */
        if (a) memcpy(a, &lilian_days, sizeof(int32_t) < 4 ? sizeof(int32_t) : 4);
        /* b may be a COBOL PIC 9(9) COMP (4 bytes) or a floating/display field.
         * Store as 32-bit integer seconds value; also try 64-bit-safe write. */
        if (b) {
            int32_t sec32 = (int32_t)(lilian_seconds & 0x7FFFFFFF);
            memcpy(b, &sec32, 4);
        }
        omf_fc_success(c);
    } else if (b != NULL) {
        /* 2-arg form: (lilian_seconds, fc) */
        if (a) {
            int32_t sec32 = (int32_t)(lilian_seconds & 0x7FFFFFFF);
            memcpy(a, &sec32, 4);
        }
        omf_fc_success(b);
    } else if (a != NULL) {
        /* 1-arg form: (lilian_seconds) */
        int32_t sec32 = (int32_t)(lilian_seconds & 0x7FFFFFFF);
        memcpy(a, &sec32, 4);
    }
}

/* alias */
OMF_LE_EXPORT void ceegmt(void *a, void *b, void *c) { CEEGMT(a, b, c); }

/*
 * CEEDATM - Convert seconds to character timestamp
 * COBOL: CALL 'CEEDATM' USING input_seconds, picture_string, output_char, fc
 * picture_string is a COBOL 80-char (or variable) picture like 'YYYYMMDDHHMISS'
 * output_char receives formatted timestamp.
 *
 * We implement the common pattern: picture 'YYYYMMDDHHMISS' (14 chars).
 * Generically we format based on picture length/content.
 */
OMF_LE_EXPORT void CEEDATM(void *input_seconds, void *picture_string, void *output_char, void *fc) {
    long long sec = 0;
    if (input_seconds) {
        /* input may be PIC S9(9) COMP (4 bytes) or larger display/comp field.
         * Read 4 bytes as signed int32. */
        int32_t s32 = 0;
        memcpy(&s32, input_seconds, 4);
        sec = (long long)s32;
    }

    /* Convert LE Lilian seconds to unix time if it looks like Lilian (> year 2000 in lilian) */
    time_t unix_t;
    if (sec > 1000000000LL) {
        /* If it's larger than unix epoch range, treat as Lilian seconds */
        long long u = sec - OMF_LILIAN_UNIX_EPOCH;
        /* but if the value is already unix-like (small), keep it */
        if (sec > OMF_LILIAN_UNIX_EPOCH / 2) {
            unix_t = (time_t)u;
        } else {
            unix_t = (time_t)sec;
        }
    } else {
        unix_t = (time_t)sec;
    }

    struct tm tmv;
#if defined(_WIN32)
    gmtime_s(&tmv, &unix_t);
#else
    gmtime_r(&unix_t, &tmv);
#endif

    char pic[256];
    memset(pic, 0, sizeof(pic));
    if (picture_string) {
        /* picture may be a fixed-length COBOL field; copy up to 255 */
        memcpy(pic, picture_string, 255);
        /* trim trailing spaces/null */
        for (int i = 254; i >= 0; i--) {
            if (pic[i] == ' ' || pic[i] == '\0') pic[i] = '\0';
            else break;
        }
    }
    if (pic[0] == '\0') strncpy(pic, "YYYYMMDDHHMISS", sizeof(pic)-1);

    char out[256];
    memset(out, ' ', sizeof(out));
    out[255] = '\0';

    /* Generic formatting: support common LE picture tokens */
    int oi = 0;
    for (int pi = 0; pic[pi] && oi < 254; ) {
        if (strncmp(&pic[pi], "YYYY", 4) == 0) { oi += sprintf(&out[oi], "%04d", tmv.tm_year + 1900); pi += 4; }
        else if (strncmp(&pic[pi], "YY", 2) == 0) { oi += sprintf(&out[oi], "%02d", (tmv.tm_year + 1900) % 100); pi += 2; }
        else if (strncmp(&pic[pi], "MM", 2) == 0) { oi += sprintf(&out[oi], "%02d", tmv.tm_mon + 1); pi += 2; }
        else if (strncmp(&pic[pi], "DD", 2) == 0) { oi += sprintf(&out[oi], "%02d", tmv.tm_mday); pi += 2; }
        else if (strncmp(&pic[pi], "HH", 2) == 0) { oi += sprintf(&out[oi], "%02d", tmv.tm_hour); pi += 2; }
        else if (strncmp(&pic[pi], "MI", 2) == 0) { oi += sprintf(&out[oi], "%02d", tmv.tm_min); pi += 2; }
        else if (strncmp(&pic[pi], "SS", 2) == 0) { oi += sprintf(&out[oi], "%02d", tmv.tm_sec); pi += 2; }
        else { out[oi++] = pic[pi++]; out[oi] = '\0'; }
    }

    if (output_char) {
        /* Write formatted result into output buffer. Caller provides fixed buffer;
         * common case is 80 chars. We copy up to 255 bytes. */
        size_t n = strlen(out);
        memcpy(output_char, out, n);
        /* do not null-terminate into COBOL field; space padding is caller's */
    }

    omf_fc_success(fc);
}

OMF_LE_EXPORT void ceedatm(void *a, void *b, void *c, void *d) { CEEDATM(a,b,c,d); }
