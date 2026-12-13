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

#define TABLE_MAGIC UINT64_C(0x3142544C4F435442) /* "BTCOLTB1" */
#define TABLE_VERSION 1u
#define TABLE_HEADER_BYTES 4096u
#define TABLE_MAXIMUM_COLUMNS 64
#define TABLE_NAME_BYTES 32
#define TABLE_MAXIMUM_ROWS (1 << 30)
#define TABLE_MAXIMUM_BLOB UINT64_C(0xFFFFFFFF)

typedef struct ColumnDescriptor {
	char name[TABLE_NAME_BYTES];
	uint32_t type;
	uint32_t width;
	uint64_t offset;
} ColumnDescriptor;

typedef struct TableHeader {
	uint64_t magic;
	uint32_t version;
	uint32_t headerBytes;
	uint64_t schemaHash;
	uint32_t columnCount;
	uint32_t capacity;
	_Atomic uint32_t rows;
	_Atomic uint32_t replaced;
	_Atomic uint64_t generation;
	_Atomic uint64_t blobUsed;
	uint64_t blobCapacity;
	uint64_t blobOffset;
	uint64_t fileBytes;
	uint8_t reserved[48];
	ColumnDescriptor columns[TABLE_MAXIMUM_COLUMNS]; /* 128 */
} TableHeader;

_Static_assert(sizeof(ColumnDescriptor) == 48, "column descriptor layout");
_Static_assert(offsetof(TableHeader, columns) == 128, "table header layout");
_Static_assert(sizeof(TableHeader) <= TABLE_HEADER_BYTES, "table header layout");

typedef struct Schema {
	int count;
	char names[TABLE_MAXIMUM_COLUMNS][TABLE_NAME_BYTES];
	uint32_t types[TABLE_MAXIMUM_COLUMNS];
	uint64_t hash;
} Schema;

typedef struct BtrcColumnTable BtrcColumnTable;

struct BtrcColumnTable {
	atomic_int references;
	char *path;
	int writable;
#if defined(_WIN32)
	HANDLE file;
	HANDLE section;
#else
	int descriptor;
#endif
	unsigned char *base;
	uint64_t bytes;
	TableHeader *header;
	uint32_t rows;      /* the writer's rows, committed or not */
	uint64_t blobUsed;  /* the writer's blob end */
	uint64_t generation;
};

static _Thread_local int tableLastError;
static _Thread_local int tableSystemError;

static BtrcColumnTable *tableFail(int error, int systemError) {
	tableLastError = error;
	tableSystemError = systemError;
	return NULL;
}

int btrcColumnTableLastError(void) { return tableLastError; }
int btrcColumnTableSystemError(void) { return tableSystemError; }

static int lastSystemError(void) {
#if defined(_WIN32)
	return (int)GetLastError();
#else
	return errno;
#endif
}

/* ---- schema ---- */

static uint32_t typeWidth(uint32_t type) {
	switch (type) {
	case BTRC_COLUMN_U8: return 1;
	case BTRC_COLUMN_U16: return 2;
	case BTRC_COLUMN_U32:
	case BTRC_COLUMN_I32:
	case BTRC_COLUMN_F32: return 4;
	case BTRC_COLUMN_I64:
	case BTRC_COLUMN_F64:
	case BTRC_COLUMN_STRING: return 8;
	default: return 0;
	}
}

static uint32_t typeNamed(const char *text, size_t length) {
	static const char *const names[] = {"u8", "u16", "u32", "i32", "i64", "f32", "f64", "string"};
	for (uint32_t i = 0; i < 8; i++) {
		if (strlen(names[i]) == length && memcmp(names[i], text, length) == 0) { return i + 1u; }
	}
	return 0;
}

static int schemaParse(const char *text, Schema *schema) {
	memset(schema, 0, sizeof *schema);
	uint64_t hash = UINT64_C(14695981039346656037);
	if (text == NULL || *text == '\0') { return 0; }
	const char *cursor = text;
	for (;;) {
		const char *colon = strchr(cursor, ':');
		if (colon == NULL || schema->count == TABLE_MAXIMUM_COLUMNS) { return 0; }
		size_t nameLength = (size_t)(colon - cursor);
		if (nameLength == 0 || nameLength >= TABLE_NAME_BYTES) { return 0; }
		for (size_t i = 0; i < nameLength; i++) {
			char c = cursor[i];
			if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) { return 0; }
		}
		const char *type = colon + 1;
		const char *end = strchr(type, ',');
		size_t typeLength = end == NULL ? strlen(type) : (size_t)(end - type);
		uint32_t kind = typeNamed(type, typeLength);
		if (kind == 0) { return 0; }
		for (int i = 0; i < schema->count; i++) {
			if (strlen(schema->names[i]) == nameLength && memcmp(schema->names[i], cursor, nameLength) == 0) { return 0; }
		}
		memcpy(schema->names[schema->count], cursor, nameLength);
		schema->types[schema->count] = kind;
		schema->count++;
		for (const char *c = cursor; c < type + typeLength; c++) { hash = (hash ^ (unsigned char)*c) * UINT64_C(1099511628211); }
		hash = (hash ^ ',') * UINT64_C(1099511628211);
		if (end == NULL) { break; }
		cursor = end + 1;
	}
	schema->hash = hash;
	return 1;
}

static uint64_t align64(uint64_t value) { return (value + 63u) & ~(uint64_t)63u; }

/* Fills a header for `schema` with room for `capacity` rows and `blob`
 * bytes, and returns the file size it needs. */
static uint64_t layout(TableHeader *header, const Schema *schema, uint32_t capacity, uint64_t blob) {
	memset(header, 0, sizeof *header);
	header->magic = TABLE_MAGIC;
	header->version = TABLE_VERSION;
	header->headerBytes = TABLE_HEADER_BYTES;
	header->schemaHash = schema->hash;
	header->columnCount = (uint32_t)schema->count;
	header->capacity = capacity;
	uint64_t offset = TABLE_HEADER_BYTES;
	for (int i = 0; i < schema->count; i++) {
		ColumnDescriptor *column = &header->columns[i];
		memcpy(column->name, schema->names[i], TABLE_NAME_BYTES);
		column->type = schema->types[i];
		column->width = typeWidth(schema->types[i]);
		column->offset = offset;
		offset = align64(offset + (uint64_t)capacity * column->width);
	}
	header->blobOffset = offset;
	header->blobCapacity = blob;
	header->fileBytes = offset + blob;
	return header->fileBytes;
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

static void tableUnmap(BtrcColumnTable *table) {
#if defined(_WIN32)
	if (table->base != NULL) { UnmapViewOfFile(table->base); }
	if (table->section != NULL) { CloseHandle(table->section); }
	if (table->file != INVALID_HANDLE_VALUE) { CloseHandle(table->file); }
	table->section = NULL;
	table->file = INVALID_HANDLE_VALUE;
#else
	if (table->base != NULL) { munmap(table->base, (size_t)table->bytes); }
	if (table->descriptor >= 0) { close(table->descriptor); }
	table->descriptor = -1;
#endif
	table->base = NULL;
	table->header = NULL;
	table->bytes = 0;
}

/* Opens `path`, for writing (`create`: a new file of `bytes`, which must not
 * exist) or reading, locks it when writing, and maps it. */
static int tableMap(BtrcColumnTable *table, const char *path, int writable, int create, uint64_t bytes) {
#if defined(_WIN32)
	wchar_t *wide = widen(path);
	if (wide == NULL) { return BTRC_COLUMN_ERROR_MEMORY; }
	/* A writer may rename its new file over the table, which needs DELETE. */
	DWORD access = writable ? GENERIC_READ | GENERIC_WRITE | DELETE : GENERIC_READ;
	/* A writer shares no writing, so a second writer is refused; everyone
	 * shares deletion, so a rewrite can rename over a file others map. */
	DWORD share = writable ? FILE_SHARE_READ | FILE_SHARE_DELETE : FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
	table->file = CreateFileW(wide, access, share, NULL, create ? CREATE_NEW : OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	free(wide);
	if (table->file == INVALID_HANDLE_VALUE) {
		DWORD error = GetLastError();
		tableSystemError = (int)error;
		if (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND) { return BTRC_COLUMN_ERROR_ABSENT; }
		return error == ERROR_SHARING_VIOLATION ? BTRC_COLUMN_ERROR_LOCKED : BTRC_COLUMN_ERROR_SYSTEM;
	}
	if (!create) {
		LARGE_INTEGER size;
		if (!GetFileSizeEx(table->file, &size)) { return BTRC_COLUMN_ERROR_SYSTEM; }
		bytes = (uint64_t)size.QuadPart;
	}
	if (bytes < TABLE_HEADER_BYTES || (uint64_t)(size_t)bytes != bytes) { return BTRC_COLUMN_ERROR_FORMAT; }
	table->section = CreateFileMappingW(table->file, NULL, writable ? PAGE_READWRITE : PAGE_READONLY, (DWORD)(bytes >> 32), (DWORD)bytes, NULL);
	if (table->section == NULL) {
		tableSystemError = (int)GetLastError();
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
	table->base = (unsigned char *)MapViewOfFile(table->section, writable ? FILE_MAP_WRITE : FILE_MAP_READ, 0, 0, (SIZE_T)bytes);
	if (table->base == NULL) {
		tableSystemError = (int)GetLastError();
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
#else
	int flags = (writable ? O_RDWR : O_RDONLY) | O_CLOEXEC | (create ? O_CREAT | O_EXCL : 0);
	table->descriptor = open(path, flags, 0644);
	if (table->descriptor < 0) {
		tableSystemError = errno;
		return errno == ENOENT ? BTRC_COLUMN_ERROR_ABSENT : BTRC_COLUMN_ERROR_SYSTEM;
	}
	if (writable && flock(table->descriptor, LOCK_EX | LOCK_NB) != 0) {
		tableSystemError = errno;
		return errno == EWOULDBLOCK ? BTRC_COLUMN_ERROR_LOCKED : BTRC_COLUMN_ERROR_SYSTEM;
	}
	if (create) {
		if (ftruncate(table->descriptor, (off_t)bytes) != 0) {
			tableSystemError = errno;
			return BTRC_COLUMN_ERROR_SYSTEM;
		}
	} else {
		struct stat status;
		if (fstat(table->descriptor, &status) != 0) {
			tableSystemError = errno;
			return BTRC_COLUMN_ERROR_SYSTEM;
		}
		bytes = (uint64_t)status.st_size;
	}
	if (bytes < TABLE_HEADER_BYTES || (uint64_t)(size_t)bytes != bytes) { return BTRC_COLUMN_ERROR_FORMAT; }
	void *base = mmap(NULL, (size_t)bytes, PROT_READ | (writable ? PROT_WRITE : 0), MAP_SHARED, table->descriptor, 0);
	if (base == MAP_FAILED) {
		tableSystemError = errno;
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
	table->base = (unsigned char *)base;
#endif
	table->bytes = bytes;
	table->header = (TableHeader *)(void *)table->base;
	return BTRC_COLUMN_ERROR_NONE;
}

static int tableFlush(BtrcColumnTable *table) {
#if defined(_WIN32)
	return FlushViewOfFile(table->base, 0) && FlushFileBuffers(table->file) ? 0 : -1;
#else
	return msync(table->base, (size_t)table->bytes, MS_SYNC);
#endif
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
static int replaceFile(BtrcColumnTable *from, const char *fromPath, const char *to) {
#if defined(_WIN32)
	wchar_t *target = widen(to);
	if (target == NULL) { return -1; }
	size_t nameBytes = wcslen(target) * sizeof(wchar_t);
	RenameRequest *request = (RenameRequest *)calloc(1, sizeof(RenameRequest) + nameBytes);
	BOOL renamed = FALSE;
	if (request != NULL) {
		request->flags = RENAME_REPLACE_IF_EXISTS | RENAME_POSIX_SEMANTICS;
		request->nameBytes = (DWORD)nameBytes;
		memcpy(request->name, target, nameBytes);
		renamed = SetFileInformationByHandle(from->file, RENAME_INFO_EX, request, (DWORD)(sizeof(RenameRequest) + nameBytes));
		free(request);
	}
	if (!renamed) {
		wchar_t *source = widen(fromPath);
		renamed = source != NULL && MoveFileExW(source, target, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
		free(source);
	}
	free(target);
	return renamed ? 0 : -1;
#else
	(void)from;
	return rename(fromPath, to);
#endif
}

static void removeFile(const char *path) {
#if defined(_WIN32)
	wchar_t *wide = widen(path);
	if (wide != NULL) { DeleteFileW(wide); }
	free(wide);
#else
	unlink(path);
#endif
}

static int validate(const BtrcColumnTable *table, const Schema *schema) {
	const TableHeader *header = table->header;
	if (header->magic != TABLE_MAGIC || header->version != TABLE_VERSION || header->headerBytes != TABLE_HEADER_BYTES) { return BTRC_COLUMN_ERROR_FORMAT; }
	if (header->columnCount == 0 || header->columnCount > TABLE_MAXIMUM_COLUMNS || header->fileBytes > table->bytes) { return BTRC_COLUMN_ERROR_FORMAT; }
	if (header->capacity == 0 || header->capacity > TABLE_MAXIMUM_ROWS || atomic_load(&table->header->rows) > header->capacity) { return BTRC_COLUMN_ERROR_FORMAT; }
	if (header->blobCapacity > TABLE_MAXIMUM_BLOB || atomic_load(&table->header->blobUsed) > header->blobCapacity) { return BTRC_COLUMN_ERROR_FORMAT; }
	if (schema != NULL && (header->schemaHash != schema->hash || header->columnCount != (uint32_t)schema->count)) { return BTRC_COLUMN_ERROR_MISMATCH; }
	/* Reconstruct the canonical layout from bounded fields. Never add an
	 * untrusted offset to a length before checking for overflow. */
	uint64_t offset = TABLE_HEADER_BYTES;
	for (uint32_t i = 0; i < header->columnCount; i++) {
		const ColumnDescriptor *column = &header->columns[i];
		if (typeWidth(column->type) == 0 || column->width != typeWidth(column->type) || column->offset != offset) { return BTRC_COLUMN_ERROR_FORMAT; }
		if (schema && (column->type != schema->types[i] || memcmp(column->name, schema->names[i], TABLE_NAME_BYTES) != 0)) { return BTRC_COLUMN_ERROR_MISMATCH; }
		offset = align64(offset + (uint64_t)header->capacity * column->width);
	}
	if (header->blobOffset != offset || header->fileBytes != offset + header->blobCapacity) { return BTRC_COLUMN_ERROR_FORMAT; }
	return BTRC_COLUMN_ERROR_NONE;
}

static BtrcColumnTable *tableAllocate(const char *path, int writable) {
	BtrcColumnTable *table = (BtrcColumnTable *)calloc(1, sizeof *table);
	size_t length = strlen(path);
	char *copy = table == NULL ? NULL : (char *)malloc(length + 1);
	if (copy == NULL) {
		free(table);
		return NULL;
	}
	memcpy(copy, path, length + 1);
	atomic_init(&table->references, 1);
	table->path = copy;
	table->writable = writable;
#if defined(_WIN32)
	table->file = INVALID_HANDLE_VALUE;
#else
	table->descriptor = -1;
#endif
	return table;
}

static BtrcColumnTable *tableRelease(BtrcColumnTable *table, int error) {
	int systemError = tableSystemError;
	tableUnmap(table);
	free(table->path);
	free(table);
	return tableFail(error, systemError);
}

/* "<path>.rewrite-<pid>": beside the table, so the rename stays in one
 * directory and one file system. */
static char *rewritePath(const char *path) {
	size_t length = strlen(path) + 32;
	char *temporary = (char *)malloc(length);
#if defined(_WIN32)
	unsigned long process = (unsigned long)GetCurrentProcessId();
#else
	unsigned long process = (unsigned long)getpid();
#endif
	if (temporary != NULL) { snprintf(temporary, length, "%s.rewrite-%lu", path, process); }
	return temporary;
}

/* Builds a table file beside `path` with `capacity` rows and `blob` bytes,
 * copying `rows` rows and the referenced strings of `source` when given,
 * publishing `published` of them, and renames it over `path`. The new file
 * stays open and locked in `into`. */
static int tableWrite(BtrcColumnTable *into, const Schema *schema, const BtrcColumnTable *source, uint32_t rows, uint32_t published, uint32_t capacity, uint64_t blob, uint64_t generation) {
	TableHeader plan;
	uint64_t bytes = layout(&plan, schema, capacity, blob);
	char *temporary = rewritePath(into->path);
	if (temporary == NULL) { return BTRC_COLUMN_ERROR_MEMORY; }
	removeFile(temporary);
	int error = tableMap(into, temporary, 1, 1, bytes);
	if (error != BTRC_COLUMN_ERROR_NONE) {
		tableUnmap(into);
		removeFile(temporary);
		free(temporary);
		return error;
	}
	TableHeader *header = into->header;
	memcpy(header, &plan, sizeof plan);
	uint64_t used = 0;
	if (source != NULL) {
		const TableHeader *old = source->header;
		for (uint32_t i = 0; i < header->columnCount; i++) {
			ColumnDescriptor *column = &header->columns[i];
			memcpy(into->base + column->offset, source->base + old->columns[i].offset, (size_t)rows * column->width);
			if (column->type != BTRC_COLUMN_STRING) { continue; }
			/* Strings move to the new blob one by one, so that bytes no cell
			 * refers to any more are left behind. */
			for (uint32_t row = 0; row < rows; row++) {
				unsigned char *cell = into->base + column->offset + (size_t)row * 8u;
				uint32_t place[2];
				memcpy(place, cell, sizeof place);
				if ((uint64_t)place[0] + place[1] > old->blobCapacity) { place[1] = 0; }
				if ((uint64_t)place[1] > blob - used) {
					tableUnmap(into);
					removeFile(temporary);
					free(temporary);
					return BTRC_COLUMN_ERROR_FORMAT;
				}
				if (place[1] != 0u) { memcpy(into->base + header->blobOffset + used, source->base + old->blobOffset + place[0], place[1]); }
				place[0] = (uint32_t)used;
				memcpy(cell, place, sizeof place);
				used += place[1];
			}
		}
	}
	atomic_store(&header->rows, published);
	atomic_store(&header->blobUsed, used);
	atomic_store(&header->generation, generation);
	if (tableFlush(into) != 0 || replaceFile(into, temporary, into->path) != 0) {
		tableSystemError = lastSystemError();
		tableUnmap(into);
		removeFile(temporary);
		free(temporary);
		return BTRC_COLUMN_ERROR_SYSTEM;
	}
	free(temporary);
	into->rows = rows;
	into->blobUsed = used;
	into->generation = generation;
	return BTRC_COLUMN_ERROR_NONE;
}

BtrcColumnTableRef btrcColumnTableCreate(const char *path, const char *schemaText, int rowCapacity, long long blobCapacity) {
	Schema schema;
	if (path == NULL || !schemaParse(schemaText, &schema)) { return tableFail(BTRC_COLUMN_ERROR_SCHEMA, 0); }
	if (rowCapacity < 1 || rowCapacity > TABLE_MAXIMUM_ROWS || blobCapacity < 0 || (uint64_t)blobCapacity > TABLE_MAXIMUM_BLOB) { return tableFail(BTRC_COLUMN_ERROR_RANGE, 0); }
	BtrcColumnTable *table = tableAllocate(path, 1);
	if (table == NULL) { return tableFail(BTRC_COLUMN_ERROR_MEMORY, 0); }
	/* A table another writer has open is not replaced under it. */
	int error = tableMap(table, path, 1, 0, 0);
	tableUnmap(table);
	if (error == BTRC_COLUMN_ERROR_LOCKED) { return tableRelease(table, error); }
	error = tableWrite(table, &schema, NULL, 0, 0, (uint32_t)rowCapacity, (uint64_t)blobCapacity, 0);
	if (error != BTRC_COLUMN_ERROR_NONE) { return tableRelease(table, error); }
	tableFail(BTRC_COLUMN_ERROR_NONE, 0);
	return table;
}

BtrcColumnTableRef btrcColumnTableOpen(const char *path, const char *schemaText, int writable) {
	Schema schema;
	if (path == NULL || !schemaParse(schemaText, &schema)) { return tableFail(BTRC_COLUMN_ERROR_SCHEMA, 0); }
	BtrcColumnTable *table = tableAllocate(path, writable != 0);
	if (table == NULL) { return tableFail(BTRC_COLUMN_ERROR_MEMORY, 0); }
	int error = tableMap(table, path, writable != 0, 0, 0);
	if (error == BTRC_COLUMN_ERROR_NONE) { error = validate(table, &schema); }
	if (error != BTRC_COLUMN_ERROR_NONE) { return tableRelease(table, error); }
	table->rows = atomic_load(&table->header->rows);
	table->blobUsed = atomic_load(&table->header->blobUsed);
	table->generation = atomic_load(&table->header->generation);
	tableFail(BTRC_COLUMN_ERROR_NONE, 0);
	return table;
}

void btrcColumnTableRetain(BtrcColumnTableRef table) {
	if (table != NULL) { atomic_fetch_add_explicit(&table->references, 1, memory_order_relaxed); }
}

void btrcColumnTableClose(BtrcColumnTableRef table) {
	if (table == NULL || atomic_fetch_sub_explicit(&table->references, 1, memory_order_acq_rel) != 1) { return; }
	tableUnmap(table);
	free(table->path);
	free(table);
}

int btrcColumnTableRows(BtrcColumnTableRef table) {
	if (table->writable) { return (int)table->rows; }
	/* A reader trusts no count past the arrays it mapped. */
	uint32_t rows = atomic_load(&table->header->rows);
	return (int)(rows < table->header->capacity ? rows : table->header->capacity);
}
int btrcColumnTableCapacity(BtrcColumnTableRef table) { return (int)table->header->capacity; }
long long btrcColumnTableGeneration(BtrcColumnTableRef table) { return (long long)atomic_load(&table->header->generation); }
long long btrcColumnTableBlobBytes(BtrcColumnTableRef table) { return table->writable ? (long long)table->blobUsed : (long long)atomic_load(&table->header->blobUsed); }
int btrcColumnTableColumnCount(BtrcColumnTableRef table) { return (int)table->header->columnCount; }
int btrcColumnTableIsWritable(BtrcColumnTableRef table) { return table->writable; }

int btrcColumnTableColumnIndex(BtrcColumnTableRef table, const char *name) {
	for (uint32_t i = 0; i < table->header->columnCount; i++) {
		if (strncmp(table->header->columns[i].name, name, TABLE_NAME_BYTES) == 0) { return (int)i; }
	}
	return -1;
}

int btrcColumnTableColumnType(BtrcColumnTableRef table, int column) { return (int)table->header->columns[column].type; }

static unsigned char *cellAt(const BtrcColumnTable *table, int column, int row) {
	const ColumnDescriptor *descriptor = &table->header->columns[column];
	return table->base + descriptor->offset + (size_t)row * descriptor->width;
}

long long btrcColumnTableGetInteger(BtrcColumnTableRef table, int column, int row) {
	const unsigned char *cell = cellAt(table, column, row);
	switch (table->header->columns[column].type) {
	case BTRC_COLUMN_U8: return cell[0];
	case BTRC_COLUMN_U16: {
		uint16_t value;
		memcpy(&value, cell, sizeof value);
		return value;
	}
	case BTRC_COLUMN_U32: {
		uint32_t value;
		memcpy(&value, cell, sizeof value);
		return value;
	}
	case BTRC_COLUMN_I32: {
		int32_t value;
		memcpy(&value, cell, sizeof value);
		return value;
	}
	default: {
		int64_t value;
		memcpy(&value, cell, sizeof value);
		return value;
	}
	}
}

void btrcColumnTableSetInteger(BtrcColumnTableRef table, int column, int row, long long value) {
	unsigned char *cell = cellAt(table, column, row);
	switch (table->header->columns[column].type) {
	case BTRC_COLUMN_U8: cell[0] = (unsigned char)value; return;
	case BTRC_COLUMN_U16: {
		uint16_t narrow = (uint16_t)value;
		memcpy(cell, &narrow, sizeof narrow);
		return;
	}
	case BTRC_COLUMN_U32:
	case BTRC_COLUMN_I32: {
		uint32_t narrow = (uint32_t)value;
		memcpy(cell, &narrow, sizeof narrow);
		return;
	}
	default: {
		int64_t wide = value;
		memcpy(cell, &wide, sizeof wide);
		return;
	}
	}
}

double btrcColumnTableGetReal(BtrcColumnTableRef table, int column, int row) {
	const unsigned char *cell = cellAt(table, column, row);
	if (table->header->columns[column].type == BTRC_COLUMN_F32) {
		float value;
		memcpy(&value, cell, sizeof value);
		return value;
	}
	double value;
	memcpy(&value, cell, sizeof value);
	return value;
}

void btrcColumnTableSetReal(BtrcColumnTableRef table, int column, int row, double value) {
	unsigned char *cell = cellAt(table, column, row);
	if (table->header->columns[column].type == BTRC_COLUMN_F32) {
		float narrow = (float)value;
		memcpy(cell, &narrow, sizeof narrow);
		return;
	}
	memcpy(cell, &value, sizeof value);
}

/* A string cell's offset and length in the blob. A cell that points past
 * the blob, which only a damaged file holds, reads as empty. */
static void stringPlace(const BtrcColumnTable *table, int column, int row, uint32_t place[2]) {
	memcpy(place, cellAt(table, column, row), 2 * sizeof(uint32_t));
	if ((uint64_t)place[0] + place[1] > table->header->blobCapacity) {
		place[0] = 0;
		place[1] = 0;
	}
}

int btrcColumnTableStringLength(BtrcColumnTableRef table, int column, int row) {
	uint32_t place[2];
	stringPlace(table, column, row, place);
	return (int)place[1];
}

void btrcColumnTableCopyString(BtrcColumnTableRef table, int column, int row, char *destination) {
	uint32_t place[2];
	stringPlace(table, column, row, place);
	if (place[1] != 0u) { memcpy(destination, table->base + table->header->blobOffset + place[0], place[1]); }
}

/* Check the exact byte count again immediately before copying. The fixed
 * scratch buffer cannot be overrun by a cell that grew after sizing. */
int btrcColumnTableReadString(BtrcColumnTableRef table, int column, int row, char *destination, int expected) {
	uint32_t place[2];
	memcpy(place, cellAt(table, column, row), sizeof place);
	if (expected < 0 || place[1] != (uint32_t)expected || (expected && !destination)) { return -1; }
	uint64_t used = table->writable ? table->blobUsed : table->header->blobCapacity;
	if ((uint64_t)place[0] + place[1] > used) { return -1; }
	if (expected != 0) { memcpy(destination, table->base + table->header->blobOffset + place[0], (size_t)expected); }
	return 0;
}

int btrcColumnTableStringEquals(BtrcColumnTableRef table, int column, int row, const char *text, int length) {
	uint32_t place[2];
	stringPlace(table, column, row, place);
	return length >= 0 && place[1] == (uint32_t)length && (length == 0 || memcmp(table->base + table->header->blobOffset + place[0], text, (size_t)length) == 0);
}

/* Moves `from`'s file and mapping into `table`, whose references, the
 * first member, stay as they are. */
static void tableAdopt(BtrcColumnTable *table, const BtrcColumnTable *from) {
	size_t state = offsetof(BtrcColumnTable, path);
	memcpy((unsigned char *)table + state, (const unsigned char *)from + state, sizeof *table - state);
}

/* Rewrites the table with room for at least `rows` rows and `blob` blob
 * bytes, doubling what is short. */
static int tableGrow(BtrcColumnTable *table, uint64_t rows, uint64_t blob) {
	TableHeader *old = table->header;
	uint64_t capacity = old->capacity;
	while (capacity < rows) { capacity *= 2u; }
	uint64_t blobCapacity = old->blobCapacity == 0 ? 4096u : old->blobCapacity;
	while (blobCapacity < blob) { blobCapacity *= 2u; }
	if (capacity > TABLE_MAXIMUM_ROWS || blobCapacity > TABLE_MAXIMUM_BLOB) { return BTRC_COLUMN_ERROR_RANGE; }
	Schema schema;
	memset(&schema, 0, sizeof schema);
	schema.count = (int)old->columnCount;
	schema.hash = old->schemaHash;
	for (int i = 0; i < schema.count; i++) {
		memcpy(schema.names[i], old->columns[i].name, TABLE_NAME_BYTES);
		schema.types[i] = old->columns[i].type;
	}
	BtrcColumnTable *grown = tableAllocate(table->path, 1);
	if (grown == NULL) { return BTRC_COLUMN_ERROR_MEMORY; }
	/* Rows not yet committed move to the new file unpublished. */
	int error = tableWrite(grown, &schema, table, table->rows, atomic_load(&old->rows), (uint32_t)capacity, blobCapacity, table->generation);
	if (error != BTRC_COLUMN_ERROR_NONE) {
		free(grown->path);
		free(grown);
		return error;
	}
	/* Readers of the old file follow the rename. */
	atomic_store(&old->replaced, 1u);
	tableUnmap(table);
	free(table->path);
	tableAdopt(table, grown);
	free(grown);
	return BTRC_COLUMN_ERROR_NONE;
}

int btrcColumnTableSetString(BtrcColumnTableRef table, int column, int row, const char *text, int length) {
	if (length < 0) {
		tableFail(BTRC_COLUMN_ERROR_RANGE, 0);
		return -BTRC_COLUMN_ERROR_RANGE;
	}
	if (btrcColumnTableStringEquals(table, column, row, text, length)) { return 0; }
	if (table->blobUsed + (uint64_t)length > table->header->blobCapacity) {
		int error = tableGrow(table, table->header->capacity, table->blobUsed + (uint64_t)length);
		if (error != BTRC_COLUMN_ERROR_NONE) {
			tableFail(error, tableSystemError);
			return -error;
		}
	}
	if (length != 0) { memcpy(table->base + table->header->blobOffset + table->blobUsed, text, (size_t)length); }
	uint32_t place[2] = {(uint32_t)table->blobUsed, (uint32_t)length};
	memcpy(cellAt(table, column, row), place, sizeof place);
	table->blobUsed += (uint64_t)length;
	return 0;
}

int btrcColumnTableAppendRow(BtrcColumnTableRef table) {
	if (table->rows == table->header->capacity) {
		int error = tableGrow(table, (uint64_t)table->rows + 1u, table->blobUsed);
		if (error != BTRC_COLUMN_ERROR_NONE) {
			tableFail(error, tableSystemError);
			return -error;
		}
	}
	uint32_t row = table->rows++;
	for (uint32_t i = 0; i < table->header->columnCount; i++) { memset(cellAt(table, (int)i, (int)row), 0, table->header->columns[i].width); }
	return (int)row;
}

void btrcColumnTableTruncate(BtrcColumnTableRef table, int rows) {
	if (rows >= 0 && (uint32_t)rows < table->rows) { table->rows = (uint32_t)rows; }
}

long long btrcColumnTableCommit(BtrcColumnTableRef table) {
	TableHeader *header = table->header;
	atomic_store_explicit(&header->blobUsed, table->blobUsed, memory_order_release);
	atomic_store_explicit(&header->rows, table->rows, memory_order_release);
	table->generation++;
	atomic_store_explicit(&header->generation, table->generation, memory_order_release);
#if defined(__EMSCRIPTEN__)
	/* Emscripten maps a copy of the file and writes it back on msync. */
	tableFlush(table);
#endif
	return (long long)table->generation;
}

int btrcColumnTableFlush(BtrcColumnTableRef table) {
	if (tableFlush(table) == 0) { return 0; }
	tableFail(BTRC_COLUMN_ERROR_SYSTEM, lastSystemError());
	return -BTRC_COLUMN_ERROR_SYSTEM;
}

int btrcColumnTableCompact(BtrcColumnTableRef table) {
	uint64_t live = 0;
	for (uint32_t i = 0; i < table->header->columnCount; i++) {
		if (table->header->columns[i].type != BTRC_COLUMN_STRING) { continue; }
		for (uint32_t row = 0; row < table->rows; row++) { live += (uint64_t)btrcColumnTableStringLength(table, (int)i, (int)row); }
	}
	TableHeader *old = table->header;
	Schema schema;
	memset(&schema, 0, sizeof schema);
	schema.count = (int)old->columnCount;
	schema.hash = old->schemaHash;
	for (int i = 0; i < schema.count; i++) {
		memcpy(schema.names[i], old->columns[i].name, TABLE_NAME_BYTES);
		schema.types[i] = old->columns[i].type;
	}
	if (live > TABLE_MAXIMUM_BLOB) {
		tableFail(BTRC_COLUMN_ERROR_RANGE, 0);
		return -BTRC_COLUMN_ERROR_RANGE;
	}
	uint64_t blob = live < 4096u ? 4096u : live + live / 2u;
	if (blob > TABLE_MAXIMUM_BLOB) { blob = TABLE_MAXIMUM_BLOB; }
	BtrcColumnTable *compact = tableAllocate(table->path, 1);
	if (compact == NULL) {
		tableFail(BTRC_COLUMN_ERROR_MEMORY, 0);
		return -BTRC_COLUMN_ERROR_MEMORY;
	}
	uint32_t capacity = table->rows > old->capacity / 4u ? old->capacity : (table->rows < 64u ? 64u : table->rows * 2u);
	if (capacity > old->capacity) { capacity = old->capacity; }
	int error = tableWrite(compact, &schema, table, table->rows, table->rows, capacity, blob, table->generation + 1u);
	if (error != BTRC_COLUMN_ERROR_NONE) {
		free(compact->path);
		free(compact);
		tableFail(error, tableSystemError);
		return -error;
	}
	atomic_store(&old->replaced, 1u);
	tableUnmap(table);
	free(table->path);
	tableAdopt(table, compact);
	free(compact);
	return BTRC_COLUMN_ERROR_NONE;
}

int btrcColumnTableRefresh(BtrcColumnTableRef table) {
	if (table->writable) { return 0; }
	if (atomic_load(&table->header->replaced) != 0u) {
		BtrcColumnTable *fresh = tableAllocate(table->path, 0);
		if (fresh == NULL) { return -BTRC_COLUMN_ERROR_MEMORY; }
		int error = tableMap(fresh, table->path, 0, 0, 0);
		if (error == BTRC_COLUMN_ERROR_NONE) { error = validate(fresh, NULL); }
		if (error == BTRC_COLUMN_ERROR_NONE && (fresh->header->schemaHash != table->header->schemaHash || fresh->header->columnCount != table->header->columnCount)) { error = BTRC_COLUMN_ERROR_MISMATCH; }
		for (uint32_t i = 0; error == BTRC_COLUMN_ERROR_NONE && i < table->header->columnCount; i++) {
			ColumnDescriptor *next = &fresh->header->columns[i];
			ColumnDescriptor *prior = &table->header->columns[i];
			if (next->type != prior->type || memcmp(next->name, prior->name, TABLE_NAME_BYTES) != 0) { error = BTRC_COLUMN_ERROR_MISMATCH; }
		}
		if (error != BTRC_COLUMN_ERROR_NONE) {
			tableUnmap(fresh);
			free(fresh->path);
			free(fresh);
			tableFail(error, tableSystemError);
			return -error;
		}
		tableUnmap(table);
		free(table->path);
		tableAdopt(table, fresh);
		free(fresh);
		table->generation = atomic_load(&table->header->generation);
		return 1;
	}
	uint64_t generation = atomic_load(&table->header->generation);
	if (generation == table->generation) { return 0; }
	table->generation = generation;
	return 1;
}
