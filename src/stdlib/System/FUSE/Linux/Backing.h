/* btrc-native-justification: abi - Linux opens backing nodes as O_PATH handles and reaches them by raw syscall, which UserspaceForwarding binds as small scalar adapters. */
#pragma once

#include <sys/syscall.h>

static inline int btrcBackingRoot(const char* path, int strict) {
	return open(path, O_PATH | O_DIRECTORY | O_CLOEXEC | (strict ? O_NOFOLLOW : 0));
}

static inline int btrcBackingChild(int parent, const char* name) {
	return openat(parent, name, O_PATH | O_NOFOLLOW | O_CLOEXEC);
}

static inline long btrcBackingStartList(int descriptor) { return (long)descriptor; }

static inline void btrcBackingCloseList(long listing) { close((int)listing); }

/* What a filesystem that forwards to a real directory needs beyond the
 * portable calls: operations on a node it holds only as a path descriptor
 * (which cannot be read, written or given attributes directly, so each one
 * goes through the descriptor's /proc name), and calls glibc exposes only
 * under Linux-specific names or constants. */

/* Every node the kernel remembers costs this process one descriptor, so let
 * it have as many as it is allowed. The new limit. */
static inline unsigned long btrcBackingDescriptorLimit(void) {
	struct rlimit limit;
	if (getrlimit(RLIMIT_NOFILE, &limit) != 0) { return 0; }
	if (limit.rlim_cur < limit.rlim_max) {
		limit.rlim_cur = limit.rlim_max;
		setrlimit(RLIMIT_NOFILE, &limit);
		getrlimit(RLIMIT_NOFILE, &limit);
	}
	return (unsigned long)limit.rlim_cur;
}

static inline int btrcBackingName(char* out, unsigned long capacity, int descriptor) {
	int written = snprintf(out, capacity, "/proc/self/fd/%d", descriptor);
	return written > 0 && (unsigned long)written < capacity ? 0 : -1;
}

static inline long btrcBackingPath(int descriptor, char* out, unsigned long capacity) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) { return -1; }
	return (long)readlink(name, out, capacity);
}

/* Open the node a path descriptor names, for real: a new descriptor, or -1
 * with errno. */
static inline int btrcBackingOpen(int descriptor, int flags) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) {
		errno = EINVAL;
		return -1;
	}
	return open(name, (flags & ~(O_NOFOLLOW | O_CREAT | O_EXCL)) | O_CLOEXEC);
}

static inline int btrcBackingSynchronize(int descriptor, int dataOnly) { return dataOnly ? fdatasync(descriptor) : fsync(descriptor); }

/* Where a symbolic link points, into `target`: its length, or a negative errno. */
static inline long btrcBackingTarget(int descriptor, unsigned char* target, unsigned long capacity) {
	ssize_t length = readlinkat(descriptor, "", (char*)target, capacity);
	return length < 0 ? -(long)errno : (long)length;
}

/* A directory's entries from `offset` on, packed into `buffer` as the kernel
 * hands them over: the bytes filled, 0 at the end, or a negative errno.
 * `offset` is 0 or the position of an entry already read. */
static inline long btrcBackingList(long listing, long offset, unsigned char* buffer, unsigned long capacity) {
	int descriptor = (int)listing;
	long length;
	if (lseek(descriptor, (off_t)offset, SEEK_SET) < 0) { return -(long)errno; }
	length = syscall(SYS_getdents64, descriptor, buffer, capacity);
	return length < 0 ? -(long)errno : length;
}

/* Rename with the flags plain renameat lacks. 0, or -1 with errno. */
static inline int btrcBackingRename(int directory, const char* name, int newDirectory, const char* newName, int exclusive, int exchange) {
	unsigned int flags = (exclusive ? RENAME_NOREPLACE : 0u) | (exchange ? RENAME_EXCHANGE : 0u);
	return (int)syscall(SYS_renameat2, directory, name, newDirectory, newName, flags);
}

/* Change the owner of the node itself, not of what a link points to. -1
 * keeps a side as it is. */
static inline int btrcBackingOwn(int descriptor, int user, int group) { return fchownat(descriptor, "", (uid_t)user, (gid_t)group, AT_EMPTY_PATH | AT_SYMLINK_NOFOLLOW); }

static inline int btrcBackingPermit(int descriptor, int permissions) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) {
		errno = EINVAL;
		return -1;
	}
	return chmod(name, (mode_t)permissions);
}

/* Set the two times. Nanoseconds of -1 leave a time alone and -2 set it to
 * now. */
static inline int btrcBackingTimes(int descriptor, long accessed, long accessedNanoseconds, long modified, long modifiedNanoseconds) {
	char name[40];
	struct timespec times[2];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) {
		errno = EINVAL;
		return -1;
	}
	times[0].tv_sec = (time_t)accessed;
	times[0].tv_nsec = accessedNanoseconds == -1 ? UTIME_OMIT : accessedNanoseconds == -2 ? UTIME_NOW : accessedNanoseconds;
	times[1].tv_sec = (time_t)modified;
	times[1].tv_nsec = modifiedNanoseconds == -1 ? UTIME_OMIT : modifiedNanoseconds == -2 ? UTIME_NOW : modifiedNanoseconds;
	return utimensat(AT_FDCWD, name, times, 0);
}

/* Another name for the node a path descriptor names. */
static inline int btrcBackingLink(int descriptor, int newDirectory, const char* newName) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) {
		errno = EINVAL;
		return -1;
	}
	return linkat(AT_FDCWD, name, newDirectory, newName, AT_SYMLINK_FOLLOW);
}

static inline int btrcBackingAllocate(int descriptor, int mode, long offset, long length) { return fallocate(descriptor, mode, (off_t)offset, (off_t)length); }

/* An extended attribute's value into `value`: its length, or a negative
 * errno. A `capacity` of 0 asks only for the length. */
static inline long btrcBackingAttribute(int descriptor, const char* attribute, unsigned char* value, unsigned long capacity) {
	char name[40];
	ssize_t length;
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) { return -EINVAL; }
	length = getxattr(name, attribute, value, capacity);
	return length < 0 ? -(long)errno : (long)length;
}

static inline long btrcBackingAttributeNames(int descriptor, unsigned char* names, unsigned long capacity) {
	char name[40];
	ssize_t length;
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) { return -EINVAL; }
	length = listxattr(name, (char*)names, capacity);
	return length < 0 ? -(long)errno : (long)length;
}

static inline int btrcBackingAttributeSet(int descriptor, const char* attribute, const unsigned char* value, unsigned long length, int flags) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) { return -EINVAL; }
	return setxattr(name, attribute, value, length, flags) != 0 ? -errno : 0;
}

static inline int btrcBackingAttributeRemove(int descriptor, const char* attribute) {
	char name[40];
	if (btrcBackingName(name, sizeof(name), descriptor) != 0) { return -EINVAL; }
	return removexattr(name, attribute) != 0 ? -errno : 0;
}
