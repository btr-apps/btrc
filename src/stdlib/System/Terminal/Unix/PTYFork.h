/* btrc-native-justification: bootstrap - forks a child onto a new pseudo-terminal and
 * runs it up to execve with only async-signal-safe calls, from argv and envp tables
 * no projection can carry (gap G3). */
#ifndef BTRC_TERMINAL_PTY_FORK_H
#define BTRC_TERMINAL_PTY_FORK_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>
#if defined(__APPLE__)
#include <util.h>
#include <sys/sysctl.h>
#elif defined(__ANDROID__)
#include <sys/ioctl.h>
#else
#include <pty.h>
#endif

/* A NULL-terminated pointer table over a private copy of packed entries, each
 * followed by one NUL. PTYProcess owns it as a unique resource. */
typedef struct BtrcPTYTableStorage {
	char **entries;
	char *text;
} *BtrcPTYTable;

static inline void btrcPTYTableRelease(BtrcPTYTable table) {
	if (table == NULL) { return; }
	free(table->entries);
	free(table->text);
	free(table);
}

/* NULL when memory runs out. Bytes after the last NUL are ignored. */
static inline BtrcPTYTable btrcPTYTableCreate(const void *packed, size_t length) {
	BtrcPTYTable table = calloc(1, sizeof(*table));
	if (table == NULL) { return NULL; }
	size_t count = 0;
	const char *bytes = packed;
	for (size_t i = 0; i < length; i++) { count += bytes[i] == 0; }
	table->entries = calloc(count + 1, sizeof(char *));
	table->text = malloc(length + 1);
	if (table->entries == NULL || table->text == NULL) {
		btrcPTYTableRelease(table);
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

#if defined(__ANDROID__)
static inline pid_t btrcAndroidForkPty(int *amaster) {
	int master = open("/dev/ptmx", O_RDWR | O_NOCTTY);
	if (master < 0) return -1;
	if (grantpt(master) != 0 || unlockpt(master) != 0) {
		close(master);
		return -1;
	}
	char *slaveName = ptsname(master);
	if (!slaveName) {
		close(master);
		return -1;
	}
	int slave = open(slaveName, O_RDWR | O_NOCTTY);
	if (slave < 0) {
		close(master);
		return -1;
	}
	pid_t pid = fork();
	if (pid < 0) {
		close(slave);
		close(master);
		return -1;
	}
	if (pid == 0) {
		close(master);
		if (setsid() < 0) _exit(126);
		if (ioctl(slave, TIOCSCTTY, 0) < 0) _exit(126);
		if (dup2(slave, 0) < 0 || dup2(slave, 1) < 0 || dup2(slave, 2) < 0) _exit(126);
		if (slave > 2) close(slave);
		return 0;
	}
	close(slave);
	*amaster = master;
	return pid;
}
#endif

/* Starts `executable` as the session leader of a new pseudo-terminal: 0 with
 * the child's pid in *child and the master descriptor in *master, or -1. The
 * child closes every descriptor above standard error below the hard
 * descriptor limit (kern.maxfilesperproc on macOS when that is unlimited)
 * before execve, and exits with 127 when execve fails. */
static inline int btrcPTYFork(const char *executable, BtrcPTYTable arguments, BtrcPTYTable environment,
		int *child, int *master) {
	struct rlimit limit;
	if (getrlimit(RLIMIT_NOFILE, &limit) != 0) return -1;
	uintmax_t bound = (uintmax_t)limit.rlim_max;
#if defined(__APPLE__)
	if (bound == (uintmax_t)RLIM_INFINITY || bound > 1048576) {
		int maximum = 0;
		size_t size = sizeof(maximum);
		if (sysctlbyname("kern.maxfilesperproc", &maximum, &size, NULL, 0) != 0 || maximum < 3) return -1;
		bound = (uintmax_t)maximum;
	}
#endif
	if (bound < 3 || bound > 1048576) {
		errno = EMFILE;
		return -1;
	}
	int opened = -1;
#if defined(__ANDROID__)
	pid_t started = btrcAndroidForkPty(&opened);
#else
	pid_t started = forkpty(&opened, NULL, NULL, NULL);
#endif
	if (started == 0) {
		/* Cover inherited descriptors above a lowered soft limit as well. */
		for (int descriptor = 3; descriptor < (int)bound; ++descriptor) {
			if (close(descriptor) != 0 && errno != EBADF) _exit(126);
		}
		execve(executable, arguments->entries, environment->entries);
		_exit(127);
	}
	if (started < 0) return -1;
	*child = (int)started;
	*master = opened;
	return 0;
}

#endif
