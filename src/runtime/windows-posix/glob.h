/* btrc-native-justification: abi — supplies the POSIX <glob.h> interface MinGW lacks, backed by GlobPolicy.btrc. */
/* POSIX directory expansion for the MinGW targets. Names are read through
   the wide UCRT directory API; the caller sees UTF-8 paths. */
#pragma once

#include <stddef.h>

#include "fnmatch.h"

#define GLOB_ERR      0x01
#define GLOB_MARK     0x02
#define GLOB_NOSORT   0x04
#define GLOB_DOOFFS   0x08
#define GLOB_NOCHECK  0x10
#define GLOB_APPEND   0x20
#define GLOB_NOESCAPE 0x40

#define GLOB_NOSPACE 1
#define GLOB_ABORTED 2
#define GLOB_NOMATCH 3

#include <errno.h>
#include <io.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "btrc_win_realpath.h"

/* One UCRT search is live at a time. Keep its handle and wide entry
   on the caller's stack, including during a nested error callback. */
struct btrc_win_glob_host {
	intptr_t handle;
	struct _wfinddata64_t entry;
	int (*onerror)(const char *, int);
};

static inline int btrc_win_glob_report(struct btrc_win_glob_host *host, const char *path, int error)
{
	if (error == ENOMEM) return GLOB_NOSPACE;
	if (error == ENOENT || error == ENOTDIR) return -1;
	return host->onerror && host->onerror(*path ? path : ".", error) ? GLOB_ABORTED : 0;
}

static inline int btrc_win_glob_kind(const char *path, int *kind)
{
	wchar_t *wide = btrc_win_path_to_wide(path);
	if (!wide) return errno == ENOMEM ? ENOMEM : 0;
	unsigned long attributes = GetFileAttributesW(wide);
	unsigned long error = attributes == 0xffffffffUL ? BTRC_WIN_GET_LAST_ERROR() : 0;
	free(wide);
	if (attributes == 0xffffffffUL) {
		btrc_win_path_error(error);
		return errno;
	}
	*kind = (attributes & _A_SUBDIR) ? 2 : 1;
	return 0;
}

/* Directory operations report zero for an entry, -1 at end, or errno. */
static inline int btrc_win_glob_open(struct btrc_win_glob_host *host, const char *query)
{
	wchar_t *wide = btrc_win_path_to_wide(query);
	if (!wide) return errno == ENOMEM ? ENOMEM : ENOTDIR;
	host->handle = _wfindfirst64(wide, &host->entry);
	int status = host->handle != -1 ? 0 : (errno == ENOENT ? -1 : errno);
	free(wide);
	return status;
}

static inline int btrc_win_glob_next(struct btrc_win_glob_host *host)
{
	if (_wfindnext64(host->handle, &host->entry) == 0) return 0;
	return errno == ENOENT ? -1 : errno;
}

static inline char *btrc_win_glob_name(struct btrc_win_glob_host *host, int *error)
{
	char *name = btrc_win_path_to_utf8(host->entry.name);
	if (!name && errno == ENOMEM) *error = ENOMEM;
	return name;
}

static inline void btrc_win_glob_close(struct btrc_win_glob_host *host)
{
	_findclose(host->handle);
}

#include "GlobPolicy.generated.h"

typedef btrc_win_glob_result glob_t;

static inline int btrc_win_glob(const char *restrict pattern, int flags,
                               int (*onerror)(const char *, int), glob_t *restrict found)
{
	struct btrc_win_glob_host host = {.handle = -1, .onerror = onerror};
	return btrc_win_glob_walk(pattern, flags, &host, found);
}

#define glob btrc_win_glob
#define globfree btrc_win_globfree
