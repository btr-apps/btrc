/* btrc-native-justification: abi - Darwin opens backing nodes with O_EVTONLY and O_SYMLINK and lists them through DIR streams that return struct dirent pointers; no binding projection fills a byte span from readdir. */
#pragma once

#include <dirent.h>
#include <limits.h>
#include <stdlib.h>
#include <sys/param.h>

/* An event-only descriptor pins the vnode without opening its data fork.
 * O_SYMLINK keeps the final link itself. Only root paths come from the host,
 * and every request below them names exactly one component. */
static inline int btrcBackingRoot(const char* path, int strict) {
	return open(path, O_EVTONLY | O_DIRECTORY | O_CLOEXEC | (strict ? O_NOFOLLOW : 0));
}

static inline int btrcBackingChild(int parent, const char* name) {
	return openat(parent, name, O_EVTONLY | O_SYMLINK | O_CLOEXEC);
}

static inline unsigned long btrcBackingDescriptorLimit(void) {
	struct rlimit limit;
	return getrlimit(RLIMIT_NOFILE, &limit) == 0 ? (unsigned long)limit.rlim_cur : 0;
}

static inline long btrcBackingPath(int descriptor, char* out, unsigned long capacity) {
	if (capacity < MAXPATHLEN) { errno = ERANGE; return -1; }
	if (fcntl(descriptor, F_GETPATH, out) != 0) { return -1; }
	return (long)strlen(out);
}

static inline int btrcBackingReject(int opened, int error) {
	close(opened);
	errno = error;
	return -1;
}

/* Reopen directories relative to their descriptor. For regular files,
 * F_GETPATH is only a hint. Deny links at every component, verify the still
 * held vnode, and only then allow truncation. A rename can make this fail
 * stale but cannot turn an old handle into a write to its replacement. */
static inline int btrcBackingOpen(int descriptor, int flags) {
	struct stat held;
	if (fstat(descriptor, &held) != 0) { return -1; }
	if (S_ISDIR(held.st_mode)) {
		if ((flags & (O_ACCMODE | O_TRUNC)) != O_RDONLY) { errno = EISDIR; return -1; }
		return openat(descriptor, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	}
	if (!S_ISREG(held.st_mode)) { errno = S_ISLNK(held.st_mode) ? ELOOP : ENOTSUP; return -1; }
	if ((flags & O_DIRECTORY) != 0) { errno = ENOTDIR; return -1; }
	if (!held.st_nlink) { errno = ESTALE; return -1; }
	char path[MAXPATHLEN];
	if (btrcBackingPath(descriptor, path, sizeof(path)) < 0) { return -1; }
	int mode = flags & (O_ACCMODE | O_APPEND | O_SYNC | O_DSYNC);
	int opened = open(path, mode | O_CLOEXEC | O_NOFOLLOW_ANY | O_NONBLOCK | O_NOCTTY);
	if (opened < 0) { return -1; }
	struct stat actual;
	if (fstat(opened, &actual) != 0) { return btrcBackingReject(opened, errno); }
	if (actual.st_dev != held.st_dev || actual.st_ino != held.st_ino || !S_ISREG(actual.st_mode)) {
		return btrcBackingReject(opened, ESTALE);
	}
	if (!(flags & O_NONBLOCK) && fcntl(opened, F_SETFL, mode) < 0) { return btrcBackingReject(opened, errno); }
	if ((flags & O_TRUNC) && ftruncate(opened, 0) != 0) { return btrcBackingReject(opened, errno); }
	return opened;
}

/* Darwin's telldir tokens belong to one DIR and can allocate per entry.
 * FSKit can reopen between pages, so expose ordinals. A live listing keeps
 * only its stream and the last entry, for a row that did not fit the reply. */
struct BtrcDarwinListing {
	DIR* stream;
	struct dirent* last;
	long position;
};

static inline long btrcBackingStartList(int descriptor) {
	struct BtrcDarwinListing* cursor = calloc(1, sizeof(*cursor));
	if (!cursor) { return -1; }
	cursor->stream = fdopendir(descriptor);
	if (!cursor->stream) { int error = errno; free(cursor); errno = error; return -1; }
	return (long)(intptr_t)cursor;
}

static inline void btrcBackingCloseList(long listing) {
	struct BtrcDarwinListing* cursor = (struct BtrcDarwinListing*)(intptr_t)listing;
	closedir(cursor->stream);
	free(cursor);
}

static inline long btrcBackingList(long listing, long offset, unsigned char* buffer, unsigned long capacity) {
	struct BtrcDarwinListing* cursor = (struct BtrcDarwinListing*)(intptr_t)listing;
	if (offset < 0 || offset == LONG_MAX) { return -EINVAL; }
	if (offset < cursor->position && (offset != cursor->position - 1 || !cursor->last)) {
		rewinddir(cursor->stream);
		cursor->position = 0;
	}
	while (cursor->position <= offset) {
		errno = 0;
		cursor->last = readdir(cursor->stream);
		if (!cursor->last) { return -(long)errno; }
		cursor->position++;
	}
	struct dirent* row = cursor->last;
	uint64_t number = row->d_ino;
	int64_t next = cursor->position;
	uint16_t size = (uint16_t)(20 + row->d_namlen);
	if (size > capacity) { return -ERANGE; }
	memcpy(buffer, &number, sizeof(number));
	memcpy(buffer + 8, &next, sizeof(next));
	memcpy(buffer + 16, &size, sizeof(size));
	buffer[18] = row->d_type;
	memcpy(buffer + 19, row->d_name, (size_t)row->d_namlen + 1);
	return size;
}

static inline long btrcBackingTarget(int descriptor, unsigned char* target, unsigned long capacity) {
	if (__builtin_available(macOS 13.0, *)) {
		ssize_t n = freadlink(descriptor, (char*)target, capacity);
		return n < 0 ? -(long)errno : (long)n;
	}
	return -ENOTSUP;
}

static inline int btrcBackingRename(int directory, const char* name, int newDirectory, const char* newName, int exclusive, int exchange) {
	unsigned flags = (exclusive ? RENAME_EXCL : 0u) | (exchange ? RENAME_SWAP : 0u);
	return renameatx_np(directory, name, newDirectory, newName, flags);
}

/* Darwin has no descriptor-source linkat. Resolving a path and then linking
 * it could link a different vnode if the name changed between the calls. */
static inline int btrcBackingLink(int descriptor, int newDirectory, const char* newName) {
	(void)descriptor;
	(void)newDirectory;
	(void)newName;
	errno = ENOTSUP;
	return -1;
}

static inline int btrcBackingOwn(int descriptor, int user, int group) {
	return fchown(descriptor, (uid_t)user, (gid_t)group);
}

static inline int btrcBackingPermit(int descriptor, int permissions) { return fchmod(descriptor, (mode_t)permissions); }

static inline int btrcBackingTimes(int descriptor, long accessed, long accessedNanoseconds, long modified, long modifiedNanoseconds) {
	struct timespec times[2] = {{(time_t)accessed, accessedNanoseconds}, {(time_t)modified, modifiedNanoseconds}};
	for (int i = 0; i < 2; i++) {
		if (times[i].tv_nsec == -1) { times[i].tv_nsec = UTIME_OMIT; }
		else if (times[i].tv_nsec == -2) { times[i].tv_nsec = UTIME_NOW; }
	}
	return futimens(descriptor, times);
}

static inline int btrcBackingSynchronize(int descriptor, int dataOnly) {
	(void)dataOnly;
	return fsync(descriptor);
}

static inline int btrcBackingAllocate(int descriptor, int mode, long offset, long length) {
	if (offset < 0 || length <= 0 || offset > LONG_MAX - length) { errno = EINVAL; return -1; }
	if (mode == 3) { /* PUNCH_HOLE | KEEP_SIZE */
		fpunchhole_t hole = {0};
		hole.fp_offset = offset;
		hole.fp_length = length;
		return fcntl(descriptor, F_PUNCHHOLE, &hole);
	}
	if (mode != 0 && mode != 1) { errno = ENOTSUP; return -1; }
	struct stat held;
	if (fstat(descriptor, &held) != 0) { return -1; }
	/* F_PREALLOCATE is relative to physical EOF. It cannot fill an
	 * arbitrary interior range or promise storage across a sparse gap. */
	if (offset != held.st_size) { errno = ENOTSUP; return -1; }
	fstore_t store = {0};
	store.fst_flags = F_ALLOCATEALL;
	store.fst_posmode = F_PEOFPOSMODE;
	store.fst_length = length;
	if (fcntl(descriptor, F_PREALLOCATE, &store) != 0) { return -1; }
	return mode == 1 ? 0 : ftruncate(descriptor, offset + length);
}

static inline long btrcBackingAttribute(int descriptor, const char* attribute, unsigned char* value, unsigned long capacity) {
	ssize_t n = fgetxattr(descriptor, attribute, value, capacity, 0, 0);
	return n < 0 ? -(long)errno : (long)n;
}

static inline long btrcBackingAttributeNames(int descriptor, unsigned char* names, unsigned long capacity) {
	ssize_t n = flistxattr(descriptor, (char*)names, capacity, 0);
	return n < 0 ? -(long)errno : (long)n;
}

static inline int btrcBackingAttributeSet(int descriptor, const char* attribute, const unsigned char* value, unsigned long length, int flags) {
	if (flags < 0 || flags > 2) { return -EINVAL; }
	int options = flags == 1 ? XATTR_CREATE : flags == 2 ? XATTR_REPLACE : 0;
	return fsetxattr(descriptor, attribute, value, length, 0, options) != 0 ? -errno : 0;
}

static inline int btrcBackingAttributeRemove(int descriptor, const char* attribute) {
	return fremovexattr(descriptor, attribute, 0) != 0 ? -errno : 0;
}
