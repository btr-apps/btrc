/* Windows ABI for Library.Net.Sockets. The generated btrc provider owns
 * token publication, borrow lifetimes, deadlines and readiness. Keep the
 * Winsock and Win32 layouts, error translation and OS calls here. */
#ifndef BTRC_STDLIB_WIN32_SOCKETS_C
#define BTRC_STDLIB_WIN32_SOCKETS_C

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include "Win32Sockets.h"
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>

#ifndef TCP_MAXRT
#define TCP_MAXRT 5
#endif
#ifndef TCP_KEEPCNT
#define TCP_KEEPCNT 16
#endif

#ifndef SIO_UDP_CONNRESET
#define SIO_UDP_CONNRESET _WSAIOW(IOC_VENDOR, 12)
#endif

#include "Win32SocketsPolicy.generated.h"

_Static_assert(WNS_ACCEPT == FD_ACCEPT && WNS_CONNECT == FD_CONNECT && WNS_READ == FD_READ &&
               WNS_WRITE == FD_WRITE && WNS_CLOSE == FD_CLOSE, "Winsock event bits");
_Static_assert(WNS_MAX_WAIT <= FD_SETSIZE && WNS_MAX_WAIT <= MAXIMUM_WAIT_OBJECTS, "Winsock wait capacity");

_Static_assert(WNS_NO_DELAY == TCP_NODELAY && WNS_KEEP_ALIVE == SO_KEEPALIVE &&
               WNS_BROADCAST == SO_BROADCAST && WNS_MAX_RETRY == TCP_MAXRT &&
               WNS_PROBES == TCP_KEEPCNT && WNS_EXCLUSIVE == SO_EXCLUSIVEADDRUSE, "Winsock options");
_Static_assert(WNS_INTERRUPT == WSAEINTR && WNS_BLOCKED == WSAEWOULDBLOCK &&
               WNS_PROGRESS == WSAEINPROGRESS && WNS_UNSUPPORTED == WSAENOPROTOOPT &&
               WNS_RESET == WSAECONNRESET, "Winsock error codes");
_Static_assert(WNS_POLL_READ == POLLRDNORM && WNS_POLL_WRITE == POLLWRNORM &&
               WNS_POLL_ERROR == (POLLERR | POLLHUP | POLLNVAL), "Winsock poll flags");

/* The published lock and value share the same allocation and lifetime.
 * The registry lives for the process, including retired generations. */
typedef struct {
    struct WinRegistry value;
    SRWLOCK lock;
} WinSocketRoot;

static inline struct WinRegistry* wsRegistry(void** root) {
    WinSocketRoot* current = InterlockedCompareExchangePointer((PVOID volatile*)root, NULL, NULL);
    if (current != NULL) { return &current->value; }
    WinSocketRoot* created = calloc(1, sizeof(*created));
    if (created == NULL) { return NULL; }
    InitializeSRWLock(&created->lock);
    current = InterlockedCompareExchangePointer((PVOID volatile*)root, created, NULL);
    if (current == NULL) { return &created->value; }
    free(created);
    return &current->value;
}

static inline void wsLock(struct WinRegistry* registry) { AcquireSRWLockExclusive(&((WinSocketRoot*)registry)->lock); }
static inline void wsUnlock(struct WinRegistry* registry) { ReleaseSRWLockExclusive(&((WinSocketRoot*)registry)->lock); }

static inline int wsStartup(void) {
    WSADATA data;
    return WSAStartup(MAKEWORD(2, 2), &data);
}

static inline void wsCleanup(void) { WSACleanup(); }

/* The POSIX errno a Winsock (or Win32) error means. */
static inline int btrcWinSocketErrno(int error) {
    switch (error) {
        case WNS_INVALID: return EINVAL;
        case WNS_BAD_TOKEN: return EBADF;
        case WNS_NO_MEMORY: return ENOMEM;
        case WNS_LIMIT: return EMFILE;
        case WNS_CANCELLED: return ECANCELED;
        case WNS_TIMED_OUT: return ETIMEDOUT;
        case WNS_NOT_CONNECTED: return ENOTCONN;
        case WSAEINTR: return EINTR;
        case WSAEBADF: return EBADF;
        case WSAEACCES: return EACCES;
        case WSAEFAULT: return EFAULT;
        case WSAEINVAL: return EINVAL;
        case WSAEMFILE: return EMFILE;
        case WSAEWOULDBLOCK: return EWOULDBLOCK;
        case WSAEINPROGRESS: return EINPROGRESS;
        case WSAEALREADY: return EALREADY;
        case WSAENOTSOCK: return ENOTSOCK;
        case WSAEDESTADDRREQ: return EDESTADDRREQ;
        case WSAEMSGSIZE: return EMSGSIZE;
        case WSAEPROTOTYPE: return EPROTOTYPE;
        case WSAENOPROTOOPT: return ENOPROTOOPT;
        case WSAEPROTONOSUPPORT: return EPROTONOSUPPORT;
        case WSAEOPNOTSUPP: return EOPNOTSUPP;
        case WSAEAFNOSUPPORT: return EAFNOSUPPORT;
        case WSAEADDRINUSE: return EADDRINUSE;
        case WSAEADDRNOTAVAIL: return EADDRNOTAVAIL;
        case WSAENETDOWN: return ENETDOWN;
        case WSAENETUNREACH: return ENETUNREACH;
        case WSAENETRESET: return ENETRESET;
        case WSAECONNABORTED: return ECONNABORTED;
        case WSAECONNRESET: return ECONNRESET;
        case WSAENOBUFS: return ENOBUFS;
        case WSAEISCONN: return EISCONN;
        case WSAENOTCONN: return ENOTCONN;
        /* A send after shutdown(SD_SEND) is POSIX's EPIPE. */
        case WSAESHUTDOWN: return EPIPE;
        case WSAETIMEDOUT: return ETIMEDOUT;
        case WSAECONNREFUSED: return ECONNREFUSED;
        case WSAEHOSTUNREACH: return EHOSTUNREACH;
        case WSAEPROCLIM: return EAGAIN;
        case WSASYSNOTREADY:
        case WSAVERNOTSUPPORTED:
        case WSANOTINITIALISED: return ENETDOWN;
        case ERROR_ACCESS_DENIED: return EACCES;
        case ERROR_INVALID_HANDLE: return EBADF;
        case ERROR_INVALID_PARAMETER: return EINVAL;
        case ERROR_NOT_ENOUGH_MEMORY:
        case ERROR_OUTOFMEMORY: return ENOMEM;
        case ERROR_MOD_NOT_FOUND:
        case ERROR_PROC_NOT_FOUND: return ENOSYS;
        default: return EIO;
    }
}

static inline int wsFail(int error) { errno = btrcWinSocketErrno(error); return WNS_FAILED; }
static inline int wsError(void) { return WSAGetLastError(); }

static inline uintptr_t wsCreate(bool datagram) {
    return WSASocketW(AF_INET, datagram ? SOCK_DGRAM : SOCK_STREAM,
                     datagram ? IPPROTO_UDP : IPPROTO_TCP, NULL, 0, WSA_FLAG_NO_HANDLE_INHERIT);
}

static inline int wsInherit(uintptr_t socket, bool clear) {
    DWORD flags = 0;
    if (!GetHandleInformation((HANDLE)socket, &flags)) { return clear ? (int)GetLastError() : -1; }
    if ((flags & HANDLE_FLAG_INHERIT) == 0) { return 0; }
    if (!clear) { return 1; }
    return SetHandleInformation((HANDLE)socket, HANDLE_FLAG_INHERIT, 0) ? 0 : (int)GetLastError();
}

static inline int wsSet(uintptr_t socket, bool tcp, int option, int value) {
    return setsockopt(socket, tcp ? IPPROTO_TCP : SOL_SOCKET, option,
                      (const char*)&value, (int)sizeof(value)) == SOCKET_ERROR ? wsError() : 0;
}

static inline int wsTiming(uintptr_t socket, uint32_t idle, uint32_t interval) {
    struct { ULONG onoff, keepalivetime, keepaliveinterval; } values = {1, idle, interval};
    DWORD returned = 0;
    return WSAIoctl(socket, _WSAIOW(IOC_VENDOR, 4), &values, (DWORD)sizeof(values),
                    NULL, 0, &returned, NULL, NULL) == SOCKET_ERROR ? wsError() : 0;
}

static inline void wsDisableReset(uintptr_t socket) {
    BOOL report = FALSE;
    DWORD ignored = 0;
    (void)WSAIoctl(socket, SIO_UDP_CONNRESET, &report, (DWORD)sizeof(report), NULL, 0, &ignored, NULL, NULL);
}

static inline struct sockaddr_in wsIPv4(uint32_t host, int port) {
    struct sockaddr_in address = {0};
    address.sin_family = AF_INET;
    address.sin_port = htons((unsigned short)port);
    address.sin_addr.s_addr = htonl(host);
    return address;
}

static inline int wsAddress(uintptr_t socket, uint32_t host, int port, bool client) {
    struct sockaddr_in address = wsIPv4(host, port);
    const struct sockaddr* target = (const struct sockaddr*)&address;
    int status = client ? connect(socket, target, (int)sizeof(address)) : bind(socket, target, (int)sizeof(address));
    return status == SOCKET_ERROR ? wsError() : 0;
}

static inline int wsListen(uintptr_t socket, int backlog) {
    return listen(socket, backlog) == SOCKET_ERROR ? wsError() : 0;
}

static inline void* wsEvent(int* error) {
    HANDLE event = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (event == NULL) { *error = (int)GetLastError(); }
    return event;
}

static inline int wsObserve(uintptr_t socket, void* event, int bits) {
    return WSAEventSelect(socket, event, bits) == SOCKET_ERROR ? wsError() : 0;
}

static inline int wsCollect(uintptr_t socket, void* event, int* bits, int* connected) {
    WSANETWORKEVENTS happened = {0};
    if (WSAEnumNetworkEvents(socket, event, &happened) == SOCKET_ERROR) { return wsError(); }
    *bits |= (int)happened.lNetworkEvents;
    if (connected != NULL) { *connected = happened.iErrorCode[FD_CONNECT_BIT]; }
    return 0;
}

static inline void wsSignal(void* event) { SetEvent(event); }
static inline void wsReleaseEvent(void* event) { CloseHandle(event); }
static inline void wsReleaseSocket(uintptr_t socket) { closesocket(socket); }
static inline uint64_t wsNow(void) { return GetTickCount64(); }

static inline int wsWait(void** handles, int count, int timeout, int* signaled) {
    DWORD status = WaitForMultipleObjects((DWORD)count, handles, FALSE, (DWORD)timeout);
    if (status == WAIT_FAILED) { return (int)GetLastError(); }
    *signaled = status == WAIT_TIMEOUT ? -1 : (int)(status - WAIT_OBJECT_0);
    return 0;
}

/* The type stays private to Winsock. The caller has merged duplicate
 * sockets and bounded each set by WNS_MAX_WAIT before appending. */
struct WinDescriptors { fd_set groups[3]; };

static inline int wsSelect(WinWaitSet* set, int count) {
    WinDescriptors descriptors;
    for (int group = 0; group < 3; group++) { FD_ZERO(&descriptors.groups[group]); }
    return socketSelect(set, count, &descriptors);
}

static inline void wsAdd(WinDescriptors* sets, int group, uintptr_t socket) {
    FD_SET(socket, &sets->groups[group]);
}

static inline int wsSelectNow(WinDescriptors* sets) {
    struct timeval zero = {0, 0};
    return select(0, &sets->groups[WNS_READ_SET], &sets->groups[WNS_WRITE_SET],
                  &sets->groups[WNS_EXCEPT_SET], &zero);
}

static inline bool wsContains(WinDescriptors* sets, int group, uintptr_t socket) {
    return FD_ISSET(socket, &sets->groups[group]) != 0;
}

static inline int wsPoll(uintptr_t socket, int events) {
    WSAPOLLFD probe = {socket, (SHORT)events, 0};
    return WSAPoll(&probe, 1, 0) > 0 ? probe.revents : 0;
}

static inline uintptr_t wsAccept(uintptr_t socket, long long* peer) {
    if (peer == NULL) { return accept(socket, NULL, NULL); }
    struct sockaddr_in address = {0};
    int length = (int)sizeof(address);
    SOCKET accepted = accept(socket, (struct sockaddr*)&address, &length);
    if (accepted != INVALID_SOCKET) { *peer = (long long)(uint32_t)ntohl(address.sin_addr.s_addr); }
    return accepted;
}

static inline int wsPort(uintptr_t socket, int* port) {
    struct sockaddr_in address = {0};
    int length = (int)sizeof(address);
    if (getsockname(socket, (struct sockaddr*)&address, &length) == SOCKET_ERROR) { return wsError(); }
    *port = (int)ntohs(address.sin_port);
    return 0;
}

static inline int wsShutdown(uintptr_t socket) {
    return shutdown(socket, SD_SEND) == SOCKET_ERROR ? wsError() : 0;
}

static inline int wsRead(uintptr_t socket, char* data, int capacity) { return recv(socket, data, capacity, 0); }
static inline int wsWrite(uintptr_t socket, const char* data, int length) { return send(socket, data, length, 0); }

static inline int wsReadFrom(uintptr_t socket, char* data, int capacity, long long* peer, int* port) {
    struct sockaddr_in address = {0};
    int length = (int)sizeof(address);
    int received = recvfrom(socket, data, capacity, 0, (struct sockaddr*)&address, &length);
    if (received != SOCKET_ERROR) {
        if (peer != NULL) { *peer = (long long)(uint32_t)ntohl(address.sin_addr.s_addr); }
        if (port != NULL) { *port = (int)ntohs(address.sin_port); }
    }
    return received;
}

static inline int wsWriteTo(uintptr_t socket, const char* data, int length, uint32_t host, int port) {
    struct sockaddr_in target = wsIPv4(host, port);
    return sendto(socket, data, length, 0, (const struct sockaddr*)&target, (int)sizeof(target));
}

static inline void* wsResolve(const char* host) {
    struct addrinfo hints = {0};
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    struct addrinfo* found = NULL;
    if (getaddrinfo(host, NULL, &hints, &found) != 0) {
        if (found != NULL) { freeaddrinfo(found); }
        return NULL;
    }
    return found;
}

static inline void* wsAddressNext(void* item, long long* result) {
    const struct addrinfo* entry = item;
    if (entry->ai_family == AF_INET && entry->ai_addr != NULL && entry->ai_addrlen >= sizeof(struct sockaddr_in)) {
        struct sockaddr_in address;
        memcpy(&address, entry->ai_addr, sizeof(address));
        *result = (long long)(uint32_t)ntohl(address.sin_addr.s_addr);
    }
    return entry->ai_next;
}

static inline void wsFreeAddresses(void* items) { freeaddrinfo(items); }

/* CRT errors and the process-wide registry slot. */
int btrcWinSocketLastErrno(void) { return errno; }

const char* btrcWinSocketErrorText(int code) { return strerror(code); }

void** btrcWinSocketDefaultRegistry(void) {
    static void* btrcDefaultRegistryRoot = NULL;
    return &btrcDefaultRegistryRoot;
}

#endif
