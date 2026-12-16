#include "Win32FileWatcher.h"
#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

static int changesWide(const char* path, unsigned short* out, int capacity) {
	return MultiByteToWideChar(CP_UTF8, 0, path, -1, out, capacity);
}

static int changesUtf8(const unsigned short* name, int units, char* out, int capacity) {
	return WideCharToMultiByte(CP_UTF8, 0, name, units, out, capacity, NULL, NULL);
}

static int changesDirectory(const unsigned short* path) {
	DWORD attrs = GetFileAttributesW(path);
	return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

static bool changesArm(void* host);
static int changesWait(void* host, int timeoutMs);
#include "../FileWatchEvents.generated.h"
#include "DirectoryChangesPolicy.generated.h"

_Static_assert(sizeof(DirectoryChangeHeader) == offsetof(FILE_NOTIFY_INFORMATION, FileName) &&
	offsetof(DirectoryChangeHeader, action) == offsetof(FILE_NOTIFY_INFORMATION, Action) &&
	offsetof(DirectoryChangeHeader, bytes) == offsetof(FILE_NOTIFY_INFORMATION, FileNameLength),
	"FILE_NOTIFY_INFORMATION layout");
_Static_assert(DC_ADDED == FILE_ACTION_ADDED && DC_REMOVED == FILE_ACTION_REMOVED &&
	DC_MODIFIED == FILE_ACTION_MODIFIED && DC_OLD == FILE_ACTION_RENAMED_OLD_NAME &&
	DC_NEW == FILE_ACTION_RENAMED_NEW_NAME, "Win32 file notification kinds");

struct BtrcWin32FileWatcherImpl {
	HANDLE dirHandle;
	HANDLE eventHandle;
	OVERLAPPED overlapped;
	DirectoryChanges changes;
	_Alignas(DWORD) unsigned char buffer[65536];
};

static bool changesArm(void* host) {
	BtrcWin32FileWatcher w = host;
	ResetEvent(w->eventHandle);
	memset(&w->overlapped, 0, sizeof(w->overlapped));
	w->overlapped.hEvent = w->eventHandle;
	DWORD filter = FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_DIR_NAME |
		FILE_NOTIFY_CHANGE_SIZE | FILE_NOTIFY_CHANGE_LAST_WRITE | FILE_NOTIFY_CHANGE_CREATION;
	BOOL ok = ReadDirectoryChangesW(w->dirHandle, w->buffer, (DWORD)sizeof(w->buffer), TRUE, filter,
		NULL, &w->overlapped, NULL);
	return ok || GetLastError() == ERROR_IO_PENDING;
}

static int changesWait(void* host, int timeoutMs) {
	BtrcWin32FileWatcher w = host;
	DWORD wait = WaitForSingleObject(w->eventHandle, timeoutMs < 0 ? INFINITE : (DWORD)timeoutMs);
	if (wait != WAIT_OBJECT_0) return 0;
	DWORD bytes = 0;
	if (!GetOverlappedResult(w->dirHandle, &w->overlapped, &bytes, FALSE)) {
		return GetLastError() == ERROR_IO_INCOMPLETE ? 0 : -1;
	}
	return bytes ? (int)bytes : -1;
}

BtrcWin32FileWatcher btrcWin32WatcherOpen(const char* rootPath) {
	BtrcWin32FileWatcher w = calloc(1, sizeof(*w));
	if (!w) return NULL;
	if (!changesInit(&w->changes, rootPath)) goto failed;
	w->dirHandle = CreateFileW(w->changes.path, FILE_LIST_DIRECTORY, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
		NULL, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED, NULL);
	if (w->dirHandle == INVALID_HANDLE_VALUE) goto failed;
	w->eventHandle = CreateEventW(NULL, TRUE, FALSE, NULL);
	if (!w->eventHandle || !changesStart(&w->changes, w)) goto failed;
	return w;
failed:
	btrcWin32WatcherClose(w);
	return NULL;
}

void btrcWin32WatcherClose(BtrcWin32FileWatcher w) {
	if (!w) return;
	if (w->changes.pending) {
		/* CancelIoEx only requests cancellation. The kernel may still use
		 * both the output buffer and the OVERLAPPED until completion. */
		DWORD ignored;
		CancelIoEx(w->dirHandle, &w->overlapped);
		GetOverlappedResult(w->dirHandle, &w->overlapped, &ignored, TRUE);
	}
	if (w->dirHandle && w->dirHandle != INVALID_HANDLE_VALUE) CloseHandle(w->dirHandle);
	if (w->eventHandle) CloseHandle(w->eventHandle);
	changesClose(&w->changes);
	free(w);
}

int btrcWin32WatcherWaitCount(BtrcWin32FileWatcher w, int timeoutMs) {
	return w ? changesPoll(&w->changes, w, w->buffer, sizeof(w->buffer), timeoutMs) : 0;
}

int btrcWin32WatcherPop(BtrcWin32FileWatcher w, int* kindOut, int* isDirOut, char* pathOut, size_t pathCap, size_t* lenOut) {
	return w ? fileWatchPop(w->changes.queue, kindOut, isDirOut, pathOut, pathCap, lenOut, false) : 0;
}
#else
BtrcWin32FileWatcher btrcWin32WatcherOpen(const char* rootPath) { (void)rootPath; return NULL; }
void btrcWin32WatcherClose(BtrcWin32FileWatcher w) { (void)w; }
int btrcWin32WatcherWaitCount(BtrcWin32FileWatcher w, int timeoutMs) { (void)w; (void)timeoutMs; return 0; }
int btrcWin32WatcherPop(BtrcWin32FileWatcher w, int* k, int* d, char* p, size_t c, size_t* l) { (void)w; (void)k; (void)d; (void)p; (void)c; (void)l; return 0; }
#endif
