/* btrc-native-justification: abi - Winsock's AF_BTH calls take SOCKADDR_BTH
 * records, fd_set macros and char-typed buffers, so each such call is one
 * adapter over scalars and byte spans. WindowsRFCOMM.btrc owns the socket
 * lifetime, the Winsock reference count, deadlines and every decision. */
#ifndef BTRC_WINDOWS_RFCOMM_H
#define BTRC_WINDOWS_RFCOMM_H
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2bth.h>
#include <stdint.h>

/* Takes one Winsock 2.2 reference; 0 on success. WSACleanup returns it. */
static inline int btrcRfStartup(void) {
    WSADATA wsa;
    return WSAStartup(MAKEWORD(2, 2), &wsa);
}

/* A nonblocking RFCOMM socket, or INVALID_SOCKET. */
static inline SOCKET btrcRfSocket(void) {
    SOCKET s = socket(AF_BTH, SOCK_STREAM, BTHPROTO_RFCOMM);
    u_long enabled = 1;
    if (s != INVALID_SOCKET && ioctlsocket(s, FIONBIO, &enabled) != 0) {
        closesocket(s);
        return INVALID_SOCKET;
    }
    return s;
}

/* Requires authentication and encryption; 1 when both were set. */
static inline int btrcRfSecure(SOCKET s) {
    BOOL enabled = TRUE;
    return setsockopt(s, SOL_RFCOMM, SO_BTH_AUTHENTICATE, (const char *)&enabled, sizeof(enabled)) == 0 &&
           setsockopt(s, SOL_RFCOMM, SO_BTH_ENCRYPT, (const char *)&enabled, sizeof(enabled)) == 0;
}

/* Waits at most `timeout` milliseconds for the socket to be readable, or
 * writable when `writing` is set: 1 ready, 0 timed out, -1 failed, -2
 * interrupted. */
static inline int btrcRfPoll(SOCKET s, int writing, int timeout) {
    struct timeval tv = {.tv_sec = timeout / 1000, .tv_usec = (timeout % 1000) * 1000};
    fd_set wait, failed;
    FD_ZERO(&wait);
    FD_SET(s, &wait);
    FD_ZERO(&failed);
    FD_SET(s, &failed);
    int n = select(0, writing ? NULL : &wait, writing ? &wait : NULL, &failed, &tv);
    if (n < 0) return WSAGetLastError() == WSAEINTR ? -2 : -1;
    return FD_ISSET(s, &failed) ? -1 : (n > 0 ? 1 : 0);
}

/* Starts a connection: 0 connected, 1 in progress, -1 failed. */
static inline int btrcRfConnect(SOCKET s, unsigned long long address, int port) {
    SOCKADDR_BTH remote = {.addressFamily = AF_BTH, .btAddr = address, .port = (ULONG)port};
    if (connect(s, (SOCKADDR *)&remote, sizeof(remote)) != SOCKET_ERROR) return 0;
    int error = WSAGetLastError();
    return error == WSAEWOULDBLOCK || error == WSAEINPROGRESS ? 1 : -1;
}

/* 1 when a connection in progress completed without error. */
static inline int btrcRfConnected(SOCKET s) {
    int error = 0, size = sizeof(error);
    return !getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&error, &size) && !error;
}

/* Binds `port`, or any port for 0, and listens; the bound port, or -1. */
static inline int btrcRfListen(SOCKET s, int port, int backlog) {
    SOCKADDR_BTH local = {.addressFamily = AF_BTH, .port = port ? (ULONG)port : BT_PORT_ANY};
    int size = sizeof(local);
    if (bind(s, (SOCKADDR *)&local, size) || listen(s, backlog) || getsockname(s, (SOCKADDR *)&local, &size)) return -1;
    return (int)local.port;
}

/* The next pending connection, or INVALID_SOCKET. */
static inline SOCKET btrcRfAccept(SOCKET listener) {
    return accept(listener, NULL, NULL);
}

/* The connected peer's BTH_ADDR, or 0 when it cannot be read. */
static inline unsigned long long btrcRfPeer(SOCKET s) {
    SOCKADDR_BTH remote = {0};
    int size = sizeof(remote);
    return getpeername(s, (SOCKADDR *)&remote, &size) == 0 ? remote.btAddr : 0ULL;
}

/* Bytes moved, -1 when the socket would block, -2 on failure. */
static inline int btrcRfExchange(SOCKET s, uint8_t *data, int size, int writing) {
    int n = writing ? send(s, (const char *)data, size, 0) : recv(s, (char *)data, size, 0);
    return n >= 0 ? n : (WSAGetLastError() == WSAEWOULDBLOCK ? -1 : -2);
}

#endif
