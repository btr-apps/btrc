/* Detached process start: a double fork on POSIX, CreateProcessW with
 * DETACHED_PROCESS on Windows. See DetachedSpawn.h for the contract. */

#if !defined(_WIN32) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif

#include "DetachedSpawn.h"

#include <stdlib.h>
#include <string.h>

static _Thread_local int detachedStage;
static _Thread_local int detachedError;

int btrcDetachedSpawnLastStage(void) { return detachedStage; }

int btrcDetachedSpawnLastError(void) { return detachedError; }

static int detachedFail(int stage, int error) {
	detachedStage = stage;
	detachedError = error;
	return 0;
}

/* Counts the entries of a packed list: one per NUL. */
static int packedCount(const char *packed, int length) {
	int count = 0;
	for (int index = 0; index < length; index++) {
		if (packed[index] == '\0') { count++; }
	}
	return count;
}

#if defined(_WIN32)

#include <windows.h>

#include <stdio.h>
#include <wchar.h>

static _Thread_local char detachedErrorText[256];

const char *btrcDetachedSpawnErrorText(int error) {
	DWORD written = FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, (DWORD)error, 0, detachedErrorText, (DWORD)sizeof(detachedErrorText), NULL);
	while (written > 0 && (detachedErrorText[written - 1] == '\n' || detachedErrorText[written - 1] == '\r' || detachedErrorText[written - 1] == '.')) { detachedErrorText[--written] = '\0'; }
	if (written == 0) { snprintf(detachedErrorText, sizeof(detachedErrorText), "Windows error %d", error); }
	return detachedErrorText;
}

static wchar_t *wideFrom(const char *text, int length) {
	int units = MultiByteToWideChar(CP_UTF8, 0, text, length, NULL, 0);
	if (units <= 0 && length != 0) { return NULL; }
	wchar_t *wide = (wchar_t *)malloc(((size_t)units + 1) * sizeof(wchar_t));
	if (wide == NULL) { return NULL; }
	if (units > 0) { MultiByteToWideChar(CP_UTF8, 0, text, length, wide, units); }
	wide[units] = L'\0';
	return wide;
}

typedef struct {
	wchar_t *text;
	size_t length;
	size_t capacity;
} WideBuffer;

static int wideAppend(WideBuffer *buffer, const wchar_t *text, size_t length) {
	if (buffer->length + length + 1 > buffer->capacity) {
		size_t capacity = buffer->capacity == 0 ? 256 : buffer->capacity;
		while (buffer->length + length + 1 > capacity) { capacity *= 2; }
		wchar_t *grown = (wchar_t *)realloc(buffer->text, capacity * sizeof(wchar_t));
		if (grown == NULL) { return 0; }
		buffer->text = grown;
		buffer->capacity = capacity;
	}
	memcpy(buffer->text + buffer->length, text, length * sizeof(wchar_t));
	buffer->length += length;
	buffer->text[buffer->length] = L'\0';
	return 1;
}

/* Quotes one argument the way CommandLineToArgvW and the C runtime read it. */
static int appendQuoted(WideBuffer *line, const wchar_t *argument) {
	if (line->length > 0 && !wideAppend(line, L" ", 1)) { return 0; }
	if (argument[0] != L'\0' && wcspbrk(argument, L" \t\n\v\"") == NULL) { return wideAppend(line, argument, wcslen(argument)); }
	if (!wideAppend(line, L"\"", 1)) { return 0; }
	for (const wchar_t *cursor = argument;; cursor++) {
		size_t backslashes = 0;
		while (*cursor == L'\\') { cursor++; backslashes++; }
		size_t repeat = *cursor == L'\0' ? backslashes * 2 : *cursor == L'"' ? backslashes * 2 + 1 : backslashes;
		for (size_t index = 0; index < repeat; index++) {
			if (!wideAppend(line, L"\\", 1)) { return 0; }
		}
		if (*cursor == L'\0') { break; }
		if (!wideAppend(line, cursor, 1)) { return 0; }
	}
	return wideAppend(line, L"\"", 1);
}

/* Whether `entry` (NAME=value) names `name`, ignoring case as Windows does. */
static int entryNames(const wchar_t *entry, const wchar_t *name, size_t nameLength) {
	const wchar_t *equals = wcschr(entry[0] == L'=' ? entry + 1 : entry, L'=');
	size_t length = equals == NULL ? wcslen(entry) : (size_t)(equals - entry);
	return length == nameLength && CompareStringOrdinal(entry, (int)length, name, (int)nameLength, TRUE) == CSTR_EQUAL;
}

static size_t entryNameLength(const wchar_t *entry) {
	const wchar_t *equals = wcschr(entry[0] == L'=' ? entry + 1 : entry, L'=');
	return equals == NULL ? wcslen(entry) : (size_t)(equals - entry);
}

/* The child's environment block: inherited entries less the unset and
 * overridden names, then the overrides. */
static wchar_t *environmentBlock(wchar_t **overrides, int overrideCount, wchar_t **unset, int unsetCount) {
	wchar_t *inherited = GetEnvironmentStringsW();
	if (inherited == NULL) { return NULL; }
	WideBuffer block = {NULL, 0, 0};
	int ok = 1;
	for (const wchar_t *entry = inherited; ok && *entry != L'\0'; entry += wcslen(entry) + 1) {
		size_t nameLength = entryNameLength(entry);
		int keep = 1;
		for (int index = 0; keep && index < unsetCount; index++) { keep = !entryNames(entry, unset[index], wcslen(unset[index])); }
		for (int index = 0; keep && index < overrideCount; index++) { keep = !entryNames(overrides[index], entry, nameLength); }
		if (keep) { ok = wideAppend(&block, entry, wcslen(entry) + 1); }
	}
	for (int index = 0; ok && index < overrideCount; index++) { ok = wideAppend(&block, overrides[index], wcslen(overrides[index]) + 1); }
	FreeEnvironmentStringsW(inherited);
	if (ok) { ok = wideAppend(&block, L"\0", 1); }
	if (!ok) {
		free(block.text);
		return NULL;
	}
	return block.text;
}

static wchar_t **wideList(const char *packed, int length, int *countOut) {
	int count = packedCount(packed, length);
	wchar_t **list = (wchar_t **)calloc((size_t)count + 1, sizeof(wchar_t *));
	if (list == NULL) { return NULL; }
	int offset = 0;
	for (int index = 0; index < count; index++) {
		int entryLength = (int)strlen(packed + offset);
		list[index] = wideFrom(packed + offset, entryLength);
		if (list[index] == NULL) {
			for (int freed = 0; freed < index; freed++) { free(list[freed]); }
			free(list);
			return NULL;
		}
		offset += entryLength + 1;
	}
	*countOut = count;
	return list;
}

static void wideListFree(wchar_t **list, int count) {
	if (list == NULL) { return; }
	for (int index = 0; index < count; index++) { free(list[index]); }
	free(list);
}

static HANDLE openStream(const char *path) {
	SECURITY_ATTRIBUTES inherit = {sizeof(SECURITY_ATTRIBUTES), NULL, TRUE};
	wchar_t *wide = wideFrom(path[0] == '\0' ? "NUL" : path, -1);
	if (wide == NULL) {
		SetLastError(ERROR_NOT_ENOUGH_MEMORY);
		return INVALID_HANDLE_VALUE;
	}
	HANDLE stream = CreateFileW(wide, FILE_APPEND_DATA | SYNCHRONIZE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, &inherit, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
	DWORD saved = GetLastError();
	free(wide);
	if (stream == INVALID_HANDLE_VALUE) { SetLastError(saved); }
	return stream;
}

int btrcDetachedSpawn(const char *path, const char *arguments, int argumentsLength, const char *overrides, int overridesLength, const char *unset, int unsetLength, const char *directory, const char *outputPath, const char *errorPath) {
	detachedStage = BTRC_DETACHED_STAGE_NONE;
	detachedError = 0;
	int argumentCount = 0;
	int overrideCount = 0;
	int unsetCount = 0;
	wchar_t **argumentList = wideList(arguments, argumentsLength, &argumentCount);
	wchar_t **overrideList = wideList(overrides, overridesLength, &overrideCount);
	wchar_t **unsetList = wideList(unset, unsetLength, &unsetCount);
	wchar_t *application = wideFrom(path, -1);
	wchar_t *workingDirectory = directory[0] == '\0' ? NULL : wideFrom(directory, -1);
	WideBuffer line = {NULL, 0, 0};
	int ok = argumentList != NULL && overrideList != NULL && unsetList != NULL && application != NULL && (directory[0] == '\0' || workingDirectory != NULL);
	for (int index = 0; ok && index < argumentCount; index++) { ok = appendQuoted(&line, argumentList[index]); }
	wchar_t *environment = ok ? environmentBlock(overrideList, overrideCount, unsetList, unsetCount) : NULL;
	HANDLE input = INVALID_HANDLE_VALUE;
	HANDLE output = INVALID_HANDLE_VALUE;
	HANDLE error = INVALID_HANDLE_VALUE;
	LPPROC_THREAD_ATTRIBUTE_LIST attributes = NULL;
	int pid = 0;
	if (!ok || environment == NULL || line.text == NULL) {
		detachedFail(BTRC_DETACHED_STAGE_ARGUMENTS, ERROR_NOT_ENOUGH_MEMORY);
		goto done;
	}
	if (workingDirectory != NULL) {
		DWORD kind = GetFileAttributesW(workingDirectory);
		if (kind == INVALID_FILE_ATTRIBUTES || (kind & FILE_ATTRIBUTE_DIRECTORY) == 0) {
			detachedFail(BTRC_DETACHED_STAGE_DIRECTORY, kind == INVALID_FILE_ATTRIBUTES ? (int)GetLastError() : ERROR_DIRECTORY);
			goto done;
		}
	}
	SECURITY_ATTRIBUTES inherit = {sizeof(SECURITY_ATTRIBUTES), NULL, TRUE};
	input = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &inherit, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	if (input == INVALID_HANDLE_VALUE) {
		detachedFail(BTRC_DETACHED_STAGE_START, (int)GetLastError());
		goto done;
	}
	output = openStream(outputPath);
	if (output == INVALID_HANDLE_VALUE) {
		detachedFail(BTRC_DETACHED_STAGE_OUTPUT, (int)GetLastError());
		goto done;
	}
	if (strcmp(outputPath, errorPath) == 0) {
		error = output;
	} else {
		error = openStream(errorPath);
		if (error == INVALID_HANDLE_VALUE) {
			detachedFail(BTRC_DETACHED_STAGE_ERROR, (int)GetLastError());
			goto done;
		}
	}
	/* Only these handles reach the child, whatever else is inheritable. */
	HANDLE inherited[3] = {input, output, error};
	DWORD inheritedCount = error == output ? 2 : 3;
	SIZE_T attributeBytes = 0;
	InitializeProcThreadAttributeList(NULL, 1, 0, &attributeBytes);
	attributes = (LPPROC_THREAD_ATTRIBUTE_LIST)malloc(attributeBytes);
	if (attributes == NULL) {
		detachedFail(BTRC_DETACHED_STAGE_START, ERROR_NOT_ENOUGH_MEMORY);
		goto done;
	}
	if (!InitializeProcThreadAttributeList(attributes, 1, 0, &attributeBytes)) {
		detachedFail(BTRC_DETACHED_STAGE_START, (int)GetLastError());
		free(attributes);
		attributes = NULL;
		goto done;
	}
	if (!UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherited, inheritedCount * sizeof(HANDLE), NULL, NULL)) {
		detachedFail(BTRC_DETACHED_STAGE_START, (int)GetLastError());
		goto done;
	}
	STARTUPINFOEXW startup;
	memset(&startup, 0, sizeof(startup));
	startup.StartupInfo.cb = sizeof(startup);
	startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
	startup.StartupInfo.hStdInput = input;
	startup.StartupInfo.hStdOutput = output;
	startup.StartupInfo.hStdError = error;
	startup.lpAttributeList = attributes;
	DWORD flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT;
	PROCESS_INFORMATION started;
	/* A job that kills its processes when it closes would take the child with
	 * the parent, so leave it when the job allows; otherwise start inside it. */
	BOOL created = CreateProcessW(application, line.text, NULL, NULL, TRUE, flags | CREATE_BREAKAWAY_FROM_JOB, environment, workingDirectory, &startup.StartupInfo, &started);
	if (!created && GetLastError() == ERROR_ACCESS_DENIED) { created = CreateProcessW(application, line.text, NULL, NULL, TRUE, flags, environment, workingDirectory, &startup.StartupInfo, &started); }
	if (!created) {
		detachedFail(BTRC_DETACHED_STAGE_EXECUTE, (int)GetLastError());
		goto done;
	}
	CloseHandle(started.hThread);
	CloseHandle(started.hProcess);
	pid = (int)started.dwProcessId;
done:
	if (attributes != NULL) {
		DeleteProcThreadAttributeList(attributes);
		free(attributes);
	}
	if (error != INVALID_HANDLE_VALUE && error != output) { CloseHandle(error); }
	if (output != INVALID_HANDLE_VALUE) { CloseHandle(output); }
	if (input != INVALID_HANDLE_VALUE) { CloseHandle(input); }
	free(environment);
	free(line.text);
	free(workingDirectory);
	free(application);
	wideListFree(unsetList, unsetCount);
	wideListFree(overrideList, overrideCount);
	wideListFree(argumentList, argumentCount);
	return pid;
}

#else

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/syscall.h>
#endif
#if defined(__APPLE__)
#include <TargetConditionals.h>
#if TARGET_OS_OSX
#define DETACHED_LISTS_DESCRIPTORS 1
#include <libproc.h>
#endif
#endif
#include <pthread.h>

const char *btrcDetachedSpawnErrorText(int error) { return strerror(error); }

/* One record on the report pipe: the intermediate child's grandchild pid
 * (stage 0), or a stage and errno from either child. Eight bytes, so each
 * write is atomic. */
typedef struct {
	int stage;
	int value;
} DetachedReport;

/* Points into the packed text; the text stays alive until the call returns. */
static char **pointerList(const char *packed, int length) {
	int count = packedCount(packed, length);
	char **list = (char **)calloc((size_t)count + 1, sizeof(char *));
	if (list == NULL) { return NULL; }
	int offset = 0;
	for (int index = 0; index < count; index++) {
		list[index] = (char *)(packed + offset);
		offset += (int)strlen(packed + offset) + 1;
	}
	return list;
}

static size_t nameLength(const char *entry) {
	const char *equals = strchr(entry, '=');
	return equals == NULL ? strlen(entry) : (size_t)(equals - entry);
}

static char **childEnvironment(char **overrides, char **unset) {
	extern char **environ;
	size_t inherited = 0;
	size_t added = 0;
	while (environ != NULL && environ[inherited] != NULL) { inherited++; }
	while (overrides[added] != NULL) { added++; }
	char **list = (char **)calloc(inherited + added + 1, sizeof(char *));
	if (list == NULL) { return NULL; }
	size_t count = 0;
	for (size_t index = 0; index < inherited; index++) {
		const char *entry = environ[index];
		size_t length = nameLength(entry);
		int keep = 1;
		for (size_t other = 0; keep && unset[other] != NULL; other++) { keep = !(strlen(unset[other]) == length && strncmp(unset[other], entry, length) == 0); }
		for (size_t other = 0; keep && overrides[other] != NULL; other++) { keep = !(nameLength(overrides[other]) == length && strncmp(overrides[other], entry, length) == 0); }
		if (keep) { list[count++] = (char *)entry; }
	}
	for (size_t index = 0; index < added; index++) { list[count++] = overrides[index]; }
	return list;
}

/* Moves a descriptor to 3 or above, close-on-exec, so a parent with a closed
 * standard stream cannot have it overwritten by dup2 in the child. */
static int aboveStandard(int descriptor) {
	if (descriptor < 0 || descriptor > 2) { return descriptor; }
	int moved = fcntl(descriptor, F_DUPFD_CLOEXEC, 3);
	int saved = errno;
	close(descriptor);
	errno = saved;
	return moved;
}

static int openStream(const char *path) {
	if (path[0] == '\0') { return aboveStandard(open("/dev/null", O_WRONLY | O_CLOEXEC)); }
	return aboveStandard(open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600));
}

static int reportPipe(int descriptors[2]) {
#if defined(__linux__)
	if (pipe2(descriptors, O_CLOEXEC) != 0) { return -1; }
#else
	if (pipe(descriptors) != 0) { return -1; }
	/* A leaked writer would make the caller wait until the program exits. */
	if (fcntl(descriptors[0], F_SETFD, FD_CLOEXEC) < 0 || fcntl(descriptors[1], F_SETFD, FD_CLOEXEC) < 0) { return -1; }
#endif
	descriptors[0] = aboveStandard(descriptors[0]);
	if (descriptors[0] < 0) { return -1; }
	descriptors[1] = aboveStandard(descriptors[1]);
	return descriptors[1] < 0 ? -1 : 0;
}

static void report(int descriptor, int stage, int value) {
	DetachedReport record = {stage, value};
	ssize_t written;
	do { written = write(descriptor, &record, sizeof(record)); } while (written < 0 && errno == EINTR);
}

/* Closes every descriptor from 3 up except `keep`, which is close-on-exec
 * and closes itself when the program starts. Runs between fork and exec, so
 * it only makes system calls; `listed` is a buffer the parent allocated. */
static void closeInherited(int keep, void *listed, int listedBytes, int bound) {
#if defined(__linux__) && defined(SYS_close_range)
	(void)listed;
	(void)listedBytes;
	if (keep > 3 && syscall(SYS_close_range, 3u, (unsigned)keep - 1u, 0u) != 0) {
		for (int descriptor = 3; descriptor < keep; descriptor++) { close(descriptor); }
	}
	if (syscall(SYS_close_range, (unsigned)keep + 1u, ~0u, 0u) == 0) { return; }
	for (int descriptor = keep + 1; descriptor < bound; descriptor++) { close(descriptor); }
#elif defined(DETACHED_LISTS_DESCRIPTORS)
	int bytes = listed == NULL ? 0 : proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, listed, listedBytes);
	if (bytes > 0 && bytes < listedBytes) {
		struct proc_fdinfo *descriptors = (struct proc_fdinfo *)listed;
		int count = bytes / (int)sizeof(struct proc_fdinfo);
		for (int index = 0; index < count; index++) {
			if (descriptors[index].proc_fd > 2 && descriptors[index].proc_fd != keep) { close(descriptors[index].proc_fd); }
		}
		return;
	}
	for (int descriptor = 3; descriptor < bound; descriptor++) {
		if (descriptor != keep) { close(descriptor); }
	}
#else
	(void)listed;
	(void)listedBytes;
	for (int descriptor = 3; descriptor < bound; descriptor++) {
		if (descriptor != keep) { close(descriptor); }
	}
#endif
}

static int descriptorBound(void) {
	struct rlimit limit;
	if (getrlimit(RLIMIT_NOFILE, &limit) != 0 || limit.rlim_cur == RLIM_INFINITY || limit.rlim_cur > (rlim_t)1048576) { return 1048576; }
	return limit.rlim_cur < (rlim_t)3 ? 3 : (int)limit.rlim_cur;
}

/* The grandchild: standard streams, directory, signals, descriptors, then
 * the program. Every step is a system call. */
static void runProgram(int reportWrite, int input, int output, int error, const char *directory, const char *path, char **arguments, char **environment, void *listed, int listedBytes, int bound) {
	if (dup2(input, 0) < 0 || dup2(output, 1) < 0 || dup2(error, 2) < 0) {
		report(reportWrite, BTRC_DETACHED_STAGE_START, errno);
		_exit(127);
	}
	if (directory[0] != '\0' && chdir(directory) != 0) {
		report(reportWrite, BTRC_DETACHED_STAGE_DIRECTORY, errno);
		_exit(127);
	}
	struct sigaction standard;
	memset(&standard, 0, sizeof(standard));
	standard.sa_handler = SIG_DFL;
	sigemptyset(&standard.sa_mask);
	for (int number = 1; number < NSIG; number++) { sigaction(number, &standard, NULL); }
	sigset_t none;
	sigemptyset(&none);
	sigprocmask(SIG_SETMASK, &none, NULL);
	closeInherited(reportWrite, listed, listedBytes, bound);
	execve(path, arguments, environment);
	report(reportWrite, BTRC_DETACHED_STAGE_EXECUTE, errno);
	_exit(127);
}

int btrcDetachedSpawn(const char *path, const char *arguments, int argumentsLength, const char *overrides, int overridesLength, const char *unset, int unsetLength, const char *directory, const char *outputPath, const char *errorPath) {
	detachedStage = BTRC_DETACHED_STAGE_NONE;
	detachedError = 0;
	char **argumentList = pointerList(arguments, argumentsLength);
	char **overrideList = pointerList(overrides, overridesLength);
	char **unsetList = pointerList(unset, unsetLength);
	char **environment = argumentList != NULL && overrideList != NULL && unsetList != NULL ? childEnvironment(overrideList, unsetList) : NULL;
	int input = -1;
	int output = -1;
	int error = -1;
	int reports[2] = {-1, -1};
	void *listed = NULL;
	int listedBytes = 0;
	int pid = 0;
#if defined(__APPLE__) && TARGET_OS_IPHONE
	detachedFail(BTRC_DETACHED_STAGE_START, ENOTSUP);
	goto done;
#endif
	if (environment == NULL || argumentList[0] == NULL) {
		detachedFail(BTRC_DETACHED_STAGE_ARGUMENTS, environment == NULL ? ENOMEM : EINVAL);
		goto done;
	}
	input = aboveStandard(open("/dev/null", O_RDONLY | O_CLOEXEC));
	if (input < 0) {
		detachedFail(BTRC_DETACHED_STAGE_START, errno);
		goto done;
	}
	output = openStream(outputPath);
	if (output < 0) {
		detachedFail(BTRC_DETACHED_STAGE_OUTPUT, errno);
		goto done;
	}
	if (strcmp(outputPath, errorPath) == 0) {
		error = output;
	} else {
		error = openStream(errorPath);
		if (error < 0) {
			detachedFail(BTRC_DETACHED_STAGE_ERROR, errno);
			goto done;
		}
	}
	if (reportPipe(reports) != 0) {
		detachedFail(BTRC_DETACHED_STAGE_START, errno);
		goto done;
	}
#if defined(DETACHED_LISTS_DESCRIPTORS)
	/* Room for the descriptor list the grandchild reads before it closes them;
	 * descriptors opened meanwhile by other threads fit in the slack. */
	int needed = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, NULL, 0);
	if (needed > 0) {
		listedBytes = needed * 2 + 64 * (int)sizeof(struct proc_fdinfo);
		listed = malloc((size_t)listedBytes);
		if (listed == NULL) { listedBytes = 0; }
	}
#endif
	int bound = descriptorBound();
	/* No handler may run in a child that shares this process's memory. */
	sigset_t all;
	sigset_t previous;
	sigfillset(&all);
	pthread_sigmask(SIG_SETMASK, &all, &previous);
	pid_t intermediate = fork();
	if (intermediate == 0) {
		close(reports[0]);
		if (setsid() < 0) {
			report(reports[1], BTRC_DETACHED_STAGE_START, errno);
			_exit(127);
		}
		pid_t program = fork();
		if (program == 0) { runProgram(reports[1], input, output, error, directory, path, argumentList, environment, listed, listedBytes, bound); }
		if (program < 0) {
			report(reports[1], BTRC_DETACHED_STAGE_START, errno);
		} else {
			report(reports[1], BTRC_DETACHED_STAGE_NONE, (int)program);
		}
		_exit(0);
	}
	int forkError = errno;
	pthread_sigmask(SIG_SETMASK, &previous, NULL);
	close(reports[1]);
	reports[1] = -1;
	if (intermediate < 0) {
		detachedFail(BTRC_DETACHED_STAGE_START, forkError);
		goto done;
	}
	/* The intermediate child exits at once; a SIGCHLD set to SIG_IGN reaps it
	 * already and waitpid reports ECHILD. */
	while (waitpid(intermediate, NULL, 0) < 0 && errno == EINTR) {}
	/* Reports arrive until the program starts, when the pipe's last write end
	 * closes on exec, or until both children have exited. */
	int program = 0;
	int failedStage = BTRC_DETACHED_STAGE_NONE;
	int failedError = 0;
	for (;;) {
		DetachedReport record;
		ssize_t got = read(reports[0], &record, sizeof(record));
		if (got < 0 && errno == EINTR) { continue; }
		if (got != (ssize_t)sizeof(record)) { break; }
		if (record.stage == BTRC_DETACHED_STAGE_NONE) {
			program = record.value;
		} else if (failedStage == BTRC_DETACHED_STAGE_NONE) {
			failedStage = record.stage;
			failedError = record.value;
		}
	}
	if (failedStage != BTRC_DETACHED_STAGE_NONE) {
		/* A failed program has exited; reap it if this process is its
		 * subreaper, else waitpid reports ECHILD at once. */
		if (program > 0) {
			while (waitpid((pid_t)program, NULL, 0) < 0 && errno == EINTR) {}
		}
		detachedFail(failedStage, failedError);
		goto done;
	}
	if (program <= 0) {
		detachedFail(BTRC_DETACHED_STAGE_START, ECHILD);
		goto done;
	}
	pid = program;
done:
	if (reports[0] >= 0) { close(reports[0]); }
	if (reports[1] >= 0) { close(reports[1]); }
	if (error >= 0 && error != output) { close(error); }
	if (output >= 0) { close(output); }
	if (input >= 0) { close(input); }
	free(listed);
	free(environment);
	free(unsetList);
	free(overrideList);
	free(argumentList);
	return pid;
}

#endif
