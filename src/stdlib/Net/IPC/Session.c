/* C11 atomic storage for the shared framing provider. */
#include "Session.h"
#include "SessionPlatform.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

static BtrcIpcSession *sessionAllocate(void);
static int sessionShut(const BtrcIpcSession *session);
static void sessionMarkShut(BtrcIpcSession *session);
static int sessionBroken(const BtrcIpcSession *session);
static void sessionMarkBroken(BtrcIpcSession *session);
static unsigned int sessionIncrementId(BtrcIpcSession *session);
static int sessionSendError(const BtrcIpcSession *session);
static void sessionPublishError(BtrcIpcSession *session, int error);

#include "SessionPolicy.generated.h"

/* The first member and the allocation share an address. Only this adapter
 * needs the atomic types or the full allocation size. */
typedef struct {
	BtrcIpcSession session;
	_Atomic unsigned int nextId;
	_Atomic int shut;
	_Atomic int broken;
	_Atomic int lastSendError;
} SessionStorage;

static BtrcIpcSession *sessionAllocate(void) {
	SessionStorage *storage = calloc(1, sizeof *storage);
	if (storage == NULL) { return NULL; }
	atomic_init(&storage->nextId, 0u);
	atomic_init(&storage->shut, 0);
	atomic_init(&storage->broken, 0);
	atomic_init(&storage->lastSendError, 0);
	return &storage->session;
}

static int sessionShut(const BtrcIpcSession *session) {
	return atomic_load(&((const SessionStorage *)session)->shut);
}

static void sessionMarkShut(BtrcIpcSession *session) {
	atomic_store(&((SessionStorage *)session)->shut, 1);
}

static int sessionBroken(const BtrcIpcSession *session) {
	return atomic_load(&((const SessionStorage *)session)->broken);
}

static void sessionMarkBroken(BtrcIpcSession *session) {
	atomic_store(&((SessionStorage *)session)->broken, 1);
}

static unsigned int sessionIncrementId(BtrcIpcSession *session) {
	return atomic_fetch_add(&((SessionStorage *)session)->nextId, 1u) + 1u;
}

static int sessionSendError(const BtrcIpcSession *session) {
	return atomic_load(&((const SessionStorage *)session)->lastSendError);
}

static void sessionPublishError(BtrcIpcSession *session, int error) {
	atomic_store(&((SessionStorage *)session)->lastSendError, error);
}
