#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2bth.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "RFCOMM.h"
#include "../Native/AddressPolicy.generated.h"

static bool rfAcquire(void) {
    WSADATA wsa;
    return WSAStartup(MAKEWORD(2, 2), &wsa) == 0;
}
static void rfRelease(void) { WSACleanup(); }
static bool rfSocket(uint64_t *result) {
    SOCKET s = socket(AF_BTH, SOCK_STREAM, BTHPROTO_RFCOMM);
    *result = s;
    return s != INVALID_SOCKET;
}
static void rfDrop(uint64_t s) { closesocket((SOCKET)s); }
static bool rfNonblocking(uint64_t s) {
    u_long enabled = 1;
    return ioctlsocket((SOCKET)s, FIONBIO, &enabled) == 0;
}
static bool rfOption(uint64_t s, int option) {
    BOOL enabled = TRUE;
    return setsockopt((SOCKET)s, SOL_RFCOMM, option, (const char *)&enabled, sizeof(enabled)) == 0;
}
static bool rfAuthenticate(uint64_t s) { return rfOption(s, SO_BTH_AUTHENTICATE); }
static bool rfEncrypt(uint64_t s) { return rfOption(s, SO_BTH_ENCRYPT); }
static int rfPoll(uint64_t socket, bool writing, int timeout) {
    SOCKET s = (SOCKET)socket;
    struct timeval tv = {.tv_sec = timeout / 1000, .tv_usec = (timeout % 1000) * 1000};
    fd_set wait, failed;
    FD_ZERO(&wait); FD_SET(s, &wait);
    FD_ZERO(&failed); FD_SET(s, &failed);
    int n = select(0, writing ? NULL : &wait, writing ? &wait : NULL, &failed, &tv);
    if (n < 0) return WSAGetLastError() == WSAEINTR ? -2 : -1;
    return FD_ISSET(s, &failed) ? -1 : n;
}
static int rfBegin(uint64_t s, unsigned long long address, int port) {
    SOCKADDR_BTH remote = {.addressFamily = AF_BTH, .btAddr = address, .port = (ULONG)port};
    if (connect((SOCKET)s, (SOCKADDR *)&remote, sizeof(remote)) != SOCKET_ERROR) return 0;
    int error = WSAGetLastError();
    return error == WSAEWOULDBLOCK || error == WSAEINPROGRESS ? 1 : -1;
}
static bool rfConnected(uint64_t s) {
    int error = 0, size = sizeof(error);
    return !getsockopt((SOCKET)s, SOL_SOCKET, SO_ERROR, (char *)&error, &size) && !error;
}
static bool rfBind(uint64_t s, int port, int backlog, int *assigned) {
    SOCKADDR_BTH local = {.addressFamily = AF_BTH, .port = port ? (ULONG)port : BT_PORT_ANY};
    int size = sizeof(local);
    if (bind((SOCKET)s, (SOCKADDR *)&local, size) || listen((SOCKET)s, backlog) ||
        getsockname((SOCKET)s, (SOCKADDR *)&local, &size)) return false;
    *assigned = (int)local.port;
    return true;
}
static bool rfIncoming(uint64_t listener, uint64_t *result, unsigned long long *address) {
    SOCKADDR_BTH remote = {0};
    int size = sizeof(remote);
    SOCKET s = accept((SOCKET)listener, (SOCKADDR *)&remote, &size);
    if (s == INVALID_SOCKET) return false;
    *result = s;
    *address = remote.btAddr;
    return true;
}
static int rfExchange(uint64_t s, unsigned char *data, int size, bool writing) {
    int n = writing ? send((SOCKET)s, (const char *)data, size, 0) : recv((SOCKET)s, (char *)data, size, 0);
    return n >= 0 ? n : WSAGetLastError() == WSAEWOULDBLOCK ? -1 : -2;
}
#include "RfcommPolicy.generated.h"

static long long rfHandle(RfChannel *channel) { return channel ? (long long)(intptr_t)channel : -1; }
int btrcRFCOMMAvailable(void) { return rfAvailable(); }
long long btrcRFCOMMConnect(unsigned char *peer, int port, int secure, int timeout) {
    return rfHandle(rfConnect(peer, port, secure != 0, timeout));
}
long long btrcRFCOMMListen(int port, int secure, int *assigned) { return rfHandle(rfListen(port, secure != 0, assigned)); }
long long btrcRFCOMMAccept(long long listener, unsigned char *peer, int timeout) {
    return rfHandle(rfAccept((RfChannel *)(intptr_t)listener, peer, timeout));
}
int btrcRFCOMMRead(long long channel, unsigned char *data, int size, int timeout) {
    return rfTransfer((RfChannel *)(intptr_t)channel, data, size, timeout, false);
}
int btrcRFCOMMWrite(long long channel, unsigned char *data, int size, int timeout) {
    return rfTransfer((RfChannel *)(intptr_t)channel, data, size, timeout, true);
}
void btrcRFCOMMClose(long long handle) { rfClose((RfChannel *)(intptr_t)handle); }
