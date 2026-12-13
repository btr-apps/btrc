#ifndef BTRC_FILESYSTEM_DIRECTORY_ENUMERATOR_NATIVE_H
#define BTRC_FILESYSTEM_DIRECTORY_ENUMERATOR_NATIVE_H

/* Streaming, cancellable native directory enumerator.
 *
 * Includes no system headers so the binding parses identically across every
 * target in the matrix.
 *
 * Entry kind codes:
 *   0 = unknown
 *   1 = regular file
 *   2 = directory
 *   3 = symbolic link
 *   4 = other (fifo, socket, device)
 */
typedef struct BtrcDirEnumerator BtrcDirEnumerator;

/* Opens an enumerator rooted at `rootPath`.
 * - `recursive`: non-zero to descend into subdirectories (never follows
 *   symlink directories or Windows reparse points).
 * - `includeMetadata`: non-zero to request size and mtime on every entry.
 *   When 0, Unix uses `d_type` with zero `stat`/`lstat` syscalls except on
 *   `DT_UNKNOWN`, while Windows still supplies size and mtime for free from
 *   `FindFirstFileExW(FindExInfoBasic, ..., FIND_FIRST_EX_LARGE_FETCH)`.
 * - `maxDepth`: -1 for unlimited depth, 0 for direct children of `rootPath`,
 *   N for descendants up to depth N.
 * - `skipHidden`: non-zero to skip dot-prefixed entries (Unix) and hidden or
 *   dot-prefixed entries (Windows). */
BtrcDirEnumerator *btrcDirEnumOpen(const char *rootPath, int recursive, int includeMetadata, int maxDepth, int skipHidden);
void btrcDirEnumClose(BtrcDirEnumerator *enumerator);

int btrcDirEnumIsOpen(const BtrcDirEnumerator *enumerator);
int btrcDirEnumIsDone(const BtrcDirEnumerator *enumerator);

/* Advances to the next entry. Returns 1 when an entry is ready, 0 when done or
 * closed. */
int btrcDirEnumNext(BtrcDirEnumerator *enumerator);

int btrcDirEnumEntryKind(const BtrcDirEnumerator *enumerator);
int btrcDirEnumEntryDepth(const BtrcDirEnumerator *enumerator);
int btrcDirEnumEntryHasMetadata(const BtrcDirEnumerator *enumerator);
long long btrcDirEnumEntrySize(const BtrcDirEnumerator *enumerator);
long long btrcDirEnumEntryMtime(const BtrcDirEnumerator *enumerator);
int btrcDirEnumEntryPathLength(const BtrcDirEnumerator *enumerator);
int btrcDirEnumEntryCopyPath(const BtrcDirEnumerator *enumerator, char *destination, int capacity);
int btrcDirEnumEntryNameLength(const BtrcDirEnumerator *enumerator);
int btrcDirEnumEntryCopyName(const BtrcDirEnumerator *enumerator, char *destination, int capacity);

int btrcDirEnumVisitedCount(const BtrcDirEnumerator *enumerator);
int btrcDirEnumSkippedDirs(const BtrcDirEnumerator *enumerator);
int btrcDirEnumStatCalls(const BtrcDirEnumerator *enumerator);
int btrcDirEnumLastErrorLength(const BtrcDirEnumerator *enumerator);
int btrcDirEnumCopyLastError(const BtrcDirEnumerator *enumerator, char *destination, int capacity);

#endif
