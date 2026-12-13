/* A thread that already has realtime priority must never consult the bus.
 * The Linux link wraps socket so this regression reproduces even on hosts
 * without a running RealtimeKit daemon or permission to enter SCHED_FIFO. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "WorkerPool.h"
#include <stdio.h>
#include <sys/resource.h>

#if defined(__linux__)
#include "../Linux/RealtimeKit.h"
#include <errno.h>
#include <unistd.h>

static int requests;
int __wrap_socket(int domain, int type, int protocol) {
    (void)domain;
    (void)type;
    (void)protocol;
    requests++;
    errno = ECONNREFUSED;
    return -1;
}

static int checkPromoted(void) {
    struct rlimit before, after;
    int ids[] = {(int)getpid(), (int)getpid(), 0};
    int promoted[] = {1, 1, 0};
    if (getrlimit(RLIMIT_RTTIME, &before) != 0) { return 1; }
    int granted = btrcRealtimeKitPromote(ids, 3, 70, promoted);
    if (getrlimit(RLIMIT_RTTIME, &after) != 0) { return 2; }
    if (granted || requests || !promoted[0] || !promoted[1] || promoted[2]) { return 3; }
    if (before.rlim_cur != after.rlim_cur || before.rlim_max != after.rlim_max) { return 4; }
    /* Positive control: a live thread without priority does need the bus. */
    promoted[1] = 0;
    if (btrcRealtimeKitPromote(ids, 3, 70, promoted) || requests != 1) { return 5; }
    return 0;
}
#endif

int main(void) {
    struct rlimit before, after;
#if defined(__linux__)
    int result = checkPromoted();
    if (result) { return result; }
#endif
    if (getrlimit(RLIMIT_CPU, &before) != 0) { return 6; }
    BtrcRealtimePool pool = btrcRealtimePoolOpen(2, 1000000LL);
    if (!pool) { return 7; }
    btrcRealtimePoolClose(pool);
    if (getrlimit(RLIMIT_CPU, &after) != 0) { return 8; }
    if (before.rlim_cur != after.rlim_cur || before.rlim_max != after.rlim_max) { return 9; }
    puts("PASS");
    return 0;
}
