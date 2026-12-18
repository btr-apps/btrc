/* btrc-native-justification: hardware - named blocks of the page's shared WebAssembly memory that pthread workers map and futex-wait on, which no JavaScript handle or safe btrc value can reach from a worker.
 *
 * Shared regions on the web.
 *
 * A page has one process. With pthreads its workers share the WebAssembly
 * memory, so a region is a named block of that memory: workers of one page
 * attach to it by name, and nothing outside the page can. Every endpoint
 * reports the same process id, so an endpoint whose worker was terminated
 * without closing still counts as attached. Waiting is emscripten's futex
 * (Atomics.wait), which needs a shared memory, so a page that is
 * cross-origin isolated, and is refused on the browser's main thread.
 *
 * Workers attach by name and keep their reference after removal. Only the
 * last detach frees an unlinked block. */

#include "../ShmRing.h"
#include "../ShmRingPlatform.h"

#include <emscripten.h>
#include <emscripten/threading.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { WEB_REGION_NAME_BYTES = BTRC_SHM_NAME_LIMIT + 1 };

struct WebRegion {
	char name[WEB_REGION_NAME_BYTES];
	void *memory;
	size_t bytes;
	size_t holders;
	bool removed;
	struct WebRegion *next;
};

static pthread_mutex_t regionLock = PTHREAD_MUTEX_INITIALIZER;
static struct WebRegion *regions;

/* A portable name is 1 to 30 bytes of letters, digits, '.', '_' and '-'
 * (System/IPC/ShmName.btrc). The ABI supplies a terminated string, so stop at
 * the first invalid byte and read at most one byte past the limit. */
static int webRegionNameValid(const char *name) {
	if (name == NULL) return 0;
	for (int i = 0; i < BTRC_SHM_NAME_LIMIT; i++) {
		char c = name[i];
		if (c == 0) return i > 0 ? 1 : 0;
		bool allowed = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
			c == '.' || c == '_' || c == '-';
		if (!allowed) return 0;
	}
	return name[BTRC_SHM_NAME_LIMIT] == 0 ? 1 : 0;
}

/* The link that points at `name`'s region, or at the list's end. Call with
 * regionLock held. */
static struct WebRegion **webRegionLink(const char *name) {
	struct WebRegion **link = &regions;
	while (*link != NULL && strcmp((*link)->name, name) != 0) link = &(*link)->next;
	return link;
}

static void webRegionFree(struct WebRegion *entry) {
	free(entry->memory);
	free(entry);
}

/* Call with regionLock held. */
static void webRegionAttach(struct WebRegion *entry, BtrcShmMapping *mapping) {
	entry->holders++;
	mapping->base = entry->memory;
	mapping->bytes = entry->bytes;
	mapping->descriptor = -1;
	mapping->system = entry;
}

int btrcShmPlatformNameValid(const char *name) { return webRegionNameValid(name); }

int btrcShmPlatformCreate(const char *name, size_t bytes, BtrcShmMapping *mapping, int *systemError) {
	(void)systemError;
	if (!webRegionNameValid(name)) return BTRC_SHM_RING_ERROR_NAME;
	pthread_mutex_lock(&regionLock);
	bool exists = *webRegionLink(name) != NULL;
	pthread_mutex_unlock(&regionLock);
	if (exists) return BTRC_SHM_RING_ERROR_EXISTS;

	/* Zero the whole block outside the registry lock, then check the name
	 * again in case another worker published it in the meantime. */
	if (bytes > ~(size_t)63) return BTRC_SHM_RING_ERROR_MEMORY;
	size_t rounded = (bytes + (size_t)63) & ~(size_t)63;
	struct WebRegion *entry = calloc(1, sizeof(*entry));
	if (entry == NULL) return BTRC_SHM_RING_ERROR_MEMORY;
	entry->memory = aligned_alloc(64, rounded);
	if (entry->memory == NULL) {
		free(entry);
		return BTRC_SHM_RING_ERROR_MEMORY;
	}
	memset(entry->memory, 0, rounded);
	memcpy(entry->name, name, strlen(name) + 1);
	entry->bytes = rounded;

	pthread_mutex_lock(&regionLock);
	if (*webRegionLink(name) != NULL) {
		pthread_mutex_unlock(&regionLock);
		webRegionFree(entry);
		return BTRC_SHM_RING_ERROR_EXISTS;
	}
	entry->next = regions;
	regions = entry;
	webRegionAttach(entry, mapping);
	pthread_mutex_unlock(&regionLock);
	return BTRC_SHM_RING_ERROR_NONE;
}

int btrcShmPlatformOpen(const char *name, BtrcShmMapping *mapping, int *systemError) {
	(void)systemError;
	pthread_mutex_lock(&regionLock);
	struct WebRegion *entry = webRegionNameValid(name) ? *webRegionLink(name) : NULL;
	if (entry != NULL) webRegionAttach(entry, mapping);
	pthread_mutex_unlock(&regionLock);
	return entry == NULL ? BTRC_SHM_RING_ERROR_ABSENT : BTRC_SHM_RING_ERROR_NONE;
}

int btrcShmPlatformRemove(const char *name, int *systemError) {
	(void)systemError;
	if (!webRegionNameValid(name)) return BTRC_SHM_RING_ERROR_ABSENT;
	pthread_mutex_lock(&regionLock);
	struct WebRegion **link = webRegionLink(name);
	struct WebRegion *entry = *link;
	if (entry == NULL) {
		pthread_mutex_unlock(&regionLock);
		return BTRC_SHM_RING_ERROR_ABSENT;
	}
	*link = entry->next;
	entry->removed = true;
	bool collect = entry->holders == 0;
	pthread_mutex_unlock(&regionLock);
	if (collect) webRegionFree(entry);
	return BTRC_SHM_RING_ERROR_NONE;
}

void btrcShmPlatformUnmap(BtrcShmMapping *mapping) {
	struct WebRegion *entry = mapping->system;
	if (entry == NULL) return;
	pthread_mutex_lock(&regionLock);
	entry->holders--;
	bool collect = entry->removed && entry->holders == 0;
	pthread_mutex_unlock(&regionLock);
	if (collect) webRegionFree(entry);
	mapping->base = NULL;
	mapping->system = NULL;
}

int btrcShmPlatformCapabilities(void) {
	int capabilities = BTRC_SHM_RING_CAN_NAME | BTRC_SHM_RING_CAN_PERSIST;
	if (emscripten_has_threading_support() && !emscripten_is_main_browser_thread()) {
		capabilities |= BTRC_SHM_RING_CAN_BLOCK | BTRC_SHM_RING_CAN_KERNEL_WAIT;
	}
	return capabilities;
}

uint32_t btrcShmPlatformProcessId(void) { return 1U; }
uint64_t btrcShmPlatformProcessToken(uint32_t processId) { return processId == 1U ? 1U : 0U; }
uint64_t btrcShmPlatformNowMilliseconds(void) { return (uint64_t)emscripten_get_now(); }

/* Web workers share the page's memory. They have no descriptors to pass to
 * another process and no kernel doorbells. */
int btrcShmPlatformCreateAnonymous(size_t bytes, BtrcShmMapping *mapping, int *systemError) {
	(void)bytes;
	(void)mapping;
	(void)systemError;
	return BTRC_SHM_RING_ERROR_UNSUPPORTED;
}

int btrcShmPlatformOpenDescriptor(int descriptor, BtrcShmMapping *mapping, int *systemError) {
	(void)descriptor;
	(void)mapping;
	(void)systemError;
	return BTRC_SHM_RING_ERROR_UNSUPPORTED;
}

int btrcShmPlatformCreateShared(size_t bytes, BtrcShmMapping *mapping, int *systemError) {
	return btrcShmPlatformCreateAnonymous(bytes, mapping, systemError);
}

int btrcShmPlatformOpenShared(int handle, BtrcShmMapping *mapping, int *systemError) {
	return btrcShmPlatformOpenDescriptor(handle, mapping, systemError);
}

int btrcShmPlatformDoorbellOpen(int *consumerEnd, int *producerEnd, int *systemError) {
	(void)systemError;
	*consumerEnd = -1;
	*producerEnd = -1;
	return BTRC_SHM_RING_ERROR_UNSUPPORTED;
}

int btrcShmPlatformDoorbellAdopt(int producerEnd, int *systemError) {
	(void)producerEnd;
	(void)systemError;
	return -1;
}

void btrcShmPlatformDoorbellClose(int end) { (void)end; }
void btrcShmPlatformDoorbellDrain(int consumerEnd) { (void)consumerEnd; }

int btrcShmPlatformDoorbellWait(int consumerEnd, int milliseconds) {
	(void)consumerEnd;
	(void)milliseconds;
	return 0;
}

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
