#ifndef BTRC_DATA_SQLITE_NATIVE_IMPLEMENTATION_H
#define BTRC_DATA_SQLITE_NATIVE_IMPLEMENTATION_H

/* Native lock storage and ABI bindings for SQLitePolicy.btrc.
 *
 * One unit for each kind of target includes this file after it has declared
 * that interface and the lock below: Apple/SystemSQLite.c from the system's
 * sqlite3.h, Windows/WinSQLite.c from the function table of winsqlite3.dll,
 * Bundled/BundledSQLite.c from the bundled library's sqlite3.h. Keeping the
 * choice in those units means no unit names a library its target lacks.
 *
 * The including unit supplies:
 *   BtrcSQLiteLock, lockInit, lockDestroy, lockEnter, lockLeave
 *       Cleanup may arrive from a thread other than the one using the
 *       connection, so the statement list and the reference count have
 *       their own lock.
 *   backendReady
 *       Whether the library can be called at all.
 *
 * BTRC_SQLITE_TEST_LINKS_BUNDLED is set only by the test that links the
 * bundled library into a macOS program in place of the system one, so that
 * the program reports what it runs. */

#include "SQLiteNative.h"

#include <stdlib.h>
#include <string.h>

int btrcSQLiteLibraryBundled(void) {
#if defined(BTRC_SQLITE_BUNDLED) || defined(BTRC_SQLITE_TEST_LINKS_BUNDLED)
    return 1;
#else
    return 0;
#endif
}

static inline int dbWindowsPaths(void) {
#if defined(_WIN32)
    return 1;
#else
    return 0;
#endif
}

static inline BtrcSQLiteConnection *dbAllocate(void);
static inline void dbDestroy(BtrcSQLiteConnection *owner);
static inline void dbEnter(BtrcSQLiteConnection *owner);
static inline void dbLeave(BtrcSQLiteConnection *owner);

/* The callback, variadic argument and destructor types belong to the
 * selected SQLite ABI. Keep these signatures fixed in the provider. */
static inline int dbExec(sqlite3 *raw, const char *sql) {
    return sqlite3_exec(raw, sql, NULL, NULL, NULL);
}

static inline int dbDefensive(sqlite3 *raw, int enabled) {
    return sqlite3_db_config(raw, SQLITE_DBCONFIG_DEFENSIVE, enabled, (int *)NULL);
}

static inline int dbBindText(sqlite3_stmt *raw, int index, const char *text) {
    return sqlite3_bind_text(raw, index, text, -1, SQLITE_TRANSIENT);
}

static inline int dbBindBlob(sqlite3_stmt *raw, int index, const unsigned char *bytes, int length) {
    return sqlite3_bind_blob(raw, index, bytes, length, SQLITE_TRANSIENT);
}

#include "SQLitePolicy.generated.h"

_Static_assert(SQP_OK == SQLITE_OK && SQP_BUSY == SQLITE_BUSY && SQP_LOCKED == SQLITE_LOCKED &&
               SQP_NOMEM == SQLITE_NOMEM && SQP_CANTOPEN == SQLITE_CANTOPEN && SQP_MISUSE == SQLITE_MISUSE &&
               SQP_ROW == SQLITE_ROW && SQP_DONE == SQLITE_DONE, "SQLite result codes");
_Static_assert(SQP_READONLY == SQLITE_OPEN_READONLY && SQP_READWRITE == SQLITE_OPEN_READWRITE &&
               SQP_CREATE == SQLITE_OPEN_CREATE && SQP_URI == SQLITE_OPEN_URI &&
               SQP_FULLMUTEX == SQLITE_OPEN_FULLMUTEX, "SQLite open flags");
_Static_assert(SQP_INTEGER == SQLITE_INTEGER && SQP_FLOAT == SQLITE_FLOAT &&
               SQP_TEXT == SQLITE_TEXT && SQP_BLOB == SQLITE_BLOB, "SQLite column types");

/* One allocation retains the platform lock for the entire lifetime of
 * the first member, even after the underlying sqlite3 handle closes. */
typedef struct {
    BtrcSQLiteConnection connection;
    BtrcSQLiteLock lock;
} BtrcSQLiteStorage;

static inline BtrcSQLiteConnection *dbAllocate(void) {
    BtrcSQLiteStorage *storage = calloc(1, sizeof *storage);
    if (storage == NULL) return NULL;
    lockInit(&storage->lock);
    return &storage->connection;
}

static inline void dbDestroy(BtrcSQLiteConnection *owner) {
    BtrcSQLiteStorage *storage = (BtrcSQLiteStorage *)owner;
    lockDestroy(&storage->lock);
    free(storage);
}

static inline void dbEnter(BtrcSQLiteConnection *owner) {
    lockEnter(&((BtrcSQLiteStorage *)owner)->lock);
}

static inline void dbLeave(BtrcSQLiteConnection *owner) {
    lockLeave(&((BtrcSQLiteStorage *)owner)->lock);
}

#endif
