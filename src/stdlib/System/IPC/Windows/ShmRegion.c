/* Shared regions on Windows.
 *
 * A region is a page-file-backed file mapping named in the session's own
 * namespace ("Local\"), so it reaches the processes of one logon session and
 * needs no privilege. It lives as long as a process holds it open: there is
 * nothing to remove, and nothing left to open once every endpoint has closed.
 * WaitOnAddress only reaches threads of the calling process, so waiters use
 * two named auto-reset events beside the mapping instead. */

#include "../ShmRing.h"
#include "../ShmRingPlatform.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <windows.h>

#include <stdbool.h>

static HANDLE winRegionCreate(const uint16_t *name, uint64_t bytes) {
	SECURITY_ATTRIBUTES attributes = {sizeof attributes, NULL, FALSE};
	return CreateFileMappingW(INVALID_HANDLE_VALUE, name ? NULL : &attributes, PAGE_READWRITE,
	                          (DWORD)(bytes >> 32), (DWORD)bytes, name);
}

static HANDLE winRegionOpen(const uint16_t *name) { return OpenFileMappingW(FILE_MAP_ALL_ACCESS, FALSE, name); }
static void *winRegionMap(HANDLE object) { return MapViewOfFile(object, FILE_MAP_ALL_ACCESS, 0, 0, 0); }

static size_t winRegionBytes(void *base) {
	MEMORY_BASIC_INFORMATION info;
	return VirtualQuery(base, &info, sizeof info) ? info.RegionSize : 0;
}

static HANDLE winRegionDuplicate(HANDLE object) {
	HANDLE process = GetCurrentProcess(), own = NULL;
	return DuplicateHandle(process, object, process, &own, 0, FALSE, DUPLICATE_SAME_ACCESS) ? own : NULL;
}

static HANDLE winRegionEvent(const uint16_t *name) { return CreateEventW(NULL, FALSE, FALSE, name); }
static HANDLE winRegionHandle(int descriptor) { return (HANDLE)(intptr_t)descriptor; }
static int winRegionDescriptor(HANDLE object) { return (int)(intptr_t)object; }

static HANDLE winRegionProcess(uint32_t pid) {
	return OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
}

static bool winRegionCreated(HANDLE process, uint64_t *birth) {
	FILETIME created, exited, kernel, user;
	if (!GetProcessTimes(process, &created, &exited, &kernel, &user)) return false;
	*birth = ((uint64_t)created.dwHighDateTime << 32) | created.dwLowDateTime;
	return true;
}

#include "WinShmRegionPolicy.generated.h"

_Static_assert(sizeof(WCHAR) == sizeof(uint16_t), "Windows region names require UTF-16");
_Static_assert(WIN_REGION_UNITS == BTRC_SHM_NAME_LIMIT + 32, "Windows region name limit");
_Static_assert((int)WIN_WAIT_DATA == (int)BTRC_SHM_WAIT_DATA && (int)WIN_WAIT_SPACE == (int)BTRC_SHM_WAIT_SPACE,
               "Windows region event order");
_Static_assert(WIN_FILE_NOT_FOUND == ERROR_FILE_NOT_FOUND && WIN_ACCESS_DENIED == ERROR_ACCESS_DENIED &&
               WIN_ALREADY_EXISTS == ERROR_ALREADY_EXISTS && WIN_WAIT_TIMEOUT == WAIT_TIMEOUT, "Windows region codes");
#define REGION_CHECK(local, abi) _Static_assert((int)WIN_##local == (int)BTRC_SHM_RING_##abi, "Windows region " #local)
REGION_CHECK(REGION_OK, ERROR_NONE);
REGION_CHECK(REGION_NAME, ERROR_NAME);
REGION_CHECK(REGION_EXISTS, ERROR_EXISTS);
REGION_CHECK(REGION_ABSENT, ERROR_ABSENT);
REGION_CHECK(REGION_UNSUPPORTED, ERROR_UNSUPPORTED);
REGION_CHECK(REGION_SYSTEM, ERROR_SYSTEM);
REGION_CHECK(REGION_MEMORY, ERROR_MEMORY);
REGION_CHECK(CAN_NAME, CAN_NAME);
REGION_CHECK(CAN_CROSS_PROCESS, CAN_CROSS_PROCESS);
REGION_CHECK(CAN_BLOCK, CAN_BLOCK);
REGION_CHECK(CAN_DETECT_CRASH, CAN_DETECT_CRASH);
REGION_CHECK(CAN_KERNEL_WAIT, CAN_KERNEL_WAIT);
#undef REGION_CHECK

void btrcShmPlatformWait(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word, uint32_t expected, int milliseconds) {
	WinRegionEvents *events = (WinRegionEvents *)mapping->system;
	if (atomic_load(word) != expected) { return; }
	WaitForSingleObject(events->wake[which], (DWORD)milliseconds);
}

void btrcShmPlatformWake(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word) {
	WinRegionEvents *events = (WinRegionEvents *)mapping->system;
	(void)word;
	SetEvent(events->wake[which]);
}
