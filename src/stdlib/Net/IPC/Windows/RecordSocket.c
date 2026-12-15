/* Same-account AF_UNIX endpoints. The socket registry owns the Winsock
 * handles and wakes outstanding waits on close. Record framing and deadlines
 * stay in LocalRecordChannel. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <afunix.h>
#include <stdlib.h>
#include <string.h>

#include "RecordSocket.h"
#include "PeerProcess.h"
#include "../../Sockets/Windows/Win32Sockets.h"
#include "../../../../runtime/windows-win32/windows_security.h"

#ifndef IO_REPARSE_TAG_AF_UNIX
#define IO_REPARSE_TAG_AF_UNIX 0x80000023u
#endif

struct BtrcWinRecord {
	int token;
	HANDLE endpoint;
};

static SOCKET newSocket(void) {
	SOCKET handle = WSASocketW(AF_UNIX, SOCK_STREAM, 0, NULL, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
	if (handle != INVALID_SOCKET) {
		u_long on = 1;
		if (ioctlsocket(handle, FIONBIO, &on) != 0) {
			closesocket(handle);
			return INVALID_SOCKET;
		}
	}
	return handle;
}

/* Open the reparse point itself. Only a listener requests delete access.
 * A second listener cannot acquire that access while the first holds it. */
static HANDLE holdEndpoint(const wchar_t *path, int listener) {
	DWORD access = READ_CONTROL | FILE_READ_ATTRIBUTES | (listener ? DELETE : 0);
	DWORD sharing = FILE_SHARE_READ | FILE_SHARE_WRITE | (listener ? 0 : FILE_SHARE_DELETE);
	HANDLE file = CreateFileW(path, access, sharing, NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
	if (file == INVALID_HANDLE_VALUE) { return INVALID_HANDLE_VALUE; }
	FILE_ATTRIBUTE_TAG_INFO tag;
	if (!GetFileInformationByHandleEx(file, FileAttributeTagInfo, &tag, sizeof tag) ||
			(tag.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) || tag.ReparseTag != IO_REPARSE_TAG_AF_UNIX ||
			btrcWinCheckPrivate(file, 0) != 0) {
		CloseHandle(file);
		return INVALID_HANDLE_VALUE;
	}
	return file;
}

/* The path might now name a different file. Never delete by name. */
static int removeEndpoint(HANDLE file) {
	if (file == INVALID_HANDLE_VALUE) { return 0; }
	FILE_DISPOSITION_INFO disposition = {TRUE};
	int removed = SetFileInformationByHandle(file, FileDispositionInfo, &disposition, sizeof disposition) != 0;
	CloseHandle(file);
	return removed;
}

/* 1 connected, -1 definitively refused, 0 in progress or unknown. */
static int connectNow(SOCKET handle, const SOCKADDR_UN *address) {
	if (connect(handle, (const struct sockaddr *)address, (int)sizeof *address) == 0) { return 1; }
	int error = WSAGetLastError();
	if (error == WSAEWOULDBLOCK) {
		WSAPOLLFD event = {handle, POLLOUT, 0};
		if (WSAPoll(&event, 1, 0) != 1) { return 0; }
		int size = sizeof error;
		if (getsockopt(handle, SOL_SOCKET, SO_ERROR, (char *)&error, &size) != 0) { return 0; }
		if (error == 0 && (event.revents & POLLOUT)) { return 1; }
	}
	return error == WSAECONNREFUSED ? -1 : 0;
}

static int bindEndpoint(SOCKET handle, const SOCKADDR_UN *address, const wchar_t *path) {
	if (bind(handle, (const struct sockaddr *)address, (int)sizeof *address) == 0) { return 1; }
	if (WSAGetLastError() != WSAEADDRINUSE) { return 0; }
	HANDLE stale = holdEndpoint(path, 1);
	if (stale == INVALID_HANDLE_VALUE) { return 0; }
	SOCKET probe = newSocket();
	int refused = probe != INVALID_SOCKET && connectNow(probe, address) < 0;
	if (probe != INVALID_SOCKET) { closesocket(probe); }
	if (!refused) {
		CloseHandle(stale);
		return 0;
	}
	return removeEndpoint(stale) && bind(handle, (const struct sockaddr *)address, (int)sizeof *address) == 0;
}

static int sameUser(SOCKET handle) {
	int foreign;
	HANDLE peer = btrcIpcPeerProcess(handle, 0, &foreign);
	if (peer == NULL) { return 0; }
	CloseHandle(peer);
	return 1;
}

static BtrcWinRecord *adopt(SOCKET handle, HANDLE endpoint) {
	int token = btrcWinSocketAdoptNative(btrcWinSocketDefaultRegistry(), (uintptr_t)handle, endpoint != INVALID_HANDLE_VALUE);
	if (token >= 0) {
		BtrcWinRecord *record = (BtrcWinRecord *)malloc(sizeof *record);
		if (record != NULL) {
			record->token = token;
			record->endpoint = endpoint;
			return record;
		}
		btrcWinSocketClose(btrcWinSocketDefaultRegistry(), token);
	}
	removeEndpoint(endpoint);
	return NULL;
}

BtrcWinRecord *btrcIpcWinRecordOpen(const char *path, int listener) {
	SOCKADDR_UN address = {0};
	size_t length = path == NULL ? 0 : strlen(path);
	if (length == 0 || length >= sizeof address.sun_path) { return NULL; }
	address.sun_family = AF_UNIX;
	for (size_t i = 0; i < length; i++) { address.sun_path[i] = path[i] == '/' ? '\\' : path[i]; }
	wchar_t wide[sizeof address.sun_path];
	if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, address.sun_path, -1, wide, (int)sizeof address.sun_path)) { return NULL; }
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) != 0) { return NULL; }
	BtrcWinRecord *result = NULL;
	SOCKET handle = newSocket();
	if (handle != INVALID_SOCKET) {
		HANDLE endpoint = INVALID_HANDLE_VALUE;
		int ok = 0;
		if (listener) {
			if (bindEndpoint(handle, &address, wide)) {
				endpoint = holdEndpoint(wide, 1);
				ok = endpoint != INVALID_HANDLE_VALUE && listen(handle, 16) == 0;
			}
		} else {
			HANDLE file = holdEndpoint(wide, 0);
			if (file != INVALID_HANDLE_VALUE) {
				ok = connectNow(handle, &address) == 1 && sameUser(handle);
				CloseHandle(file);
			}
		}
		if (ok) {
			result = adopt(handle, endpoint);
		} else {
			closesocket(handle);
			removeEndpoint(endpoint);
		}
	}
	WSACleanup();
	return result;
}

BtrcWinRecord *btrcIpcWinRecordAccept(int listener) {
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) != 0) { return NULL; }
	SOCKET peer = (SOCKET)btrcWinSocketAcceptNative(btrcWinSocketDefaultRegistry(), listener);
	BtrcWinRecord *result = NULL;
	if (peer != INVALID_SOCKET) {
		if (sameUser(peer)) { result = adopt(peer, INVALID_HANDLE_VALUE); }
		else { closesocket(peer); }
	}
	WSACleanup();
	return result;
}

int btrcIpcWinRecordToken(const BtrcWinRecord *record) { return record->token; }

void btrcIpcWinRecordRelease(BtrcWinRecord *record) {
	if (record == NULL) { return; }
	btrcWinSocketClose(btrcWinSocketDefaultRegistry(), record->token);
	removeEndpoint(record->endpoint);
	free(record);
}

int btrcIpcWinRecordReceive(int token, char *data, int size) {
	int bytes = 0;
	int status = btrcWinSocketReceive(btrcWinSocketDefaultRegistry(), token, data, size, &bytes);
	return status == 0 ? bytes : status == 1 ? -2 : -1;
}

int btrcIpcWinRecordSend(int token, char *data, int size) {
	int bytes = 0;
	int status = btrcWinSocketSend(btrcWinSocketDefaultRegistry(), token, data, size, &bytes);
	return status == 0 ? bytes : status == 1 ? -2 : -1;
}

int btrcIpcWinRecordWritable(int token, int milliseconds) {
	int events = 4;
	return btrcWinSocketWaitReady(btrcWinSocketDefaultRegistry(), &token, &events, 1, milliseconds, NULL) != 0;
}

/* The external token can be a notification socket from a different service.
 * Preserve its position even when either record channel is absent. */
int btrcIpcWinRecordWait(int first, int second, int external, int writeFirst, int writeSecond, int milliseconds) {
	int input[] = {first, second, external};
	int writes[] = {writeFirst, writeSecond, 0};
	int tokens[3], events[3], positions[3], observed[3];
	int count = 0;
	for (int i = 0; i < 3; i++) {
		if (input[i] < 0) { continue; }
		tokens[count] = input[i];
		events[count] = writes[i] ? 5 : 1;
		positions[count++] = i;
	}
	if (count == 0) {
		if (milliseconds > 0) { Sleep((DWORD)milliseconds); }
		return 0;
	}
	btrcWinSocketWaitReady(btrcWinSocketDefaultRegistry(), tokens, events, count, milliseconds, observed);
	int ready = 0;
	for (int i = 0; i < count; i++) {
		if (observed[i] & 1) { ready |= 1 << positions[i]; }
		if (observed[i] & 4) { ready |= 8 << positions[i]; }
	}
	return ready;
}
