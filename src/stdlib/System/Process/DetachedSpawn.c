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

#include "DetachedSpawnPolicy.generated.h"

_Static_assert((int)DETACHED_NONE == BTRC_DETACHED_STAGE_NONE && (int)DETACHED_OUTPUT == BTRC_DETACHED_STAGE_OUTPUT &&
	(int)DETACHED_ERROR == BTRC_DETACHED_STAGE_ERROR && (int)DETACHED_DIRECTORY == BTRC_DETACHED_STAGE_DIRECTORY &&
	(int)DETACHED_START == BTRC_DETACHED_STAGE_START && (int)DETACHED_EXECUTE == BTRC_DETACHED_STAGE_EXECUTE &&
	(int)DETACHED_ARGUMENTS == BTRC_DETACHED_STAGE_ARGUMENTS, "detached spawn error ABI");

static _Thread_local int detachedStage;
static _Thread_local int detachedError;

int btrcDetachedSpawnLastStage(void) { return detachedStage; }

int btrcDetachedSpawnLastError(void) { return detachedError; }

static int detachedFail(int stage, int error) {
	detachedStage = stage;
	detachedError = error;
	return 0;
}

#if defined(_WIN32)

#include <windows.h>

#include <stdio.h>
#include <wchar.h>

/* Use the same UTF-8 decoder, argv quoting and environment ordering as
 * foreground and piped Windows processes. */
#include "../../../runtime/windows-win32/windows_utf.h"
static inline int wos_ordinal(const unsigned short *left, size_t leftLength,
		const unsigned short *right, size_t rightLength, int ignoreCase) {
	if (leftLength > INT_MAX || rightLength > INT_MAX) { return 2; }
	int order = CompareStringOrdinal(left, (int)leftLength, right, (int)rightLength, ignoreCase);
	return order == 0 ? 2 : order - CSTR_EQUAL;
}
#define windows_utf8_next btrc_windows_utf8_next
#include "../../../runtime/windows-win32/WindowsPolicy.generated.h"
#undef windows_utf8_next

#include "DetachedWindowsPolicy.generated.h"

static _Thread_local char detachedErrorText[256];

const char *btrcDetachedSpawnErrorText(int error) {
	DWORD written = FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, (DWORD)error, 0, detachedErrorText, (DWORD)sizeof(detachedErrorText), NULL);
	if (!detachedTrim(detachedErrorText, written)) { snprintf(detachedErrorText, sizeof(detachedErrorText), "Windows error %d", error); }
	return detachedErrorText;
}

static int detachedArgumentError(int memory) {
	return detachedFail(DETACHED_ARGUMENTS, memory ? ERROR_NOT_ENOUGH_MEMORY : ERROR_INVALID_PARAMETER);
}

static int detachedNoMemory(void) { return ERROR_NOT_ENOUGH_MEMORY; }
static bool detachedJobDenied(int error) { return error == ERROR_ACCESS_DENIED; }

static int detachedBuildEnvironment(unsigned short *inherited, DetachedLaunch *launch) {
	BtrcWindowsEnvironment environment = {0};
	int reason = wos_build_environment(inherited, launch->overrides, launch->overrideCount,
		launch->unset, launch->unsetCount, L"PATH", &environment);
	if (reason == 0) { launch->block = environment.block; }
	return reason;
}

static int detachedCheckDirectory(const unsigned short *directory) {
	DWORD kind = GetFileAttributesW(directory);
	if (kind == INVALID_FILE_ATTRIBUTES) { return (int)GetLastError(); }
	return kind & FILE_ATTRIBUTE_DIRECTORY ? 0 : ERROR_DIRECTORY;
}

static uintptr_t detachedOpen(const char *path, int input) {
	SECURITY_ATTRIBUTES inherit = {sizeof(SECURITY_ATTRIBUTES), NULL, TRUE};
	wchar_t *wide = NULL;
	if (path[0] && wos_widen(path, &wide) != 0) {
		SetLastError(ERROR_NOT_ENOUGH_MEMORY);
		return 0;
	}
	HANDLE stream = CreateFileW(wide ? wide : L"NUL", input ? GENERIC_READ : FILE_APPEND_DATA | SYNCHRONIZE,
		FILE_SHARE_READ | FILE_SHARE_WRITE | (input ? 0 : FILE_SHARE_DELETE), &inherit,
		input ? OPEN_EXISTING : OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
	DWORD saved = GetLastError();
	free(wide);
	if (stream != INVALID_HANDLE_VALUE) { return (uintptr_t)stream; }
	SetLastError(saved);
	return 0;
}

static int detachedStreamError(void) { return (int)GetLastError(); }
static void detachedClose(uintptr_t stream) { CloseHandle((HANDLE)stream); }

static size_t detachedAttributeBytes(void) {
	SIZE_T bytes = 0;
	InitializeProcThreadAttributeList(NULL, 1, 0, &bytes);
	return bytes;
}

static bool detachedInitialize(void *attributes, size_t bytes) {
	return InitializeProcThreadAttributeList(attributes, 1, 0, &bytes) != 0;
}

static bool detachedAttach(void *attributes, uintptr_t *streams, size_t count) {
	_Static_assert(sizeof(uintptr_t) == sizeof(HANDLE), "inherited handle representation");
	return UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, streams,
		count * sizeof(HANDLE), NULL, NULL) != 0;
}

static void detachedDelete(void *attributes) { DeleteProcThreadAttributeList(attributes); }

static bool detachedCreate(DetachedLaunch *launch, void *attributes, bool breakaway, int *pid) {
	STARTUPINFOEXW startup = {0};
	startup.StartupInfo.cb = sizeof(startup);
	startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
	startup.StartupInfo.hStdInput = (HANDLE)launch->input;
	startup.StartupInfo.hStdOutput = (HANDLE)launch->output;
	startup.StartupInfo.hStdError = (HANDLE)launch->error;
	startup.lpAttributeList = attributes;
	DWORD flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT;
	PROCESS_INFORMATION started;
	if (!CreateProcessW(launch->image, launch->command, NULL, NULL, TRUE, flags | (breakaway ? CREATE_BREAKAWAY_FROM_JOB : 0),
			launch->block, launch->workingDirectory, &startup.StartupInfo, &started)) {
		return false;
	}
	CloseHandle(started.hThread);
	CloseHandle(started.hProcess);
	*pid = (int)started.dwProcessId;
	return true;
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

static int detachedArgumentError(int memory) {
	return detachedFail(DETACHED_ARGUMENTS, memory ? ENOMEM : EINVAL);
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

static uintptr_t detachedOpen(const char *path, int input) {
	int fd = path[0] ? open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600)
		: open("/dev/null", (input ? O_RDONLY : O_WRONLY) | O_CLOEXEC);
	fd = aboveStandard(fd);
	return fd < 0 ? 0 : (uintptr_t)fd;
}

static int detachedStreamError(void) { return errno; }
static void detachedClose(uintptr_t stream) { close((int)stream); }

#if defined(__APPLE__) && TARGET_OS_IPHONE
static int detachedPrepare(DetachedLaunch *launch) {
	(void)launch;
	return detachedFail(DETACHED_START, ENOTSUP);
}
static int detachedStart(DetachedLaunch *launch) { return detachedPrepare(launch); }
#else

#include "DetachedPosixPolicy.generated.h"

static char **detachedInherited(void) {
	extern char **environ;
	return environ;
}

static int detachedMissingChild(void) { return ECHILD; }
static bool detachedInterrupted(void) { return errno == EINTR; }
static void detachedExit(int status) { _exit(status); }

static int detachedPipe(DetachedPipe *reports) {
	int pair[2];
#if defined(__linux__)
	if (pipe2(pair, O_CLOEXEC) != 0) { return -1; }
#else
	if (pipe(pair) != 0) { return -1; }
#endif
	reports->reader = pair[0];
	reports->writer = pair[1];
#if !defined(__linux__)
	/* A leaked writer would make the caller wait until the program exits. */
	if (fcntl(pair[0], F_SETFD, FD_CLOEXEC) < 0 || fcntl(pair[1], F_SETFD, FD_CLOEXEC) < 0) { return -1; }
#endif
	reports->reader = aboveStandard(pair[0]);
	if (reports->reader < 0) { return -1; }
	reports->writer = aboveStandard(pair[1]);
	return reports->writer < 0 ? -1 : 0;
}

static uint64_t detachedLimit(void) {
	struct rlimit limit;
	if (getrlimit(RLIMIT_NOFILE, &limit) != 0 || limit.rlim_cur == RLIM_INFINITY) { return UINT64_MAX; }
	return limit.rlim_cur;
}

static int detachedDescriptors(DetachedDescriptor *entries, int bytes) {
#if defined(DETACHED_LISTS_DESCRIPTORS)
	_Static_assert(sizeof(DetachedDescriptor) == sizeof(struct proc_fdinfo) &&
		offsetof(DetachedDescriptor, descriptor) == offsetof(struct proc_fdinfo, proc_fd), "Darwin descriptor layout");
	return proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, entries, bytes);
#else
	(void)entries;
	(void)bytes;
	return 0;
#endif
}

static bool detachedCloseRange(uint32_t first, uint32_t last) {
#if defined(__linux__) && defined(SYS_close_range)
	return syscall(SYS_close_range, first, last, 0u) == 0;
#else
	(void)first;
	(void)last;
	return false;
#endif
}

/* Block handlers across fork. Only the parent restores its old mask. */
static int detachedFork(void) {
	sigset_t all, previous;
	sigfillset(&all);
	int error = pthread_sigmask(SIG_SETMASK, &all, &previous);
	if (error != 0) { errno = error; return -1; }
	pid_t child = fork();
	if (child != 0) {
		int saved = errno;
		pthread_sigmask(SIG_SETMASK, &previous, NULL);
		errno = saved;
	}
	return (int)child;
}

static void detachedResetSignals(void) {
	struct sigaction standard;
	memset(&standard, 0, sizeof(standard));
	standard.sa_handler = SIG_DFL;
	sigemptyset(&standard.sa_mask);
	for (int number = 1; number < NSIG; number++) { sigaction(number, &standard, NULL); }
	sigset_t none;
	sigemptyset(&none);
	sigprocmask(SIG_SETMASK, &none, NULL);
}

#endif
#endif
