#include "MacOSFileWatcher.h"

#include <CoreFoundation/CoreFoundation.h>
#include <CoreServices/CoreServices.h>
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>

#include "MacOSFileWatcherPolicy.generated.h"

struct BtrcMacOSFileWatcher {
	FSEventStreamRef stream;
	dispatch_queue_t queue;
	pthread_mutex_t mu;
	pthread_cond_t cv;
	int closed;
	WatchQueue pending;
};

static void btrcWatcherBarrierNoop(void *ctx) { (void)ctx; }

static void btrcFSEventsCallback(
	ConstFSEventStreamRef streamRef,
	void *clientCallBackInfo,
	size_t numEvents,
	void *eventPaths,
	const FSEventStreamEventFlags eventFlags[],
	const FSEventStreamEventId eventIds[]) {
	(void)streamRef;
	(void)eventIds;
	BtrcMacOSFileWatcher *w = (BtrcMacOSFileWatcher *)clientCallBackInfo;
	char **paths = (char **)eventPaths;
	pthread_mutex_lock(&w->mu);
	bool pushed = false;
	for (size_t i = 0; !w->closed && i < numEvents; i++) {
		FSEventStreamEventFlags f = eventFlags[i];
		int kind = watchKind(
			(f & (kFSEventStreamEventFlagMustScanSubDirs | kFSEventStreamEventFlagUserDropped |
				kFSEventStreamEventFlagKernelDropped | kFSEventStreamEventFlagRootChanged)) != 0,
			(f & kFSEventStreamEventFlagItemRemoved) != 0,
			(f & kFSEventStreamEventFlagItemRenamed) != 0,
			(f & kFSEventStreamEventFlagItemCreated) != 0,
			(f & (kFSEventStreamEventFlagItemModified | kFSEventStreamEventFlagItemInodeMetaMod |
				kFSEventStreamEventFlagItemXattrMod)) != 0);
		if (watchPush(&w->pending, kind, (f & kFSEventStreamEventFlagItemIsDir) != 0, paths[i])) { pushed = true; }
	}
	if (pushed) { pthread_cond_broadcast(&w->cv); }
	pthread_mutex_unlock(&w->mu);
}

BtrcMacOSFileWatcher *btrcMacOSWatcherOpen(const char *rootPath, int latencyMs) {
	if (!rootPath || rootPath[0] == '\0') { return NULL; }
	struct stat st;
	if (stat(rootPath, &st) != 0 || !S_ISDIR(st.st_mode)) { return NULL; }

	BtrcMacOSFileWatcher *w = (BtrcMacOSFileWatcher *)calloc(1, sizeof(BtrcMacOSFileWatcher));
	if (!w) { return NULL; }
	if (pthread_mutex_init(&w->mu, NULL) != 0) {
		free(w);
		return NULL;
	}
	if (pthread_cond_init(&w->cv, NULL) != 0) {
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}

	CFStringRef cfPath = CFStringCreateWithCString(kCFAllocatorDefault, rootPath, kCFStringEncodingUTF8);
	if (!cfPath) {
		pthread_cond_destroy(&w->cv);
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}
	CFArrayRef paths = CFArrayCreate(kCFAllocatorDefault, (const void **)&cfPath, 1, &kCFTypeArrayCallBacks);
	CFRelease(cfPath);
	if (!paths) {
		pthread_cond_destroy(&w->cv);
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}

	FSEventStreamContext ctx;
	memset(&ctx, 0, sizeof(ctx));
	ctx.info = w;
	double latencySec = watchLatency(latencyMs);
	FSEventStreamCreateFlags flags = kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagNoDefer;
	w->stream = FSEventStreamCreate(
		kCFAllocatorDefault,
		btrcFSEventsCallback,
		&ctx,
		paths,
		kFSEventStreamEventIdSinceNow,
		latencySec,
		flags);
	CFRelease(paths);
	if (!w->stream) {
		pthread_cond_destroy(&w->cv);
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}

	w->queue = dispatch_queue_create("btrc.filesystem.fsevents", DISPATCH_QUEUE_SERIAL);
	if (!w->queue) {
		FSEventStreamRelease(w->stream);
		pthread_cond_destroy(&w->cv);
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}

	FSEventStreamSetDispatchQueue(w->stream, w->queue);
	if (!FSEventStreamStart(w->stream)) {
		FSEventStreamInvalidate(w->stream);
		FSEventStreamRelease(w->stream);
		dispatch_release(w->queue);
		pthread_cond_destroy(&w->cv);
		pthread_mutex_destroy(&w->mu);
		free(w);
		return NULL;
	}
	return w;
}

void btrcMacOSWatcherClose(BtrcMacOSFileWatcher *w) {
	if (!w) { return; }
	pthread_mutex_lock(&w->mu);
	w->closed = 1;
	pthread_cond_broadcast(&w->cv);
	pthread_mutex_unlock(&w->mu);

	if (w->stream) {
		FSEventStreamStop(w->stream);
		FSEventStreamInvalidate(w->stream);
		FSEventStreamRelease(w->stream);
		w->stream = NULL;
	}
	if (w->queue) {
		/* Barrier ensures any in-flight callback finished before freeing struct. */
		dispatch_sync_f(w->queue, NULL, btrcWatcherBarrierNoop);
		dispatch_release(w->queue);
		w->queue = NULL;
	}

	pthread_cond_destroy(&w->cv);
	pthread_mutex_destroy(&w->mu);
	free(w);
}

int btrcMacOSWatcherWaitCount(BtrcMacOSFileWatcher *w, int timeoutMs) {
	if (!w) { return 0; }
	pthread_mutex_lock(&w->mu);
	if (w->pending.count == 0 && !w->closed && timeoutMs > 0) {
		struct timeval tv;
		gettimeofday(&tv, NULL);
		struct timespec ts;
		long long totalUs = (long long)tv.tv_usec + (long long)timeoutMs * 1000LL;
		ts.tv_sec = tv.tv_sec + (time_t)(totalUs / 1000000LL);
		ts.tv_nsec = (long)((totalUs % 1000000LL) * 1000LL);
		while (w->pending.count == 0 && !w->closed) {
			int rc = pthread_cond_timedwait(&w->cv, &w->mu, &ts);
			if (rc == ETIMEDOUT) { break; }
		}
	}
	int n = w->pending.count;
	pthread_mutex_unlock(&w->mu);
	return n;
}

int btrcMacOSWatcherPop(BtrcMacOSFileWatcher *w, int *outKind, int *outIsDir, char *pathBuf, size_t pathBufCap, size_t *outLen) {
	if (!w) { return 0; }
	pthread_mutex_lock(&w->mu);
	int result = watchPop(&w->pending, outKind, outIsDir, pathBuf, pathBufCap, outLen);
	pthread_mutex_unlock(&w->mu);
	return result;
}
