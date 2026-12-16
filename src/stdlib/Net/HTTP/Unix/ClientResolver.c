/* getaddrinfo has no portable deadline. A worker owns the lookup until
 * libc returns. The caller can leave on timeout without joining it or
 * leaving its own storage in use. Saturated callers wait on the same
 * monotonic deadline, bounding the number of outstanding resolver threads. */
#include "ClientSockets.h"
#include <arpa/inet.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdlib.h>
#include <time.h>

#include <stdbool.h>
static void resolverEnter(void);
static void resolverLeave(void);
static void resolverNotify(void);
static int resolverWait(long long deadline);
static bool resolverStart(void *lookup);
static long long resolverNow(void);
static int resolverNumeric(const char *host, char *output);
static int resolverAddress(void **cursor, char *output);
static int resolverBegin(void **cursor, int *descriptor);
static int resolverPoll(int descriptor, int milliseconds);
#include "ClientResolverPolicy.generated.h"

static pthread_mutex_t resolverLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t resolverOnce = PTHREAD_ONCE_INIT;
static pthread_cond_t resolverChanged;
static int resolverInitError;
static unsigned int activeLookups;

static void resolverEnter(void) { pthread_mutex_lock(&resolverLock); }
static void resolverLeave(void) { pthread_mutex_unlock(&resolverLock); }
static void resolverNotify(void) { pthread_cond_broadcast(&resolverChanged); }

static long long resolverNow(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return LLONG_MAX;
    return (long long)now.tv_sec * 1000LL + now.tv_nsec / 1000000L;
}

static void initResolver(void) {
#if defined(__APPLE__)
    resolverInitError = pthread_cond_init(&resolverChanged, NULL);
#else
    pthread_condattr_t attributes;
    resolverInitError = pthread_condattr_init(&attributes);
    if (resolverInitError != 0) { return; }
    resolverInitError = pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
    if (resolverInitError == 0) {
        resolverInitError = pthread_cond_init(&resolverChanged, &attributes);
    }
    pthread_condattr_destroy(&attributes);
#endif
}

static int waitUntil(const struct timespec *deadline) {
#if defined(__APPLE__)
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) { return errno; }
    struct timespec left = {deadline->tv_sec - now.tv_sec, deadline->tv_nsec - now.tv_nsec};
    if (left.tv_nsec < 0) { left.tv_sec--; left.tv_nsec += 1000000000L; }
    if (left.tv_sec < 0) { return ETIMEDOUT; }
    return pthread_cond_timedwait_relative_np(&resolverChanged, &resolverLock, &left);
#else
    return pthread_cond_timedwait(&resolverChanged, &resolverLock, deadline);
#endif
}

static void *resolveHost(void *context) {
    struct HttpLookup *lookup = context;
    struct addrinfo hints = {0};
    struct addrinfo *addresses = NULL;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_flags = AI_NUMERICSERV;
    int status = getaddrinfo(lookup->host, lookup->service, &hints, &addresses);
    resolverFinish(lookup, status == 0 ? addresses : NULL, &activeLookups);
    return NULL;
}

static int resolverWait(long long deadline) {
    struct timespec until = {(time_t)(deadline / 1000), (long)(deadline % 1000) * 1000000L};
    int status = waitUntil(&until);
    return status == 0 ? 0 : status == ETIMEDOUT ? -1 : -2;
}

static bool resolverStart(void *lookup) {
    pthread_attr_t attributes;
    if (pthread_attr_init(&attributes)) return false;
    pthread_t worker;
    bool started = pthread_attr_setdetachstate(&attributes, PTHREAD_CREATE_DETACHED) == 0 &&
        pthread_create(&worker, &attributes, resolveHost, lookup) == 0;
    pthread_attr_destroy(&attributes);
    return started;
}

int btrcHttpResolve(const char *host, const char *service, long long deadlineMs, void **result) {
    pthread_once(&resolverOnce, initResolver);
    if (resolverInitError) { *result = NULL; return -2; }
    return resolverLookup(host, service, deadlineMs, result, &activeLookups);
}

/* Advance even when socket creation fails so the caller can try the next
 * candidate. The address remains owned by the head of the resolver list. */
int btrcHttpAddressSocket(void **cursor, struct sockaddr **address, socklen_t *length) {
    const struct addrinfo *entry = *cursor;
    *cursor = entry->ai_next;
    *address = entry->ai_addr;
    *length = entry->ai_addrlen;
    return socket(entry->ai_family, entry->ai_socktype, entry->ai_protocol);
}

void btrcHttpFreeAddresses(void *addresses) {
    freeaddrinfo(addresses);
}

static int resolverNumeric(const char *host, char *output) {
    if (inet_pton(AF_INET, host, output) == 1) return 4;
    return inet_pton(AF_INET6, host, output) == 1 ? 16 : 0;
}

static int resolverAddress(void **cursor, char *output) {
    struct addrinfo *p = *cursor;
    *cursor = p->ai_next;
    if (p->ai_family == AF_INET) {
        memcpy(output, &((struct sockaddr_in *)p->ai_addr)->sin_addr, 4);
        return 4;
    }
    if (p->ai_family == AF_INET6) {
        memcpy(output, &((struct sockaddr_in6 *)p->ai_addr)->sin6_addr, 16);
        return 16;
    }
    return 0;
}

int btrcHttpSocksAddress(const char *host, int local, int onlyIPv4, long long deadline, char *output) {
    return resolverSocks(host, local != 0, onlyIPv4 != 0, deadline, output);
}

static int btrcHttpConfigureSocket(int fd) {
    int fdFlags = fcntl(fd, F_GETFD, 0);
    if (fdFlags < 0 || fcntl(fd, F_SETFD, fdFlags | FD_CLOEXEC) < 0) { return 0; }
    int statusFlags = fcntl(fd, F_GETFL, 0);
    if (statusFlags < 0 || fcntl(fd, F_SETFL, statusFlags | O_NONBLOCK) < 0) { return 0; }
    return 1;
}

static int resolverBegin(void **cursor, int *descriptor) {
    struct sockaddr *address = NULL;
    socklen_t length = 0;
    int fd = btrcHttpAddressSocket(cursor, &address, &length);
    *descriptor = fd;
    if (fd < 0 || !btrcHttpConfigureSocket(fd)) return -1;
    if (connect(fd, address, length) == 0) return 1;
    return errno == EINPROGRESS || errno == EINTR ? 0 : -1;
}

static int resolverPoll(int descriptor, int milliseconds) {
    struct pollfd pending = {descriptor, POLLOUT, 0};
    int ready = poll(&pending, (nfds_t)1, milliseconds);
    if (ready < 0 && errno == EINTR) return 0;
    if (ready <= 0 || !(pending.revents & POLLOUT)) return -1;
    int failure = 0;
    socklen_t length = sizeof failure;
    return getsockopt(descriptor, SOL_SOCKET, SO_ERROR, &failure, &length) == 0 && failure == 0 ? 1 : -1;
}

int btrcHttpConnectHost(const char *host, int port, long long deadlineMs) {
    return resolverConnect(host, port, deadlineMs);
}
