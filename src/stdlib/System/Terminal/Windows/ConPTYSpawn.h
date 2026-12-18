/* btrc-native-justification: abi - starts a child on a pseudoconsole through a
 * PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE attribute list, an opaque self-sized record,
 * with a UTF-16 environment block (gap G3); no projection holds either. */
#ifndef BTRC_TERMINAL_WINDOWS_CONPTY_SPAWN_H
#define BTRC_TERMINAL_WINDOWS_CONPTY_SPAWN_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#ifndef PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE
#define PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE 0x00020016u
#endif

/* Starts `path` on `console` with a private copy of `command`, which
 * CreateProcessW may modify, and the packed UTF-8 environment (each entry
 * followed by one NUL) as one UTF-16 block. Returns 0 with the process handle
 * in *process, or a Windows error. The thread handle is closed. */
static inline DWORD btrcConptySpawn(HPCON console, LPCWSTR path, LPCWSTR command, const void *environment,
		size_t environmentBytes, HANDLE *process) {
	*process = NULL;
	if (environmentBytes > (size_t)INT_MAX - 2) { return ERROR_INVALID_PARAMETER; }
	/* An empty environment is two NULs; otherwise the block ends with one more. */
	char *utf8 = calloc(environmentBytes + 2, 1);
	if (utf8 == NULL) { return ERROR_NOT_ENOUGH_MEMORY; }
	if (environmentBytes > 0) { memcpy(utf8, environment, environmentBytes); }
	int units = (int)environmentBytes + (environmentBytes == 0 ? 2 : 1);
	int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, units, NULL, 0);
	WCHAR *block = needed > 0 ? calloc((size_t)needed, sizeof(WCHAR)) : NULL;
	size_t commandUnits = wcslen(command) + 1;
	WCHAR *line = calloc(commandUnits, sizeof(WCHAR));
	DWORD failure = 0;
	SIZE_T attributeBytes = 0;
	LPPROC_THREAD_ATTRIBUTE_LIST attributes = NULL;
	BOOL initialized = FALSE;
	if (needed <= 0) {
		failure = GetLastError();
	} else if (block == NULL || line == NULL) {
		failure = ERROR_NOT_ENOUGH_MEMORY;
	} else if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, units, block, needed) != needed) {
		failure = GetLastError();
	} else {
		memcpy(line, command, commandUnits * sizeof(WCHAR));
		InitializeProcThreadAttributeList(NULL, 1, 0, &attributeBytes);
		attributes = malloc(attributeBytes);
		initialized = attributes != NULL && InitializeProcThreadAttributeList(attributes, 1, 0, &attributeBytes);
		if (!initialized ||
		    !UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, console, sizeof(console), NULL, NULL)) {
			failure = attributes == NULL ? ERROR_NOT_ENOUGH_MEMORY : GetLastError();
		} else {
			STARTUPINFOEXW startup;
			memset(&startup, 0, sizeof(startup));
			startup.StartupInfo.cb = sizeof(startup);
			startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
			startup.lpAttributeList = attributes;
			PROCESS_INFORMATION started;
			memset(&started, 0, sizeof(started));
			if (!CreateProcessW(path, line, NULL, NULL, FALSE, EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
					block, NULL, &startup.StartupInfo, &started)) {
				failure = GetLastError();
			} else {
				CloseHandle(started.hThread);
				*process = started.hProcess;
			}
		}
	}
	if (initialized) { DeleteProcThreadAttributeList(attributes); }
	free(attributes);
	free(line);
	free(block);
	free(utf8);
	return failure;
}

#endif
