#ifndef BTRC_SYSTEM_FILESYSTEM_HELD_FILE_H
#define BTRC_SYSTEM_FILESYSTEM_HELD_FILE_H

/* The Darwin and Linux extended attribute ABIs take different arguments.
 * Return negative errno before any allocation in the caller can change it. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/xattr.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/ioctl.h>
#include <linux/fs.h>
#endif

static inline int btrcHeldStorage(int fd, long long *fields) {
    struct stat info;
    if (fstat(fd, &info)) {
        /* Zero promises the caller that all four fields have been written. */
        int code = errno;
        return code ? code : EIO;
    }
#if defined(__APPLE__)
    struct timespec modified = info.st_mtimespec;
    struct timespec accessed = info.st_atimespec;
#else
    struct timespec modified = info.st_mtim;
    struct timespec accessed = info.st_atim;
#endif
    if (info.st_blocks < 0 || (unsigned long long)info.st_blocks > LLONG_MAX / 512 ||
        modified.tv_sec > (LLONG_MAX - 999) / 1000 || modified.tv_sec < LLONG_MIN / 1000) { return EOVERFLOW; }
    fields[0] = (long long)info.st_blocks * 512;
    fields[1] = (long long)info.st_nlink;
    fields[2] = (long long)modified.tv_sec * 1000 + modified.tv_nsec / 1000000;
    fields[3] = (long long)accessed.tv_sec;
    return 0;
}

static inline int btrcHeldSetTime(int fd, long long value, int accessed) {
    long long seconds = accessed ? value : value / 1000;
    long long millis = accessed ? 0 : value % 1000;
    if (millis < 0) { seconds--; millis += 1000; }
    if ((long long)(time_t)seconds != seconds) { return EINVAL; }
    struct timespec times[2] = {{0, UTIME_OMIT}, {0, UTIME_OMIT}};
    times[accessed ? 0 : 1] = (struct timespec){(time_t)seconds, (long)millis * 1000000};
    return futimens(fd, times) == 0 ? 0 : errno;
}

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

/* The extent selectors are SDK extensions, including on GNU/Linux. */
static inline long long btrcHeldSeek(int fd, long long offset, int hole) {
#if defined(SEEK_DATA) && defined(SEEK_HOLE)
    off_t found = lseek(fd, (off_t)offset, hole ? SEEK_HOLE : SEEK_DATA);
    return found < 0 ? -(long long)errno : (long long)found;
#else
    (void)fd; (void)offset; (void)hole;
    return -ENOTSUP;
#endif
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
