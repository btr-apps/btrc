/* btrc-native-justification: abi - selects the POSIX declarations DaemonControlFiles
 * and DaemonRandomProvider bind, and copies realpath's allocated result into a
 * caller buffer because no projection releases a returned malloc string. */
#ifndef BTRC_SYSTEM_DAEMON_POSIX_H
#define BTRC_SYSTEM_DAEMON_POSIX_H

/* glibc hides O_CLOEXEC, O_NOFOLLOW, lstat and realpath under strict C11.
 * The package manifest defines _GNU_SOURCE for Linux ahead of every include;
 * this covers a translation unit that includes the header first on its own. */
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE 1
#endif

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* The real path's length in bytes. The path and its NUL are copied only when
 * they fit in `capacity`. -1 with errno when it cannot be resolved. */
static inline int btrcPosixDaemonRealpath(const char *path, char *buffer, size_t capacity) {
	char *resolved = realpath(path, NULL);
	if (resolved == NULL) { return -1; }
	size_t length = strlen(resolved);
	if (length < capacity) { memcpy(buffer, resolved, length + 1); }
	free(resolved);
	if (length > (size_t)INT_MAX) {
		errno = ENAMETOOLONG;
		return -1;
	}
	return (int)length;
}

#endif
