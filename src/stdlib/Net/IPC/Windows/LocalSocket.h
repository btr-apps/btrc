/* btrc-native-justification: abi - selects the Winsock AF_UNIX, WSAPoll and file declarations Net.IPC binds; the adapters below cover shapes no projection expresses yet: SOCKADDR_UN records (G2), in/out lengths and arguments, WSABUF gathers, HANDLE values carried as integers and the self-relative TOKEN_USER record. */
#ifndef BTRC_STDLIB_NET_IPC_WINDOWS_LOCAL_SOCKET_H
#define BTRC_STDLIB_NET_IPC_WINDOWS_LOCAL_SOCKET_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <afunix.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef SIO_AF_UNIX_GETPEERPID
#define SIO_AF_UNIX_GETPEERPID _WSAIOR(IOC_VENDOR, 256)
#endif

/* G2: a SOCKADDR_UN record from a NUL-terminated UTF-8 path. */
static inline int btrcIpcWinAddress(const char *path, SOCKADDR_UN *address) {
	size_t length = strlen(path);
	if (length >= sizeof(address->sun_path)) {
		WSASetLastError(WSAEINVAL);
		return 0;
	}
	memset(address, 0, sizeof(*address));
	address->sun_family = AF_UNIX;
	memcpy(address->sun_path, path, length + 1);
	return 1;
}

/* G2: connect with a SOCKADDR_UN. */
static inline int btrcIpcWinConnect(SOCKET socketHandle, const char *path) {
	SOCKADDR_UN address;
	if (!btrcIpcWinAddress(path, &address)) { return SOCKET_ERROR; }
	return connect(socketHandle, (const struct sockaddr *)&address, (int)sizeof(address));
}

/* G2: bind with a SOCKADDR_UN. */
static inline int btrcIpcWinBind(SOCKET socketHandle, const char *path) {
	SOCKADDR_UN address;
	if (!btrcIpcWinAddress(path, &address)) { return SOCKET_ERROR; }
	return bind(socketHandle, (const struct sockaddr *)&address, (int)sizeof(address));
}

/* G2: the byte capacity of sun_path, terminator included. */
static inline int btrcIpcWinPathCapacity(void) { return (int)sizeof(((SOCKADDR_UN *)0)->sun_path); }

/* In/out length: SO_ERROR of a socket. */
static inline int btrcIpcWinSocketError(SOCKET socketHandle, int *error) {
	int value = 0;
	int length = (int)sizeof(value);
	if (getsockopt(socketHandle, SOL_SOCKET, SO_ERROR, (char *)&value, &length) != 0) { return SOCKET_ERROR; }
	*error = value;
	return 0;
}

/* In/out argument: FIONBIO reads its value through the pointer. */
static inline int btrcIpcWinNonblocking(SOCKET socketHandle) {
	u_long on = 1;
	return ioctlsocket(socketHandle, FIONBIO, &on);
}

/* WSABUF holds pointers: one gathered send of two byte ranges. */
static inline int btrcIpcWinSendPieces(SOCKET socketHandle, const void *first, int firstLength, const void *second, int secondLength, int *sent) {
	WSABUF pieces[2];
	pieces[0].buf = (CHAR *)(uintptr_t)first;
	pieces[0].len = (ULONG)firstLength;
	pieces[1].buf = (CHAR *)(uintptr_t)second;
	pieces[1].len = (ULONG)secondLength;
	DWORD count = 0;
	if (WSASend(socketHandle, pieces, secondLength > 0 ? 2u : 1u, &count, 0, NULL, NULL) != 0) { return SOCKET_ERROR; }
	*sent = (int)count;
	return 0;
}

/* WSAIoctl's in/out buffers and returned length: the peer's process id. */
static inline int btrcIpcWinPeerProcessId(SOCKET socketHandle, unsigned long *processId) {
	DWORD pid = 0;
	DWORD returned = 0;
	if (WSAIoctl(socketHandle, SIO_AF_UNIX_GETPEERPID, NULL, 0, &pid, sizeof pid, &returned, NULL, NULL) != 0) { return SOCKET_ERROR; }
	*processId = (unsigned long)pid;
	return 0;
}

/* HANDLE values as integers: they cross the session wire and LocalSession's
 * public API as 64-bit numbers, which no projection converts. */
static inline unsigned long long btrcIpcWinOpenProcess(DWORD access, DWORD processId) {
	return (unsigned long long)(uintptr_t)OpenProcess(access, FALSE, processId);
}

static inline unsigned long long btrcIpcWinCurrentProcess(void) { return (unsigned long long)(uintptr_t)GetCurrentProcess(); }

static inline BOOL btrcIpcWinCloseHandle(unsigned long long handle) { return CloseHandle((HANDLE)(uintptr_t)handle); }

static inline BOOL btrcIpcWinDuplicateInto(unsigned long long target, unsigned long long handle, unsigned long long *remote) {
	HANDLE copy = NULL;
	if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(uintptr_t)handle, (HANDLE)(uintptr_t)target, &copy, 0, FALSE, DUPLICATE_SAME_ACCESS)) { return FALSE; }
	*remote = (unsigned long long)(uintptr_t)copy;
	return TRUE;
}

static inline BOOL btrcIpcWinCloseRemote(unsigned long long target, unsigned long long remote) {
	return DuplicateHandle((HANDLE)(uintptr_t)target, (HANDLE)(uintptr_t)remote, NULL, NULL, 0, FALSE, DUPLICATE_CLOSE_SOURCE);
}

static inline BOOL btrcIpcWinDuplicateLocal(unsigned long long handle, unsigned long long *copy) {
	HANDLE duplicate = NULL;
	if (!DuplicateHandle(GetCurrentProcess(), (HANDLE)(uintptr_t)handle, GetCurrentProcess(), &duplicate, 0, FALSE, DUPLICATE_SAME_ACCESS)) { return FALSE; }
	*copy = (unsigned long long)(uintptr_t)duplicate;
	return TRUE;
}

/* TOKEN_USER is self-relative through an absolute PSID: copy the SID bytes
 * of a token's user. Returns the SID length, 0 on failure. */
static inline DWORD btrcIpcWinTokenSid(unsigned long long token, unsigned char *sid, DWORD capacity) {
	union {
		TOKEN_USER user;
		unsigned char bytes[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE];
	} storage;
	DWORD needed = 0;
	if (!GetTokenInformation((HANDLE)(uintptr_t)token, TokenUser, &storage, (DWORD)sizeof(storage), &needed)) { return 0; }
	DWORD length = GetLengthSid(storage.user.User.Sid);
	if (length > capacity) {
		SetLastError(ERROR_INSUFFICIENT_BUFFER);
		return 0;
	}
	return CopySid(capacity, (PSID)sid, storage.user.User.Sid) ? length : 0;
}

/* HANDLE values as integers: the token of a process. */
static inline BOOL btrcIpcWinProcessToken(unsigned long long process, unsigned long long *token) {
	HANDLE opened = NULL;
	if (!OpenProcessToken((HANDLE)(uintptr_t)process, TOKEN_QUERY, &opened)) { return FALSE; }
	*token = (unsigned long long)(uintptr_t)opened;
	return TRUE;
}

/* HANDLE values as integers: the calling thread's token, or ERROR_NO_TOKEN. */
static inline BOOL btrcIpcWinThreadToken(DWORD access, unsigned long long *token) {
	HANDLE opened = NULL;
	if (!OpenThreadToken(GetCurrentThread(), access, TRUE, &opened)) { return FALSE; }
	*token = (unsigned long long)(uintptr_t)opened;
	return TRUE;
}

static inline BOOL btrcIpcWinRestoreThreadToken(unsigned long long token) { return SetThreadToken(NULL, (HANDLE)(uintptr_t)token); }

static inline BOOL btrcIpcWinPipeClientProcessId(unsigned long long pipe, ULONG *processId) {
	return GetNamedPipeClientProcessId((HANDLE)(uintptr_t)pipe, processId);
}

static inline BOOL btrcIpcWinImpersonatePipe(unsigned long long pipe) { return ImpersonateNamedPipeClient((HANDLE)(uintptr_t)pipe); }

/* HANDLE values as integers: the volume and index of the file or reparse
 * point at a path, without following it. */
static inline BOOL btrcIpcWinFileIdentity(const wchar_t *path, unsigned long long *volume, unsigned long long *index) {
	HANDLE file = CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
		FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
	if (file == INVALID_HANDLE_VALUE) { return FALSE; }
	BY_HANDLE_FILE_INFORMATION information;
	BOOL read = GetFileInformationByHandle(file, &information);
	DWORD error = GetLastError();
	CloseHandle(file);
	if (!read) {
		SetLastError(error);
		return FALSE;
	}
	*volume = (unsigned long long)information.dwVolumeSerialNumber;
	*index = ((unsigned long long)information.nFileIndexHigh << 32) | (unsigned long long)information.nFileIndexLow;
	return TRUE;
}

#endif
