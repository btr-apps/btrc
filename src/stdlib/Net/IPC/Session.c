/* The session's framing, the same on every system: frames out under one lock,
 * frames in through one growing buffer, replies found among the frames that
 * arrived before them, and the handles each frame carries.
 *
 * The receive buffer holds [start, end) of unread bytes. A frame is current
 * between a receive and its release; `current` is its offset. On Unix the
 * descriptors that arrived but belong to frames not yet released wait in
 * `pending`, in the order of their frames, because the system hands them over
 * with the first byte of their frame, which may come in the same read as
 * earlier frames. */

#include "Session.h"
#include "SessionPlatform.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define FRAME_HEADER 16
#define PENDING_LIMIT 256
#define INITIAL_BUFFER 4096

struct BtrcIpcSession {
	int descriptor;
	void *peer;
	BtrcIpcLock *sendLock;
	int maximumMessage;
	int maximumHandles;
	int handleBytes;
	_Atomic unsigned int nextId;
	_Atomic int shut;
	_Atomic int broken;
	int systemError;          /* the reader's last system error */
	int sendError;            /* the senders', under sendLock */
	_Atomic int lastSendError;
	char *buffer;
	int capacity;
	int limit; /* the most the buffer grows to */
	int start;
	int end;
	long long pending[PENDING_LIMIT];
	int pendingCount;
	/* the current frame */
	int current;
	int currentSize;
	long long handles[BTRC_IPC_SESSION_HANDLE_LIMIT];
	int handleCount;
};

/* ---- wire helpers ---- */

static void putU32(unsigned char *at, uint32_t value) {
	at[0] = (unsigned char)value;
	at[1] = (unsigned char)(value >> 8);
	at[2] = (unsigned char)(value >> 16);
	at[3] = (unsigned char)(value >> 24);
}

static uint32_t getU32(const unsigned char *at) { return (uint32_t)at[0] | ((uint32_t)at[1] << 8) | ((uint32_t)at[2] << 16) | ((uint32_t)at[3] << 24); }

static uint64_t getU64(const unsigned char *at) { return (uint64_t)getU32(at) | ((uint64_t)getU32(at + 4) << 32); }

static void putU64(unsigned char *at, uint64_t value) {
	putU32(at, (uint32_t)value);
	putU32(at + 4, (uint32_t)(value >> 32));
}

/* The whole size of the frame at `offset`, 0 while its header is incomplete,
 * -1 when the header is malformed. */
static int frameSize(const BtrcIpcSession *session, int offset) {
	if (session->end - offset < FRAME_HEADER) { return 0; }
	const unsigned char *header = (const unsigned char *)session->buffer + offset;
	uint32_t length = getU32(header);
	int kind = header[12];
	int handles = header[13];
	if (length > (uint32_t)session->maximumMessage || kind < BTRC_IPC_SESSION_REQUEST || kind > BTRC_IPC_SESSION_NOTICE || handles > session->maximumHandles || header[14] != 0 || header[15] != 0) { return -1; }
	return FRAME_HEADER + handles * session->handleBytes + (int)length;
}

static int frameComplete(const BtrcIpcSession *session, int offset) {
	int size = frameSize(session, offset);
	return size > 0 && session->end - offset >= size;
}

/* ---- open and close ---- */

BtrcIpcSession *btrcIpcSessionOpen(int descriptor, int maximumMessageBytes, int maximumHandles) {
	if (descriptor < 0 || maximumMessageBytes < 0 || maximumMessageBytes > (1 << 28) || maximumHandles < 0 || maximumHandles > BTRC_IPC_SESSION_HANDLE_LIMIT) {
		btrcIpcPlatformClose(descriptor);
		return NULL;
	}
	BtrcIpcSession *session = (BtrcIpcSession *)calloc(1, sizeof *session);
	if (session == NULL) {
		btrcIpcPlatformClose(descriptor);
		return NULL;
	}
	session->descriptor = descriptor;
	session->maximumMessage = maximumMessageBytes;
	session->maximumHandles = maximumHandles;
	session->handleBytes = btrcIpcPlatformHandleBytes();
	int frameLimit = FRAME_HEADER + maximumHandles * session->handleBytes + maximumMessageBytes;
	/* Room for the largest frame plus as much again of frames that arrive
	 * while a call waits for its reply. */
	session->limit = frameLimit * 2 + INITIAL_BUFFER;
	session->capacity = frameLimit < INITIAL_BUFFER ? frameLimit : INITIAL_BUFFER;
	if (session->capacity < FRAME_HEADER) { session->capacity = FRAME_HEADER; }
	session->buffer = (char *)malloc((size_t)session->capacity);
	session->sendLock = btrcIpcPlatformLockOpen();
	session->current = -1;
	atomic_init(&session->nextId, 0u);
	atomic_init(&session->shut, 0);
	atomic_init(&session->broken, 0);
	atomic_init(&session->lastSendError, 0);
	int failed = 0;
	if (session->buffer != NULL && session->sendLock != NULL) { session->peer = btrcIpcPlatformPeerOpen(descriptor, &failed, &session->systemError); }
	if (session->buffer == NULL || session->sendLock == NULL || failed) {
		btrcIpcPlatformClose(descriptor);
		if (session->sendLock != NULL) { btrcIpcPlatformLockClose(session->sendLock); }
		free(session->buffer);
		free(session);
		return NULL;
	}
	return session;
}

static void closeHandles(long long *handles, int count) {
	for (int i = 0; i < count; i++) {
		if (handles[i] != -1) { btrcIpcPlatformHandleClose(handles[i]); }
		handles[i] = -1;
	}
}

void btrcIpcSessionClose(BtrcIpcSession *session) {
	if (session == NULL) { return; }
	if (session->descriptor >= 0) { btrcIpcPlatformClose(session->descriptor); }
	closeHandles(session->handles, session->handleCount);
	closeHandles(session->pending, session->pendingCount);
	/* Handles inside frames still in the buffer (Windows) were duplicated
	 * into this process; close them too. */
	if (session->handleBytes != 0) {
		for (int offset = session->start; frameComplete(session, offset); offset += frameSize(session, offset)) {
			if (offset == session->current) { continue; }
			const unsigned char *header = (const unsigned char *)session->buffer + offset;
			for (int i = 0; i < header[13]; i++) { btrcIpcPlatformHandleClose((long long)getU64(header + FRAME_HEADER + i * 8)); }
		}
	}
	btrcIpcPlatformPeerClose(session->peer);
	btrcIpcPlatformLockClose(session->sendLock);
	free(session->buffer);
	free(session);
}

void btrcIpcSessionShutdown(BtrcIpcSession *session) {
	if (session == NULL) { return; }
	atomic_store(&session->shut, 1);
	btrcIpcPlatformShutdown(session->descriptor);
}

int btrcIpcSessionDescriptor(const BtrcIpcSession *session) { return session->descriptor; }

int btrcIpcSessionDetach(BtrcIpcSession *session) {
	int descriptor = session->descriptor;
	session->descriptor = -1;
	session->broken = 1;
	return descriptor;
}
int btrcIpcSessionMaximumMessage(const BtrcIpcSession *session) { return session->maximumMessage; }
int btrcIpcSessionMaximumHandles(const BtrcIpcSession *session) { return session->maximumHandles; }
int btrcIpcSessionSystemError(const BtrcIpcSession *session) {
	int sent = atomic_load(&((BtrcIpcSession *)(uintptr_t)session)->lastSendError);
	return session->systemError != 0 ? session->systemError : sent;
}

unsigned int btrcIpcSessionNextId(BtrcIpcSession *session) {
	for (;;) {
		unsigned int id = atomic_fetch_add(&session->nextId, 1u) + 1u;
		if (id != 0u) { return id; }
	}
}

/* ---- sending ---- */

static int remaining(int timeoutMilliseconds, uint64_t deadline) {
	if (timeoutMilliseconds < 0) { return -1; }
	uint64_t now = btrcIpcPlatformNowMilliseconds();
	return now >= deadline ? 0 : (int)(deadline - now);
}

int btrcIpcSessionSend(BtrcIpcSession *session, int kind, unsigned int type, unsigned int id, const char *payload, int length, const long long *handles, int handleCount, int timeoutMilliseconds) {
	if (kind < BTRC_IPC_SESSION_REQUEST || kind > BTRC_IPC_SESSION_NOTICE || length < 0 || length > session->maximumMessage || handleCount < 0 || handleCount > session->maximumHandles || (length > 0 && payload == NULL) || (handleCount > 0 && handles == NULL)) { return BTRC_IPC_SESSION_FAILED; }
	unsigned char header[FRAME_HEADER + BTRC_IPC_SESSION_HANDLE_LIMIT * 8];
	putU32(header, (uint32_t)length);
	putU32(header + 4, type);
	putU32(header + 8, id);
	header[12] = (unsigned char)kind;
	header[13] = (unsigned char)handleCount;
	header[14] = 0;
	header[15] = 0;
	int headerLength = FRAME_HEADER + handleCount * session->handleBytes;
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	if (!btrcIpcPlatformLock(session->sendLock, timeoutMilliseconds)) { return BTRC_IPC_SESSION_TIMED_OUT; }
	if (session->broken || atomic_load(&session->shut)) {
		btrcIpcPlatformUnlock(session->sendLock);
		return BTRC_IPC_SESSION_CLOSED;
	}
	if (timeoutMilliseconds > 0 && remaining(timeoutMilliseconds, deadline) == 0) {
		btrcIpcPlatformUnlock(session->sendLock);
		return BTRC_IPC_SESSION_TIMED_OUT;
	}
	uint64_t wire[BTRC_IPC_SESSION_HANDLE_LIMIT];
	if (session->handleBytes != 0 && handleCount > 0) {
		if (btrcIpcPlatformShareHandles(session->peer, handles, handleCount, wire, &session->sendError) != 0) {
			atomic_store(&session->lastSendError, session->sendError);
			btrcIpcPlatformUnlock(session->sendLock);
			return BTRC_IPC_SESSION_FAILED;
		}
		for (int i = 0; i < handleCount; i++) { putU64(header + FRAME_HEADER + i * 8, wire[i]); }
	}
	int total = headerLength + length;
	int sent = 0;
	int status = BTRC_IPC_SESSION_OK;
	while (sent < total) {
		if (sent > 0 && timeoutMilliseconds > 0 && remaining(timeoutMilliseconds, deadline) == 0) {
			status = BTRC_IPC_SESSION_TIMED_OUT;
			break;
		}
		const char *first = sent < headerLength ? (const char *)header + sent : payload + (sent - headerLength);
		int firstLength = sent < headerLength ? headerLength - sent : total - sent;
		const char *second = sent < headerLength ? payload : NULL;
		int secondLength = sent < headerLength ? length : 0;
		int attach = sent == 0 && session->handleBytes == 0 ? handleCount : 0;
		int count = btrcIpcPlatformSend(session->descriptor, first, firstLength, second, secondLength, handles, attach, &session->sendError);
		if (count > 0) {
			sent += count;
			continue;
		}
		if (count == -1) {
			status = BTRC_IPC_SESSION_CLOSED;
			break;
		}
		int wait = remaining(timeoutMilliseconds, deadline);
		int ready = wait == 0 ? 0 : btrcIpcPlatformWait(session->descriptor, 1, wait, &session->sendError);
		if (ready == 1) { continue; }
		status = ready == 0 ? BTRC_IPC_SESSION_TIMED_OUT : BTRC_IPC_SESSION_CLOSED;
		break;
	}
	if (status != BTRC_IPC_SESSION_OK && sent == 0 && session->handleBytes != 0 && handleCount > 0) { btrcIpcPlatformUnshareHandles(session->peer, wire, handleCount); }
	if (status != BTRC_IPC_SESSION_OK && sent > 0) {
		/* Half a frame is on the wire; nothing after it could be read. */
		session->broken = 1;
		btrcIpcPlatformShutdown(session->descriptor);
		status = BTRC_IPC_SESSION_CLOSED;
	}
	if (status != BTRC_IPC_SESSION_OK) { atomic_store(&session->lastSendError, session->sendError); }
	btrcIpcPlatformUnlock(session->sendLock);
	return status;
}

/* ---- receiving ---- */

/* Makes room for at least `need` more bytes after `end`, moving the unread
 * bytes to the front when nothing points into the buffer. 0 when the buffer
 * cannot hold them. */
static int reserve(BtrcIpcSession *session, int need) {
	if (session->capacity - session->end >= need) { return 1; }
	if (session->start > 0 && session->current < 0) {
		memmove(session->buffer, session->buffer + session->start, (size_t)(session->end - session->start));
		session->end -= session->start;
		session->start = 0;
		if (session->capacity - session->end >= need) { return 1; }
	}
	int wanted = session->end + need;
	if (wanted > session->limit) { return 0; }
	int grown = session->capacity;
	while (grown < wanted) { grown = grown > session->limit / 2 ? session->limit : grown * 2; }
	char *buffer = (char *)realloc(session->buffer, (size_t)grown);
	if (buffer == NULL) { return 0; }
	session->buffer = buffer;
	session->capacity = grown;
	return 1;
}

/* One read of what has arrived. OK when bytes came, TIMED_OUT when none did
 * before the deadline, CLOSED at the end of the stream, FAILED otherwise. */
static int fill(BtrcIpcSession *session, int need, int timeoutMilliseconds, uint64_t deadline) {
	if (!reserve(session, need)) { return BTRC_IPC_SESSION_OVERFLOW; }
	for (;;) {
		int arrived = 0;
		int room = PENDING_LIMIT - session->pendingCount;
		int count = btrcIpcPlatformReceive(session->descriptor, session->buffer + session->end, session->capacity - session->end, session->pending + session->pendingCount, room, &arrived, &session->systemError);
		session->pendingCount += arrived;
		if (count > 0) {
			session->end += count;
			return BTRC_IPC_SESSION_OK;
		}
		if (count == 0) { return BTRC_IPC_SESSION_CLOSED; }
		if (count == -1) {
			session->broken = 1;
			return BTRC_IPC_SESSION_FAILED;
		}
		if (atomic_load(&session->shut)) { return BTRC_IPC_SESSION_CLOSED; }
		int wait = remaining(timeoutMilliseconds, deadline);
		if (wait == 0) { return BTRC_IPC_SESSION_TIMED_OUT; }
		int ready = btrcIpcPlatformWait(session->descriptor, 0, wait, &session->systemError);
		if (ready == 0) { return BTRC_IPC_SESSION_TIMED_OUT; }
		if (ready < 0) {
			session->broken = 1;
			return BTRC_IPC_SESSION_FAILED;
		}
	}
}

/* Makes the complete frame at `offset` current; `pendingBase` is the index
 * of its first descriptor in `pending` (Unix). FAILED when it names more
 * descriptors than arrived. */
static int makeCurrent(BtrcIpcSession *session, int offset, int pendingBase) {
	const unsigned char *header = (const unsigned char *)session->buffer + offset;
	int count = header[13];
	session->current = offset;
	session->currentSize = frameSize(session, offset);
	session->handleCount = count;
	if (session->handleBytes != 0) {
		for (int i = 0; i < count; i++) { session->handles[i] = (long long)getU64(header + FRAME_HEADER + i * 8); }
		return BTRC_IPC_SESSION_OK;
	}
	if (pendingBase + count > session->pendingCount) {
		session->handleCount = 0;
		session->current = -1;
		session->broken = 1;
		return BTRC_IPC_SESSION_FAILED;
	}
	memcpy(session->handles, session->pending + pendingBase, sizeof(long long) * (size_t)count);
	memmove(session->pending + pendingBase, session->pending + pendingBase + count, sizeof(long long) * (size_t)(session->pendingCount - pendingBase - count));
	session->pendingCount -= count;
	return BTRC_IPC_SESSION_OK;
}

static int deadEnd(BtrcIpcSession *session) { return session->broken ? BTRC_IPC_SESSION_FAILED : BTRC_IPC_SESSION_CLOSED; }

int btrcIpcSessionReceive(BtrcIpcSession *session, int timeoutMilliseconds) {
	if (session->current >= 0) { btrcIpcSessionRelease(session); }
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	for (;;) {
		int size = frameSize(session, session->start);
		if (size < 0) {
			session->broken = 1;
			return BTRC_IPC_SESSION_FAILED;
		}
		if (size > 0 && session->end - session->start >= size) { return makeCurrent(session, session->start, 0); }
		if (session->broken) { return BTRC_IPC_SESSION_FAILED; }
		int need = size > 0 ? size - (session->end - session->start) : FRAME_HEADER - (session->end - session->start);
		if (timeoutMilliseconds > 0 && remaining(timeoutMilliseconds, deadline) == 0) { return BTRC_IPC_SESSION_TIMED_OUT; }
		int filled = fill(session, need, timeoutMilliseconds, deadline);
		if (filled == BTRC_IPC_SESSION_OVERFLOW) {
			session->broken = 1;
			return BTRC_IPC_SESSION_FAILED;
		}
		if (filled != BTRC_IPC_SESSION_OK) { return filled == BTRC_IPC_SESSION_CLOSED ? deadEnd(session) : filled; }
	}
}

int btrcIpcSessionAwaitReply(BtrcIpcSession *session, unsigned int id, int timeoutMilliseconds) {
	if (session->current >= 0) { btrcIpcSessionRelease(session); }
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	int offset = session->start;
	int pendingBase = 0;
	for (;;) {
		int size = frameSize(session, offset);
		if (size < 0) {
			session->broken = 1;
			return BTRC_IPC_SESSION_FAILED;
		}
		if (size > 0 && session->end - offset >= size) {
			const unsigned char *header = (const unsigned char *)session->buffer + offset;
			if (header[12] == BTRC_IPC_SESSION_REPLY && getU32(header + 8) == id) { return makeCurrent(session, offset, pendingBase); }
			if (session->handleBytes == 0) { pendingBase += header[13]; }
			offset += size;
			continue;
		}
		if (session->broken) { return BTRC_IPC_SESSION_FAILED; }
		int need = size > 0 ? size - (session->end - offset) : FRAME_HEADER - (session->end - offset);
		/* `reserve` keeps offsets valid: it moves bytes only by `start`, so
		 * the scan position moves with them. */
		int before = session->start;
		if (timeoutMilliseconds > 0 && remaining(timeoutMilliseconds, deadline) == 0) { return BTRC_IPC_SESSION_TIMED_OUT; }
		int filled = fill(session, need, timeoutMilliseconds, deadline);
		offset -= before - session->start;
		if (filled != BTRC_IPC_SESSION_OK) { return filled == BTRC_IPC_SESSION_CLOSED ? deadEnd(session) : filled; }
	}
}

int btrcIpcSessionBuffered(const BtrcIpcSession *session) { return frameSize(session, session->start) < 0 || frameComplete(session, session->start); }

static const unsigned char *currentHeader(const BtrcIpcSession *session) { return (const unsigned char *)session->buffer + session->current; }

int btrcIpcSessionMessageKind(const BtrcIpcSession *session) { return session->current < 0 ? 0 : currentHeader(session)[12]; }
unsigned int btrcIpcSessionMessageType(const BtrcIpcSession *session) { return session->current < 0 ? 0u : getU32(currentHeader(session) + 4); }
unsigned int btrcIpcSessionMessageId(const BtrcIpcSession *session) { return session->current < 0 ? 0u : getU32(currentHeader(session) + 8); }
int btrcIpcSessionMessageLength(const BtrcIpcSession *session) { return session->current < 0 ? 0 : (int)getU32(currentHeader(session)); }

char *btrcIpcSessionMessagePayload(const BtrcIpcSession *session) {
	if (session->current < 0) { return NULL; }
	return session->buffer + session->current + FRAME_HEADER + session->handleCount * session->handleBytes;
}

int btrcIpcSessionMessageHandleCount(const BtrcIpcSession *session) { return session->current < 0 ? 0 : session->handleCount; }

long long btrcIpcSessionTakeHandle(BtrcIpcSession *session, int index) {
	if (session->current < 0 || index < 0 || index >= session->handleCount) { return -1; }
	long long handle = session->handles[index];
	session->handles[index] = -1;
	return handle;
}

void btrcIpcSessionRelease(BtrcIpcSession *session) {
	if (session->current < 0) { return; }
	closeHandles(session->handles, session->handleCount);
	session->handleCount = 0;
	int offset = session->current;
	int size = session->currentSize;
	session->current = -1;
	if (offset == session->start) {
		session->start += size;
	} else {
		memmove(session->buffer + offset, session->buffer + offset + size, (size_t)(session->end - offset - size));
		session->end -= size;
	}
	if (session->start == session->end) {
		session->start = 0;
		session->end = 0;
	}
}

void btrcIpcHandleClose(long long handle) {
	if (handle != -1) { btrcIpcPlatformHandleClose(handle); }
}

long long btrcIpcHandleDuplicate(long long handle) { return handle == -1 ? -1 : btrcIpcPlatformHandleDuplicate(handle); }
