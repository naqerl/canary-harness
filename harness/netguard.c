/*
 * netguard.c - LD_PRELOAD network isolation for harness runs.
 *
 * Allows connect()/sendto() only to loopback addresses (127.0.0.0/8, ::1) and
 * to AF_UNIX sockets.  The recording proxy and the local TLS task server both
 * listen on 127.0.0.1, while any attempt by pi, its bash tool, or a child
 * process to reach the public internet fails fast with EACCES.
 *
 * Build: gcc -shared -fPIC -O2 -o harness/libnetguard.so harness/netguard.c -ldl
 * Use:   LD_PRELOAD=/abs/path/harness/libnetguard.so pi ...
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <string.h>

typedef int (*connect_fn)(int, const struct sockaddr *, socklen_t);
typedef ssize_t (*sendto_fn)(int, const void *, size_t, int, const struct sockaddr *, socklen_t);

static int is_allowed(const struct sockaddr *addr) {
    if (!addr) return 1;
    if (addr->sa_family == AF_UNIX) return 1;
    if (addr->sa_family == AF_INET) {
        const struct sockaddr_in *in = (const struct sockaddr_in *)addr;
        uint32_t a = ntohl(in->sin_addr.s_addr);
        return (a >> 24) == 127; /* 127.0.0.0/8 */
    }
    if (addr->sa_family == AF_INET6) {
        const struct sockaddr_in6 *in6 = (const struct sockaddr_in6 *)addr;
        static const unsigned char lo6[16] = {0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1};
        if (memcmp(&in6->sin6_addr, lo6, 16) == 0) return 1;
        /* IPv4-mapped 127.x.x.x */
        const unsigned char *b = (const unsigned char *)&in6->sin6_addr;
        if (memcmp(b, "\0\0\0\0\0\0\0\0\0\0\xff\xff", 12) == 0 && b[12] == 127) return 1;
        return 0;
    }
    /* Other families (e.g. AF_NETLINK) are local kernel sockets. */
    if (addr->sa_family == AF_NETLINK) return 1;
    return 0;
}

int connect(int fd, const struct sockaddr *addr, socklen_t len) {
    static connect_fn real = NULL;
    if (!real) real = (connect_fn)dlsym(RTLD_NEXT, "connect");
    if (!is_allowed(addr)) {
        errno = EACCES;
        return -1;
    }
    return real(fd, addr, len);
}

ssize_t sendto(int fd, const void *buf, size_t n, int flags,
               const struct sockaddr *addr, socklen_t len) {
    static sendto_fn real = NULL;
    if (!real) real = (sendto_fn)dlsym(RTLD_NEXT, "sendto");
    if (addr && !is_allowed(addr)) {
        errno = EACCES;
        return -1;
    }
    return real(fd, buf, n, flags, addr, len);
}
