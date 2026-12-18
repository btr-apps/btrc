/* btrc-native-justification: abi - owns the mapped address of MappedRegion.h
 * (mmap, msync and munmap; CreateFileMappingW, MapViewOfFile,
 * FlushViewOfFile and UnmapViewOfFile) and the atomic words inside it, which
 * no projection expresses yet (gap G1). */

#include "MappedRegion.h"

#include <stdatomic.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#if !defined(_WIN32)
#include <errno.h>
#include <sys/mman.h>
#endif

struct BtrcMappedView {
	atomic_int references;
	unsigned char *base;
	long long bytes;
};

static _Thread_local int lastError;

static int systemError(void) {
#if defined(_WIN32)
	return (int)GetLastError();
#else
	return errno;
#endif
}

#if defined(_WIN32)
BtrcMappedRegionRef btrcMappedRegionMap(HANDLE file, long long bytes, int writable) {
#else
BtrcMappedRegionRef btrcMappedRegionMap(int file, long long bytes, int writable) {
#endif
	if (bytes < 0 || (unsigned long long)bytes > (unsigned long long)SIZE_MAX) {
		lastError = 0;
		return NULL;
	}
	BtrcMappedRegionRef region = calloc(1, sizeof *region);
	if (region == NULL) {
		lastError = systemError();
		return NULL;
	}
	atomic_init(&region->references, 1);
	region->bytes = bytes;
	if (bytes == 0) { return region; }
#if defined(_WIN32)
	/* The view keeps the section alive after its handle closes. */
	HANDLE section = CreateFileMappingW(file, NULL, writable ? PAGE_READWRITE : PAGE_READONLY,
		(DWORD)((unsigned long long)bytes >> 32), (DWORD)bytes, NULL);
	if (section != NULL) {
		region->base = MapViewOfFile(section, writable ? FILE_MAP_WRITE : FILE_MAP_READ, 0, 0, (SIZE_T)bytes);
		if (region->base == NULL) { lastError = systemError(); }
		CloseHandle(section);
	} else {
		lastError = systemError();
	}
#else
	void *base = mmap(NULL, (size_t)bytes, PROT_READ | (writable ? PROT_WRITE : 0), MAP_SHARED, file, 0);
	if (base == MAP_FAILED) {
		lastError = systemError();
	} else {
		region->base = base;
	}
#endif
	if (region->base == NULL) {
		free(region);
		return NULL;
	}
	return region;
}

int btrcMappedRegionLastError(void) { return lastError; }

void btrcMappedRegionRetain(BtrcMappedRegionRef region) {
	if (region != NULL) { atomic_fetch_add_explicit(&region->references, 1, memory_order_relaxed); }
}

void btrcMappedRegionRelease(BtrcMappedRegionRef region) {
	if (region == NULL || atomic_fetch_sub_explicit(&region->references, 1, memory_order_acq_rel) != 1) { return; }
	if (region->base != NULL) {
#if defined(_WIN32)
		UnmapViewOfFile(region->base);
#else
		munmap(region->base, (size_t)region->bytes);
#endif
	}
	free(region);
}

long long btrcMappedRegionSize(BtrcMappedRegionRef region) { return region != NULL ? region->bytes : 0; }

int btrcMappedRegionFlush(BtrcMappedRegionRef region) {
	if (region == NULL || region->base == NULL) { return 0; }
#if defined(_WIN32)
	bool flushed = FlushViewOfFile(region->base, 0) != 0;
#else
	bool flushed = msync(region->base, (size_t)region->bytes, MS_SYNC) == 0;
#endif
	if (flushed) { return 0; }
	lastError = systemError();
	return lastError != 0 ? lastError : -1;
}

static unsigned char *regionAt(BtrcMappedRegionRef region, long long offset, size_t bytes) {
	if (region == NULL || region->base == NULL || offset < 0 || offset > region->bytes ||
		(unsigned long long)bytes > (unsigned long long)(region->bytes - offset)) { return NULL; }
	return region->base + offset;
}

int btrcMappedRegionRead(BtrcMappedRegionRef region, long long offset, void *destination, size_t bytes) {
	if (bytes == 0) { return 0; }
	unsigned char *at = regionAt(region, offset, bytes);
	if (at == NULL || destination == NULL) { return -1; }
	memcpy(destination, at, bytes);
	return 0;
}

int btrcMappedRegionWrite(BtrcMappedRegionRef region, long long offset, const void *source, size_t bytes) {
	if (bytes == 0) { return 0; }
	unsigned char *at = regionAt(region, offset, bytes);
	if (at == NULL || source == NULL) { return -1; }
	memmove(at, source, bytes);
	return 0;
}

static _Atomic uint32_t *word32(BtrcMappedRegionRef region, long long offset) {
	if ((offset & 3) != 0) { return NULL; }
	return (_Atomic uint32_t *)(void *)regionAt(region, offset, sizeof(uint32_t));
}

static _Atomic uint64_t *word64(BtrcMappedRegionRef region, long long offset) {
	if ((offset & 7) != 0) { return NULL; }
	return (_Atomic uint64_t *)(void *)regionAt(region, offset, sizeof(uint64_t));
}

uint32_t btrcMappedRegionLoad32(BtrcMappedRegionRef region, long long offset) {
	_Atomic uint32_t *word = word32(region, offset);
	return word != NULL ? atomic_load_explicit(word, memory_order_seq_cst) : 0u;
}

uint64_t btrcMappedRegionLoad64(BtrcMappedRegionRef region, long long offset) {
	_Atomic uint64_t *word = word64(region, offset);
	return word != NULL ? atomic_load_explicit(word, memory_order_seq_cst) : 0u;
}

void btrcMappedRegionStore32(BtrcMappedRegionRef region, long long offset, uint32_t value, int order) {
	_Atomic uint32_t *word = word32(region, offset);
	if (word == NULL) { return; }
	atomic_store_explicit(word, value, order == BTRC_MAPPED_SEQUENTIAL ? memory_order_seq_cst : memory_order_release);
}

void btrcMappedRegionStore64(BtrcMappedRegionRef region, long long offset, uint64_t value, int order) {
	_Atomic uint64_t *word = word64(region, offset);
	if (word == NULL) { return; }
	atomic_store_explicit(word, value, order == BTRC_MAPPED_SEQUENTIAL ? memory_order_seq_cst : memory_order_release);
}
