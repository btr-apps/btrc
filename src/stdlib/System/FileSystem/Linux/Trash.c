#define _GNU_SOURCE 1
#include "../Trash.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/fs.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "TrashPolicy.generated.h"

_Static_assert(TRASH_INVALID == EINVAL && TRASH_MEMORY == ENOMEM && TRASH_EXISTS == EEXIST,
    "Linux trash error codes");
_Static_assert(TRASH_NAME == NAME_MAX && TRASH_TOO_LONG == ENAMETOOLONG, "Linux trash name limit");

static int trashError(void) { return errno; }

static int trashMake(const char *path) {
    return mkdir(path, 0700) == 0 || errno == EEXIST ? 0 : -1;
}

static int trashOpen(const char *path) { return open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC); }

static int trashItem(int parent, const char *leaf) {
    struct stat status;
    return fstatat(parent, leaf, &status, AT_SYMLINK_NOFOLLOW);
}

static int trashParent(int directory) {
    return openat(directory, "..", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
}

static int trashShared(int directory) {
    int fd = openat(directory, ".Trash", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) == 0 && (st.st_mode & S_ISVTX)) return fd;
    close(fd);
    return -1;
}

static int trashPrivate(int parent, const char *name) {
    if (mkdirat(parent, name, 0700) < 0 && errno != EEXIST) return -1;
    int fd = openat(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    int error = fstat(fd, &st) < 0 ? errno : (st.st_uid != geteuid() || (st.st_mode & 0077) ? EACCES : 0);
    if (!error) return fd;
    close(fd);
    errno = error;
    return -1;
}

static int trashSameMount(int left, int right) {
#if defined(STATX_MNT_ID) && defined(SYS_statx)
    struct statx a, b;
    if (syscall(SYS_statx, left, "", AT_EMPTY_PATH, STATX_MNT_ID, &a) == 0 &&
        syscall(SYS_statx, right, "", AT_EMPTY_PATH, STATX_MNT_ID, &b) == 0 &&
        (a.stx_mask & b.stx_mask & STATX_MNT_ID))
        return a.stx_mnt_id == b.stx_mnt_id;
#endif
    struct stat l, r;
    if (fstat(left, &l) < 0 || fstat(right, &r) < 0) return -1;
    return l.st_dev == r.st_dev;
}

static int trashReserve(int directory, const char *record) {
    return openat(directory, record, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
}

static int trashWriteInfo(int fd, const char *escaped) {
    time_t now = time(NULL);
    struct tm local;
    char stamp[32];
    if (!localtime_r(&now, &local) || !strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%S", &local)) return EOVERFLOW;
    return dprintf(fd, "[Trash Info]\nPath=%s\nDeletionDate=%s\n", escaped, stamp) < 0 ? errno : 0;
}

static int trashRename(int parent, const char *leaf, int files, const char *name) {
    return syscall(SYS_renameat2, parent, leaf, files, name, RENAME_NOREPLACE) < 0 ? errno : 0;
}

static int trashRemove(int directory, const char *name) { return unlinkat(directory, name, 0); }

BtrcTrashResult btrcMoveToTrash(const char *input) {
    BtrcTrashResult result = calloc(1, sizeof *result);
    if (result) result->fallback = trashExecute(input, &result->destination, &result->message);
    return result;
}
