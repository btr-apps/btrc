#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#if !defined(_DEFAULT_SOURCE)
#define _DEFAULT_SOURCE 1
#endif

#include "../DirectoryEnumeratorNative.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct UnixDirFrame {
    DIR *dir;
    int dirFd;
    char *path;
    size_t pathLen;
    int depth;
} UnixDirFrame;

struct BtrcDirEnumerator {
    UnixDirFrame *frames;
    int frameCount;
    int frameCap;
    int recursive;
    int includeMetadata;
    int maxDepth;
    int skipHidden;
    int open;
    int done;
    int pendingDescend;

    char *pathBuf;
    size_t pathCap;
    size_t pathLen;
    size_t nameOffset;
    size_t nameLen;

    int entryKind;
    int entryDepth;
    int entryHasMetadata;
    long long entrySize;
    long long entryMtime;

    int visitedCount;
    int skippedDirs;
    int statCalls;
    char lastError[256];
};

static void dirEnumSetError(BtrcDirEnumerator *enumerator, const char *message) {
    if (enumerator == NULL) { return; }
    if (message == NULL) {
        enumerator->lastError[0] = '\0';
        return;
    }
    snprintf(enumerator->lastError, sizeof(enumerator->lastError), "%s", message);
}

static int dirEnumEnsurePath(BtrcDirEnumerator *enumerator, size_t needed) {
    if (needed <= enumerator->pathCap) { return 1; }
    size_t nextCap = enumerator->pathCap > 0 ? enumerator->pathCap : 256u;
    while (nextCap < needed) {
        if (nextCap > ((size_t)-1) / 2u) { return 0; }
        nextCap *= 2u;
    }
    char *grown = (char *)realloc(enumerator->pathBuf, nextCap);
    if (grown == NULL) { return 0; }
    enumerator->pathBuf = grown;
    enumerator->pathCap = nextCap;
    return 1;
}

static int dirEnumPushFrame(BtrcDirEnumerator *enumerator, DIR *dir, const char *path, size_t pathLen, int depth) {
    if (enumerator->frameCount >= enumerator->frameCap) {
        int nextCap = enumerator->frameCap > 0 ? enumerator->frameCap * 2 : 16;
        UnixDirFrame *grown = (UnixDirFrame *)realloc(enumerator->frames, (size_t)nextCap * sizeof(UnixDirFrame));
        if (grown == NULL) { return 0; }
        enumerator->frames = grown;
        enumerator->frameCap = nextCap;
    }
    char *copy = (char *)malloc(pathLen + 1u);
    if (copy == NULL) { return 0; }
    memcpy(copy, path, pathLen);
    copy[pathLen] = '\0';
    UnixDirFrame *frame = &enumerator->frames[enumerator->frameCount++];
    frame->dir = dir;
    frame->dirFd = dirfd(dir);
    frame->path = copy;
    frame->pathLen = pathLen;
    frame->depth = depth;
    return 1;
}

static void dirEnumPopFrame(BtrcDirEnumerator *enumerator) {
    if (enumerator->frameCount <= 0) { return; }
    UnixDirFrame *top = &enumerator->frames[--enumerator->frameCount];
    if (top->dir != NULL) { closedir(top->dir); }
    free(top->path);
    top->dir = NULL;
    top->path = NULL;
}

static int dirEnumKindFromMode(mode_t mode) {
    if (S_ISREG(mode)) { return 1; }
    if (S_ISDIR(mode)) { return 2; }
    if (S_ISLNK(mode)) { return 3; }
    return 4;
}

static DIR *dirEnumOpenChild(UnixDirFrame *parent, const char *name, const char *fullPath) {
#if defined(O_DIRECTORY) && defined(O_NOFOLLOW)
    if (parent != NULL && parent->dirFd >= 0) {
        int flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW;
#ifdef O_CLOEXEC
        flags |= O_CLOEXEC;
#endif
        int fd = openat(parent->dirFd, name, flags);
        if (fd < 0) { return NULL; }
        DIR *sub = fdopendir(fd);
        if (sub == NULL) {
            int saved = errno;
            close(fd);
            errno = saved;
        }
        return sub;
    }
#else
    (void)parent;
    (void)name;
#endif
    return opendir(fullPath);
}

BtrcDirEnumerator *btrcDirEnumOpen(const char *rootPath, int recursive, int includeMetadata, int maxDepth, int skipHidden) {
    BtrcDirEnumerator *enumerator = (BtrcDirEnumerator *)calloc(1u, sizeof(BtrcDirEnumerator));
    if (enumerator == NULL) { return NULL; }
    enumerator->recursive = recursive != 0 ? 1 : 0;
    enumerator->includeMetadata = includeMetadata != 0 ? 1 : 0;
    enumerator->maxDepth = maxDepth;
    enumerator->skipHidden = skipHidden != 0 ? 1 : 0;
    if (rootPath == NULL || rootPath[0] == '\0') {
        enumerator->done = 1;
        dirEnumSetError(enumerator, "root path is empty");
        return enumerator;
    }
    size_t rootLen = strlen(rootPath);
    while (rootLen > 1u && rootPath[rootLen - 1u] == '/') { rootLen--; }
    if (!dirEnumEnsurePath(enumerator, rootLen + 1u)) {
        enumerator->done = 1;
        dirEnumSetError(enumerator, "out of memory");
        return enumerator;
    }
    memcpy(enumerator->pathBuf, rootPath, rootLen);
    enumerator->pathBuf[rootLen] = '\0';

    DIR *dir = opendir(enumerator->pathBuf);
    if (dir == NULL) {
        enumerator->done = 1;
        dirEnumSetError(enumerator, strerror(errno));
        return enumerator;
    }
    if (!dirEnumPushFrame(enumerator, dir, enumerator->pathBuf, rootLen, 0)) {
        closedir(dir);
        enumerator->done = 1;
        dirEnumSetError(enumerator, "out of memory");
        return enumerator;
    }
    enumerator->open = 1;
    enumerator->done = 0;
    return enumerator;
}

void btrcDirEnumClose(BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL) { return; }
    while (enumerator->frameCount > 0) { dirEnumPopFrame(enumerator); }
    free(enumerator->frames);
    free(enumerator->pathBuf);
    free(enumerator);
}

int btrcDirEnumIsOpen(const BtrcDirEnumerator *enumerator) {
    return enumerator != NULL && enumerator->open != 0 && enumerator->done == 0 ? 1 : 0;
}

int btrcDirEnumIsDone(const BtrcDirEnumerator *enumerator) {
    return enumerator == NULL || enumerator->done != 0 ? 1 : 0;
}

int btrcDirEnumNext(BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL || !enumerator->open || enumerator->done) { return 0; }

    if (enumerator->pendingDescend) {
        enumerator->pendingDescend = 0;
        if (enumerator->frameCount > 0 && enumerator->pathBuf != NULL) {
            UnixDirFrame *parent = &enumerator->frames[enumerator->frameCount - 1];
            const char *childName = enumerator->pathBuf + enumerator->nameOffset;
            DIR *sub = dirEnumOpenChild(parent, childName, enumerator->pathBuf);
            if (sub != NULL) {
                if (!dirEnumPushFrame(enumerator, sub, enumerator->pathBuf, enumerator->pathLen, parent->depth + 1)) {
                    closedir(sub);
                    enumerator->skippedDirs++;
                    dirEnumSetError(enumerator, "out of memory");
                }
            } else {
                enumerator->skippedDirs++;
                dirEnumSetError(enumerator, strerror(errno));
            }
        }
    }

    while (enumerator->frameCount > 0) {
        UnixDirFrame *top = &enumerator->frames[enumerator->frameCount - 1];
        errno = 0;
        struct dirent *ent = readdir(top->dir);
        if (ent == NULL) {
            if (errno != 0) { dirEnumSetError(enumerator, strerror(errno)); }
            dirEnumPopFrame(enumerator);
            continue;
        }
        const char *name = ent->d_name;
        if (name[0] == '.' && (name[1] == '\0' || (name[1] == '.' && name[2] == '\0'))) { continue; }
        if (enumerator->skipHidden && name[0] == '.') { continue; }

        size_t nameLen = strlen(name);
        int rootSlashOnly = (top->pathLen == 1u && top->path[0] == '/');
        size_t fullLen = top->pathLen + (rootSlashOnly ? 0u : 1u) + nameLen;
        if (!dirEnumEnsurePath(enumerator, fullLen + 1u)) {
            dirEnumSetError(enumerator, "out of memory");
            enumerator->done = 1;
            return 0;
        }
        memcpy(enumerator->pathBuf, top->path, top->pathLen);
        size_t nameOff = top->pathLen;
        if (!rootSlashOnly) { enumerator->pathBuf[nameOff++] = '/'; }
        memcpy(enumerator->pathBuf + nameOff, name, nameLen);
        enumerator->pathBuf[fullLen] = '\0';
        enumerator->pathLen = fullLen;
        enumerator->nameOffset = nameOff;
        enumerator->nameLen = nameLen;

        int kind = 0;
#ifdef DT_UNKNOWN
        switch (ent->d_type) {
            case DT_REG: kind = 1; break;
            case DT_DIR: kind = 2; break;
            case DT_LNK: kind = 3; break;
            case DT_UNKNOWN: kind = 0; break;
            default: kind = 4; break;
        }
#endif
        int hasMetadata = 0;
        long long size = 0LL;
        long long mtime = 0LL;
        if (enumerator->includeMetadata || kind == 0) {
            struct stat st;
            int rc = -1;
            enumerator->statCalls++;
#ifdef AT_SYMLINK_NOFOLLOW
            if (top->dirFd >= 0) {
                rc = fstatat(top->dirFd, name, &st, AT_SYMLINK_NOFOLLOW);
            } else {
                rc = lstat(enumerator->pathBuf, &st);
            }
#else
            rc = lstat(enumerator->pathBuf, &st);
#endif
            if (rc == 0) {
                kind = dirEnumKindFromMode(st.st_mode);
                hasMetadata = 1;
                size = S_ISREG(st.st_mode) ? (long long)st.st_size : 0LL;
                mtime = (long long)st.st_mtime;
            }
        }

        enumerator->entryKind = kind;
        enumerator->entryDepth = top->depth;
        enumerator->entryHasMetadata = hasMetadata;
        enumerator->entrySize = size;
        enumerator->entryMtime = mtime;
        enumerator->visitedCount++;

        if (kind == 2 && enumerator->recursive && (enumerator->maxDepth < 0 || top->depth < enumerator->maxDepth)) {
            enumerator->pendingDescend = 1;
        }
        return 1;
    }

    enumerator->done = 1;
    return 0;
}

int btrcDirEnumEntryKind(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryKind; }
int btrcDirEnumEntryDepth(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryDepth; }
int btrcDirEnumEntryHasMetadata(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryHasMetadata; }
long long btrcDirEnumEntrySize(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0LL : enumerator->entrySize; }
long long btrcDirEnumEntryMtime(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0LL : enumerator->entryMtime; }
int btrcDirEnumEntryPathLength(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : (int)enumerator->pathLen; }

int btrcDirEnumEntryCopyPath(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    if ((size_t)capacity < enumerator->pathLen) { return -1; }
    if (enumerator->pathLen > 0u) { memcpy(destination, enumerator->pathBuf, enumerator->pathLen); }
    return (int)enumerator->pathLen;
}

int btrcDirEnumEntryNameLength(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : (int)enumerator->nameLen; }

int btrcDirEnumEntryCopyName(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    if ((size_t)capacity < enumerator->nameLen) { return -1; }
    if (enumerator->nameLen > 0u) { memcpy(destination, enumerator->pathBuf + enumerator->nameOffset, enumerator->nameLen); }
    return (int)enumerator->nameLen;
}

int btrcDirEnumVisitedCount(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->visitedCount; }
int btrcDirEnumSkippedDirs(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->skippedDirs; }
int btrcDirEnumStatCalls(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->statCalls; }

int btrcDirEnumLastErrorLength(const BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL) { return 0; }
    return (int)strlen(enumerator->lastError);
}

int btrcDirEnumCopyLastError(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    size_t len = strlen(enumerator->lastError);
    if ((size_t)capacity < len) { return -1; }
    if (len > 0u) { memcpy(destination, enumerator->lastError, len); }
    return (int)len;
}
