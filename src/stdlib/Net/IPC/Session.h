#ifndef BTRC_STDLIB_NET_IPC_SESSION_H
#define BTRC_STDLIB_NET_IPC_SESSION_H

/* A long-lived duplex connection between two local processes: framed binary
 * messages in both directions, requests matched to replies by number, and
 * descriptors (Unix) or handles (Windows) carried with a message.
 *
 * This header includes nothing, so that it reads the same for every target.
 * Session.c is the framing and is the same on every system; SessionPlatform.h
 * lists what each system supplies (Unix/SessionPlatform.c and
 * Windows/SessionPlatform.c).
 *
 * A frame on the wire is a 16-byte header in little-endian order, then on
 * Windows 8 bytes per handle, then the payload:
 *
 *   0   payload length (32 bits)
 *   4   message type, the application's (32 bits)
 *   8   request number; a reply repeats its request's, a notice has 0
 *   12  kind: 1 request, 2 reply, 3 notice (8 bits)
 *   13  handle count (8 bits)
 *   14  zero (16 bits)
 *
 * On Unix the descriptors travel as SCM_RIGHTS with the header's first byte. */

typedef struct BtrcIpcSession BtrcIpcSession;
typedef struct BtrcIpcListener BtrcIpcListener;
typedef struct BtrcIpcWaitSet BtrcIpcWaitSet;

enum {
	BTRC_IPC_SESSION_REQUEST = 1,
	BTRC_IPC_SESSION_REPLY = 2,
	BTRC_IPC_SESSION_NOTICE = 3
};

/* What a send or a receive came back with. */
enum {
	BTRC_IPC_SESSION_OK = 0,
	BTRC_IPC_SESSION_TIMED_OUT = 1,  /* nothing arrived, or nothing could be sent, in time */
	BTRC_IPC_SESSION_CLOSED = 2,     /* the peer closed, or this end was shut down */
	BTRC_IPC_SESSION_FAILED = 3,     /* a system error or a malformed frame; the session is closed */
	BTRC_IPC_SESSION_OVERFLOW = 4    /* awaitReply: other messages filled the queue first */
};

/* Why a listen, accept or connect failed; the system's code is separate. */
enum {
	BTRC_IPC_ENDPOINT_OK = 0,
	BTRC_IPC_ENDPOINT_INVALID = 1,          /* the path does not fit a socket address */
	BTRC_IPC_ENDPOINT_INSECURE = 2,         /* the directory or socket is not private to this user */
	BTRC_IPC_ENDPOINT_CONFLICT = 3,         /* something other than a stale socket is at the path */
	BTRC_IPC_ENDPOINT_RUNNING = 4,          /* a server already answers at the path */
	BTRC_IPC_ENDPOINT_ABSENT = 5,           /* no server answers at the path */
	BTRC_IPC_ENDPOINT_TIMED_OUT = 6,        /* the connection did not complete in time */
	BTRC_IPC_ENDPOINT_FOREIGN_PEER = 7,     /* the other process runs as another user */
	BTRC_IPC_ENDPOINT_SYSTEM = 8,           /* the system refused */
	BTRC_IPC_ENDPOINT_UNSUPPORTED = 9       /* this system has no such sockets */
};

/* The most handles one message carries. */
#define BTRC_IPC_SESSION_HANDLE_LIMIT 16

/* ---- endpoints ---- */

/* Binds and listens at `path`, a socket in a directory private to this user.
 * NULL on failure, with the reason in *errorKind and the system's code in
 * *systemError. */
BtrcIpcListener *btrcIpcListen(const char *path, int backlog, int *errorKind, int *systemError);
/* Stops listening and removes the socket file while it is still the one this
 * listener made. */
void btrcIpcListenerClose(BtrcIpcListener *listener);
int btrcIpcListenerDescriptor(const BtrcIpcListener *listener);
/* A connected descriptor, or -1 when nobody waits (errorKind OK), a peer of
 * another user was turned away (FOREIGN_PEER) or accept failed (SYSTEM). */
int btrcIpcListenerAccept(BtrcIpcListener *listener, int *errorKind, int *systemError);
/* A connected descriptor to the server at `path`, or -1. */
int btrcIpcConnect(const char *path, int timeoutMilliseconds, int *errorKind, int *systemError);
/* Two connected descriptors in *first and *second; 0 on success. */
int btrcIpcSessionPairDescriptors(int *first, int *second, int *systemError);
/* Closes a descriptor no session owns. */
void btrcIpcDescriptorClose(int descriptor);

/* ---- sessions ---- */

/* Takes ownership of a connected descriptor. NULL when memory runs out (the
 * descriptor is then closed). */
BtrcIpcSession *btrcIpcSessionOpen(int descriptor, int maximumMessageBytes, int maximumHandles);
/* Closes the connection, unclaimed handles and the session's memory. */
void btrcIpcSessionClose(BtrcIpcSession *session);
/* Shuts the connection down from any thread: the reader and the peer see it
 * closed. The memory stays until btrcIpcSessionClose. */
void btrcIpcSessionShutdown(BtrcIpcSession *session);
int btrcIpcSessionDescriptor(const BtrcIpcSession *session);
/* Hands the descriptor to the caller and stops using it; the session's
 * memory goes with btrcIpcSessionClose, which then closes nothing. */
int btrcIpcSessionDetach(BtrcIpcSession *session);
int btrcIpcSessionMaximumMessage(const BtrcIpcSession *session);
int btrcIpcSessionMaximumHandles(const BtrcIpcSession *session);
int btrcIpcSessionSystemError(const BtrcIpcSession *session);
/* A new request number, never 0. Any thread. */
unsigned int btrcIpcSessionNextId(BtrcIpcSession *session);

/* Sends one frame, from any thread; frames from several threads never
 * interleave. The handles are shared, not moved: the caller keeps its own.
 * A frame that could not start before the timeout is TIMED_OUT and the
 * session stays usable; one that stops part way closes the session. */
int btrcIpcSessionSend(BtrcIpcSession *session, int kind, unsigned int type, unsigned int id, const char *payload, int length, const long long *handles, int handleCount, int timeoutMilliseconds);

/* One reader at a time. Waits for the next frame and makes it current. */
int btrcIpcSessionReceive(BtrcIpcSession *session, int timeoutMilliseconds);
/* Waits for the reply to request `id` and makes it current; frames that
 * arrive first stay queued, in order, for btrcIpcSessionReceive. */
int btrcIpcSessionAwaitReply(BtrcIpcSession *session, unsigned int id, int timeoutMilliseconds);
/* Whether a whole frame is already buffered, so a receive will not wait. */
int btrcIpcSessionBuffered(const BtrcIpcSession *session);

/* The current frame, valid until btrcIpcSessionRelease. */
int btrcIpcSessionMessageKind(const BtrcIpcSession *session);
unsigned int btrcIpcSessionMessageType(const BtrcIpcSession *session);
unsigned int btrcIpcSessionMessageId(const BtrcIpcSession *session);
int btrcIpcSessionMessageLength(const BtrcIpcSession *session);
char *btrcIpcSessionMessagePayload(const BtrcIpcSession *session);
int btrcIpcSessionMessageHandleCount(const BtrcIpcSession *session);
/* Moves one handle of the current frame to the caller; -1 when taken. */
long long btrcIpcSessionTakeHandle(BtrcIpcSession *session, int index);
/* Drops the current frame and closes the handles nobody took. */
void btrcIpcSessionRelease(BtrcIpcSession *session);

/* Closes a handle a frame carried: a descriptor on Unix, a HANDLE on Windows. */
void btrcIpcHandleClose(long long handle);
/* A copy of one of this process's handles that the caller owns, or -1. */
long long btrcIpcHandleDuplicate(long long handle);

/* ---- waiting on several sessions at once ---- */

BtrcIpcWaitSet *btrcIpcWaitSetOpen(void);
void btrcIpcWaitSetClose(BtrcIpcWaitSet *set);
/* Waits until one descriptor is readable (or hung up). Returns its index, -1
 * when the time ran out, -2 when btrcIpcWaitSetWake woke it, -3 on failure.
 * At most 63 descriptors. */
int btrcIpcWaitSetWait(BtrcIpcWaitSet *set, const int *descriptors, int count, int timeoutMilliseconds);
/* Also watch writable descriptor slots selected by bitmask. Returns 64 +
 * the index for write readiness, otherwise the normal Wait result. */
int btrcIpcWaitSetReady(BtrcIpcWaitSet *set, const int *descriptors, int count, unsigned long long writable, int timeoutMilliseconds);
/* Wakes the current or next wait, from any thread. */
void btrcIpcWaitSetWake(BtrcIpcWaitSet *set);

#endif
