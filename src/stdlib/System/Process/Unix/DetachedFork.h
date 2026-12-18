/* btrc-native-justification: bootstrap - runs the two forked children of a detached
 * start, which may make only async-signal-safe calls, and builds the argv and envp
 * tables they exec with (no projection carries a char* array, gap G3). */
#ifndef BTRC_SYSTEM_PROCESS_DETACHED_FORK_H
#define BTRC_SYSTEM_PROCESS_DETACHED_FORK_H

#if !defined(_GNU_SOURCE)
#define _GNU_SOURCE 1
#endif
#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <pthread.h>
#if defined(__linux__)
#include <sys/syscall.h>
#endif
#if defined(__APPLE__)
#include <TargetConditionals.h>
#if TARGET_OS_OSX
#define BTRC_DETACHED_LISTS_DESCRIPTORS 1
#include <libproc.h>
#endif
#endif

/* A NULL-terminated pointer table over a private copy of packed entries, each
 * followed by one NUL. The DetachedProcess binding owns it as a unique resource. */
typedef struct BtrcDetachedTableStorage {
	char **entries;
	char *text;
} *BtrcDetachedTable;

static inline void btrcDetachedTableRelease(BtrcDetachedTable table) {
	if (table == NULL) { return; }
	free(table->entries);
	free(table->text);
	free(table);
}

/* NULL when memory runs out. Bytes after the last NUL are ignored. */
static inline BtrcDetachedTable btrcDetachedTableCreate(const void *packed, size_t length) {
	BtrcDetachedTable table = calloc(1, sizeof(*table));
	if (table == NULL) { return NULL; }
	size_t count = 0;
	const char *bytes = packed;
	for (size_t i = 0; i < length; i++) { count += bytes[i] == 0; }
	table->entries = calloc(count + 1, sizeof(char *));
	table->text = malloc(length + 1);
	if (table->entries == NULL || table->text == NULL) {
		btrcDetachedTableRelease(table);
		return NULL;
	}
	if (length > 0) { memcpy(table->text, packed, length); }
	size_t slot = 0, start = 0;
	for (size_t i = 0; i < length && slot < count; i++) {
		if (table->text[i] == 0) {
			table->entries[slot++] = table->text + start;
			start = i + 1;
		}
	}
	return table;
}

/* The inherited environment, packed the same way. Returns the bytes it needs;
 * the entries are copied only when they all fit in `capacity`. */
static inline size_t btrcDetachedEnvironment(void *buffer, size_t capacity) {
	extern char **environ;
	size_t needed = 0;
	for (char **entry = environ; entry != NULL && *entry != NULL; entry++) { needed += strlen(*entry) + 1; }
	if (needed > capacity) { return needed; }
	char *out = buffer;
	for (char **entry = environ; entry != NULL && *entry != NULL; entry++) {
		size_t bytes = strlen(*entry) + 1;
		memcpy(out, *entry, bytes);
		out += bytes;
	}
	return needed;
}

/* A report is two little-endian 32-bit words, one atomic pipe write. */
static inline void btrcDetachedReport(int writer, int stage, int value) {
	unsigned char record[8];
	for (int i = 0; i < 4; i++) {
		record[i] = (unsigned char)((uint32_t)stage >> (8 * i));
		record[4 + i] = (unsigned char)((uint32_t)value >> (8 * i));
	}
	while (write(writer, record, sizeof record) < 0 && errno == EINTR) {}
}

/* Keeps a descriptor out of 0..2, which the program's dup2 overwrites. */
static inline int btrcDetachedRelocate(int descriptor) {
	if (descriptor < 0 || descriptor > 2) { return descriptor; }
	int moved = fcntl(descriptor, F_DUPFD_CLOEXEC, 3);
	int error = errno;
	close(descriptor);
	errno = error;
	return moved;
}

static inline void btrcDetachedCloseInherited(int writer, int bound, void *listed, int listedBytes) {
#if defined(BTRC_DETACHED_LISTS_DESCRIPTORS)
	if (listed != NULL) {
		int bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, listed, listedBytes);
		if (bytes > 0 && bytes < listedBytes) {
			struct proc_fdinfo *entries = listed;
			for (int i = 0; i < bytes / (int)sizeof(struct proc_fdinfo); i++) {
				if (entries[i].proc_fd > 2 && entries[i].proc_fd != writer) { close(entries[i].proc_fd); }
			}
			return;
		}
	}
#else
	(void)listed;
	(void)listedBytes;
#endif
#if defined(__linux__) && defined(SYS_close_range)
	if (writer <= 3 || syscall(SYS_close_range, 3u, (unsigned)writer - 1u, 0u) != 0) {
		for (int fd = 3; fd < writer; fd++) { close(fd); }
	}
	if (syscall(SYS_close_range, (unsigned)writer + 1u, ~0u, 0u) != 0) {
		for (int fd = writer + 1; fd < bound; fd++) { close(fd); }
	}
#else
	for (int fd = 3; fd < writer; fd++) { close(fd); }
	for (int fd = writer + 1; fd < bound; fd++) { close(fd); }
#endif
}

/* Stage values match DetachedProcess: 0 started, 3 directory, 4 start, 5 execute. */
static inline void btrcDetachedChild(const char *path, BtrcDetachedTable arguments, BtrcDetachedTable environment,
		const char *directory, int input, int output, int error, int reader, int writer, int bound,
		void *listed, int listedBytes) {
	close(reader);
	if (setsid() < 0) {
		btrcDetachedReport(writer, 4, errno);
		_exit(127);
	}
	pid_t program = fork();
	if (program == 0) {
		int stage = 4;
		if (dup2(input, 0) >= 0 && dup2(output, 1) >= 0 && dup2(error, 2) >= 0) {
			stage = 3;
			if (directory[0] == 0 || chdir(directory) == 0) {
				struct sigaction standard;
				memset(&standard, 0, sizeof standard);
				standard.sa_handler = SIG_DFL;
				sigemptyset(&standard.sa_mask);
				for (int number = 1; number < NSIG; number++) { sigaction(number, &standard, NULL); }
				sigset_t none;
				sigemptyset(&none);
				sigprocmask(SIG_SETMASK, &none, NULL);
				btrcDetachedCloseInherited(writer, bound, listed, listedBytes);
				execve(path, arguments->entries, environment->entries);
				stage = 5;
			}
		}
		btrcDetachedReport(writer, stage, errno);
		_exit(127);
	}
	btrcDetachedReport(writer, program < 0 ? 4 : 0, program < 0 ? errno : (int)program);
	_exit(0);
}

/* The system's text for an errno value a child reported. */
static inline const char *btrcDetachedErrorText(int error) { return strerror(error); }

/* Forks the intermediate child: 0 with its pid in *intermediate and the read
 * end of the report pipe in *reader, or -1 with errno when the pipe or the fork
 * fails. The caller reaps the intermediate child, drains the reports and closes
 * the reader. Handlers are blocked across fork; only the parent restores its
 * mask. */
static inline int btrcDetachedFork(const char *path, BtrcDetachedTable arguments, BtrcDetachedTable environment,
		const char *directory, int input, int output, int error, int *intermediate, int *reader) {
	int ends[2];
#if defined(__linux__)
	if (pipe2(ends, O_CLOEXEC) != 0) { return -1; }
#else
	if (pipe(ends) != 0) { return -1; }
	if (fcntl(ends[0], F_SETFD, FD_CLOEXEC) != 0 || fcntl(ends[1], F_SETFD, FD_CLOEXEC) != 0) {
		int saved = errno;
		close(ends[0]);
		close(ends[1]);
		errno = saved;
		return -1;
	}
#endif
	/* A leaked writer would keep the parent waiting past exec. */
	int readEnd = btrcDetachedRelocate(ends[0]);
	if (readEnd < 0) {
		int saved = errno;
		close(ends[1]);
		errno = saved;
		return -1;
	}
	int writeEnd = btrcDetachedRelocate(ends[1]);
	if (writeEnd < 0) {
		int saved = errno;
		close(readEnd);
		errno = saved;
		return -1;
	}
	struct rlimit limit;
	int bound = getrlimit(RLIMIT_NOFILE, &limit) != 0 || limit.rlim_cur == RLIM_INFINITY || limit.rlim_cur > 1048576
		? 1048576 : (limit.rlim_cur < 3 ? 3 : (int)limit.rlim_cur);
	/* Leave room for concurrent opens. A missing or full list falls back to
	 * closing the ranges on either side of the report writer. */
	void *listed = NULL;
	int listedBytes = 0;
#if defined(BTRC_DETACHED_LISTS_DESCRIPTORS)
	int needed = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, NULL, 0);
	int slack = 64 * (int)sizeof(struct proc_fdinfo);
	if (needed > 0 && needed <= (2147483647 - slack) / 2) {
		listedBytes = needed * 2 + slack;
		listed = malloc((size_t)listedBytes);
	}
#endif
	sigset_t all, previous;
	sigfillset(&all);
	int masked = pthread_sigmask(SIG_SETMASK, &all, &previous);
	if (masked != 0) {
		free(listed);
		close(readEnd);
		close(writeEnd);
		errno = masked;
		return -1;
	}
	pid_t child = fork();
	if (child == 0) {
		btrcDetachedChild(path, arguments, environment, directory, input, output, error, readEnd, writeEnd, bound,
			listed, listedBytes);
	}
	int saved = errno;
	pthread_sigmask(SIG_SETMASK, &previous, NULL);
	free(listed);
	close(writeEnd);
	if (child < 0) {
		close(readEnd);
		errno = saved;
		return -1;
	}
	*intermediate = (int)child;
	*reader = readEnd;
	return 0;
}

#endif
