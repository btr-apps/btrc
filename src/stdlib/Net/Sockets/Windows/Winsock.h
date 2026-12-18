/* btrc-native-justification: abi - selects the Winsock and Win32 declarations Net.Sockets binds on Windows; the adapters below cover shapes no projection expresses yet: sockaddr_in records (G2), the addrinfo list, a SOCKET passed as a HANDLE, WSAIoctl's unused output and overlapped arguments, and the contiguous HANDLE array WaitForMultipleObjects takes. Every policy is btrc in WinSocketRegistry. */
#ifndef BTRC_STDLIB_NET_SOCKETS_WINSOCK_H
#define BTRC_STDLIB_NET_SOCKETS_WINSOCK_H

#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* G2: an IPv4 socket address from a host-order address and port. */
static inline struct sockaddr_in btrcWinSocketIPv4(uint32_t host, int port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	address.sin_family = AF_INET;
	address.sin_port = htons((unsigned short)port);
	address.sin_addr.s_addr = htonl(host);
	return address;
}

/* G2: bind to an IPv4 address. */
static inline int btrcWinSocketBindIPv4(SOCKET socketHandle, uint32_t host, int port) {
	struct sockaddr_in address = btrcWinSocketIPv4(host, port);
	return bind(socketHandle, (const struct sockaddr *)&address, (int)sizeof(address));
}

/* G2: start connecting to an IPv4 address. */
static inline int btrcWinSocketConnectIPv4(SOCKET socketHandle, uint32_t host, int port) {
	struct sockaddr_in address = btrcWinSocketIPv4(host, port);
	return connect(socketHandle, (const struct sockaddr *)&address, (int)sizeof(address));
}

/* G2: accept, reporting the IPv4 peer in host order. */
static inline SOCKET btrcWinSocketAcceptIPv4(SOCKET socketHandle, uint32_t *host) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	int length = (int)sizeof(address);
	SOCKET accepted = accept(socketHandle, (struct sockaddr *)&address, &length);
	*host = accepted != INVALID_SOCKET ? ntohl(address.sin_addr.s_addr) : 0u;
	return accepted;
}

/* G2: accept any address family without reading the peer, as AF_UNIX
 * listeners need (a sockaddr_in is too short for their peer address). */
static inline SOCKET btrcWinSocketAcceptAny(SOCKET socketHandle) { return accept(socketHandle, NULL, NULL); }

/* G2: the local port of a bound IPv4 socket. */
static inline int btrcWinSocketPortIPv4(SOCKET socketHandle, int *port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	int length = (int)sizeof(address);
	*port = 0;
	if (getsockname(socketHandle, (struct sockaddr *)&address, &length) == SOCKET_ERROR) { return SOCKET_ERROR; }
	*port = (int)ntohs(address.sin_port);
	return 0;
}

/* G2: one datagram to an IPv4 address. An empty datagram still passes a
 * valid buffer. */
static inline int btrcWinSocketSendToIPv4(SOCKET socketHandle, const void *data, int length, uint32_t host, int port) {
	struct sockaddr_in address = btrcWinSocketIPv4(host, port);
	static const char empty = 0;
	const char *payload = length > 0 ? (const char *)data : &empty;
	return sendto(socketHandle, payload, length, 0, (const struct sockaddr *)&address, (int)sizeof(address));
}

/* G2: one datagram, reporting its IPv4 sender in host order. */
static inline int btrcWinSocketReceiveFromIPv4(SOCKET socketHandle, void *data, int capacity, uint32_t *host, int *port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	int length = (int)sizeof(address);
	int received = recvfrom(socketHandle, (char *)data, capacity, 0, (struct sockaddr *)&address, &length);
	*host = received != SOCKET_ERROR ? ntohl(address.sin_addr.s_addr) : 0u;
	*port = received != SOCKET_ERROR ? (int)ntohs(address.sin_port) : 0;
	return received;
}

/* addrinfo is a linked list of records holding sockaddr pointers: copy the
 * IPv4 addresses of `host`, in host order and in the resolver's order,
 * duplicates included. Returns how many were copied, or -1. */
static inline int btrcWinSocketResolveIPv4(const char *host, uint32_t *addresses, int capacity) {
	struct addrinfo hints;
	memset(&hints, 0, sizeof(hints));
	hints.ai_family = AF_INET;
	hints.ai_socktype = SOCK_STREAM;
	struct addrinfo *found = NULL;
	if (getaddrinfo(host, NULL, &hints, &found) != 0) {
		if (found != NULL) { freeaddrinfo(found); }
		return -1;
	}
	int count = 0;
	for (struct addrinfo *entry = found; entry != NULL && count < capacity; entry = entry->ai_next) {
		if (entry->ai_family != AF_INET || entry->ai_addr == NULL || entry->ai_addrlen < sizeof(struct sockaddr_in)) { continue; }
		struct sockaddr_in address;
		memcpy(&address, entry->ai_addr, sizeof(address));
		addresses[count] = ntohl(address.sin_addr.s_addr);
		count++;
	}
	freeaddrinfo(found);
	return count;
}

/* A SOCKET is a kernel HANDLE, which no projection converts: 1 when child
 * processes inherit it, 0 when not, -1 when the flags cannot be read. */
static inline int btrcWinSocketInherits(SOCKET socketHandle) {
	DWORD flags = 0;
	if (!GetHandleInformation((HANDLE)socketHandle, &flags)) { return -1; }
	return (flags & HANDLE_FLAG_INHERIT) != 0 ? 1 : 0;
}

/* The same conversion: clear the inherit flag. Returns 0 or the error. */
static inline int btrcWinSocketKeepPrivate(SOCKET socketHandle) {
	DWORD flags = 0;
	if (!GetHandleInformation((HANDLE)socketHandle, &flags)) { return (int)GetLastError(); }
	if ((flags & HANDLE_FLAG_INHERIT) == 0) { return 0; }
	return SetHandleInformation((HANDLE)socketHandle, HANDLE_FLAG_INHERIT, 0) ? 0 : (int)GetLastError();
}

/* WSAIoctl with an input buffer only: the output buffer, returned length,
 * overlapped record and completion routine are unused. Returns 0 or the
 * Winsock error. */
static inline int btrcWinSocketControl(SOCKET socketHandle, DWORD code, const void *input, DWORD inputBytes) {
	DWORD returned = 0;
	if (WSAIoctl(socketHandle, code, (LPVOID)(uintptr_t)input, inputBytes, NULL, 0, &returned, NULL, NULL) == SOCKET_ERROR) {
		return WSAGetLastError();
	}
	return 0;
}

/* WaitForMultipleObjects takes a contiguous HANDLE array, and no projection
 * builds one from btrc resources. The registry's event handles therefore
 * live in this table, one per registry slot; btrc decides when each is
 * created, signalled, associated, collected, waited on and closed. */
enum { BTRC_WIN_SOCKET_EVENT_SLOTS = 1024 };

typedef struct BtrcWinSocketEventTable {
	HANDLE events[BTRC_WIN_SOCKET_EVENT_SLOTS];
} *BtrcWinSocketEvents;

static inline BtrcWinSocketEvents btrcWinSocketEventsOpen(void) {
	return (BtrcWinSocketEvents)calloc(1, sizeof(struct BtrcWinSocketEventTable));
}

static inline void btrcWinSocketEventsRelease(BtrcWinSocketEvents table) {
	if (table == NULL) { return; }
	for (int slot = 0; slot < BTRC_WIN_SOCKET_EVENT_SLOTS; slot++) {
		if (table->events[slot] != NULL) { CloseHandle(table->events[slot]); }
	}
	free(table);
}

static inline int btrcWinSocketEventValid(int slot) { return slot >= 0 && slot < BTRC_WIN_SOCKET_EVENT_SLOTS; }

/* A manual-reset event for `slot`. Returns 0 or the Win32 error. */
static inline DWORD btrcWinSocketEventCreate(BtrcWinSocketEvents table, int slot) {
	if (!btrcWinSocketEventValid(slot) || table->events[slot] != NULL) { return ERROR_INVALID_PARAMETER; }
	HANDLE event = CreateEventW(NULL, TRUE, FALSE, NULL);
	if (event == NULL) { return GetLastError(); }
	table->events[slot] = event;
	return 0;
}

static inline void btrcWinSocketEventClose(BtrcWinSocketEvents table, int slot) {
	if (!btrcWinSocketEventValid(slot) || table->events[slot] == NULL) { return; }
	CloseHandle(table->events[slot]);
	table->events[slot] = NULL;
}

static inline void btrcWinSocketEventSignal(BtrcWinSocketEvents table, int slot) {
	if (btrcWinSocketEventValid(slot) && table->events[slot] != NULL) { SetEvent(table->events[slot]); }
}

/* WSAEventSelect with the slot's event. Returns 0 or the Winsock error. */
static inline int btrcWinSocketEventSelect(BtrcWinSocketEvents table, int slot, SOCKET socketHandle, int bits) {
	if (!btrcWinSocketEventValid(slot) || table->events[slot] == NULL) { return WSAEINVAL; }
	return WSAEventSelect(socketHandle, table->events[slot], (long)bits) == SOCKET_ERROR ? WSAGetLastError() : 0;
}

/* WSAEnumNetworkEvents with the slot's event, which it resets: the network
 * event bits and the FD_CONNECT error. Returns 0 or the Winsock error. */
static inline int btrcWinSocketEventCollect(BtrcWinSocketEvents table, int slot, SOCKET socketHandle, int *bits, int *connectError) {
	*bits = 0;
	*connectError = 0;
	if (!btrcWinSocketEventValid(slot) || table->events[slot] == NULL) { return WSAEINVAL; }
	WSANETWORKEVENTS happened;
	memset(&happened, 0, sizeof(happened));
	if (WSAEnumNetworkEvents(socketHandle, table->events[slot], &happened) == SOCKET_ERROR) { return WSAGetLastError(); }
	*bits = (int)happened.lNetworkEvents;
	*connectError = happened.iErrorCode[FD_CONNECT_BIT];
	return 0;
}

/* Waits for any of the events of `slots`. `signaled` is the position in
 * `slots` of a signalled event, or -1 at the timeout. Returns 0 or the Win32
 * error. */
static inline DWORD btrcWinSocketEventWait(BtrcWinSocketEvents table, const int *slots, int count, DWORD milliseconds, int *signaled) {
	HANDLE handles[MAXIMUM_WAIT_OBJECTS];
	*signaled = -1;
	if (count <= 0 || count > MAXIMUM_WAIT_OBJECTS) { return ERROR_INVALID_PARAMETER; }
	for (int index = 0; index < count; index++) {
		if (!btrcWinSocketEventValid(slots[index]) || table->events[slots[index]] == NULL) { return ERROR_INVALID_HANDLE; }
		handles[index] = table->events[slots[index]];
	}
	DWORD status = WaitForMultipleObjects((DWORD)count, handles, FALSE, milliseconds);
	if (status == WAIT_FAILED) { return GetLastError(); }
	if (status != WAIT_TIMEOUT) { *signaled = (int)(status - WAIT_OBJECT_0); }
	return 0;
}

#endif
