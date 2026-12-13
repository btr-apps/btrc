#ifndef BTRC_STDLIB_NET_IPC_SESSION_PLATFORM_H
#define BTRC_STDLIB_NET_IPC_SESSION_PLATFORM_H

/* What Session.c needs from a system: a connected stream socket that carries
 * handles beside its bytes, a lock, and a clock. Unix/SessionPlatform.c and
 * Windows/SessionPlatform.c each define all of these. */

#include <stddef.h>
#include <stdint.h>

typedef struct BtrcIpcLock BtrcIpcLock;

/* How many bytes of the frame each handle takes in the byte stream: 0 where
 * handles travel beside the bytes (Unix), 8 where the sender writes the value
 * it duplicated into the peer (Windows). */
int btrcIpcPlatformHandleBytes(void);

/* Makes a connected descriptor nonblocking and ready for frames. Returns the
 * peer state the sender needs to share handles with (a process handle on
 * Windows; NULL and success on Unix), or sets *failed. */
void *btrcIpcPlatformPeerOpen(int descriptor, int *failed, int *systemError);
void btrcIpcPlatformPeerClose(void *peer);

/* Shares `count` handles with the peer. On Windows each is duplicated into
 * the peer's process and its value there is written to `wire`; on Unix
 * nothing happens here. 0 on success. */
int btrcIpcPlatformShareHandles(void *peer, const long long *handles, int count, uint64_t *wire, int *systemError);
/* Takes back handles shared by btrcIpcPlatformShareHandles that the peer will
 * never see, after a send that failed before its first byte. */
void btrcIpcPlatformUnshareHandles(void *peer, const uint64_t *wire, int count);

/* One nonblocking send of `first` then `second`, with `handles` attached when
 * `handleCount` is not 0 (Unix). Returns the bytes sent, -2 when the socket
 * takes nothing now, -1 on failure. */
int btrcIpcPlatformSend(int descriptor, const char *first, int firstLength, const char *second, int secondLength, const long long *handles, int handleCount, int *systemError);
/* One nonblocking receive. Handles that arrive are appended to `handles`
 * (Unix), at most `handleRoom` of them, and counted in *handleCount.
 * Returns the bytes read, 0 at the end of the stream, -2 when nothing has
 * arrived, -1 on failure (also when handles arrived that did not fit). */
int btrcIpcPlatformReceive(int descriptor, char *buffer, int capacity, long long *handles, int handleRoom, int *handleCount, int *systemError);
/* Waits until the socket is readable (writing 0) or writable (1). 1 ready, 0
 * time ran out, -1 failure. A negative timeout waits without limit. */
int btrcIpcPlatformWait(int descriptor, int writing, int timeoutMilliseconds, int *systemError);
void btrcIpcPlatformShutdown(int descriptor);
void btrcIpcPlatformClose(int descriptor);
/* A handle received from the peer that is now this process's. */
void btrcIpcPlatformHandleClose(long long handle);
/* A copy of one of this process's handles, or -1. */
long long btrcIpcPlatformHandleDuplicate(long long handle);

BtrcIpcLock *btrcIpcPlatformLockOpen(void);
void btrcIpcPlatformLockClose(BtrcIpcLock *lock);
/* 1 if acquired. Zero timeout never waits, negative waits indefinitely. */
int btrcIpcPlatformLock(BtrcIpcLock *lock, int timeoutMilliseconds);
void btrcIpcPlatformUnlock(BtrcIpcLock *lock);

uint64_t btrcIpcPlatformNowMilliseconds(void);

#endif
