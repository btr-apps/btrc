#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include "ConPTY.h"

#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#ifndef PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE
#define PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE 0x00020016u
#endif

typedef void *BtrcHPCON;
typedef HRESULT(WINAPI *BtrcCreatePseudoConsoleFn)(COORD, HANDLE, HANDLE, DWORD, BtrcHPCON *);
typedef HRESULT(WINAPI *BtrcResizePseudoConsoleFn)(BtrcHPCON, COORD);
typedef void(WINAPI *BtrcClosePseudoConsoleFn)(BtrcHPCON);

static int conptySpawn(void *storage, uint16_t *path, uint16_t *command, uint16_t *environment);
static int conptyReadChunk(void *storage, char *bytes, int capacity);
static int conptyWriteChunk(void *storage, const char *bytes, int count);
static uint16_t *conptyWide(const char *utf8, int bytes);

#include "ConPTYPolicy.generated.h"

_Static_assert(sizeof(wchar_t) == sizeof(uint16_t), "ConPTY requires UTF-16");

struct BtrcPTYStorage {
	PtyState state;
	BtrcHPCON console;
	BtrcResizePseudoConsoleFn resizeFn;
	BtrcClosePseudoConsoleFn closeFn;
	HANDLE hProcess;
	HANDLE hInputWrite;
	HANDLE hOutputRead;
};

static uint16_t *conptyWide(const char *utf8, int bytes) {
	int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, bytes, NULL, 0);
	if (needed <= 0) { return NULL; }
	wchar_t *wide = (wchar_t *)malloc((size_t)needed * sizeof(wchar_t));
	if (wide == NULL) { return NULL; }
	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, bytes, wide, needed) != needed) {
		free(wide);
		return NULL;
	}
	return wide;
}

static void conptyStop(BtrcPTY session) {
	if (session == NULL) { return; }
	if (session->hProcess != NULL) {
		(void)TerminateProcess(session->hProcess, 137u);
	}
	if (session->console != NULL && session->closeFn != NULL) {
		session->closeFn(session->console);
		session->console = NULL;
	}
	if (session->hInputWrite != NULL) {
		CloseHandle(session->hInputWrite);
		session->hInputWrite = NULL;
	}
	if (session->hOutputRead != NULL) {
		CloseHandle(session->hOutputRead);
		session->hOutputRead = NULL;
	}
	if (session->hProcess != NULL) {
		(void)WaitForSingleObject(session->hProcess, 5000);
		CloseHandle(session->hProcess);
		session->hProcess = NULL;
	}
}

BtrcPTY ptyCreate(void) {
	BtrcPTY session = (BtrcPTY)calloc(1, sizeof(*session));
	if (session != NULL) { session->state.status = -1; }
	return session;
}

void ptyRelease(BtrcPTY session) {
	if (session == NULL) { return; }
	conptyStop(session);
	conptyClearLaunch(&session->state);
	free(session);
}

int ptyAppend(BtrcPTY session, const char *value, int environment) {
	return session ? conptyAppend(&session->state, value, environment) : 0;
}

int ptyStart(BtrcPTY session, const char *executable) {
	return session ? conptyStart(&session->state, session, executable) : 0;
}

static int conptySpawn(void *storage, uint16_t *appPath, uint16_t *cmdLine, uint16_t *envBlock) {
	BtrcPTY session = storage;
	HMODULE kernel32 = GetModuleHandleW(L"kernel32.dll");
	if (kernel32 == NULL) { return 0; }

	BtrcCreatePseudoConsoleFn createFn = NULL;
	BtrcResizePseudoConsoleFn resizeFn = NULL;
	BtrcClosePseudoConsoleFn closeFn = NULL;
	FARPROC pCreate = GetProcAddress(kernel32, "CreatePseudoConsole");
	FARPROC pResize = GetProcAddress(kernel32, "ResizePseudoConsole");
	FARPROC pClose = GetProcAddress(kernel32, "ClosePseudoConsole");
	if (pCreate == NULL || pResize == NULL || pClose == NULL) { return 0; }
	memcpy(&createFn, &pCreate, sizeof(createFn));
	memcpy(&resizeFn, &pResize, sizeof(resizeFn));
	memcpy(&closeFn, &pClose, sizeof(closeFn));

	HANDLE inRead = NULL, inWrite = NULL, outRead = NULL, outWrite = NULL;
	if (!CreatePipe(&inRead, &inWrite, NULL, 0) || !CreatePipe(&outRead, &outWrite, NULL, 0)) {
		if (inRead) { CloseHandle(inRead); }
		if (inWrite) { CloseHandle(inWrite); }
		if (outRead) { CloseHandle(outRead); }
		if (outWrite) { CloseHandle(outWrite); }
		return 0;
	}

	COORD initialSize;
	initialSize.X = 80;
	initialSize.Y = 24;
	BtrcHPCON console = NULL;
	HRESULT hr = createFn(initialSize, inRead, outWrite, 0, &console);
	CloseHandle(inRead);
	CloseHandle(outWrite);
	if (FAILED(hr) || console == NULL) {
		CloseHandle(inWrite);
		CloseHandle(outRead);
		return 0;
	}

	SIZE_T attrSize = 0;
	InitializeProcThreadAttributeList(NULL, 1, 0, &attrSize);
	LPPROC_THREAD_ATTRIBUTE_LIST attrs = (LPPROC_THREAD_ATTRIBUTE_LIST)malloc(attrSize);
	BOOL initialized = attrs != NULL && InitializeProcThreadAttributeList(attrs, 1, 0, &attrSize);
	if (!initialized ||
	    !UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, console, sizeof(console), NULL, NULL)) {
		if (initialized) DeleteProcThreadAttributeList(attrs);
		free(attrs);
		closeFn(console);
		CloseHandle(inWrite);
		CloseHandle(outRead);
		return 0;
	}

	STARTUPINFOEXW si;
	memset(&si, 0, sizeof(si));
	si.StartupInfo.cb = sizeof(si);
	si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
	si.lpAttributeList = attrs;

	PROCESS_INFORMATION pi;
	memset(&pi, 0, sizeof(pi));
	BOOL ok = CreateProcessW(
	    appPath,
	    cmdLine,
	    NULL,
	    NULL,
	    FALSE,
	    EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
	    envBlock,
	    NULL,
	    &si.StartupInfo,
	    &pi);

	DeleteProcThreadAttributeList(attrs);
	free(attrs);

	if (!ok) {
		closeFn(console);
		CloseHandle(inWrite);
		CloseHandle(outRead);
		return 0;
	}
	CloseHandle(pi.hThread);
	session->console = console;
	session->resizeFn = resizeFn;
	session->closeFn = closeFn;
	session->hProcess = pi.hProcess;
	session->hInputWrite = inWrite;
	session->hOutputRead = outRead;
	return 1;
}

static int conptyReadChunk(void *storage, char *bytes, int capacity) {
	BtrcPTY session = storage;
	DWORD available = 0;
	if (!PeekNamedPipe(session->hOutputRead, NULL, 0, NULL, &available, NULL)) return -1;
	if (!available) return 0;
	DWORD got = 0;
	if (!ReadFile(session->hOutputRead, bytes, (DWORD)capacity, &got, NULL) || !got) return -1;
	return (int)got;
}

int ptyRead(BtrcPTY session, int milliseconds) {
	if (!session || !session->hOutputRead) return -1;
	return conptyRead(&session->state, session, milliseconds);
}

const void *ptyOutput(BtrcPTY session) { return session ? session->state.output : NULL; }
int ptyOutputLength(BtrcPTY session) { return session ? session->state.outputLength : 0; }

static int conptyWriteChunk(void *storage, const char *bytes, int count) {
	BtrcPTY session = storage;
	DWORD written = 0;
	return WriteFile(session->hInputWrite, bytes, (DWORD)count, &written, NULL) ? (int)written : -1;
}

int ptyWrite(BtrcPTY session, const void *bytes, int length, int offset, int milliseconds) {
	(void)milliseconds;
	if (!session || !session->hInputWrite) return -1;
	return conptyWrite(session, bytes, length, offset);
}

int ptyEchoDisabled(BtrcPTY session) {
	(void)session;
	return 0;
}

int ptyWait(BtrcPTY session) {
	if (session == NULL) { return -1; }
	if (session->hProcess == NULL) { return session->state.status; }
	DWORD waited = WaitForSingleObject(session->hProcess, 0);
	if (waited == WAIT_TIMEOUT) { return -2; }
	if (waited != WAIT_OBJECT_0) { return -1; }
	DWORD code = 0;
	if (!GetExitCodeProcess(session->hProcess, &code)) { code = 1; }
	session->state.status = (int)code;
	CloseHandle(session->hProcess);
	session->hProcess = NULL;
	conptyStop(session);
	return session->state.status;
}

int ptyResize(BtrcPTY session, int columns, int rows) {
	if (session == NULL || session->console == NULL || session->resizeFn == NULL) {
		return 0;
	}
	COORD size;
	size.X = (SHORT)conptyDimension(columns);
	size.Y = (SHORT)conptyDimension(rows);
	if (!size.X || !size.Y) return 0;
	return SUCCEEDED(session->resizeFn(session->console, size)) ? 1 : 0;
}
