/* btrc-native-justification: abi - shared POSIX adapters for UserspaceForwarding over stat, statvfs and xattr records; UserspaceForwarding still passes raw buffers to them, which issue #412 tracks. */
#pragma once

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>

/* What `fstat` reports about a descriptor, as plain numbers. */
struct BtrcBackingStatus {
	unsigned long device;
	unsigned long number;
	unsigned long size;
	unsigned long blocks;
	unsigned long special;
	long accessed;
	long modified;
	long changed;
	long accessedNanoseconds;
	long modifiedNanoseconds;
	long changedNanoseconds;
	unsigned int mode;
	unsigned int links;
	unsigned int user;
	unsigned int group;
	unsigned int blockSize;
};

/* 0, or -1 with errno. */
static inline int btrcBackingInspect(int descriptor, struct BtrcBackingStatus* out) {
	struct stat status;
	if (fstat(descriptor, &status) != 0) { return -1; }
	out->device = (unsigned long)status.st_dev;
	out->number = (unsigned long)status.st_ino;
	out->size = (unsigned long)status.st_size;
	out->blocks = (unsigned long)status.st_blocks;
	out->special = (unsigned long)status.st_rdev;
#if defined(__APPLE__)
	out->accessed = (long)status.st_atimespec.tv_sec;
	out->modified = (long)status.st_mtimespec.tv_sec;
	out->changed = (long)status.st_ctimespec.tv_sec;
	out->accessedNanoseconds = status.st_atimespec.tv_nsec;
	out->modifiedNanoseconds = status.st_mtimespec.tv_nsec;
	out->changedNanoseconds = status.st_ctimespec.tv_nsec;
#else
	out->accessed = (long)status.st_atim.tv_sec;
	out->modified = (long)status.st_mtim.tv_sec;
	out->changed = (long)status.st_ctim.tv_sec;
	out->accessedNanoseconds = status.st_atim.tv_nsec;
	out->modifiedNanoseconds = status.st_mtim.tv_nsec;
	out->changedNanoseconds = status.st_ctim.tv_nsec;
#endif
	out->mode = status.st_mode;
	out->links = (unsigned int)status.st_nlink;
	out->user = status.st_uid;
	out->group = status.st_gid;
	out->blockSize = (unsigned int)status.st_blksize;
	return 0;
}

/* FSKit creation requests always refer to a new name. Even if a link or a
 * different file appeared in the meantime, creation must not follow it. */
static inline int btrcBackingCreate(int parent, const char* name, int flags, int permissions) {
#if defined(__APPLE__)
	flags |= O_EXCL;
#endif
	return openat(parent, name, flags | O_CREAT | O_CLOEXEC | O_NOFOLLOW, (mode_t)permissions);
}

static inline int btrcBackingMatches(int descriptor, unsigned long device, unsigned long number) {
	struct stat status;
	return fstat(descriptor, &status) == 0 && device == (unsigned long)status.st_dev && number == (unsigned long)status.st_ino;
}

/* Read and write at an offset: the count, or a negative errno. */
static inline long btrcBackingRead(int descriptor, unsigned char* buffer, unsigned long size, long offset) {
	ssize_t length = pread(descriptor, buffer, size, (off_t)offset);
	return length < 0 ? -(long)errno : (long)length;
}

static inline long btrcBackingWrite(int descriptor, const unsigned char* data, unsigned long size, long offset) {
	ssize_t length = pwrite(descriptor, data, size, (off_t)offset);
	return length < 0 ? -(long)errno : (long)length;
}

static inline int btrcBackingResize(int descriptor, long size) { return ftruncate(descriptor, (off_t)size); }

/* One packed entry, `at` bytes into the buffer: the kernel's layout is an
 * inode number, the position after the entry, the entry's length, its kind
 * and its name. */
static inline unsigned long btrcBackingListedNumber(const unsigned char* buffer, unsigned long at) {
	uint64_t value;
	memcpy(&value, buffer + at, sizeof(value));
	return (unsigned long)value;
}

static inline long btrcBackingListedPosition(const unsigned char* buffer, unsigned long at) {
	int64_t value;
	memcpy(&value, buffer + at + 8, sizeof(value));
	return (long)value;
}

static inline unsigned long btrcBackingListedLength(const unsigned char* buffer, unsigned long at) {
	uint16_t value;
	memcpy(&value, buffer + at + 16, sizeof(value));
	return value;
}

static inline unsigned int btrcBackingListedKind(const unsigned char* buffer, unsigned long at) { return buffer[at + 18]; }

static inline const char* btrcBackingListedName(const unsigned char* buffer, unsigned long at) { return (const char*)(buffer + at + 19); }

static inline int btrcBackingSymbolicLink(const char* target, int directory, const char* name) { return symlinkat(target, directory, name); }

/* The next hole or data at or after `offset`, or a negative errno. */
static inline long btrcBackingSeek(int descriptor, long offset, int toHole) {
	off_t found = lseek(descriptor, (off_t)offset, toHole ? SEEK_HOLE : SEEK_DATA);
	return found < 0 ? -(long)errno : (long)found;
}

/* Room and counts of the filesystem a descriptor is on; `which` picks one:
 * 0 block size, 1 blocks, 2 free, 3 available, 4 nodes, 5 free nodes,
 * 6 longest name. 0 when the call fails. */
static inline unsigned long btrcBackingRoom(int descriptor, int which) {
	struct statvfs room;
	if (fstatvfs(descriptor, &room) != 0) { return 0; }
	switch (which) {
	case 0: return room.f_frsize;
	case 1: return room.f_blocks;
	case 2: return room.f_bfree;
	case 3: return room.f_bavail;
	case 4: return room.f_files;
	case 5: return room.f_ffree;
	default: return room.f_namemax;
	}
}

#if defined(__APPLE__)
#include "../MacOS/Backing.h"
#else
#include "../Linux/Backing.h"
#endif
