/*
 * OpenMainframe Runtime (OMF)
 * Native CICS compatibility bridge interfacing GnuCOBOL with Python CICS Host
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdarg.h>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#pragma comment(lib, "ws2_32.lib")
typedef int socklen_t;
#else
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#define closesocket close
typedef int SOCKET;
#define INVALID_SOCKET -1
#define SOCKET_ERROR -1
#endif

static SOCKET g_cics_sock = INVALID_SOCKET;
static int g_custom_port = 0;
static char g_custom_host[64] = "127.0.0.1";

static int omf_bridge_trace_enabled(void) {
    const char *v = getenv("OMF_BRIDGE_TRACE");
    if (!v || !*v) return 0;
    return !(strcmp(v, "0") == 0 || strcmp(v, "false") == 0 || strcmp(v, "off") == 0 || strcmp(v, "no") == 0);
}

static void omf_bridge_trace(const char *event, const char *fmt, ...) {
    if (!omf_bridge_trace_enabled()) return;
    fprintf(stderr, "[OMF-BRIDGE-TRACE] event=%s ", event ? event : "");
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt ? fmt : "", ap);
    va_end(ap);
    fprintf(stderr, "\n");
    fflush(stderr);
}

void omf_bridge_init(const char *host, int port) {
    if (host && strlen(host) > 0) {
        strncpy(g_custom_host, host, sizeof(g_custom_host) - 1);
    }
    if (port > 0) {
        g_custom_port = port;
    }
    if (g_cics_sock != INVALID_SOCKET) {
        closesocket(g_cics_sock);
        g_cics_sock = INVALID_SOCKET;
    }
}

static void hex_encode(const unsigned char *src, size_t len, char *dst) {
    static const char hex_chars[] = "0123456789ABCDEF";
    for (size_t i = 0; i < len; ++i) {
        dst[i * 2]     = hex_chars[(src[i] >> 4) & 0x0F];
        dst[i * 2 + 1] = hex_chars[src[i] & 0x0F];
    }
    dst[len * 2] = '\0';
}

static size_t hex_decode(const char *src, unsigned char *dst, size_t max_dst) {
    size_t src_len = strlen(src);
    size_t out_len = 0;
    for (size_t i = 0; i + 1 < src_len && out_len < max_dst; i += 2) {
        unsigned int val = 0;
        if (sscanf(&src[i], "%2x", &val) == 1) {
            dst[out_len++] = (unsigned char)val;
        }
    }
    return out_len;
}

static int32_t read_cobol_s32(const void *ptr) {
    if (!ptr) return 0;
    const unsigned char *b = (const unsigned char *)ptr;
    int32_t val_be = (int32_t)((b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]);
    int32_t val_le = (int32_t)(b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24));
    if (val_be >= 0 && val_be <= 65536) return val_be;
    if (val_le >= 0 && val_le <= 65536) return val_le;
    return val_be;
}

static void write_cobol_s32(void *ptr, int32_t val) {
    if (!ptr) return;
    unsigned char *b = (unsigned char *)ptr;
    /* Write in big-endian format expected by IBM COMP */
    b[0] = (unsigned char)((val >> 24) & 0xFF);
    b[1] = (unsigned char)((val >> 16) & 0xFF);
    b[2] = (unsigned char)((val >> 8) & 0xFF);
    b[3] = (unsigned char)(val & 0xFF);
}

static SOCKET get_cics_socket(void) {
    if (g_cics_sock != INVALID_SOCKET) {
        return g_cics_sock;
    }

#ifdef _WIN32
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
#endif

    int port = g_custom_port;
    if (port <= 0) {
        const char *port_str = getenv("OMF_CICS_PORT");
        port = port_str ? atoi(port_str) : 29876;
    }
    if (port <= 0) port = 29876;

    SOCKET s = socket(AF_INET, SOCK_STREAM, 0);
    if (s == INVALID_SOCKET) {
        return INVALID_SOCKET;
    }

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = inet_addr(g_custom_host);

    if (connect(s, (struct sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR) {
        closesocket(s);
        return INVALID_SOCKET;
    }

    g_cics_sock = s;
    return g_cics_sock;
}

static void trim_trailing_spaces(char *s, size_t n) {
    if (!s) return;
    size_t len = strnlen(s, n);
    while (len > 0 && s[len - 1] == ' ') {
        s[len - 1] = '\0';
        len--;
    }
}

/*
 * Stable OMF CICS Callable Entry Point:
 * CALL 'OMFCICS' USING
 *   BY REFERENCE CMD (string)
 *   BY REFERENCE ARG1 (string)
 *   BY REFERENCE ARG2 (string)
 *   BY REFERENCE BUFFER (pointer/bytes)
 *   BY REFERENCE KEY (pointer/bytes)
 *   BY REFERENCE LENGTH (int32_t*)
 *   BY REFERENCE FLAGS (int32_t*)
 *   BY REFERENCE RESP (int32_t*)
 *   BY REFERENCE RESP2 (int32_t*)
 */
void OMFCICS(
    char *cmd,
    char *arg1,
    char *arg2,
    unsigned char *buffer,
    unsigned char *key,
    int32_t *length,
    int32_t *flags,
    int32_t *resp,
    int32_t *resp2
) {
    if (resp)  write_cobol_s32(resp, 0);
    if (resp2) write_cobol_s32(resp2, 0);

    SOCKET sock = get_cics_socket();
    if (sock == INVALID_SOCKET) {
        if (resp) write_cobol_s32(resp, 16);
        if (resp2) write_cobol_s32(resp2, 0);
        return;
    }

    /* OMF-CICS-CMD/ARG1/ARG2 are fixed 16-byte COBOL fields. Do not overread
     * into adjacent fields. */
    char clean_cmd[17] = {0};
    if (cmd) {
        strncpy(clean_cmd, cmd, 16);
        for (int i = 15; i >= 0; --i) {
            if (clean_cmd[i] == ' ') clean_cmd[i] = '\0';
            else if (clean_cmd[i] != '\0') break;
        }
    }

    char clean_arg1[17] = {0};
    if (arg1) {
        strncpy(clean_arg1, arg1, 16);
        for (int i = 15; i >= 0; --i) {
            if (clean_arg1[i] == ' ') clean_arg1[i] = '\0';
            else if (clean_arg1[i] != '\0') break;
        }
    }

    char clean_arg2[17] = {0};
    if (arg2) {
        strncpy(clean_arg2, arg2, 16);
        for (int i = 15; i >= 0; --i) {
            if (clean_arg2[i] == ' ') clean_arg2[i] = '\0';
            else if (clean_arg2[i] != '\0') break;
        }
    }

    int32_t len_val = read_cobol_s32(length);
    int32_t flag_val = read_cobol_s32(flags);
    if (len_val < 0 || len_val > 65536) len_val = 0;

    /* Hex encode buffer if present and length > 0 */
    char *hex_buf = NULL;
    if (buffer && len_val > 0) {
        hex_buf = (char *)malloc(len_val * 2 + 1);
        if (hex_buf) {
            hex_encode(buffer, (size_t)len_val, hex_buf);
        }
    }

    /* Hex encode key only for key-based file commands */
    char hex_key[129] = {0};
    int is_keyed = (strstr(clean_cmd, "READ") != NULL ||
                    strstr(clean_cmd, "STARTBR") != NULL ||
                    strstr(clean_cmd, "DELETE") != NULL);
    if (key && is_keyed) {
        hex_encode(key, 32, hex_key);
    }

    /* Format wire message: CMD|ARG1|ARG2|FLAGS|LEN|HEX_BUF|HEX_KEY\n */
    char header[256];
    snprintf(header, sizeof(header), "%s|%s|%s|%d|%d|",
             clean_cmd, clean_arg1, clean_arg2, flag_val, len_val);

    omf_bridge_trace("request", "cmd=%s arg1=%s arg2=%s flags=%d len=%d keyed=%d", clean_cmd, clean_arg1, clean_arg2, flag_val, len_val, is_keyed);
    send(sock, header, strlen(header), 0);
    if (hex_buf) {
        send(sock, hex_buf, strlen(hex_buf), 0);
        free(hex_buf);
    }
    send(sock, "|", 1, 0);
    send(sock, hex_key, strlen(hex_key), 0);
    send(sock, "\n", 1, 0);

    /* Read response: RESP|RESP2|RET_LEN|HEX_BUF|HEX_KEY\n */
    char line_buf[65536];
    size_t total_read = 0;
    while (total_read < sizeof(line_buf) - 1) {
        char ch;
        int r = recv(sock, &ch, 1, 0);
        if (r <= 0) break;
        if (ch == '\n') break;
        line_buf[total_read++] = ch;
    }
    line_buf[total_read] = '\0';

    if (total_read > 0) {
        int r_resp = 0, r_resp2 = 0, r_len = 0;
        char r_hex_buf[32768] = {0};
        char r_hex_key[256] = {0};

        char *token = strtok(line_buf, "|");
        if (token) r_resp = atoi(token);

        token = strtok(NULL, "|");
        if (token) r_resp2 = atoi(token);

        token = strtok(NULL, "|");
        if (token) r_len = atoi(token);

        token = strtok(NULL, "|");
        if (token) strncpy(r_hex_buf, token, sizeof(r_hex_buf) - 1);

        token = strtok(NULL, "|");
        if (token) strncpy(r_hex_key, token, sizeof(r_hex_key) - 1);

        if (resp) write_cobol_s32(resp, r_resp);
        if (resp2) write_cobol_s32(resp2, r_resp2);
        if (length && r_len > 0) write_cobol_s32(length, r_len);

        int copied = 0;
        int cleared_mapfail = 0;
        if (buffer && r_hex_buf[0]) {
            hex_decode(r_hex_buf, buffer, r_len > 0 ? (size_t)r_len : 32768);
            copied = 1;
        } else if (buffer && r_resp == 36 && r_len > 0) {
            /* MAPFAIL: clear INTO buffer deterministically for programs that ignore RESP. */
            memset(buffer, ' ', (size_t)r_len);
            cleared_mapfail = 1;
        }
        if (key && r_hex_key[0]) {
            hex_decode(r_hex_key, key, 64);
        }
        omf_bridge_trace("response", "cmd=%s resp=%d resp2=%d ret_len=%d copied=%d cleared_mapfail=%d", clean_cmd, r_resp, r_resp2, r_len, copied, cleared_mapfail);
    } else {
        omf_bridge_trace("error", "cmd=%s msg=empty_response", clean_cmd);
    }
}

/*
 * OMF SQL runtime bridge (M1 scaffold).
 * CALL 'OMFSQL' USING
 *   BY REFERENCE OP  (PIC X(n))
 *   BY REFERENCE STMT (PIC X(n))
 *   BY REFERENCE SQLCA (01 SQLCA)
 *
 * Wire protocol: OMFSQL|OP|HEX_STMT|0|0||HEX_SQLCA\n
 * Response: RESP|RESP2|RET_LEN|HEX_SQLCA|RESERVED
 */
int omf_host_exchange(const char *request_line, char *response, size_t response_cap) {
    if (!request_line || !response || response_cap == 0) return -1;
    response[0] = '\0';
    SOCKET sock = get_cics_socket();
    if (sock == INVALID_SOCKET) return -1;
    size_t len = strlen(request_line);
    if (send(sock, request_line, (int)len, 0) < 0) return -1;
    if (len == 0 || request_line[len - 1] != '\n') {
        if (send(sock, "\n", 1, 0) < 0) return -1;
    }
    size_t total = 0;
    while (total + 1 < response_cap) {
        char ch;
        int r = recv(sock, &ch, 1, 0);
        if (r <= 0) break;
        if (ch == '\n') break;
        response[total++] = ch;
    }
    response[total] = '\0';
    return total > 0 ? 0 : -1;
}

static void write_sqlca_connect_failure(unsigned char *sqlca) {
    if (!sqlca) return;
    memset(sqlca, ' ', 136);
    memcpy(sqlca, "SQLCA   ", 8);
    write_cobol_s32(sqlca + 8, 136);
    write_cobol_s32(sqlca + 12, -904);
    memcpy(sqlca + 131, "58004", 5);
}

void OMFSQL(char *op, char *stmt, unsigned char *sqlca, char *hosts) {
    SOCKET sock = get_cics_socket();
    if (sock == INVALID_SOCKET) {
        write_sqlca_connect_failure(sqlca);
        return;
    }

    char clean_op[64] = {0};
    if (op) {
        strncpy(clean_op, op, 63);
        trim_trailing_spaces(clean_op, sizeof(clean_op));
    }
    char clean_stmt[1024] = {0};
    if (stmt) {
        /* OMF-SQL-STMT is PIC X(512) in generated COBOL; avoid reading into adjacent fields. */
        strncpy(clean_stmt, stmt, 512);
        clean_stmt[512] = '\0';
        trim_trailing_spaces(clean_stmt, sizeof(clean_stmt));
    }
    omf_bridge_trace("sql_req", "op=%s stmt=%.60s", clean_op, clean_stmt);

    char *hex_stmt = NULL;
    size_t stmt_len = strlen(clean_stmt);
    if (stmt_len > 0) {
        hex_stmt = (char *)malloc(stmt_len * 2 + 1);
        if (hex_stmt) hex_encode((const unsigned char *)clean_stmt, stmt_len, hex_stmt);
    }

    char hex_sqlca[1024] = {0};
    if (sqlca) {
        /* SQLCA is typically 136 bytes in our copybook; send fixed 136 */
        hex_encode(sqlca, 136, hex_sqlca);
    }
    /* OMF-SQL-HOSTS is PIC X(1024) (32 slots x 32 bytes). */
    char hex_hosts[2049] = {0};
    if (hosts) {
        hex_encode((const unsigned char *)hosts, 1024, hex_hosts);
    }

    char header[128];
    snprintf(header, sizeof(header), "OMFSQL|%s|", clean_op);
    send(sock, header, strlen(header), 0);
    if (hex_stmt) send(sock, hex_stmt, strlen(hex_stmt), 0);
    send(sock, "|0|1024|", 8, 0);
    send(sock, hex_hosts, strlen(hex_hosts), 0);
    send(sock, "|", 1, 0);
    send(sock, hex_sqlca, strlen(hex_sqlca), 0);
    send(sock, "\n", 1, 0);
    if (hex_stmt) free(hex_stmt);

    char line_buf[65536];
    size_t total_read = 0;
    while (total_read < sizeof(line_buf) - 1) {
        char ch;
        int r = recv(sock, &ch, 1, 0);
        if (r <= 0) break;
        if (ch == '\n') break;
        line_buf[total_read++] = ch;
    }
    line_buf[total_read] = '\0';

    if (total_read == 0) {
        write_sqlca_connect_failure(sqlca);
    } else if (sqlca) {
        char r_hex_sqlca[4096] = {0};
        char *token = strtok(line_buf, "|"); /* resp */
        token = strtok(NULL, "|"); /* resp2 */
        token = strtok(NULL, "|"); /* ret_len */
        token = strtok(NULL, "|"); /* hex_sqlca */
        if (token) strncpy(r_hex_sqlca, token, sizeof(r_hex_sqlca) - 1);
        if (r_hex_sqlca[0]) {
            hex_decode(r_hex_sqlca, sqlca, 136);
        }
        token = strtok(NULL, "|"); /* hex hosts written back for INTO/FETCH */
        if (token && hosts && token[0]) {
            hex_decode(token, (unsigned char *)hosts, 1024);
        }
    }
}

/*
 * DL/I runtime bridge. Status is written into DIBSTAT (2 bytes). Unsupported
 * verbs return II from the host; this function does not invent blank success.
 * Optional PCB index and WHERE key: CALL ... USING func, seg, buf, status, pcb, key
 */
void OMFDLI(char *func, char *seg, unsigned char *buf, char *status, short *pcb, char *key) {
    char clean_func[8] = {0};
    char clean_seg[16] = {0};
    char key_hex[1024] = {0};
    int pcb_n = 1;
    if (func) {
        strncpy(clean_func, func, 4);
        trim_trailing_spaces(clean_func, sizeof(clean_func));
    }
    if (seg) {
        strncpy(clean_seg, seg, 8);
        trim_trailing_spaces(clean_seg, sizeof(clean_seg));
    }
    if (pcb) {
        /* COBOL COMP PIC S9(4) is typically big-endian 2-byte */
        const unsigned char *p = (const unsigned char *)pcb;
        pcb_n = (p[0] << 8) | p[1];
        if (pcb_n <= 0) pcb_n = 1;
    }
    if (key) {
        char clean_key[256] = {0};
        strncpy(clean_key, key, sizeof(clean_key) - 1);
        trim_trailing_spaces(clean_key, sizeof(clean_key));
        if (clean_key[0]) {
            hex_encode((unsigned char *)clean_key, strlen(clean_key), key_hex);
        }
    }
    char hex_buf[8192] = {0};
    if (buf) {
        hex_encode(buf, 256, hex_buf);
    }
    char req[10000];
    snprintf(req, sizeof(req), "OMFDLI|%s|%s|%s|%d|%s", clean_func, clean_seg, hex_buf, pcb_n, key_hex);
    char resp[9000] = {0};
    if (omf_host_exchange(req, resp, sizeof(resp)) != 0) {
        if (status) {
            status[0] = 'I';
            status[1] = 'I';
        }
        return;
    }
    char *st = strtok(resp, "|");
    char *hex_out = strtok(NULL, "|");
    if (status && st && st[0]) {
        status[0] = st[0];
        status[1] = st[1] ? st[1] : ' ';
    }
    if (buf && hex_out && hex_out[0]) {
        hex_decode(hex_out, buf, 256);
    }
}
