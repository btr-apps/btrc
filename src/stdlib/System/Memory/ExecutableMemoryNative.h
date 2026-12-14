#ifndef BTRC_SYSTEM_MEMORY_EXECUTABLE_MEMORY_NATIVE_H
#define BTRC_SYSTEM_MEMORY_EXECUTABLE_MEMORY_NATIVE_H

#include <stddef.h>
#include <stdint.h>

typedef struct BtrcExecMem BtrcExecMem;

/* Returns 1 when host OS permits W^X JIT executable memory allocation, 0 otherwise (iOS, Web). */
int btrcExecMemSupported(void);

/* Returns host virtual memory page size in bytes (fallback 4096). */
size_t btrcExecMemPageSize(void);

/* Allocates a page-aligned W^X executable code region of at least minimumBytes.
 * The region starts in execute-only / read-execute mode (not writable).
 * Returns NULL on invalid size, unsupported platform, or allocation failure. */
BtrcExecMem *btrcExecMemAlloc(size_t minimumBytes);

/* Releases the executable mapping and descriptor. Safe on NULL. */
void btrcExecMemFree(BtrcExecMem *mem);

/* Actual page-aligned byte capacity of the region, or 0 if NULL. */
size_t btrcExecMemCapacity(const BtrcExecMem *mem);

/* Base virtual address of the executable region as uint64, or 0 if NULL. */
uint64_t btrcExecMemBaseAddress(const BtrcExecMem *mem);

/* Returns 1 while inside a beginWrite/endWrite window, 0 otherwise. */
int btrcExecMemIsWritable(const BtrcExecMem *mem);

/* Returns 1 when backed by distinct RW/RX virtual views (e.g., Linux memfd_create
 * dual mapping with zero per-write mprotect syscalls), 0 otherwise. */
int btrcExecMemIsDualMapped(const BtrcExecMem *mem);

/* Enters writable mode (nesting supported). Returns 1 on success, 0 on failure. */
int btrcExecMemBeginWrite(BtrcExecMem *mem);

/* Leaves writable mode on outermost call, flushes instruction cache for either
 * the explicit [flushOffset, flushOffset + flushLength) range (when flushLength > 0)
 * or the tracked dirty range (when flushLength == 0), and restores execute mode.
 * Returns 1 on success, 0 on error. */
int btrcExecMemEndWrite(BtrcExecMem *mem, size_t flushOffset, size_t flushLength);

/* Bounds-checked little-endian writes. Automatically brackets W^X + icache flush
 * when called outside an active beginWrite/endWrite block. Returns 1 on success. */
int btrcExecMemWriteU32(BtrcExecMem *mem, size_t offset, uint32_t word);
int btrcExecMemWriteU64(BtrcExecMem *mem, size_t offset, uint64_t word);
int btrcExecMemWriteBytes(BtrcExecMem *mem, size_t offset, const unsigned char *data, size_t length);

/* Bounds-checked little-endian 32-bit instruction word readback. Returns 1 on success. */
int btrcExecMemReadU32(const BtrcExecMem *mem, size_t offset, unsigned int *outWord);

/* Flushes host instruction cache for [offset, offset + length). Returns 1 on success. */
int btrcExecMemFlush(const BtrcExecMem *mem, size_t offset, size_t length);

/* Typed zero-overhead native entry trampolines (SysV / AAPCS64 / Win64 integer/ptr ABI).
 * Requires mem != NULL, entryOffset < capacity, and not currently in write mode. */
uint64_t btrcExecMemCall0(const BtrcExecMem *mem, size_t entryOffset);
uint64_t btrcExecMemCall1(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0);
uint64_t btrcExecMemCall2(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1);
uint64_t btrcExecMemCall3(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1, uint64_t a2);
uint64_t btrcExecMemCall4(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3);

#endif
