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
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef SIO_AF_UNIX_GETPEERPID
#define SIO_AF_UNIX_GETPEERPID _WSAIOR(IOC_VENDOR, 256)
#endif

struct BtrcIpcLock {
	HANDLE gate;
};

struct BtrcIpcListener {
	SOCKET socket;
	wchar_t *path;
};

struct BtrcIpcWaitSet {
	int wake[2];
};

static void startWinsock(void) {
	static _Atomic int started;
	if (atomic_load(&started)) { return; }
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) == 0) { atomic_store(&started, 1); }
}

static int pathFits(const char *path) {
	SOCKADDR_UN sample;
	size_t length = path == NULL ? 0 : strlen(path);
	return length >= 2 && length < sizeof sample.sun_path;
}

static void fillAddress(const char *path, SOCKADDR_UN *address) {
	memset(address, 0, sizeof *address);
	address->sun_family = AF_UNIX;
	memcpy(address->sun_path, path, strlen(path) + 1);
}

static wchar_t *widen(const char *text) {
	int count = MultiByteToWideChar(CP_UTF8, 0, text, -1, NULL, 0);
	if (count <= 0) { return NULL; }
	wchar_t *wide = (wchar_t *)calloc((size_t)count, sizeof(wchar_t));
	if (wide != NULL) { MultiByteToWideChar(CP_UTF8, 0, text, -1, wide, count); }
	return wide;
}

static SOCKET newSocket(void) {
	startWinsock();
	SOCKET socketHandle = socket(AF_UNIX, SOCK_STREAM, 0);
	if (socketHandle == INVALID_SOCKET) { return INVALID_SOCKET; }
	u_long on = 1;
	ioctlsocket(socketHandle, FIONBIO, &on);
	SetHandleInformation((HANDLE)socketHandle, HANDLE_FLAG_INHERIT, 0);
	return socketHandle;
}

/* The user SID of a process's token, allocated; NULL when it cannot be read. */
static TOKEN_USER *processUser(HANDLE process) {
	HANDLE token = NULL;
	if (!OpenProcessToken(process, TOKEN_QUERY, &token)) { return NULL; }
	DWORD needed = 0;
	GetTokenInformation(token, TokenUser, NULL, 0, &needed);
	TOKEN_USER *user = needed > 0 ? (TOKEN_USER *)malloc(needed) : NULL;
	if (user != NULL && !GetTokenInformation(token, TokenUser, user, needed, &needed)) {
		free(user);
		user = NULL;
	}
	CloseHandle(token);
	return user;
}

/* The peer's process, opened to check its account and to duplicate handles
 * into it; NULL when it runs as another account or cannot be opened. */
static HANDLE peerProcess(SOCKET socketHandle, int *foreign) {
	*foreign = 0;
	DWORD pid = 0;
	DWORD returned = 0;
	if (WSAIoctl(socketHandle, SIO_AF_UNIX_GETPEERPID, NULL, 0, &pid, sizeof pid, &returned, NULL, NULL) != 0 || pid == 0) { return NULL; }
	HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_DUP_HANDLE, FALSE, pid);
	if (process == NULL) { process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid); }
	if (process == NULL) { return NULL; }
	TOKEN_USER *mine = processUser(GetCurrentProcess());
	TOKEN_USER *theirs = processUser(process);
	int same = mine != NULL && theirs != NULL && EqualSid(mine->User.Sid, theirs->User.Sid);
	free(mine);
	free(theirs);
	if (!same) {
		*foreign = 1;
		CloseHandle(process);
		return NULL;
	}
	return process;
}

/* ---- endpoints ---- */

static int answers(const char *path) {
	SOCKET probe = newSocket();
	if (probe == INVALID_SOCKET) { return 0; }
	SOCKADDR_UN address;
	fillAddress(path, &address);
	int connected = connect(probe, (struct sockaddr *)&address, (int)sizeof address) == 0;
	if (!connected && WSAGetLastError() == WSAEWOULDBLOCK) {
		WSAPOLLFD entry = {probe, POLLOUT, 0};
		connected = WSAPoll(&entry, 1, 250) == 1 && (entry.revents & POLLOUT) != 0;
	}
	closesocket(probe);
	return connected;
}

BtrcIpcListener *btrcIpcListen(const char *path, int backlog, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	if (!pathFits(path)) {
		*errorKind = BTRC_IPC_ENDPOINT_INVALID;
		return NULL;
	}
	wchar_t *wide = widen(path);
	if (wide == NULL) {
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = ERROR_NOT_ENOUGH_MEMORY;
		return NULL;
	}
	DWORD attributes = GetFileAttributesW(wide);
	if (attributes != INVALID_FILE_ATTRIBUTES) {
		/* A socket file stays behind a server that is gone. */
		if ((attributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0 || (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0) {
			*errorKind = BTRC_IPC_ENDPOINT_CONFLICT;
			free(wide);
			return NULL;
		}
		if (answers(path)) {
			*errorKind = BTRC_IPC_ENDPOINT_RUNNING;
			free(wide);
			return NULL;
		}
		if (!DeleteFileW(wide)) {
			*errorKind = BTRC_IPC_ENDPOINT_CONFLICT;
			*systemError = (int)GetLastError();
			free(wide);
			return NULL;
		}
	}
	SOCKET socketHandle = newSocket();
	SOCKADDR_UN address;
	fillAddress(path, &address);
	if (socketHandle == INVALID_SOCKET || bind(socketHandle, (struct sockaddr *)&address, (int)sizeof address) != 0 || listen(socketHandle, backlog) != 0) {
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = WSAGetLastError();
		if (socketHandle != INVALID_SOCKET) { closesocket(socketHandle); }
		free(wide);
		return NULL;
	}
	BtrcIpcListener *listener = (BtrcIpcListener *)calloc(1, sizeof *listener);
	if (listener == NULL) {
		closesocket(socketHandle);
		DeleteFileW(wide);
		free(wide);
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = ERROR_NOT_ENOUGH_MEMORY;
		return NULL;
	}
	listener->socket = socketHandle;
	listener->path = wide;
	return listener;
}

void btrcIpcListenerClose(BtrcIpcListener *listener) {
	if (listener == NULL) { return; }
	closesocket(listener->socket);
	DeleteFileW(listener->path);
	free(listener->path);
	free(listener);
}

int btrcIpcListenerDescriptor(const BtrcIpcListener *listener) { return (int)listener->socket; }

int btrcIpcListenerAccept(BtrcIpcListener *listener, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	SOCKET peer = accept(listener->socket, NULL, NULL);
	if (peer == INVALID_SOCKET) {
		int code = WSAGetLastError();
		if (code != WSAEWOULDBLOCK && code != WSAEINTR) {
			*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
			*systemError = code;
		}
		return -1;
	}
	u_long on = 1;
	ioctlsocket(peer, FIONBIO, &on);
	SetHandleInformation((HANDLE)peer, HANDLE_FLAG_INHERIT, 0);
	int foreign = 0;
	HANDLE process = peerProcess(peer, &foreign);
	if (process == NULL) {
		*errorKind = foreign ? BTRC_IPC_ENDPOINT_FOREIGN_PEER : BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = foreign ? 0 : (int)GetLastError();
		closesocket(peer);
		return -1;
	}
	CloseHandle(process);
	return (int)peer;
}

int btrcIpcConnect(const char *path, int timeoutMilliseconds, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	if (!pathFits(path)) {
		*errorKind = BTRC_IPC_ENDPOINT_INVALID;
		return -1;
	}
	SOCKET socketHandle = newSocket();
	if (socketHandle == INVALID_SOCKET) {
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = WSAGetLastError();
		return -1;
	}
	SOCKADDR_UN address;
	fillAddress(path, &address);
	if (connect(socketHandle, (struct sockaddr *)&address, (int)sizeof address) != 0) {
		int code = WSAGetLastError();
		int ready = 0;
		if (code == WSAEWOULDBLOCK) {
			ready = btrcIpcPlatformWait((int)socketHandle, 1, timeoutMilliseconds, systemError);
			int failure = 0;
			int length = (int)sizeof failure;
			if (ready == 1 && (getsockopt(socketHandle, SOL_SOCKET, SO_ERROR, (char *)&failure, &length) != 0 || failure != 0)) {
				code = failure;
				ready = -1;
			}
		}
		if (ready != 1) {
			*systemError = code;
			*errorKind = ready == 0 ? BTRC_IPC_ENDPOINT_TIMED_OUT : (code == WSAECONNREFUSED || code == WSAENETDOWN || code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND || code == WSAEWOULDBLOCK ? BTRC_IPC_ENDPOINT_ABSENT : BTRC_IPC_ENDPOINT_SYSTEM);
			closesocket(socketHandle);
			return -1;
		}
	}
	int foreign = 0;
	HANDLE process = peerProcess(socketHandle, &foreign);
	if (process == NULL) {
		*errorKind = foreign ? BTRC_IPC_ENDPOINT_FOREIGN_PEER : BTRC_IPC_ENDPOINT_SYSTEM;
		*systemError = foreign ? 0 : (int)GetLastError();
		closesocket(socketHandle);
		return -1;
	}
	CloseHandle(process);
	return (int)socketHandle;
}

/* Windows has no socketpair: a listener at a fresh temporary path, one
 * connection to it, and the path removed at once. */
int btrcIpcSessionPairDescriptors(int *first, int *second, int *systemError) {
	static _Atomic unsigned int counter;
	char directory[MAX_PATH];
	DWORD length = GetTempPathA((DWORD)sizeof directory, directory);
	if (length == 0 || length > 60) {
		*systemError = (int)GetLastError();
		return -1;
	}
	char path[108];
	snprintf(path, sizeof path, "%sbtrc-%lu-%u-%lu.sock", directory, (unsigned long)GetCurrentProcessId(), atomic_fetch_add(&counter, 1u), (unsigned long)GetTickCount());
	SOCKET listener = newSocket();
	SOCKADDR_UN address;
	fillAddress(path, &address);
	if (listener == INVALID_SOCKET || bind(listener, (struct sockaddr *)&address, (int)sizeof address) != 0 || listen(listener, 1) != 0) {
		*systemError = WSAGetLastError();
		if (listener != INVALID_SOCKET) { closesocket(listener); }
		DeleteFileA(path);
		return -1;
	}
	SOCKET client = newSocket();
	int started = client != INVALID_SOCKET && (connect(client, (struct sockaddr *)&address, (int)sizeof address) == 0 || WSAGetLastError() == WSAEWOULDBLOCK);
	SOCKET server = INVALID_SOCKET;
	if (started) {
		WSAPOLLFD entry = {listener, POLLRDNORM, 0};
		if (WSAPoll(&entry, 1, 5000) == 1) { server = accept(listener, NULL, NULL); }
	}
	closesocket(listener);
	DeleteFileA(path);
	if (server == INVALID_SOCKET) {
		*systemError = WSAGetLastError();
		if (client != INVALID_SOCKET) { closesocket(client); }
		return -1;
	}
	u_long on = 1;
	ioctlsocket(server, FIONBIO, &on);
	SetHandleInformation((HANDLE)server, HANDLE_FLAG_INHERIT, 0);
	*first = (int)client;
	*second = (int)server;
	return 0;
}

void btrcIpcDescriptorClose(int descriptor) {
	if (descriptor >= 0) { closesocket((SOCKET)descriptor); }
}

/* ---- the connected socket ---- */

int btrcIpcPlatformHandleBytes(void) { return 8; }

void *btrcIpcPlatformPeerOpen(int descriptor, int *failed, int *systemError) {
	*failed = 0;
	u_long on = 1;
	if (ioctlsocket((SOCKET)descriptor, FIONBIO, &on) != 0) {
		*failed = 1;
		*systemError = WSAGetLastError();
		return NULL;
	}
	/* Without the peer's process the session still carries bytes; only a
	 * send with handles fails. */
	int foreign = 0;
	return (void *)peerProcess((SOCKET)descriptor, &foreign);
}

void btrcIpcPlatformPeerClose(void *peer) {
	if (peer != NULL) { CloseHandle((HANDLE)peer); }
}

int btrcIpcPlatformShareHandles(void *peer, const long long *handles, int count, uint64_t *wire, int *systemError) {
	if (peer == NULL) {
		*systemError = ERROR_ACCESS_DENIED;
		return -1;
	}
	for (int i = 0; i < count; i++) {
		HANDLE remote = NULL;
		if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(intptr_t)handles[i], (HANDLE)peer, &remote, 0, FALSE, DUPLICATE_SAME_ACCESS)) {
			*systemError = (int)GetLastError();
			btrcIpcPlatformUnshareHandles(peer, wire, i);
			return -1;
		}
		wire[i] = (uint64_t)(uintptr_t)remote;
	}
	return 0;
}

void btrcIpcPlatformUnshareHandles(void *peer, const uint64_t *wire, int count) {
	for (int i = 0; i < count; i++) { DuplicateHandle((HANDLE)peer, (HANDLE)(uintptr_t)wire[i], NULL, NULL, 0, FALSE, DUPLICATE_CLOSE_SOURCE); }
}

int btrcIpcPlatformSend(int descriptor, const char *first, int firstLength, const char *second, int secondLength, const long long *handles, int handleCount, int *systemError) {
	(void)handles;
	(void)handleCount;
	WSABUF pieces[2];
	pieces[0].buf = (CHAR *)(uintptr_t)first;
	pieces[0].len = (ULONG)firstLength;
	pieces[1].buf = (CHAR *)(uintptr_t)second;
	pieces[1].len = (ULONG)secondLength;
	DWORD sent = 0;
	if (WSASend((SOCKET)descriptor, pieces, secondLength > 0 ? 2u : 1u, &sent, 0, NULL, NULL) == 0) { return (int)sent; }
	int code = WSAGetLastError();
	if (code == WSAEWOULDBLOCK || code == WSAEINTR) { return -2; }
	*systemError = code;
	return -1;
}

int btrcIpcPlatformReceive(int descriptor, char *buffer, int capacity, long long *handles, int handleRoom, int *handleCount, int *systemError) {
	(void)handles;
	(void)handleRoom;
	*handleCount = 0;
	int count = recv((SOCKET)descriptor, buffer, capacity, 0);
	if (count >= 0) { return count; }
	int code = WSAGetLastError();
	if (code == WSAEWOULDBLOCK || code == WSAEINTR) { return -2; }
	if (code == WSAECONNRESET || code == WSAESHUTDOWN || code == WSAECONNABORTED) { return 0; }
	*systemError = code;
	return -1;
}

int btrcIpcPlatformWait(int descriptor, int writing, int timeoutMilliseconds, int *systemError) {
	WSAPOLLFD entry;
	entry.fd = (SOCKET)descriptor;
	entry.events = writing ? POLLWRNORM : POLLRDNORM;
	entry.revents = 0;
	int ready = WSAPoll(&entry, 1, timeoutMilliseconds < 0 ? -1 : timeoutMilliseconds);
	if (ready > 0) {
		if ((entry.revents & POLLNVAL) != 0) {
			*systemError = WSAENOTSOCK;
			return -1;
		}
		return 1;
	}
	if (ready == 0) { return 0; }
	*systemError = WSAGetLastError();
	return -1;
}

void btrcIpcPlatformShutdown(int descriptor) { shutdown((SOCKET)descriptor, SD_BOTH); }

void btrcIpcPlatformClose(int descriptor) {
	if (descriptor >= 0) { closesocket((SOCKET)descriptor); }
}

void btrcIpcPlatformHandleClose(long long handle) {
	if (handle != -1 && handle != 0) { CloseHandle((HANDLE)(intptr_t)handle); }
}

long long btrcIpcPlatformHandleDuplicate(long long handle) {
	HANDLE copy = NULL;
	if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(intptr_t)handle, GetCurrentProcess(), &copy, 0, FALSE, DUPLICATE_SAME_ACCESS)) { return -1; }
	return (long long)(intptr_t)copy;
}

BtrcIpcLock *btrcIpcPlatformLockOpen(void) {
	BtrcIpcLock *lock = (BtrcIpcLock *)malloc(sizeof *lock);
	if (lock == NULL) { return NULL; }
	lock->gate = CreateSemaphoreW(NULL, 1, 1, NULL);
	if (lock->gate == NULL) {
		free(lock);
		return NULL;
	}
	return lock;
}

void btrcIpcPlatformLockClose(BtrcIpcLock *lock) {
	if (lock == NULL) { return; }
	CloseHandle(lock->gate);
	free(lock);
}

int btrcIpcPlatformLock(BtrcIpcLock *lock, int timeoutMilliseconds) {
	DWORD timeout = timeoutMilliseconds < 0 ? INFINITE : (DWORD)timeoutMilliseconds;
	return WaitForSingleObject(lock->gate, timeout) == WAIT_OBJECT_0;
}

void btrcIpcPlatformUnlock(BtrcIpcLock *lock) { ReleaseSemaphore(lock->gate, 1, NULL); }

uint64_t btrcIpcPlatformNowMilliseconds(void) { return (uint64_t)GetTickCount64(); }

/* ---- waiting on several ---- */

BtrcIpcWaitSet *btrcIpcWaitSetOpen(void) {
	BtrcIpcWaitSet *set = (BtrcIpcWaitSet *)malloc(sizeof *set);
	int error = 0;
	if (set != NULL && btrcIpcSessionPairDescriptors(&set->wake[0], &set->wake[1], &error) != 0) {
		free(set);
		return NULL;
	}
	return set;
}

void btrcIpcWaitSetClose(BtrcIpcWaitSet *set) {
	if (set == NULL) { return; }
	closesocket((SOCKET)set->wake[0]);
	closesocket((SOCKET)set->wake[1]);
	free(set);
}

int btrcIpcWaitSetWait(BtrcIpcWaitSet *set, const int *descriptors, int count, int timeoutMilliseconds) {
	return btrcIpcWaitSetReady(set, descriptors, count, 0, timeoutMilliseconds);
}

int btrcIpcWaitSetReady(BtrcIpcWaitSet *set, const int *descriptors, int count, unsigned long long writable, int timeoutMilliseconds) {
	if (count < 0 || count > 63) { return -3; }
	WSAPOLLFD entries[64];
	for (int i = 0; i < count; i++) {
		entries[i].fd = (SOCKET)descriptors[i];
		entries[i].events = POLLRDNORM;
		if (writable & (1ULL << i)) { entries[i].events |= POLLWRNORM; }
		entries[i].revents = 0;
	}
	entries[count].fd = (SOCKET)set->wake[1];
	entries[count].events = POLLRDNORM;
	entries[count].revents = 0;
	int ready = WSAPoll(entries, (ULONG)count + 1u, timeoutMilliseconds < 0 ? -1 : timeoutMilliseconds);
	if (ready < 0) { return -3; }
	if (ready == 0) { return -1; }
	if (entries[count].revents != 0) {
		char drained[64];
		while (recv((SOCKET)set->wake[1], drained, (int)sizeof drained, 0) > 0) {}
		return -2;
	}
	for (int i = 0; i < count; i++) {
		if (entries[i].revents & (POLLERR | POLLHUP | POLLNVAL)) { return i; }
		if (entries[i].revents & POLLWRNORM) { return 64 + i; }
		if (entries[i].revents != 0) { return i; }
	}
	return -1;
}

void btrcIpcWaitSetWake(BtrcIpcWaitSet *set) {
	char one = 1;
	send((SOCKET)set->wake[0], &one, 1, 0);
}
