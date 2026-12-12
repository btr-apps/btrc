#ifndef BTRC_SYSTEM_IPC_SHM_RING_PLATFORM_H
#define BTRC_SYSTEM_IPC_SHM_RING_PLATFORM_H

/* What ShmRing.c needs from a system: a region of shared bytes, a way to wait
 * on a 32-bit word in it, and whether a process is still running. Each system
 * has one file that defines these. */

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

/* A region mapped into this process. `descriptor` is the POSIX file
 * descriptor behind it, or -1. `system` is whatever else the system file
 * keeps for it. */
typedef struct BtrcShmMapping {
	void *base;
	size_t bytes;
	int descriptor;
	void *system;
} BtrcShmMapping;

enum { BTRC_SHM_WAIT_DATA = 0, BTRC_SHM_WAIT_SPACE = 1 };

/* The longest name every system takes: macOS limits a POSIX shared-memory
 * name to 31 bytes, of which one is the leading slash. */
#define BTRC_SHM_NAME_LIMIT 30

/* Letters, digits, '.', '_' and '-', 1 to 30 bytes: the names every system
 * takes unchanged. */
static inline int btrcShmPortableName(const char *name) {
	size_t length = 0;
	if (name == NULL) { return 0; }
	for (; name[length] != '\0'; length++) {
		char c = name[length];
		int ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-';
		if (!ok || length >= BTRC_SHM_NAME_LIMIT) { return 0; }
	}
	return length > 0;
}

/* Each returns a BTRC_SHM_RING_ERROR_* value and, for ERROR_SYSTEM, leaves the
 * system's code in *systemError. A created region is zero-filled. */
int btrcShmPlatformNameValid(const char *name);
int btrcShmPlatformCreate(const char *name, size_t bytes, BtrcShmMapping *mapping, int *systemError);
int btrcShmPlatformOpen(const char *name, BtrcShmMapping *mapping, int *systemError);
int btrcShmPlatformCreateAnonymous(size_t bytes, BtrcShmMapping *mapping, int *systemError);
int btrcShmPlatformOpenDescriptor(int descriptor, BtrcShmMapping *mapping, int *systemError);
int btrcShmPlatformRemove(const char *name, int *systemError);
void btrcShmPlatformUnmap(BtrcShmMapping *mapping);

/* A region without a name that another process maps once it holds the
 * descriptor (Unix) or handle (Windows, as an int: a handle's value fits in
 * 32 bits). The same as CreateAnonymous and OpenDescriptor on Unix; Windows
 * makes an unnamed section, with no wait events. OpenShared works on a
 * duplicate and leaves `handle` with the caller. */
int btrcShmPlatformCreateShared(size_t bytes, BtrcShmMapping *mapping, int *systemError);
int btrcShmPlatformOpenShared(int handle, BtrcShmMapping *mapping, int *systemError);

/* A doorbell: something a consumer sleeps on, in its own wait or in a run
 * loop, and a producer in any process rings (RecordRing.h's
 * btrcRecordRingRingDoorbell). Linux and Android: an eventfd, whose
 * consumer end is also its producer end. macOS and iOS: a pipe, read end
 * and write end. Windows: an auto-reset event. Each returns a
 * BTRC_SHM_RING_ERROR_* value. */
int btrcShmPlatformDoorbellOpen(int *consumerEnd, int *producerEnd, int *systemError);
/* A duplicate of a producer end this process was given, or -1. */
int btrcShmPlatformDoorbellAdopt(int producerEnd, int *systemError);
void btrcShmPlatformDoorbellClose(int end);
/* 1 when rung, 0 after `milliseconds` (negative waits without limit). */
int btrcShmPlatformDoorbellWait(int consumerEnd, int milliseconds);
/* Takes back the rings that woke it, so the next wait sleeps. */
void btrcShmPlatformDoorbellDrain(int consumerEnd);

int btrcShmPlatformCapabilities(void);
uint32_t btrcShmPlatformProcessId(void);
/* 0 when no such process runs (a zombie does not run), 1 when it runs and
 * its start time cannot be read, otherwise its start time, which tells it
 * from a later process that was given the same id. */
uint64_t btrcShmPlatformProcessToken(uint32_t processId);
uint64_t btrcShmPlatformNowMilliseconds(void);

/* Returns when `*word` is no longer `expected`, when woken, after
 * `milliseconds`, or for no reason at all; the caller rechecks its condition. */
void btrcShmPlatformWait(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word, uint32_t expected, int milliseconds);
void btrcShmPlatformWake(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word);

#endif
