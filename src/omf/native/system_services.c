/*
 * OpenMainframe Runtime (OMF)
 * Native Compatibility Subroutines for MVS & Language Environment Services
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <unistd.h>
#endif

/*
 * GnuCOBOL BINARY (COMP/COMP-4) fields are stored in big-endian byte order
 * in IBM-compatible dialects/configurations. Read/write them explicitly so
 * the native bridge is correct on little-endian hosts.
 */
static int16_t be_i16(const void *p) {
    const uint8_t *b = (const uint8_t *)p;
    return (int16_t)((uint16_t)b[0] << 8 | (uint16_t)b[1]);
}

static void set_be_i16(void *p, int16_t v) {
    uint8_t *b = (uint8_t *)p;
    uint16_t u = (uint16_t)v;
    b[0] = (uint8_t)(u >> 8);
    b[1] = (uint8_t)(u & 0xFF);
}

static int32_t be_i32(const void *p) {
    const uint8_t *b = (const uint8_t *)p;
    return (int32_t)((uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | (uint32_t)b[3]);
}

static void set_be_i32(void *p, int32_t v) {
    uint8_t *b = (uint8_t *)p;
    uint32_t u = (uint32_t)v;
    b[0] = (uint8_t)(u >> 24);
    b[1] = (uint8_t)((u >> 16) & 0xFF);
    b[2] = (uint8_t)((u >> 8) & 0xFF);
    b[3] = (uint8_t)(u & 0xFF);
}

/*
 * MVSWAIT: Interval delay timer (STIMER emulation)
 * Called as: CALL 'MVSWAIT' USING MVSWAIT-TIME
 * MVSWAIT-TIME is PIC 9(8) COMP (4-byte binary integer in hundredths of a second)
 */
void MVSWAIT(int32_t *delay_val) {
    if (!delay_val) return;
    int32_t val = be_i32(delay_val);
    if (val <= 0) return;

    /* val is in hundredths of a second (1/100 sec = 10,000 microseconds) */
#ifdef _WIN32
    Sleep((DWORD)(val * 10));
#else
    usleep((useconds_t)(val * 10000));
#endif
}

/*
 * COBDATFT: Date conversion subroutine
 * Input is CODATECN-REC from CODATECN.cpy:
 * Offset 0:  CODATECN-TYPE (1 byte): '1' = YYYYMMDD, '2' = YYYY-MM-DD
 * Offset 1:  CODATECN-INP-DATE (20 bytes)
 * Offset 21: CODATECN-OUTTYPE (1 byte): '1' = YYYY-MM-DD, '2' = YYYYMMDD
 * Offset 22: CODATECN-0UT-DATE (20 bytes)
 * Offset 42: CODATECN-ERROR-MSG (38 bytes)
 */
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
            /* pad with spaces to 20 */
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

/*
 * Helper: Days in month for leap year calculation
 */
static int is_leap(int year) {
    return (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0);
}

static int days_in_month(int year, int month) {
    static const int dim[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (month == 2 && is_leap(year)) return 29;
    if (month >= 1 && month <= 12) return dim[month - 1];
    return 30;
}

/*
 * CEEDAYS: IBM Language Environment Date Service
 * Calculates Lilian date (days since 14 October 1582)
 *
 * Parameters:
 *   1. date_vstring: struct { PIC S9(4) BINARY length; char chars[256]; }
 *   2. format_vstring: struct { PIC S9(4) BINARY length; char chars[256]; }
 *   3. output_lillian: PIC S9(9) BINARY *
 *   4. feedback_code: IBM LE feedback token (12 bytes)
 */
#pragma pack(push, 1)
typedef struct {
    unsigned char length[2]; /* PIC S9(4) BINARY, big-endian */
    char chars[256];
} VString;

typedef struct {
    unsigned char severity[2]; /* PIC S9(4) BINARY */
    unsigned char msg_no[2];   /* PIC S9(4) BINARY */
    uint8_t case_sev_ctl;      /* PIC X */
    char fac_id[3];            /* PIC XXX */
    unsigned char isi[4];      /* PIC S9(9) BINARY */
} FeedbackCode;
#pragma pack(pop)

static void ceedays_set_feedback(FeedbackCode *fc, int16_t severity, int16_t msg_no) {
    memset(fc, 0, sizeof(*fc));
    set_be_i16(fc->severity, severity);
    set_be_i16(fc->msg_no, msg_no);
    if (severity != 0 || msg_no != 0) {
        memcpy(fc->fac_id, "CEE", 3);
    }
}

void CEEDAYS(VString *date_in, VString *format_in, int32_t *output_lillian, FeedbackCode *fc) {
    if (!date_in || !format_in || !output_lillian || !fc) return;

    int d_len = (int)be_i16(date_in->length);
    if (d_len <= 0 || d_len > 255) {
        ceedays_set_feedback(fc, 3, 2513); /* Insufficient data */
        set_be_i32(output_lillian, 0);
        return;
    }

    char d_buf[256] = {0};
    memcpy(d_buf, date_in->chars, d_len);

    int year = 0, month = 0, day = 0;
    /* Parse formats like YYYYMMDD or YYYY-MM-DD */
    if (sscanf(d_buf, "%4d-%2d-%2d", &year, &month, &day) != 3) {
        if (sscanf(d_buf, "%4d%2d%2d", &year, &month, &day) != 3) {
            ceedays_set_feedback(fc, 3, 2514); /* Date value error */
            set_be_i32(output_lillian, 0);
            return;
        }
    }

    if (month < 1 || month > 12 || day < 1 || day > days_in_month(year, month)) {
        ceedays_set_feedback(fc, 3, 2514);
        set_be_i32(output_lillian, 0);
        return;
    }

    /* Compute Julian Day Number, then convert to Lilian Date (Lilian = JDN - 2299160) */
    int a = (14 - month) / 12;
    int y = year + 4800 - a;
    int m = month + 12 * a - 3;
    int32_t jdn = day + (153 * m + 2) / 5 + 365 * y + y / 4 - y / 100 + y / 400 - 32045;
    int32_t lilian = jdn - 2299160;

    set_be_i32(output_lillian, lilian);
    ceedays_set_feedback(fc, 0, 0); /* Success */
}

/*
 * Shared helper: Lilian date for a broken-down calendar date (local or UTC).
 */
static int32_t lilian_from_ymd(int year, int month, int day) {
    int a = (14 - month) / 12;
    int y = year + 4800 - a;
    int m = month + 12 * a - 3;
    int32_t jdn = day + (153 * m + 2) / 5 + 365 * y + y / 4 - y / 100 + y / 400 - 32045;
    return jdn - 2299160;
}

static void fill_gregorian17(char *out17, const struct tm *tm, int millis) {
    /* YYYYMMDDHHMMSSmmm (17 chars) as used by CEELOCT gregorian output */
    if (!out17 || !tm) return;
    snprintf(
        out17,
        18,
        "%04d%02d%02d%02d%02d%02d%03d",
        tm->tm_year + 1900,
        tm->tm_mon + 1,
        tm->tm_mday,
        tm->tm_hour,
        tm->tm_min,
        tm->tm_sec,
        millis < 0 ? 0 : (millis > 999 ? 999 : millis)
    );
}

/*
 * CEELOCT: current local date/time as Lilian, seconds (COMP-2), gregorian X(17).
 * CALL "CEELOCT" USING lilian, seconds, gregorian, fc
 */
void CEELOCT(int32_t *output_lillian, double *output_seconds, char *output_gregorian, FeedbackCode *fc) {
    time_t now = time(NULL);
    struct tm local_tm;
#if defined(_WIN32)
    localtime_s(&local_tm, &now);
#else
    localtime_r(&now, &local_tm);
#endif
    int32_t lilian = lilian_from_ymd(local_tm.tm_year + 1900, local_tm.tm_mon + 1, local_tm.tm_mday);
    double secs = (double)local_tm.tm_hour * 3600.0 + (double)local_tm.tm_min * 60.0 + (double)local_tm.tm_sec;
    if (output_lillian) set_be_i32(output_lillian, lilian);
    if (output_seconds) *output_seconds = secs;
    if (output_gregorian) fill_gregorian17(output_gregorian, &local_tm, 0);
    if (fc) ceedays_set_feedback(fc, 0, 0);
}

/*
 * CEEGMT: current GMT/UTC as Lilian + seconds since midnight (COMP-2) + FC.
 * CALL 'CEEGMT' USING lilian, seconds, fc
 */
void CEEGMT(int32_t *output_lillian, double *output_seconds, FeedbackCode *fc) {
    time_t now = time(NULL);
    struct tm gmt_tm;
#if defined(_WIN32)
    gmtime_s(&gmt_tm, &now);
#else
    gmtime_r(&now, &gmt_tm);
#endif
    int32_t lilian = lilian_from_ymd(gmt_tm.tm_year + 1900, gmt_tm.tm_mon + 1, gmt_tm.tm_mday);
    double secs = (double)gmt_tm.tm_hour * 3600.0 + (double)gmt_tm.tm_min * 60.0 + (double)gmt_tm.tm_sec;
    if (output_lillian) set_be_i32(output_lillian, lilian);
    if (output_seconds) *output_seconds = secs;
    if (fc) ceedays_set_feedback(fc, 0, 0);
}

/*
 * CEEDATM: format a Lilian date (or numeric timestamp input) into a character buffer.
 * CALL 'CEEDATM' USING input, picture(length+format), output [, fc]
 * Picture is { PIC 9999 COMP length; PIC X(n) format }.
 */
void CEEDATM(int32_t *input_lilian, void *picture, char *output_dest, FeedbackCode *fc) {
    if (!input_lilian || !picture || !output_dest) {
        if (fc) ceedays_set_feedback(fc, 3, 2515);
        return;
    }
    uint8_t *pic = (uint8_t *)picture;
    int16_t plen = be_i16(pic);
    if (plen <= 0 || plen > 80) plen = 14;
    char fmt[81] = {0};
    memcpy(fmt, pic + 2, (size_t)plen);
    fmt[plen] = '\0';

    /* Convert Lilian → civil date (inverse of lilian_from_ymd via JDN). */
    int32_t lilian = be_i32(input_lilian);
    int32_t jdn = lilian + 2299160;
    int32_t a = jdn + 32044;
    int32_t b = (4 * a + 3) / 146097;
    int32_t c = a - (146097 * b) / 4;
    int32_t d = (4 * c + 3) / 1461;
    int32_t e = c - (1461 * d) / 4;
    int32_t m = (5 * e + 2) / 153;
    int day = (int)(e - (153 * m + 2) / 5 + 1);
    int month = (int)(m + 3 - 12 * (m / 10));
    int year = (int)(100 * b + d - 4800 + m / 10);

    char buf[81];
    memset(buf, ' ', sizeof(buf));
    if (strncmp(fmt, "YYYYMMDDHHMISS", 14) == 0) {
        snprintf(buf, sizeof(buf), "%04d%02d%02d000000", year, month, day);
    } else if (strncmp(fmt, "YYYYMMDD", 8) == 0) {
        snprintf(buf, sizeof(buf), "%04d%02d%02d", year, month, day);
    } else {
        snprintf(buf, sizeof(buf), "%04d%02d%02d", year, month, day);
    }
    size_t n = strlen(buf);
    memcpy(output_dest, buf, n);
    if (n < 80) memset(output_dest + n, ' ', 80 - n);
    if (fc) ceedays_set_feedback(fc, 0, 0);
}

/*
 * CEE3ABD: IBM Language Environment Abnormal Termination
 */
void CEE3ABD(int32_t *abcode, int32_t *cleanup) {
    (void)cleanup;
    int code = abcode ? (int)be_i32(abcode) : 0;
    fprintf(stderr, "CEE3ABD invoked with abend code: %d\n", code);
    exit(code > 0 ? code : 1);
}

/*
 * IBM MQ subset. Calls the OMF host for durable queue semantics.
 * If the host is unreachable, completion is MQCC_FAILED / MQRC_CONNECTION_BROKEN.
 * Success is never fabricated.
 */
extern int omf_host_exchange(const char *request_line, char *response, size_t response_cap);

static void mq_set(int32_t *compcode, int32_t *reason, int cc, int rsn) {
    if (compcode) set_be_i32(compcode, cc);
    if (reason) set_be_i32(reason, rsn);
}

static void mq_hex_encode(const unsigned char *src, size_t len, char *dst) {
    static const char hex_chars[] = "0123456789ABCDEF";
    size_t i;
    for (i = 0; i < len; ++i) {
        dst[i * 2] = hex_chars[(src[i] >> 4) & 0x0F];
        dst[i * 2 + 1] = hex_chars[src[i] & 0x0F];
    }
    dst[len * 2] = '\0';
}

static size_t mq_hex_decode(const char *src, unsigned char *dst, size_t max_dst) {
    size_t i = 0, out = 0;
    if (!src) return 0;
    while (src[i] && src[i + 1] && out < max_dst) {
        unsigned int val = 0;
        if (sscanf(src + i, "%2x", &val) != 1) break;
        dst[out++] = (unsigned char)val;
        i += 2;
    }
    return out;
}

static void mqod_queue_name(void *od, char *out, size_t cap) {
    size_t i;
    if (!out || cap == 0) return;
    out[0] = '\0';
    if (!od) return;
    /* IBM MQOD ObjectName is a 48-byte field at offset 12. */
    const char *name = (const char *)od + 12;
    size_t n = 48;
    if (n >= cap) n = cap - 1;
    memcpy(out, name, n);
    out[n] = '\0';
    for (i = 0; i < n; ++i) {
        if (out[i] == '\0') break;
    }
    while (i > 0 && out[i - 1] == ' ') {
        out[--i] = '\0';
    }
    if (out[0] == '\0') {
        /* Fallback when the caller passed a bare COBOL queue name. */
        strncpy(out, (const char *)od, cap - 1);
        out[cap - 1] = '\0';
    }
}

static int32_t mq_options_from_pmo(void *pmo) {
    /* MQPMO/MQGMO: StrucId(4) + Version(4) + Options(4) at offset 8 */
    if (!pmo) return 0;
    return be_i32((const unsigned char *)pmo + 8);
}

static int mq_exchange(const char *verb, int hconn, int hobj, const char *queue,
                       const unsigned char *buf, int buflen, int options,
                       int *out_cc, int *out_reason, int *out_hconn, int *out_hobj,
                       unsigned char *outbuf, int outcap, int *out_len) {
    char hex[8192] = {0};
    char req[9000];
    char resp[9000];
    int n = buflen > 0 ? buflen : 0;
    if (n > 2000) n = 2000;
    if (buf && n > 0) mq_hex_encode(buf, (size_t)n, hex);
    snprintf(req, sizeof(req), "OMFMQ|%s|%d|%d|%s|%s|%d|%d",
             verb ? verb : "", hconn, hobj, queue ? queue : "", hex, n, options);
    if (omf_host_exchange(req, resp, sizeof(resp)) != 0) {
        if (out_cc) *out_cc = 2;
        if (out_reason) *out_reason = 2009;
        return -1;
    }
    int cc = 2, reason = 2009, hc = 0, ho = 0, dlen = 0;
    char hex_out[8192] = {0};
    sscanf(resp, "%d|%d|%d|%d|%d|%8191s", &cc, &reason, &hc, &ho, &dlen, hex_out);
    if (out_cc) *out_cc = cc;
    if (out_reason) *out_reason = reason;
    if (out_hconn) *out_hconn = hc;
    if (out_hobj) *out_hobj = ho;
    if (out_len) *out_len = 0;
    if (outbuf && outcap > 0 && hex_out[0]) {
        size_t got = mq_hex_decode(hex_out, outbuf, (size_t)outcap);
        if (out_len) *out_len = (int)got;
    }
    return 0;
}

void MQCONN(char *qmgr, int32_t *hconn, int32_t *compcode, int32_t *reason) {
    char name[64] = {0};
    int cc = 2, rsn = 2009, handle = 0;
    if (qmgr) {
        strncpy(name, qmgr, sizeof(name) - 1);
    }
    mq_exchange("MQCONN", 0, 0, name, NULL, 0, 0, &cc, &rsn, &handle, NULL, NULL, 0, NULL);
    if (hconn) set_be_i32(hconn, handle);
    mq_set(compcode, reason, cc, rsn);
}

void MQDISC(int32_t *hconn, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int handle = hconn ? (int)be_i32(hconn) : 0;
    mq_exchange("MQDISC", handle, 0, "", NULL, 0, 0, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    if (cc == 0 && hconn) set_be_i32(hconn, 0);
    mq_set(compcode, reason, cc, rsn);
}

void MQOPEN(int32_t *hconn, void *od, int32_t *options, int32_t *hobj, int32_t *compcode, int32_t *reason) {
    char queue[64] = {0};
    int cc = 2, rsn = 2009, out_obj = 0;
    int handle = hconn ? (int)be_i32(hconn) : 0;
    (void)options;
    mqod_queue_name(od, queue, sizeof(queue));
    mq_exchange("MQOPEN", handle, 0, queue, NULL, 0, 0, &cc, &rsn, NULL, &out_obj, NULL, 0, NULL);
    if (hobj) set_be_i32(hobj, out_obj);
    mq_set(compcode, reason, cc, rsn);
}

void MQCLOSE(int32_t *hconn, int32_t *hobj, int32_t *options, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    int ho = hobj ? (int)be_i32(hobj) : 0;
    (void)options;
    mq_exchange("MQCLOSE", hc, ho, "", NULL, 0, 0, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    if (cc == 0 && hobj) set_be_i32(hobj, 0);
    mq_set(compcode, reason, cc, rsn);
}

void MQPUT(int32_t *hconn, int32_t *hobj, void *md, void *pmo, int32_t *buflen, void *buf, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    int ho = hobj ? (int)be_i32(hobj) : 0;
    int len = buflen ? (int)be_i32(buflen) : 0;
    int opts = mq_options_from_pmo(pmo);
    (void)md;
    mq_exchange("MQPUT", hc, ho, "", (const unsigned char *)buf, len, opts, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    mq_set(compcode, reason, cc, rsn);
}

void MQPUT1(int32_t *hconn, void *od, void *md, void *pmo, int32_t *buflen, void *buf, int32_t *compcode, int32_t *reason) {
    char queue[64] = {0};
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    int len = buflen ? (int)be_i32(buflen) : 0;
    int opts = mq_options_from_pmo(pmo);
    (void)md;
    mqod_queue_name(od, queue, sizeof(queue));
    mq_exchange("MQPUT1", hc, 0, queue, (const unsigned char *)buf, len, opts, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    mq_set(compcode, reason, cc, rsn);
}

void MQGET(int32_t *hconn, int32_t *hobj, void *md, void *gmo, int32_t *buflen, void *buf, int32_t *datalen, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009, got = 0;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    int ho = hobj ? (int)be_i32(hobj) : 0;
    int cap = buflen ? (int)be_i32(buflen) : 0;
    int opts = mq_options_from_pmo(gmo);
    (void)md;
    if (mq_exchange("MQGET", hc, ho, "", NULL, 0, opts, &cc, &rsn, NULL, NULL, (unsigned char *)buf, cap, &got) != 0) {
        mq_set(compcode, reason, 2, 2009);
        if (datalen) set_be_i32(datalen, 0);
        return;
    }
    if (datalen) set_be_i32(datalen, got);
    mq_set(compcode, reason, cc, rsn);
}

void MQINQ(int32_t *hconn, int32_t *hobj, int32_t *selectorCount, void *selectors,
           int32_t *intAttrCount, void *intAttrs, int32_t *charAttrLength,
           void *charAttrs, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    int ho = hobj ? (int)be_i32(hobj) : 0;
    unsigned char depth_buf[4] = {0};
    int got = 0;
    int i, nsel, nattr;
    (void)charAttrLength;
    (void)charAttrs;
    if (mq_exchange("MQINQ", hc, ho, "", NULL, 0, 0, &cc, &rsn, NULL, NULL, depth_buf, 4, &got) != 0) {
        mq_set(compcode, reason, 2, 2009);
        return;
    }
    /* MQIA_CURRENT_Q_DEPTH = 3 — write depth into matching intAttrs slots */
    nsel = selectorCount ? (int)be_i32(selectorCount) : 0;
    nattr = intAttrCount ? (int)be_i32(intAttrCount) : 0;
    if (cc == 0 && selectors && intAttrs && nsel > 0 && nattr > 0) {
        int32_t depth = (got >= 4) ? be_i32(depth_buf) : 0;
        int attr_i = 0;
        for (i = 0; i < nsel && attr_i < nattr; ++i) {
            int32_t sel = be_i32((const unsigned char *)selectors + (size_t)i * 4);
            if (sel == 3) { /* MQIA_CURRENT_Q_DEPTH */
                set_be_i32((unsigned char *)intAttrs + (size_t)attr_i * 4, depth);
                attr_i++;
            }
        }
    }
    mq_set(compcode, reason, cc, rsn);
}

void MQCMIT(int32_t *hconn, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    mq_exchange("MQCMIT", hc, 0, "", NULL, 0, 0, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    mq_set(compcode, reason, cc, rsn);
}

void MQBACK(int32_t *hconn, int32_t *compcode, int32_t *reason) {
    int cc = 2, rsn = 2009;
    int hc = hconn ? (int)be_i32(hconn) : 0;
    mq_exchange("MQBACK", hc, 0, "", NULL, 0, 0, &cc, &rsn, NULL, NULL, NULL, 0, NULL);
    mq_set(compcode, reason, cc, rsn);
}

static void cbltdli_status(char *pcb, const char *status) {
    if (!pcb) return;
    pcb[0] = status && status[0] ? status[0] : 'I';
    pcb[1] = status && status[1] ? status[1] : 'I';
}

static void cbltdli_parse_ssa(const char *ssa, char *seg, size_t seg_cap, char *key, size_t key_cap) {
    size_t i = 0;
    if (seg && seg_cap) seg[0] = '\0';
    if (key && key_cap) key[0] = '\0';
    if (!ssa) return;
    while (ssa[i] == ' ') i++;
    size_t n = 0;
    while (ssa[i] && ssa[i] != ' ' && ssa[i] != '(' && n + 1 < seg_cap) {
        seg[n++] = ssa[i++];
    }
    if (seg) seg[n] = '\0';
    const char *eq = strchr(ssa, '=');
    if (!eq || !key || key_cap == 0) return;
    eq++;
    while (*eq == ' ') eq++;
    n = 0;
    while (eq[n] && eq[n] != ')' && eq[n] != ' ' && n + 1 < key_cap) {
        key[n] = eq[n];
        n++;
    }
    key[n] = '\0';
}

/*
 * CBLTDLI is another entry to the same DL/I subset. A missing host is status II,
 * never a blank success.
 * CALL 'CBLTDLI' USING function, pcb, io-area, ssa
 */
void CBLTDLI(char *func, char *pcb, unsigned char *io_area, char *ssa) {
    char clean_func[8] = {0};
    char seg[16] = {0};
    char key[64] = {0};
    char req[2800];
    char resp[1400] = {0};
    if (func) {
        memcpy(clean_func, func, 4);
        clean_func[4] = '\0';
    }
    cbltdli_parse_ssa(ssa, seg, sizeof(seg), key, sizeof(key));
    {
        char io_hex[1024] = {0};
        char key_hex[1024] = {0};
        if (io_area) {
            mq_hex_encode(io_area, 256, io_hex);
        }
        if (key[0]) {
            mq_hex_encode((const unsigned char *)key, strlen(key), key_hex);
        }
        /* PCB index unknown from CBLTDLI mask pointer — default PCB 1 */
        snprintf(req, sizeof(req), "OMFDLI|%s|%s|%s|1|%s", clean_func, seg, io_hex, key_hex);
    }
    if (omf_host_exchange(req, resp, sizeof(resp)) != 0) {
        cbltdli_status(pcb, "II");
        return;
    }
    cbltdli_status(pcb, resp);
    char *hex_out = strchr(resp, '|');
    if (io_area && hex_out && hex_out[1]) {
        mq_hex_decode(hex_out + 1, io_area, 256);
    }
}
