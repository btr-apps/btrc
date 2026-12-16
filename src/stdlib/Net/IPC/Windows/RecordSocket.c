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
	if (file == INVALID_HANDLE_VALUE) { return NULL; }
	FILE_ATTRIBUTE_TAG_INFO tag;
	if (!GetFileInformationByHandleEx(file, FileAttributeTagInfo, &tag, sizeof tag) ||
			(tag.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) || tag.ReparseTag != IO_REPARSE_TAG_AF_UNIX ||
			btrcWinCheckPrivate(file, 0) != 0) {
		CloseHandle(file);
		return NULL;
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

static int recordBind(SOCKET handle, const SOCKADDR_UN *address) {
	if (bind(handle, (const struct sockaddr *)address, sizeof *address) == 0) { return 1; }
	return WSAGetLastError() == WSAEADDRINUSE ? 0 : -1;
}

static void recordSleep(int milliseconds) { Sleep((DWORD)milliseconds); }

static int sameUser(SOCKET handle) {
	int foreign;
	HANDLE peer = btrcIpcPeerProcess(handle, 0, &foreign);
	if (peer == NULL) { return 0; }
	CloseHandle(peer);
	return 1;
}

#include "RecordSocketPolicy.generated.h"

BtrcWinRecord *btrcIpcWinRecordOpen(const char *path, int listener) {
	SOCKADDR_UN address = {0};
	if (!recordPath(path, address.sun_path, sizeof address.sun_path)) { return NULL; }
	address.sun_family = AF_UNIX;
	wchar_t wide[sizeof address.sun_path];
	if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, address.sun_path, -1, wide, (int)sizeof address.sun_path)) { return NULL; }
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) != 0) { return NULL; }
	BtrcWinRecord *result = recordOpen(&address, wide, listener != 0);
	WSACleanup();
	return result;
}

BtrcWinRecord *btrcIpcWinRecordAccept(int listener) {
	WSADATA data;
	if (WSAStartup(MAKEWORD(2, 2), &data) != 0) { return NULL; }
	BtrcWinRecord *result = recordAccept(listener);
	WSACleanup();
	return result;
}

int btrcIpcWinRecordToken(const BtrcWinRecord *record) { return record->token; }

void btrcIpcWinRecordRelease(BtrcWinRecord *record) { recordRelease(record); }

int btrcIpcWinRecordReceive(int token, char *data, int size) { return recordTransfer(token, data, size, false); }
int btrcIpcWinRecordSend(int token, char *data, int size) { return recordTransfer(token, data, size, true); }

int btrcIpcWinRecordWritable(int token, int milliseconds) {
	int events = 4;
	return btrcWinSocketWaitReady(btrcWinSocketDefaultRegistry(), &token, &events, 1, milliseconds, NULL) != 0;
}

int btrcIpcWinRecordWait(int first, int second, int external, int writeFirst, int writeSecond, int milliseconds) {
	return recordWait(first, second, external, writeFirst, writeSecond, milliseconds);
}
