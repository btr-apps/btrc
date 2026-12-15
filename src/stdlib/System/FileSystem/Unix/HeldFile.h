#ifndef BTRC_SYSTEM_FILESYSTEM_HELD_FILE_H
#define BTRC_SYSTEM_FILESYSTEM_HELD_FILE_H

/* The Darwin and Linux extended attribute ABIs take different arguments.
 * Return negative errno before any allocation in the caller can change it. */
#include <errno.h>
#include <fcntl.h>
#include <sys/types.h>
#include <sys/xattr.h>
#if defined(__linux__)
#include <sys/ioctl.h>
#include <linux/fs.h>
#endif

static inline long long btrcHeldGet(int fd, const char *name, char *buffer, int capacity) {
#if defined(__APPLE__)
    ssize_t count = fgetxattr(fd, name, buffer, (size_t)capacity, 0, 0);
#else
    ssize_t count = fgetxattr(fd, name, buffer, (size_t)capacity);
#endif
    return count < 0 ? -(long long)errno : (long long)count;
}

static inline int btrcHeldSet(int fd, const char *name, const char *bytes, int length) {
#if defined(__APPLE__)
    int result = fsetxattr(fd, name, bytes, (size_t)length, 0, 0);
#else
    int result = fsetxattr(fd, name, bytes, (size_t)length, 0);
#endif
    return result == 0 ? 0 : errno;
}

static inline int btrcHeldRemove(int fd, const char *name) {
#if defined(__APPLE__)
    int result = fremovexattr(fd, name, 0);
#else
    int result = fremovexattr(fd, name);
#endif
    return result == 0 ? 0 : errno;
}

static inline int btrcHeldPunch(int fd, long long offset, long long length) {
#if defined(__APPLE__) && defined(F_PUNCHHOLE)
    struct fpunchhole punch = {0};
    punch.fp_offset = (off_t)offset;
    punch.fp_length = (off_t)length;
    return fcntl(fd, F_PUNCHHOLE, &punch) == 0 ? 0 : errno;
#elif defined(__linux__)
    return fallocate(fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, (off_t)offset, (off_t)length) == 0 ? 0 : errno;
#else
    (void)fd; (void)offset; (void)length;
    return ENOTSUP;
#endif
}

/* Darwin's clonefile variants require a destination name. */
static inline int btrcHeldClone(int destination, int source) {
#if defined(FICLONE)
    return ioctl(destination, FICLONE, source) == 0 ? 0 : errno;
#else
    (void)destination; (void)source;
    return ENOTSUP;
#endif
}

#endif
