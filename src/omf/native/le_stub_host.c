/* Weak host exchange stub so LE date modules can link without the CICS bridge. */
#include <stddef.h>

int omf_host_exchange(const char *request_line, char *response, size_t response_cap) {
    (void)request_line;
    if (response && response_cap > 0) {
        response[0] = '\0';
    }
    return -1;
}
