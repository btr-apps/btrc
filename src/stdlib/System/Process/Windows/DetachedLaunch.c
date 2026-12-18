/* btrc-native-justification: abi - builds the command line and UTF-16 environment
 * block with the runtime's shared Windows launch policy from char* tables (gap G3)
 * and hands CreateProcessW a handle-list attribute, an opaque self-sized record
 * no projection can hold. See DetachedLaunch.h. */

#include "DetachedLaunch.h"

#include <stdlib.h>
#include <string.h>

/* The same UTF-8 decoder, argv quoting and environment ordering as foreground
 * and piped Windows processes. */
#include "../../../../runtime/windows-win32/windows_utf.h"
static inline int wos_ordinal(const unsigned short *left, size_t leftLength,
		const unsigned short *right, size_t rightLength, int ignoreCase) {
	if (leftLength > INT_MAX || rightLength > INT_MAX) { return 2; }
	int order = CompareStringOrdinal(left, (int)leftLength, right, (int)rightLength, ignoreCase);
	return order == 0 ? 2 : order - CSTR_EQUAL;
}
#define windows_utf8_next btrc_windows_utf8_next
#include "../../../../runtime/windows-win32/WindowsPolicy.generated.h"
#undef windows_utf8_next

struct BtrcDetachedPlanStorage {
	unsigned short *command;
	unsigned short *block;
	DWORD error;
};

/* Pointers into the packed bytes, which must end with NUL. */
static char **detachedTable(const void *packed, size_t length, size_t *count) {
	const char *bytes = packed;
	*count = 0;
	for (size_t i = 0; i < length; i++) { *count += bytes[i] == 0; }
	char **entries = calloc(*count + 1, sizeof(char *));
	if (entries == NULL) { return NULL; }
	size_t slot = 0, start = 0;
	for (size_t i = 0; i < length && slot < *count; i++) {
		if (bytes[i] == 0) {
			entries[slot++] = (char *)(bytes + start);
			start = i + 1;
		}
	}
	return entries;
}

static DWORD detachedPrepare(BtrcDetachedPlan plan, const void *arguments, size_t argumentsLength,
		const void *overrides, size_t overridesLength, const void *unset, size_t unsetLength) {
	size_t argumentCount, overrideCount, unsetCount;
	char **argv = detachedTable(arguments, argumentsLength, &argumentCount);
	char **edits = detachedTable(overrides, overridesLength, &overrideCount);
	char **removed = detachedTable(unset, unsetLength, &unsetCount);
	DWORD error = 0;
	size_t units = 0;
	if (argv == NULL || edits == NULL || removed == NULL) {
		error = ERROR_NOT_ENOUGH_MEMORY;
	} else if (argumentCount == 0 || wos_quote(argv, argumentCount, NULL, 0, &units, 32767) > 0) {
		error = ERROR_INVALID_PARAMETER;
	} else if ((plan->command = calloc(units, sizeof(unsigned short))) == NULL) {
		error = ERROR_NOT_ENOUGH_MEMORY;
	} else if (wos_quote(argv, argumentCount, plan->command, units, &units, 32767) != 0) {
		error = ERROR_INVALID_PARAMETER;
	} else {
		unsigned short *inherited = GetEnvironmentStringsW();
		if (inherited == NULL) {
			error = GetLastError();
		} else {
			BtrcWindowsEnvironment environment = {0};
			int reason = wos_build_environment(inherited, edits, overrideCount, removed, unsetCount, L"PATH", &environment);
			FreeEnvironmentStringsW(inherited);
			if (reason == 0) { plan->block = environment.block; }
			else { error = reason < 0 ? ERROR_NOT_ENOUGH_MEMORY : ERROR_INVALID_PARAMETER; }
		}
	}
	free(removed);
	free(edits);
	free(argv);
	return error;
}

BtrcDetachedPlan btrcDetachedPlanCreate(const void *arguments, size_t argumentsLength, const void *overrides,
		size_t overridesLength, const void *unset, size_t unsetLength) {
	BtrcDetachedPlan plan = calloc(1, sizeof(*plan));
	if (plan == NULL) { return NULL; }
	plan->error = detachedPrepare(plan, arguments, argumentsLength, overrides, overridesLength, unset, unsetLength);
	return plan;
}

void btrcDetachedPlanRelease(BtrcDetachedPlan plan) {
	if (plan == NULL) { return; }
	free(plan->block);
	free(plan->command);
	free(plan);
}

DWORD btrcDetachedPlanError(BtrcDetachedPlan plan) { return plan->error; }

/* The allow-list stays live until the attribute list is deleted. A shared log
 * file contributes exactly one inheritable handle. */
DWORD btrcDetachedPlanStart(BtrcDetachedPlan plan, LPCWSTR image, LPCWSTR directory, HANDLE input, HANDLE output,
		HANDLE error, BOOL breakaway, DWORD *processId, int *stage) {
	*processId = 0;
	*stage = 4;
	if (plan->error != 0) { return plan->error; }
	HANDLE streams[3] = {input, output, error};
	SIZE_T count = error == output ? 2 : 3;
	SIZE_T bytes = 0;
	InitializeProcThreadAttributeList(NULL, 1, 0, &bytes);
	LPPROC_THREAD_ATTRIBUTE_LIST attributes = malloc(bytes);
	if (attributes == NULL) { return ERROR_NOT_ENOUGH_MEMORY; }
	if (!InitializeProcThreadAttributeList(attributes, 1, 0, &bytes)) {
		DWORD failure = GetLastError();
		free(attributes);
		return failure;
	}
	DWORD failure = 0;
	if (!UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, streams, count * sizeof(HANDLE),
			NULL, NULL)) {
		failure = GetLastError();
	} else {
		STARTUPINFOEXW startup = {0};
		startup.StartupInfo.cb = sizeof(startup);
		startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
		startup.StartupInfo.hStdInput = input;
		startup.StartupInfo.hStdOutput = output;
		startup.StartupInfo.hStdError = error;
		startup.lpAttributeList = attributes;
		DWORD flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_UNICODE_ENVIRONMENT |
			EXTENDED_STARTUPINFO_PRESENT | (breakaway ? CREATE_BREAKAWAY_FROM_JOB : 0);
		PROCESS_INFORMATION started;
		if (!CreateProcessW(image, plan->command, NULL, NULL, TRUE, flags, plan->block,
				directory != NULL && directory[0] != 0 ? directory : NULL, &startup.StartupInfo, &started)) {
			failure = GetLastError();
			*stage = 5;
		} else {
			CloseHandle(started.hThread);
			CloseHandle(started.hProcess);
			*processId = started.dwProcessId;
			*stage = 0;
		}
	}
	DeleteProcThreadAttributeList(attributes);
	free(attributes);
	return failure;
}
