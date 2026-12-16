#include "Host.h"
#ifdef _WIN32
#include "../../../Net/Sockets/Windows/Win32Sockets.h"
static int openPipe(int pair[2]) {
    if (!btrcWinSocketPair(btrcWinSocketDefaultRegistry(), &pair[0], &pair[1]))
        return 0;
    errno = btrcWinSocketLastErrno();
    return -1;
}
static int readSignal(int token, char *bytes, int length) {
    int count = 0;
    if (!btrcWinSocketReceive(btrcWinSocketDefaultRegistry(), token, bytes, length, &count))
        return count;
    errno = EIO;
    return -1;
}
static int writeSignal(int token, const char *bytes, int length) {
    int count = 0;
    if (!btrcWinSocketSend(btrcWinSocketDefaultRegistry(), token, (char *)bytes, length, &count))
        return count;
    errno = EIO;
    return -1;
}
static void closeSignal(int token) { btrcWinSocketClose(btrcWinSocketDefaultRegistry(), token); }
#else
#include <fcntl.h>
#include <unistd.h>
static int openPipe(int fds[2]) {
    if (pipe(fds) != 0)
        return -1;
    if (fcntl(fds[0], F_SETFD, FD_CLOEXEC) || fcntl(fds[1], F_SETFD, FD_CLOEXEC)) {
        int saved = errno;
        close(fds[0]);
        close(fds[1]);
        errno = saved;
        return -1;
    }
    return 0;
}
#define readSignal read
#define writeSignal write
#define closeSignal close
#endif

BtrcFSHost btrcFSCreate(int *status) {
    BtrcFSHost host = calloc(1, sizeof(*host));
    if (!host) {
        *status = ENOMEM;
        return NULL;
    }
    *status = pthread_mutex_init(&host->mutex, NULL);
    if (*status) {
        free(host);
        return NULL;
    }
    *status = pthread_cond_init(&host->changed, NULL);
    if (*status) {
        pthread_mutex_destroy(&host->mutex);
        free(host);
        return NULL;
    }
    if (openPipe(host->signal)) {
        *status = errno;
        pthread_cond_destroy(&host->changed);
        pthread_mutex_destroy(&host->mutex);
        free(host);
        return NULL;
    }
    host->next = 1;
    return host;
}

typedef struct BtrcFSHostState BtrcFSHostState;
static int fsInvalid(void) { return EINVAL; }
static int fsNoMemory(void) { return ENOMEM; }
static int fsDisconnected(void) { return ENOTCONN; }
static int fsOverflow(void) { return EOVERFLOW; }
static long fsLastId(void) { return LONG_MAX; }

static void fsLock(BtrcFSHost host) { pthread_mutex_lock(&host->mutex); }
static void fsUnlock(BtrcFSHost host) { pthread_mutex_unlock(&host->mutex); }
static void fsWake(BtrcFSHost host) { pthread_cond_broadcast(&host->changed); }
static void fsWait(BtrcFSHost host) { pthread_cond_wait(&host->changed, &host->mutex); }

static int fsSignal(int descriptor, char signal) {
    int written;
    do {
        written = (int)writeSignal(descriptor, &signal, 1);
    } while (written < 0 && errno == EINTR);
    return written == 1 ? 0 : (errno ? errno : EIO);
}

static void fsDrain(int descriptor) {
    char signal;
    int count;
    do {
        count = (int)readSignal(descriptor, &signal, 1);
    } while (count < 0 && errno == EINTR);
}

static void fsDestroy(BtrcFSHost host) {
    closeSignal(host->signal[0]);
    closeSignal(host->signal[1]);
    pthread_cond_destroy(&host->changed);
    pthread_mutex_destroy(&host->mutex);
    free(host);
}

#include "FSHostPolicy.generated.h"
