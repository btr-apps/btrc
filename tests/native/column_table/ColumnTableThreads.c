/* ColumnTable from threads, for TSan: one writer thread appends and commits
 * 200000 rows through growth rewrites while three reader threads, each with
 * its own handle, follow the committed rows and check every cell. A last
 * pass compacts and reopens. Usage: ColumnTableThreads <directory> */

#include "ColumnTable.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ROWS 200000
#define READERS 3
#define SCHEMA "name:string,count:u32,position:f64,id:i64"

static char tablePath[1024];
static atomic_int failures;

static void fail(const char *what, int row) {
	fprintf(stderr, "FAIL: %s at row %d\n", what, row);
	atomic_fetch_add(&failures, 1);
}

static int nameOf(int row, char *text) { return snprintf(text, 32, "item-%d", row); }

static int rowMatches(BtrcColumnTableRef table, int row) {
	char expected[32];
	int length = nameOf(row, expected);
	return btrcColumnTableStringEquals(table, 0, row, expected, length) && btrcColumnTableGetInteger(table, 1, row) == (long long)row * 3 && btrcColumnTableGetReal(table, 2, row) == (double)row * 0.5 && btrcColumnTableGetInteger(table, 3, row) == -(long long)row;
}

static void *writer(void *argument) {
	BtrcColumnTableRef table = (BtrcColumnTableRef)argument;
	char text[32];
	for (int row = 0; row < ROWS; row++) {
		if (btrcColumnTableAppendRow(table) != row) {
			fail("append", row);
			return NULL;
		}
		int length = nameOf(row, text);
		if (btrcColumnTableSetString(table, 0, row, text, length) != 0) { fail("set string", row); }
		btrcColumnTableSetInteger(table, 1, row, (long long)row * 3);
		btrcColumnTableSetReal(table, 2, row, (double)row * 0.5);
		btrcColumnTableSetInteger(table, 3, row, -(long long)row);
		if (row % 97 == 96 || row == ROWS - 1) { btrcColumnTableCommit(table); }
	}
	return NULL;
}

static void *reader(void *argument) {
	(void)argument;
	BtrcColumnTableRef table = btrcColumnTableOpen(tablePath, SCHEMA, 0);
	if (table == NULL) {
		fail("open reader", 0);
		return NULL;
	}
	int checked = 0;
	while (checked < ROWS && atomic_load(&failures) == 0) {
		if (btrcColumnTableRefresh(table) < 0) {
			fail("refresh", checked);
			break;
		}
		int rows = btrcColumnTableRows(table);
		for (; checked < rows; checked++) {
			if (!rowMatches(table, checked)) {
				fail("cell", checked);
				break;
			}
		}
	}
	btrcColumnTableClose(table);
	return NULL;
}

int main(int argc, char **argv) {
	if (argc != 2) { return 2; }
	snprintf(tablePath, sizeof tablePath, "%s/threads.table", argv[1]);
	BtrcColumnTableRef table = btrcColumnTableCreate(tablePath, SCHEMA, 64, 256);
	if (table == NULL) { return 3; }
	pthread_t readers[READERS];
	pthread_t writing;
	for (int i = 0; i < READERS; i++) { pthread_create(&readers[i], NULL, reader, NULL); }
	pthread_create(&writing, NULL, writer, table);
	pthread_join(writing, NULL);
	for (int i = 0; i < READERS; i++) { pthread_join(readers[i], NULL); }
	for (int row = 0; row < ROWS; row += 2) { btrcColumnTableSetString(table, 0, row, "x", 1); }
	long long before = btrcColumnTableBlobBytes(table);
	if (btrcColumnTableCompact(table) != 0 || btrcColumnTableBlobBytes(table) >= before) { fail("compact", 0); }
	btrcColumnTableClose(table);
	table = btrcColumnTableOpen(tablePath, SCHEMA, 1);
	if (table == NULL || btrcColumnTableRows(table) != ROWS) {
		fail("reopen", 0);
	} else {
		for (int row = 1; row < ROWS; row += 2) {
			if (!rowMatches(table, row)) { fail("reopened cell", row); }
		}
	}
	btrcColumnTableClose(table);
	if (atomic_load(&failures) != 0) { return 1; }
	printf("PASS: %d rows from a writer thread followed by %d reader threads through rewrites; compaction kept them\n", ROWS, READERS);
	return 0;
}
