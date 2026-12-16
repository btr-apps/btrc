#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif

#include "ExecutableMemoryNative.h"

#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#if !defined(TARGET_OS_IPHONE) || !TARGET_OS_IPHONE
#define BTRC_EXEC_MEM_MACOS 1
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>
/* Declared directly from libSystem to avoid pulling Darwin-only libkern headers into cross scans. */
extern void sys_icache_invalidate(void *start, size_t len);
#else
#define BTRC_EXEC_MEM_UNSUPPORTED 1
#endif
#elif defined(_WIN32)
#define BTRC_EXEC_MEM_WINDOWS 1
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#elif defined(__EMSCRIPTEN__) || defined(__wasm__)
#define BTRC_EXEC_MEM_UNSUPPORTED 1
#elif defined(__linux__) || defined(__unix__)
#define BTRC_EXEC_MEM_POSIX 1
#include <errno.h>
#include <stdatomic.h>
#include <sys/mman.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/syscall.h>
#endif
#else
#define BTRC_EXEC_MEM_UNSUPPORTED 1
#endif

static int execMap(BtrcExecMem *mem);
static void execUnmap(BtrcExecMem *mem);
static int execProtectWrite(BtrcExecMem *mem);
static int execProtectRun(BtrcExecMem *mem);
static int execFlush(const BtrcExecMem *mem, size_t offset, size_t length);
static size_t execRemainder(size_t bytes, size_t page) { return bytes % page; }

#include "ExecutableMemoryPolicy.generated.h"

int btrcExecMemSupported(void) {
#if defined(BTRC_EXEC_MEM_UNSUPPORTED)
	return 0;
#else
	return 1;
#endif
}

size_t btrcExecMemPageSize(void) {
#if defined(BTRC_EXEC_MEM_WINDOWS)
	SYSTEM_INFO si;
	GetSystemInfo(&si);
	return si.dwPageSize > 0 ? (size_t)si.dwPageSize : 4096u;
#elif defined(BTRC_EXEC_MEM_MACOS) || defined(BTRC_EXEC_MEM_POSIX)
	long ps = sysconf(_SC_PAGESIZE);
	return ps > 0 ? (size_t)ps : 4096u;
#else
	return 4096u;
#endif
}

static int execProtectWrite(BtrcExecMem *mem) {
#if defined(BTRC_EXEC_MEM_MACOS)
	(void)mem;
#if defined(__aarch64__) || defined(__arm64__)
	if (pthread_jit_write_protect_supported_np()) {
		pthread_jit_write_protect_np(0);
	}
#endif
	return 1;
#elif defined(BTRC_EXEC_MEM_POSIX)
	if (mem->dualMapped) { return 1; }
	return mprotect(mem->base, mem->capacity, PROT_READ | PROT_WRITE) == 0 ? 1 : 0;
#elif defined(BTRC_EXEC_MEM_WINDOWS)
	DWORD oldProt = 0;
	return VirtualProtect(mem->base, mem->capacity, PAGE_READWRITE, &oldProt) != 0 ? 1 : 0;
#else
	(void)mem;
	return 0;
#endif
}

static int execProtectRun(BtrcExecMem *mem) {
#if defined(BTRC_EXEC_MEM_MACOS)
	(void)mem;
#if defined(__aarch64__) || defined(__arm64__)
	if (pthread_jit_write_protect_supported_np()) {
		pthread_jit_write_protect_np(1);
	}
#endif
	return 1;
#elif defined(BTRC_EXEC_MEM_POSIX)
	if (mem->dualMapped) { return 1; }
	return mprotect(mem->base, mem->capacity, PROT_READ | PROT_EXEC) == 0 ? 1 : 0;
#elif defined(BTRC_EXEC_MEM_WINDOWS)
	DWORD oldProt = 0;
	return VirtualProtect(mem->base, mem->capacity, PAGE_EXECUTE_READ, &oldProt) != 0 ? 1 : 0;
#else
	(void)mem;
	return 0;
#endif
}

static int execFlush(const BtrcExecMem *mem, size_t offset, size_t length) {
#if defined(BTRC_EXEC_MEM_MACOS)
	sys_icache_invalidate(mem->base + offset, length);
	return 1;
#elif defined(BTRC_EXEC_MEM_POSIX)
	if (mem->dualMapped) {
		atomic_thread_fence(memory_order_release);
		char *writeStart = (char *)(mem->writeBase + offset);
		__builtin___clear_cache(writeStart, writeStart + length);
	}
	char *execStart = (char *)(mem->base + offset);
	__builtin___clear_cache(execStart, execStart + length);
	return 1;
#elif defined(BTRC_EXEC_MEM_WINDOWS)
	return FlushInstructionCache(GetCurrentProcess(), mem->base + offset, length) != 0 ? 1 : 0;
#else
	(void)mem;
	(void)offset;
	(void)length;
	return 0;
#endif
}

#if defined(BTRC_EXEC_MEM_POSIX) && defined(__linux__) && defined(SYS_memfd_create)
#define BTRC_EXEC_MEM_MFD_CLOEXEC_ 0x0001u

static int btrcExecMemAllocLinuxDual_(size_t rounded, unsigned char **outExecBase, unsigned char **outWriteBase) {
	if (rounded > (size_t)INT64_MAX || (off_t)rounded <= (off_t)0 || (size_t)(off_t)rounded != rounded) {
		return 0;
	}
	int fd = (int)syscall(SYS_memfd_create, "btrc-jit", (unsigned int)BTRC_EXEC_MEM_MFD_CLOEXEC_);
	if (fd < 0) { return 0; }
	int truncRc = 0;
	do {
		truncRc = ftruncate(fd, (off_t)rounded);
	} while (truncRc != 0 && errno == EINTR);
	if (truncRc != 0) {
		close(fd);
		return 0;
	}
	void *execMap = mmap(NULL, rounded, PROT_READ | PROT_EXEC, MAP_SHARED, fd, (off_t)0);
	if (execMap == MAP_FAILED) {
		close(fd);
		return 0;
	}
	void *writeMap = mmap(NULL, rounded, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)0);
	close(fd);
	if (writeMap == MAP_FAILED) {
		munmap(execMap, rounded);
		return 0;
	}
	*outExecBase = (unsigned char *)execMap;
	*outWriteBase = (unsigned char *)writeMap;
	return 1;
}
#endif

static int execMap(BtrcExecMem *mem) {
#if defined(BTRC_EXEC_MEM_UNSUPPORTED)
	(void)mem;
	return 0;
#else
	size_t rounded = mem->capacity;
#if defined(BTRC_EXEC_MEM_MACOS)
	void *mapped = mmap(NULL, rounded, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0);
	if (mapped == MAP_FAILED) { return 0; }
#if defined(__aarch64__) || defined(__arm64__)
	if (pthread_jit_write_protect_supported_np()) {
		pthread_jit_write_protect_np(1);
	}
#endif
#elif defined(BTRC_EXEC_MEM_POSIX)
#if defined(__linux__) && defined(SYS_memfd_create)
	if (btrcExecMemAllocLinuxDual_(rounded, &mem->base, &mem->writeBase)) {
		mem->dualMapped = 1;
		return 1;
	}
#endif
	void *mapped = mmap(NULL, rounded, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (mapped == MAP_FAILED) { return 0; }
	if (mprotect(mapped, rounded, PROT_READ | PROT_EXEC) != 0) {
		munmap(mapped, rounded);
		return 0;
	}
#elif defined(BTRC_EXEC_MEM_WINDOWS)
	void *mapped = VirtualAlloc(NULL, rounded, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
	if (!mapped) { return 0; }
	DWORD oldProt = 0;
	if (!VirtualProtect(mapped, rounded, PAGE_EXECUTE_READ, &oldProt)) {
		VirtualFree(mapped, 0, MEM_RELEASE);
		return 0;
	}
#endif
	mem->base = (unsigned char *)mapped;
	mem->writeBase = mem->base;
	return 1;
#endif
}

static void execUnmap(BtrcExecMem *mem) {
#if defined(BTRC_EXEC_MEM_MACOS)
	if (mem->writeDepth > 0) { (void)execProtectRun(mem); }
	munmap(mem->base, mem->capacity);
#elif defined(BTRC_EXEC_MEM_POSIX)
	if (mem->dualMapped && mem->writeBase && mem->writeBase != mem->base) {
		munmap(mem->writeBase, mem->capacity);
	}
	munmap(mem->base, mem->capacity);
#elif defined(BTRC_EXEC_MEM_WINDOWS)
	VirtualFree(mem->base, 0, MEM_RELEASE);
#else
	(void)mem;
#endif
}

uint64_t btrcExecMemBaseAddress(const BtrcExecMem *mem) {
	return (mem && mem->base) ? (uint64_t)(uintptr_t)mem->base : UINT64_C(0);
}

typedef uint64_t (*BtrcExecFn0_)(void);
typedef uint64_t (*BtrcExecFn1_)(uint64_t);
typedef uint64_t (*BtrcExecFn2_)(uint64_t, uint64_t);
typedef uint64_t (*BtrcExecFn3_)(uint64_t, uint64_t, uint64_t);
typedef uint64_t (*BtrcExecFn4_)(uint64_t, uint64_t, uint64_t, uint64_t);

/* JIT-emitted native code has no compiler function-type prologue prefix at (entry - 8),
 * so Clang's -fsanitize=function check must be suppressed on the trampoline wrappers. */
#if defined(__clang__)
#define BTRC_EXEC_MEM_TRAMPOLINE_ __attribute__((no_sanitize("function")))
#else
#define BTRC_EXEC_MEM_TRAMPOLINE_
#endif

BTRC_EXEC_MEM_TRAMPOLINE_
uint64_t btrcExecMemCall0(const BtrcExecMem *mem, size_t entryOffset) {
	uintptr_t addr = (uintptr_t)execEntry(mem, entryOffset);
	if (addr == 0u) { return UINT64_C(0); }
	BtrcExecFn0_ fn = NULL;
	memcpy(&fn, &addr, sizeof fn);
	return fn();
}

BTRC_EXEC_MEM_TRAMPOLINE_
uint64_t btrcExecMemCall1(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0) {
	uintptr_t addr = (uintptr_t)execEntry(mem, entryOffset);
	if (addr == 0u) { return UINT64_C(0); }
	BtrcExecFn1_ fn = NULL;
	memcpy(&fn, &addr, sizeof fn);
	return fn(a0);
}

BTRC_EXEC_MEM_TRAMPOLINE_
uint64_t btrcExecMemCall2(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1) {
	uintptr_t addr = (uintptr_t)execEntry(mem, entryOffset);
	if (addr == 0u) { return UINT64_C(0); }
	BtrcExecFn2_ fn = NULL;
	memcpy(&fn, &addr, sizeof fn);
	return fn(a0, a1);
}

BTRC_EXEC_MEM_TRAMPOLINE_
uint64_t btrcExecMemCall3(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1, uint64_t a2) {
	uintptr_t addr = (uintptr_t)execEntry(mem, entryOffset);
	if (addr == 0u) { return UINT64_C(0); }
	BtrcExecFn3_ fn = NULL;
	memcpy(&fn, &addr, sizeof fn);
	return fn(a0, a1, a2);
}

BTRC_EXEC_MEM_TRAMPOLINE_
uint64_t btrcExecMemCall4(const BtrcExecMem *mem, size_t entryOffset, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) {
	uintptr_t addr = (uintptr_t)execEntry(mem, entryOffset);
	if (addr == 0u) { return UINT64_C(0); }
	BtrcExecFn4_ fn = NULL;
	memcpy(&fn, &addr, sizeof fn);
	return fn(a0, a1, a2, a3);
}
