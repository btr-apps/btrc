/* Sessions on Windows: Winsock AF_UNIX stream sockets, WSAPoll for waiting,
 * and handles duplicated into the peer's process, found through the socket's
 * peer process id. Both ends check that the other process runs as the same
 * account (the user SID of its token). */

#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <afunix.h>

#include "../Session.h"
#include "../SessionPlatform.h"

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "PeerProcess.h"

struct BtrcIpcLock {
	HANDLE gate;
};

static void startWinsock(void) {
	static _Atomic int started;
	if (atomic_load(&started)) { return; }
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) == 0) { atomic_store(&started, 1); }
}

static size_t pathCapacity(void) { return sizeof(((SOCKADDR_UN *)0)->sun_path); }
static size_t pathUnit(void) { return sizeof(wchar_t); }
static bool privateDirectoryRequired(void) { return false; }
static int memoryError(void) { return ERROR_NOT_ENOUGH_MEMORY; }

static void fillAddress(const char *path, SOCKADDR_UN *address) {
	memset(address, 0, sizeof *address);
	address->sun_family = AF_UNIX;
	memcpy(address->sun_path, path, strlen(path) + 1);
}

static void configure(SOCKET peer) {
	u_long on = 1;
	ioctlsocket(peer, FIONBIO, &on);
	SetHandleInformation((HANDLE)peer, HANDLE_FLAG_INHERIT, 0);
}

static SOCKET newSocket(void) {
	startWinsock();
	SOCKET socketHandle = socket(AF_UNIX, SOCK_STREAM, 0);
	if (socketHandle != INVALID_SOCKET) { configure(socketHandle); }
	return socketHandle;
}

/* ---- endpoints ---- */

static int checkPath(const char *path, size_t parentLength, int listening, int *systemError) {
	(void)parentLength;
	(void)path;
	(void)listening;
	(void)systemError;
	/* Winsock checks access on connect. The peer SID is checked on both ends. */
	return BTRC_IPC_ENDPOINT_OK;
}

static int nativePath(BtrcIpcListener *listener, const char *path, size_t size, int *systemError);
static int listenerInspect(BtrcIpcListener *listener, int *systemError);
static int listenerRemove(BtrcIpcListener *listener, int *systemError);

static int64_t openSocket(int *systemError);
static int64_t openProbe(int *systemError) { return openSocket(systemError); }

static int probeEndpoint(int64_t socketId, const char *path, int *systemError) {
	(void)systemError;
	SOCKET probe = (SOCKET)socketId;
	SOCKADDR_UN address;
	fillAddress(path, &address);
	int connected = connect(probe, (struct sockaddr *)&address, (int)sizeof address) == 0;
	if (!connected && WSAGetLastError() == WSAEWOULDBLOCK) {
		WSAPOLLFD entry = {probe, POLLOUT, 0};
		connected = WSAPoll(&entry, 1, 250) == 1 && (entry.revents & POLLOUT) != 0;
	}
	return connected;
}

static int listenerBind(BtrcIpcListener *listener, int64_t socketId, const char *path, int backlog, int *systemError) {
	SOCKADDR_UN address;
	fillAddress(path, &address);
	if (bind((SOCKET)socketId, (struct sockaddr *)&address, (int)sizeof address) != 0) {
		*systemError = WSAGetLastError();
		return -1;
	}
	if (listen((SOCKET)socketId, backlog) != 0) {
		*systemError = WSAGetLastError();
		if (listener == NULL) { DeleteFileA(path); }
		return -1;
	}
	return 0;
}

static int64_t acceptSocket(int64_t listener, int *systemError) {
	SOCKET peer = accept((SOCKET)listener, NULL, NULL);
	if (peer == INVALID_SOCKET) {
		int code = WSAGetLastError();
		if (code != WSAEWOULDBLOCK && code != WSAEINTR) { *systemError = code; }
		return -1;
	}
	configure(peer);
	return (int64_t)peer;
}

static int64_t openSocket(int *systemError) {
	SOCKET peer = newSocket();
	if (peer == INVALID_SOCKET) {
		*systemError = WSAGetLastError();
		return -1;
	}
	return (int64_t)peer;
}

static void closeSocket(int64_t socketId) { closesocket((SOCKET)socketId); }

static int startConnection(int64_t socketId, const char *path, int *systemError) {
	SOCKADDR_UN address;
	fillAddress(path, &address);
	if (connect((SOCKET)socketId, (struct sockaddr *)&address, (int)sizeof address) == 0) { return 1; }
	*systemError = WSAGetLastError();
	return *systemError == WSAEWOULDBLOCK ? 0 : -2;
}

static int finishConnection(int64_t socketId, int *systemError) {
	int failure = 0;
	int length = (int)sizeof failure;
	if (getsockopt((SOCKET)socketId, SOL_SOCKET, SO_ERROR, (char *)&failure, &length) != 0 || failure != 0) {
		*systemError = failure;
		return -1;
	}
	*systemError = 0;
	return 0;
}

static int endpointAbsent(int code) {
	return code == WSAECONNREFUSED || code == WSAENETDOWN || code == ERROR_FILE_NOT_FOUND ||
		code == ERROR_PATH_NOT_FOUND || code == WSAEWOULDBLOCK;
}

static int checkPeer(int64_t socketId, int *systemError) {
	int foreign = 0;
	HANDLE process = btrcIpcPeerProcess((SOCKET)socketId, PROCESS_DUP_HANDLE, &foreign);
	if (process == NULL) {
		*systemError = foreign ? 0 : (int)GetLastError();
		return foreign ? BTRC_IPC_ENDPOINT_FOREIGN_PEER : BTRC_IPC_ENDPOINT_SYSTEM;
	}
	CloseHandle(process);
	return BTRC_IPC_ENDPOINT_OK;
}

/* ---- the connected socket ---- */

int btrcIpcPlatformHandleBytes(void) { return 8; }

static int configurePeer(int descriptor, int *systemError) {
	u_long on = 1;
	if (ioctlsocket((SOCKET)descriptor, FIONBIO, &on) != 0) {
		*systemError = WSAGetLastError();
		return 1;
	}
	return 0;
}

static void *peerProcess(int descriptor) {
	/* Without the peer's process the session still carries bytes; only a
	 * send with handles fails. */
	int foreign = 0;
	return (void *)btrcIpcPeerProcess((SOCKET)descriptor, PROCESS_DUP_HANDLE, &foreign);
}

void btrcIpcPlatformPeerClose(void *peer) {
	if (peer != NULL) { CloseHandle((HANDLE)peer); }
}

static void receivedDescriptor(int descriptor) { (void)descriptor; }
static int shareDenied(void) { return ERROR_ACCESS_DENIED; }

static int shareHandle(void *peer, long long handle, uint64_t *wire, int *systemError) {
	HANDLE remote = NULL;
	if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(intptr_t)handle, (HANDLE)peer, &remote, 0, FALSE, DUPLICATE_SAME_ACCESS)) {
		*systemError = (int)GetLastError();
		return -1;
	}
	*wire = (uint64_t)(uintptr_t)remote;
	return 0;
}

static void unshareHandle(void *peer, uint64_t remote) {
	DuplicateHandle((HANDLE)peer, (HANDLE)(uintptr_t)remote, NULL, NULL, 0, FALSE, DUPLICATE_CLOSE_SOURCE);
}

static int transferError(void) { return WSAGetLastError(); }
static bool transferInterrupted(int error) { (void)error; return false; }
static bool transferBlocked(int error) { return error == WSAEWOULDBLOCK || error == WSAEINTR; }
static bool transferEnded(int error) {
	return error == WSAECONNRESET || error == WSAESHUTDOWN || error == WSAECONNABORTED;
}

static int socketSend(int descriptor, const char *first, int firstLength, const char *second, int secondLength, const long long *handles, int handleCount) {
	(void)handles;
	(void)handleCount;
	WSABUF pieces[2];
	pieces[0].buf = (CHAR *)(uintptr_t)first;
	pieces[0].len = (ULONG)firstLength;
	pieces[1].buf = (CHAR *)(uintptr_t)second;
	pieces[1].len = (ULONG)secondLength;
	DWORD sent = 0;
	if (WSASend((SOCKET)descriptor, pieces, secondLength > 0 ? 2u : 1u, &sent, 0, NULL, NULL) == 0) { return (int)sent; }
	return -1;
}

static int socketReceive(int descriptor, char *buffer, int capacity, long long *handles, int handleRoom, int *handleCount) {
	(void)handles;
	(void)handleRoom;
	(void)handleCount;
	return recv((SOCKET)descriptor, buffer, capacity, 0);
}

void btrcIpcPlatformShutdown(int descriptor) { shutdown((SOCKET)descriptor, SD_BOTH); }

void btrcIpcPlatformHandleClose(long long handle) {
	if (handle != -1 && handle != 0) { CloseHandle((HANDLE)(intptr_t)handle); }
}

long long btrcIpcPlatformHandleDuplicate(long long handle) {
	HANDLE copy = NULL;
	if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(intptr_t)handle, GetCurrentProcess(), &copy, 0, FALSE, DUPLICATE_SAME_ACCESS)) { return -1; }
	return (long long)(intptr_t)copy;
}

static size_t lockBytes(void) { return sizeof(BtrcIpcLock); }

static int lockInit(BtrcIpcLock *lock) {
	lock->gate = CreateSemaphoreW(NULL, 1, 1, NULL);
	return lock->gate == NULL ? -1 : 0;
}

static void lockDestroy(BtrcIpcLock *lock) { CloseHandle(lock->gate); }

int btrcIpcPlatformLock(BtrcIpcLock *lock, int timeoutMilliseconds) {
	DWORD timeout = timeoutMilliseconds < 0 ? INFINITE : (DWORD)timeoutMilliseconds;
	return WaitForSingleObject(lock->gate, timeout) == WAIT_OBJECT_0;
}

void btrcIpcPlatformUnlock(BtrcIpcLock *lock) { ReleaseSemaphore(lock->gate, 1, NULL); }

uint64_t btrcIpcPlatformNowMilliseconds(void) { return (uint64_t)GetTickCount64(); }

/* ---- wake sockets and WSAPoll ABI ---- */

static int openWake(int *reader, int *writer) {
	int error = 0;
	return btrcIpcSessionPairDescriptors(writer, reader, &error);
}

static void signalWake(int writer) {
	char one = 1;
	send((SOCKET)writer, &one, 1, 0);
}

static int readWake(int reader, char *buffer, int length) { return recv((SOCKET)reader, buffer, length, 0); }

static void pollEntry(void *entries, int index, int64_t descriptor, bool reading, bool writing) {
	WSAPOLLFD *entry = (WSAPOLLFD *)entries + index;
	entry->fd = (SOCKET)descriptor;
	entry->events = (short)((reading ? POLLRDNORM : 0) | (writing ? POLLWRNORM : 0));
	entry->revents = 0;
}

static int pollRun(void *entries, int count, int timeoutMilliseconds, int *systemError) {
	int ready = WSAPoll(entries, (ULONG)count, timeoutMilliseconds);
	if (ready >= 0) { return ready; }
	*systemError = WSAGetLastError();
	return -1;
}

static int pollInvalid(void *entry, int *systemError) {
	if ((((WSAPOLLFD *)entry)->revents & POLLNVAL) == 0) { return 0; }
	*systemError = WSAENOTSOCK;
	return 1;
}

static int pollEvents(void *entries, int index) { return ((WSAPOLLFD *)entries)[index].revents; }
static int pollErrors(void) { return POLLERR | POLLHUP | POLLNVAL; }
static int pollWritable(void) { return POLLWRNORM; }

static int openPair(int *first, int *second, int *systemError);
#include "../SessionPlatformPolicy.generated.h"

static int nativePath(BtrcIpcListener *listener, const char *path, size_t size, int *systemError) {
	if (MultiByteToWideChar(CP_UTF8, 0, path, -1, listener->path, (int)size) > 0) { return 0; }
	*systemError = (int)GetLastError();
	return -1;
}

static int listenerInspect(BtrcIpcListener *listener, int *systemError) {
	(void)systemError;
	DWORD attributes = GetFileAttributesW(listener->path);
	if (attributes == INVALID_FILE_ATTRIBUTES) { return 0; }
	return (attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 && (attributes & FILE_ATTRIBUTE_DIRECTORY) == 0 ? 1 : -1;
}

static int listenerRemove(BtrcIpcListener *listener, int *systemError) {
	if (DeleteFileW(listener->path)) { return 0; }
	*systemError = (int)GetLastError();
	return -1;
}

/* Windows has no socketpair: a listener at a fresh temporary path, one
 * connection to it, and the path removed at once. */
static int openPair(int *first, int *second, int *systemError) {
	static _Atomic unsigned int counter;
	char directory[MAX_PATH];
	DWORD length = GetTempPathA((DWORD)sizeof directory, directory);
	if (length == 0 || length > 60) {
		*systemError = (int)GetLastError();
		return -1;
	}
	char path[sizeof(((SOCKADDR_UN *)0)->sun_path)];
	int size = snprintf(path, sizeof path, "%sbtrc-%lu-%u-%lu.sock", directory, (unsigned long)GetCurrentProcessId(),
						atomic_fetch_add(&counter, 1u), (unsigned long)GetTickCount());
	if (size < 0 || (size_t)size >= sizeof path) {
		*systemError = ERROR_FILENAME_EXCED_RANGE;
		return -1;
	}
	WSAPOLLFD entry;
	int bound = 0;
	int result = temporaryPair(&entry, path, first, second, &bound, systemError);
	if (bound) { DeleteFileA(path); }
	return result == 0 ? 1 : -1;
}

int btrcIpcPlatformWait(int descriptor, int writing, int timeoutMilliseconds, int *systemError) {
	WSAPOLLFD entry;
	return waitOnSocket(&entry, descriptor, writing, timeoutMilliseconds, systemError);
}

int btrcIpcWaitSetReady(BtrcIpcWaitSet *set, const int *descriptors, int count, unsigned long long writable, int timeoutMilliseconds) {
	WSAPOLLFD entries[WAIT_SLOTS];
	return waitOnSet(entries, set, descriptors, count, writable, timeoutMilliseconds);
}
