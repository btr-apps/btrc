/* FileSystem.cloneFile and FileSystem.renameNoReplace for the POSIX targets:
 * macOS, iOS and iPadOS (clonefile, renamex_np), Linux and Android (FICLONE,
 * renameat2), and the Web, whose in-memory file system copies and renames
 * on the page's one thread. */
#if (defined(__linux__) || defined(__ANDROID__)) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE 1
#endif
#include "../FileTransfer.h"
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#if defined(__APPLE__)
#include <sys/clonefile.h>
#elif !defined(__EMSCRIPTEN__)
#include <sys/ioctl.h>
#include <sys/syscall.h>
#ifndef FICLONE
#define FICLONE _IOW(0x94, 9, int)
#endif
#ifndef RENAME_NOREPLACE
#define RENAME_NOREPLACE (1u << 0)
#endif
#endif

static int posixTransferError(void) { return errno; }
static int posixTransferSource(const char *source) { return open(source, O_RDONLY | O_CLOEXEC); }
static int posixTransferMode(int target, int mode) { return fchmod(target, (mode_t)mode); }

static bool posixTransferRegular(int file) {
    struct stat st;
    return fstat(file, &st) == 0 && S_ISREG(st.st_mode);
}

static bool posixTransferCloneName(int file, const char *path, int *failure) {
#if defined(__APPLE__)
    if (fclonefileat(file, AT_FDCWD, path, 0u) == 0) return true;
    *failure = errno;
#else
    (void)file; (void)path; (void)failure;
#endif
    return false;
}

static int posixTransferTarget(const char *path, bool cloned) {
    int flags = O_WRONLY | O_CLOEXEC | O_NOFOLLOW;
    return cloned ? open(path, flags) : open(path, flags | O_CREAT | O_EXCL, 0600);
}

static bool posixTransferCloneData(int source, int target) {
#if !defined(__APPLE__) && !defined(__EMSCRIPTEN__)
    return ioctl(target, FICLONE, source) == 0;
#else
    (void)source; (void)target;
    return false;
#endif
}

static int posixTransferRead(int file, char *buffer, int count) {
    return (int)read(file, buffer, (size_t)count);
}

static int posixTransferWrite(int file, const char *buffer, int count) {
    return (int)write(file, buffer, (size_t)count);
}

static int posixTransferRename(const char *source, const char *destination) {
#if defined(__APPLE__)
    int status = renamex_np(source, destination, RENAME_EXCL);
#elif defined(__EMSCRIPTEN__) && !defined(__EMSCRIPTEN_PTHREADS__)
    /* The page's file system belongs to its one thread and no other process
     * shares it, so nothing can create the destination between the check and
     * the rename. A build with threads has no such guarantee and fails. */
    struct stat existing;
    int status = -1;
    if (lstat(destination, &existing) == 0) {
        errno = EEXIST;
    } else if (errno == ENOENT) {
        status = rename(source, destination);
    }
#elif defined(__EMSCRIPTEN__)
    int status = -1;
    errno = ENOTSUP;
#else
    int status = (int)syscall(SYS_renameat2, AT_FDCWD, source, AT_FDCWD, destination, RENAME_NOREPLACE);
#endif
    return status;
}

#include "PosixFileTransferPolicy.generated.h"

static const PosixTransferErrors transferErrors = { EINTR, EEXIST, ENOMEM, EIO, EXDEV, ENOSYS, ENOTSUP };

int btrcFileClone(const char *source, const char *destination, int mode, char **message) {
    return posixTransferClone(source, destination, mode, message, &transferErrors);
}

int btrcFileRenameExclusive(const char *source, const char *destination, char **message) {
    return posixTransferExclusive(source, destination, message, &transferErrors);
}
