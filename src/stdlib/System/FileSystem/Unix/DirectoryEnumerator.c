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
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "../DirectoryEnumeratorPolicy.generated.h"

typedef struct UnixDirFrame {
    DIR *dir;
    int dirFd;
    size_t prefix;
} UnixDirFrame;

static char dirSeparator(void) { return '/'; }
static size_t dirFrameBytes(void) { return sizeof(UnixDirFrame); }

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

static int dirOpenFrame(BtrcDirEnumerator *walk, size_t length) {
    UnixDirFrame *frames = walk->frames;
    const char *path = walk->path.bytes;
    DIR *dir = walk->count == 0 ? opendir(path)
        : dirEnumOpenChild(&frames[walk->count - 1], path + walk->nameOffset, path);
    if (!dir) {
        dirError(walk, strerror(errno));
        return -1;
    }
    frames[walk->count] = (UnixDirFrame){dir, dirfd(dir), length};
    return 1;
}

static void dirCloseFrame(BtrcDirEnumerator *walk) {
    UnixDirFrame *frames = walk->frames;
    closedir(frames[walk->count].dir);
}

static int dirReadEntry(BtrcDirEnumerator *walk) {
    UnixDirFrame *frame = &((UnixDirFrame *)walk->frames)[walk->count - 1];
    errno = 0;
    struct dirent *ent = readdir(frame->dir);
    if (ent == NULL) {
        if (errno != 0) { dirError(walk, strerror(errno)); }
        return 0;
    }
    const char *name = ent->d_name;
    if (!dirAccept(walk, frame->prefix, name, 0)) { return -1; }
    int kind = 0;
#ifdef DT_UNKNOWN
    switch (ent->d_type) {
        case DT_REG: kind = 1; break;
        case DT_DIR: kind = 2; break;
        case DT_LNK: kind = 3; break;
        case DT_UNKNOWN: break;
        default: kind = 4; break;
    }
#endif
    walk->kind = kind;
    walk->size = 0;
    walk->mtime = 0;
    walk->hasMetadata = 0;
    if (dirNeedsStat(walk, kind)) {
        struct stat st;
        int rc;
#ifdef AT_SYMLINK_NOFOLLOW
        if (frame->dirFd >= 0) {
            rc = fstatat(frame->dirFd, name, &st, AT_SYMLINK_NOFOLLOW);
        } else
#endif
        {
            rc = lstat(walk->path.bytes, &st);
        }
        if (rc == 0) {
            walk->kind = dirEnumKindFromMode(st.st_mode);
            walk->hasMetadata = 1;
            walk->size = S_ISREG(st.st_mode) ? (long long)st.st_size : 0LL;
            walk->mtime = (long long)st.st_mtime;
        }
    }
    return 1;
}
