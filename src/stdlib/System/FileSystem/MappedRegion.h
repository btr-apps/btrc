/* btrc-native-justification: abi - maps an open file and moves bytes and
 * cross-process publication words in and out of the mapping; no projection
 * yet turns a mapped address and length into a resource-owned span, or gives
 * an atomic view of span bytes another process shares (gap G1).
 *
 * Everything else stays in btrc: the caller opens, locks, sizes, renames and
 * closes the file, and reads every layout through `btrcMappedRegionRead`.
 * A region keeps its view after the caller closes the file. */
#ifndef BTRC_FILESYSTEM_MAPPED_REGION_H
#define BTRC_FILESYSTEM_MAPPED_REGION_H

#include <stddef.h>
#include <stdint.h>
#if defined(_WIN32)
#include <windows.h>
#endif

typedef struct BtrcMappedView *BtrcMappedRegionRef;

/* The mapping orders of the publication stores. Loads are sequentially
 * consistent. */
enum {
	BTRC_MAPPED_RELEASE = 0,
	BTRC_MAPPED_SEQUENTIAL = 1
};

/* Maps `bytes` of `file` from offset 0, shared with every other mapping of
 * the file. Zero bytes gives a region with nothing mapped. Null on failure,
 * with the system error in btrcMappedRegionLastError. */
#if defined(_WIN32)
BtrcMappedRegionRef btrcMappedRegionMap(HANDLE file, long long bytes, int writable);
#else
BtrcMappedRegionRef btrcMappedRegionMap(int file, long long bytes, int writable);
#endif

/* errno or GetLastError from this thread's last failed map or flush. */
int btrcMappedRegionLastError(void);

/* Reference-counted: the last release unmaps the view. */
void btrcMappedRegionRetain(BtrcMappedRegionRef region);
void btrcMappedRegionRelease(BtrcMappedRegionRef region);

long long btrcMappedRegionSize(BtrcMappedRegionRef region);

/* Writes the view's dirty pages to the file and waits. 0 or the system error. */
int btrcMappedRegionFlush(BtrcMappedRegionRef region);

/* Copy `bytes` between the mapping at `offset` and a caller buffer. 0, or -1
 * when the range does not lie within the mapping. */
int btrcMappedRegionRead(BtrcMappedRegionRef region, long long offset, void *destination, size_t bytes);
int btrcMappedRegionWrite(BtrcMappedRegionRef region, long long offset, const void *source, size_t bytes);

/* Atomic words at an aligned offset inside the mapping. An offset outside it
 * or misaligned loads 0 and stores nothing. */
uint32_t btrcMappedRegionLoad32(BtrcMappedRegionRef region, long long offset);
uint64_t btrcMappedRegionLoad64(BtrcMappedRegionRef region, long long offset);
void btrcMappedRegionStore32(BtrcMappedRegionRef region, long long offset, uint32_t value, int order);
void btrcMappedRegionStore64(BtrcMappedRegionRef region, long long offset, uint64_t value, int order);

#endif
