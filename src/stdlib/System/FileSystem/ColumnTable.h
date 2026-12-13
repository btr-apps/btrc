#ifndef BTRC_FILESYSTEM_COLUMN_TABLE_H
#define BTRC_FILESYSTEM_COLUMN_TABLE_H

/* ColumnTable's native side: a file of typed per-row columns and a string
 * blob, mapped into memory. This header includes nothing, so that it reads
 * the same for every target.
 *
 * File layout, little-endian:
 *
 *   0      header, 4096 bytes: magic "BTCOLTB1", version, the schema's hash,
 *          column count, row capacity, committed rows, generation, blob
 *          bytes used and blob capacity, whether a rewrite replaced the
 *          file, then one 48-byte descriptor per column (name, type, width,
 *          offset)
 *   4096   each column's array, `capacity` values, starting on 64 bytes
 *   ...    the string blob
 *
 * A string cell holds the offset and length of its bytes in the blob. */

typedef struct BtrcColumnTable *BtrcColumnTableRef;

enum {
	BTRC_COLUMN_U8 = 1,
	BTRC_COLUMN_U16 = 2,
	BTRC_COLUMN_U32 = 3,
	BTRC_COLUMN_I32 = 4,
	BTRC_COLUMN_I64 = 5,
	BTRC_COLUMN_F32 = 6,
	BTRC_COLUMN_F64 = 7,
	BTRC_COLUMN_STRING = 8
};

/* Why the last create or open on this thread failed. */
enum {
	BTRC_COLUMN_ERROR_NONE = 0,
	BTRC_COLUMN_ERROR_SCHEMA = 1,   /* the schema text is not valid */
	BTRC_COLUMN_ERROR_ABSENT = 2,   /* open: no such file */
	BTRC_COLUMN_ERROR_FORMAT = 3,   /* the file is not a table of this version */
	BTRC_COLUMN_ERROR_MISMATCH = 4, /* the file's schema differs from the one given */
	BTRC_COLUMN_ERROR_LOCKED = 5,   /* another writer has the table open */
	BTRC_COLUMN_ERROR_SYSTEM = 6,   /* the system refused; see btrcColumnTableSystemError */
	BTRC_COLUMN_ERROR_MEMORY = 7,
	BTRC_COLUMN_ERROR_RANGE = 8     /* a capacity out of range */
};

int btrcColumnTableLastError(void);
int btrcColumnTableSystemError(void);

/* `schema` is "name:type,name:type,...", type one of u8 u16 u32 i32 i64 f32
 * f64 string; 1 to 64 columns, names of 1 to 31 bytes. Create replaces any
 * file at `path` atomically. */
BtrcColumnTableRef btrcColumnTableCreate(const char *path, const char *schema, int rowCapacity, long long blobCapacity);
BtrcColumnTableRef btrcColumnTableOpen(const char *path, const char *schema, int writable);
/* A table is reference-counted: Retain adds a reference, Close drops one,
 * and the last Close unmaps the table and gives up the writer's lock. */
void btrcColumnTableRetain(BtrcColumnTableRef table);
void btrcColumnTableClose(BtrcColumnTableRef table);

int btrcColumnTableRows(BtrcColumnTableRef table);
int btrcColumnTableCapacity(BtrcColumnTableRef table);
long long btrcColumnTableGeneration(BtrcColumnTableRef table);
long long btrcColumnTableBlobBytes(BtrcColumnTableRef table);
int btrcColumnTableColumnCount(BtrcColumnTableRef table);
int btrcColumnTableColumnIndex(BtrcColumnTableRef table, const char *name);
int btrcColumnTableColumnType(BtrcColumnTableRef table, int column);
int btrcColumnTableIsWritable(BtrcColumnTableRef table);

long long btrcColumnTableGetInteger(BtrcColumnTableRef table, int column, int row);
void btrcColumnTableSetInteger(BtrcColumnTableRef table, int column, int row, long long value);
double btrcColumnTableGetReal(BtrcColumnTableRef table, int column, int row);
void btrcColumnTableSetReal(BtrcColumnTableRef table, int column, int row, double value);
int btrcColumnTableStringLength(BtrcColumnTableRef table, int column, int row);
/* Copies the string's bytes into `destination` (room for its length). */
void btrcColumnTableCopyString(BtrcColumnTableRef table, int column, int row, char *destination);
/* Copies only if the exact expected count still fits. Zero or -1. */
int btrcColumnTableReadString(BtrcColumnTableRef table, int column, int row, char *destination, int expected);
/* 1 when equal; compares in place, without a copy. */
int btrcColumnTableStringEquals(BtrcColumnTableRef table, int column, int row, const char *text, int length);
/* 0, or an error: the blob is grown by a rewrite when it is full. */
int btrcColumnTableSetString(BtrcColumnTableRef table, int column, int row, const char *text, int length);

/* The new row's index, zero-filled; the table grows by a rewrite when it is
 * full. Negative: an error. */
int btrcColumnTableAppendRow(BtrcColumnTableRef table);
/* Drops rows from `rows` on. */
void btrcColumnTableTruncate(BtrcColumnTableRef table, int rows);
/* Publishes the rows and strings appended since the last commit to readers
 * and returns the new generation: three atomic stores, no system call. */
long long btrcColumnTableCommit(BtrcColumnTableRef table);
/* Waits until the table's pages are on the disk. 0, or an error. */
int btrcColumnTableFlush(BtrcColumnTableRef table);
/* Writes the table, without the blob bytes no cell refers to any more, to a
 * new file that atomically replaces this one. 0 or an error. */
int btrcColumnTableCompact(BtrcColumnTableRef table);
/* A reader: follows a rewrite to the new file and maps rows committed since.
 * 1 when anything changed, 0 when nothing did, negative an error. */
int btrcColumnTableRefresh(BtrcColumnTableRef table);

#endif
