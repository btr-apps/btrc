/* Shared regions on the web.
 *
 * A page has one process. With pthreads its workers share the WebAssembly
 * memory, so a region is a named block of that memory: workers of one page
 * attach to it by name, and nothing outside the page can. Every endpoint
 * reports the same process id, so an endpoint whose worker was terminated
 * without closing still counts as attached. Waiting is emscripten's futex
 * (Atomics.wait), which needs a shared memory, so a page that is
 * cross-origin isolated, and is refused on the browser's main thread. */

#include "../ShmRing.h"
#include "../ShmRingPlatform.h"

#include <emscripten.h>
#include <emscripten/threading.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static pthread_mutex_t regionLock = PTHREAD_MUTEX_INITIALIZER;
static struct WebRegion *regions;

static struct WebRegion **webRegionsLock(void) {
	pthread_mutex_lock(&regionLock);
	return &regions;
}

static void webRegionsUnlock(void) { pthread_mutex_unlock(&regionLock); }

#include "WebShmRegionPolicy.generated.h"

_Static_assert(WEB_REGION_NAME_BYTES == BTRC_SHM_NAME_LIMIT + 1, "Web region name limit");
#define REGION_CHECK(local, abi) _Static_assert((int)WEB_##local == (int)BTRC_SHM_RING_##abi, "Web region " #local)
REGION_CHECK(REGION_OK, ERROR_NONE);
REGION_CHECK(REGION_NAME, ERROR_NAME);
REGION_CHECK(REGION_EXISTS, ERROR_EXISTS);
REGION_CHECK(REGION_ABSENT, ERROR_ABSENT);
REGION_CHECK(REGION_UNSUPPORTED, ERROR_UNSUPPORTED);
REGION_CHECK(REGION_MEMORY, ERROR_MEMORY);
REGION_CHECK(CAN_NAME, CAN_NAME);
REGION_CHECK(CAN_BLOCK, CAN_BLOCK);
REGION_CHECK(CAN_PERSIST, CAN_PERSIST);
REGION_CHECK(CAN_KERNEL_WAIT, CAN_KERNEL_WAIT);
#undef REGION_CHECK

void btrcShmPlatformWait(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word, uint32_t expected, int milliseconds) {
	(void)mapping;
	(void)which;
	emscripten_futex_wait((void *)word, expected, (double)milliseconds);
}

void btrcShmPlatformWake(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word) {
	(void)mapping;
	(void)which;
	emscripten_futex_wake((void *)word, INT_MAX);
}
