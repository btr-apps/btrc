/* ColumnTable's native side: the file, its mapping, the single-writer lock
 * and the atomic rewrite. See ColumnTable.h for the layout.
 *
 * One process writes; any number read. The writer holds an exclusive lock
 * on the file (flock on Unix; on Windows it alone opens the file for
 * writing). Rows it appends and blob bytes it adds become visible to readers
 * at commit, when the row count and generation are stored with release
 * order. A cell set on a committed row is visible as soon as it is stored.
 * A table that needs more rows or blob than its file holds is rewritten: a
 * new file with twice the room is filled, flushed, and renamed over the old
 * one, whose header is then marked replaced so that readers follow it. */

#if !defined(_WIN32) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif

#include "ColumnTable.h"

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ColumnTablePolicy.generated.h"

#if defined(_WIN32)
#include <windows.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

/* Put the publication atomics in their v1 slots between the two immutable
 * sections of the generated layout. */
typedef struct TableHeader {
	ColumnFormat format;
	_Atomic uint32_t rows;
	_Atomic uint32_t replaced;
	_Atomic uint64_t generation;
	_Atomic uint64_t blobUsed;
	ColumnData data;
} TableHeader;

_Static_assert(sizeof(ColumnDescriptor) == 48, "column descriptor layout");
_Static_assert(sizeof(ColumnPlace) == 8, "string cell layout");
_Static_assert((int)TableStorage_TABLE_U8 == BTRC_COLUMN_U8 && (int)TableStorage_TABLE_U16 == BTRC_COLUMN_U16 &&
	(int)TableStorage_TABLE_U32 == BTRC_COLUMN_U32 && (int)TableStorage_TABLE_I32 == BTRC_COLUMN_I32 &&
	(int)TableStorage_TABLE_I64 == BTRC_COLUMN_I64 && (int)TableStorage_TABLE_F32 == BTRC_COLUMN_F32 &&
	(int)TableStorage_TABLE_F64 == BTRC_COLUMN_F64 && (int)TableStorage_TABLE_STRING == BTRC_COLUMN_STRING,
	"column type ABI");
_Static_assert(offsetof(TableHeader, rows) == 32, "table row publication");
_Static_assert(offsetof(TableHeader, replaced) == 36, "table replacement flag");
_Static_assert(offsetof(TableHeader, generation) == 40, "table generation");
_Static_assert(offsetof(TableHeader, blobUsed) == 48, "table blob publication");
_Static_assert(offsetof(TableHeader, data) == 56, "table blob layout");
_Static_assert(offsetof(TableHeader, data) + offsetof(ColumnData, columns) == 128, "table header layout");
_Static_assert(sizeof(TableHeader) <= TableFormatLimits_TABLE_HEADER_BYTES, "table header layout");

_Static_assert((int)TABLE_OK == BTRC_COLUMN_ERROR_NONE && (int)TABLE_SCHEMA == BTRC_COLUMN_ERROR_SCHEMA &&
	(int)TABLE_FORMAT == BTRC_COLUMN_ERROR_FORMAT && (int)TABLE_MISMATCH == BTRC_COLUMN_ERROR_MISMATCH &&
	(int)TABLE_LOCKED == BTRC_COLUMN_ERROR_LOCKED && (int)TABLE_SYSTEM == BTRC_COLUMN_ERROR_SYSTEM &&
	(int)TABLE_MEMORY == BTRC_COLUMN_ERROR_MEMORY && (int)TABLE_RANGE == BTRC_COLUMN_ERROR_RANGE,
	"column error ABI");

/* The path and atomic reference count belong to the stable handle.
 * The mapping is the only state transferred by a rewrite. */
struct BtrcColumnTable {
	atomic_int references;
	ColumnState state;
	char path[];
};

static BtrcColumnTable *tableNew(size_t pathBytes) {
	if (pathBytes > SIZE_MAX - sizeof(BtrcColumnTable)) { return NULL; }
	BtrcColumnTable *table = calloc(1, sizeof *table + pathBytes);
	if (table != NULL) { atomic_init(&table->references, 1); }
	return table;
}

static ColumnState *tableState(BtrcColumnTable *table) { return &table->state; }
static char *tablePath(BtrcColumnTable *table) { return table->path; }
static TableHeader *tableHeader(BtrcColumnTable *table) { return (TableHeader *)(void *)table->state.base; }

static _Thread_local int tableLastError;
static _Thread_local int tableSystemError;

static BtrcColumnTable *tableFail(int error, int systemError) {
	tableLastError = error;
	tableSystemError = systemError;
	return NULL;
}

int btrcColumnTableLastError(void) { return tableLastError; }
int btrcColumnTableSystemError(void) { return tableSystemError; }

static int tableSystemCode(void) { return tableSystemError; }

static int lastSystemError(void) {
#if defined(_WIN32)
	return (int)GetLastError();
#else
	return errno;
#endif
}

/* ---- files ---- */

#if defined(_WIN32)
static wchar_t *widen(const char *path) {
	int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
	if (units <= 0) { return NULL; }
	wchar_t *wide = (wchar_t *)malloc((size_t)units * sizeof(wchar_t));
	if (wide != NULL && MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, units) != units) {
		free(wide);
		return NULL;
	}
	return wide;
}
#endif

static void tableCloseFile(ColumnState *state) {
#if defined(_WIN32)
	if (state->base != NULL) { UnmapViewOfFile(state->base); }
	if (state->file.section != NULL) { CloseHandle(state->file.section); }
	if (state->file.handle != NULL) { CloseHandle(state->file.handle); }
#else
	if (state->base != NULL) { munmap(state->base, (size_t)state->bytes); }
	if (state->file.descriptor >= 0) { close(state->file.descriptor); }
#endif
}

static int tableOpenFile(ColumnState *state, const char *path, int create) {
	int writable = state->writable;
#if defined(_WIN32)
	wchar_t *wide = widen(path);
	if (wide == NULL) { return BTRC_COLUMN_ERROR_MEMORY; }
	/* A writer may rename its new file over the table, which needs DELETE. */
	DWORD access = writable ? GENERIC_READ | GENERIC_WRITE | DELETE : GENERIC_READ;
	/* A writer shares no writing, so a second writer is refused; everyone
	 * shares deletion, so a rewrite can rename over a file others map. */
	DWORD share = writable ? FILE_SHARE_READ | FILE_SHARE_DELETE : FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
	HANDLE file = CreateFileW(wide, access, share, NULL, create ? CREATE_NEW : OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	DWORD error = GetLastError();
	free(wide);
	if (file == INVALID_HANDLE_VALUE) {
		tableSystemError = (int)error;
		if (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND) { return BTRC_COLUMN_ERROR_ABSENT; }
		return error == ERROR_SHARING_VIOLATION ? BTRC_COLUMN_ERROR_LOCKED : BTRC_COLUMN_ERROR_SYSTEM;
	}
	state->file.handle = file;
	if (!create) {
		LARGE_INTEGER size;
		if (!GetFileSizeEx(state->file.handle, &size)) {
			tableSystemError = lastSystemError();
			return BTRC_COLUMN_ERROR_SYSTEM;
		}
		state->bytes = (uint64_t)size.QuadPart;
	}
#else
	int flags = (writable ? O_RDWR : O_RDONLY) | O_CLOEXEC | (create ? O_CREAT | O_EXCL : 0);
	state->file.descriptor = open(path, flags, 0644);
	if (state->file.descriptor < 0) {
		tableSystemError = errno;
		return errno == ENOENT ? BTRC_COLUMN_ERROR_ABSENT : BTRC_COLUMN_ERROR_SYSTEM;
	}
	if (writable && flock(state->file.descriptor, LOCK_EX | LOCK_NB) != 0) {
		tableSystemError = errno;
		return errno == EWOULDBLOCK ? BTRC_COLUMN_ERROR_LOCKED : BTRC_COLUMN_ERROR_SYSTEM;
	}
	if (create) {
		if (ftruncate(state->file.descriptor, (off_t)state->bytes) != 0) {
			tableSystemError = errno;
			return BTRC_COLUMN_ERROR_SYSTEM;
		}
	} else {
		struct stat status;
		if (fstat(state->file.descriptor, &status) != 0) {
			tableSystemError = errno;
			return BTRC_COLUMN_ERROR_SYSTEM;
		}
		state->bytes = (uint64_t)status.st_size;
	}
#endif
	return BTRC_COLUMN_ERROR_NONE;
}

static int tableMapView(ColumnState *state) {
	uint64_t bytes = state->bytes;
	int writable = state->writable;
#if defined(_WIN32)
	state->file.section = CreateFileMappingW(state->file.handle, NULL, writable ? PAGE_READWRITE : PAGE_READONLY, (DWORD)(bytes >> 32), (DWORD)bytes, NULL);
	if (state->file.section == NULL) {
		tableSystemError = (int)GetLastError();
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
	state->base = (unsigned char *)MapViewOfFile(state->file.section, writable ? FILE_MAP_WRITE : FILE_MAP_READ, 0, 0, (SIZE_T)bytes);
	if (state->base == NULL) {
		tableSystemError = (int)GetLastError();
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
#else
	void *base = mmap(NULL, (size_t)bytes, PROT_READ | (writable ? PROT_WRITE : 0), MAP_SHARED, state->file.descriptor, 0);
	if (base == MAP_FAILED) {
		tableSystemError = errno;
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
	state->base = (unsigned char *)base;
#endif
	TableHeader *header = (TableHeader *)(void *)state->base;
	state->data = &header->data;
	state->format = &header->format;
	return BTRC_COLUMN_ERROR_NONE;
}

static int tableFlush(BtrcColumnTable *table) {
	ColumnState *state = &table->state;
#if defined(_WIN32)
	int result = FlushViewOfFile(state->base, 0) && FlushFileBuffers(state->file.handle) ? 0 : -1;
#else
	int result = msync(state->base, (size_t)state->bytes, MS_SYNC);
#endif
	if (result != 0) { tableSystemError = lastSystemError(); }
	return result;
}

#if defined(_WIN32)
/* FILE_RENAME_INFO with the flags member of Windows 10 1607, whose header
 * declaration depends on _WIN32_WINNT. */
typedef struct RenameRequest {
	DWORD flags;
	HANDLE rootDirectory;
	DWORD nameBytes;
	WCHAR name[1];
} RenameRequest;

#define RENAME_INFO_EX ((FILE_INFO_BY_HANDLE_CLASS)22)
#define RENAME_REPLACE_IF_EXISTS 0x1u
#define RENAME_POSIX_SEMANTICS 0x2u
#endif

/* Renames the open file `from` over `to` in one step. On Windows readers
 * keep their mapping of the old file: POSIX semantics replace a file others
 * have open, which MoveFileEx, the fallback before Windows 10 1607, does
 * not. */
static int tableReplace(BtrcColumnTable *from, const char *fromPath, const char *to) {
#if defined(_WIN32)
	wchar_t *target = widen(to);
	if (target == NULL) { tableSystemError = ERROR_NOT_ENOUGH_MEMORY; return -1; }
	size_t nameBytes = wcslen(target) * sizeof(wchar_t);
	RenameRequest *request = (RenameRequest *)calloc(1, sizeof(RenameRequest) + nameBytes);
	BOOL renamed = FALSE;
	if (request != NULL) {
		request->flags = RENAME_REPLACE_IF_EXISTS | RENAME_POSIX_SEMANTICS;
		request->nameBytes = (DWORD)nameBytes;
		memcpy(request->name, target, nameBytes);
		renamed = SetFileInformationByHandle(from->state.file.handle, RENAME_INFO_EX, request, (DWORD)(sizeof(RenameRequest) + nameBytes));
		free(request);
	}
	if (!renamed) {
		wchar_t *source = widen(fromPath);
		renamed = source != NULL && MoveFileExW(source, target, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
		if (!renamed) { tableSystemError = source == NULL ? ERROR_NOT_ENOUGH_MEMORY : lastSystemError(); }
		free(source);
	}
	free(target);
	return renamed ? 0 : -1;
#else
	(void)from;
	int result = rename(fromPath, to);
	if (result != 0) { tableSystemError = lastSystemError(); }
	return result;
#endif
}

static void tableRemove(const char *path) {
#if defined(_WIN32)
	wchar_t *wide = widen(path);
	if (wide != NULL) { DeleteFileW(wide); }
	free(wide);
#else
	unlink(path);
#endif
}

static uint32_t tableProcess(void) {
#if defined(_WIN32)
	return (uint32_t)GetCurrentProcessId();
#else
	return (uint32_t)getpid();
#endif
}

void btrcColumnTableRetain(BtrcColumnTableRef table) {
	if (table != NULL) { atomic_fetch_add_explicit(&table->references, 1, memory_order_relaxed); }
}

static bool tableLastReference(BtrcColumnTable *table) {
	return atomic_fetch_sub_explicit(&table->references, 1, memory_order_acq_rel) == 1;
}

static void tableMarkReplaced(BtrcColumnTable *table) { atomic_store(&tableHeader(table)->replaced, 1u); }
static uint32_t tablePublishedRows(BtrcColumnTable *table) { return atomic_load(&tableHeader(table)->rows); }
static uint64_t tablePublishedBlob(BtrcColumnTable *table) { return atomic_load(&tableHeader(table)->blobUsed); }
static uint64_t tableGeneration(BtrcColumnTable *table) { return atomic_load(&tableHeader(table)->generation); }
static int tableReplaced(BtrcColumnTable *table) { return atomic_load(&tableHeader(table)->replaced) != 0u; }

static void tablePublish(BtrcColumnTable *table, uint32_t rows, uint64_t used, uint64_t generation, int commit) {
	TableHeader *header = tableHeader(table);
	atomic_store_explicit(&header->blobUsed, used, memory_order_release);
	atomic_store_explicit(&header->rows, rows, memory_order_release);
	atomic_store_explicit(&header->generation, generation, memory_order_release);
#if defined(__EMSCRIPTEN__)
	/* Emscripten maps a copy of the file and writes it back on msync. */
	if (commit) { tableFlush(table); }
#else
	(void)commit;
#endif
}
