#include "LinuxFileWatcher.h"

#include <dirent.h>
#include <poll.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <unistd.h>

static bool notifyDirectory(const char* path, bool follow) {
	struct stat st;
	int status = follow ? stat(path, &st) : lstat(path, &st);
	return status == 0 && S_ISDIR(st.st_mode);
}

static int notifyOpen(void) { return inotify_init1(IN_NONBLOCK | IN_CLOEXEC); }

static int notifyAdd(int fd, const char* path) {
	return inotify_add_watch(fd, path, IN_CREATE | IN_MODIFY | IN_CLOSE_WRITE | IN_DELETE |
		IN_MOVED_FROM | IN_MOVED_TO | IN_DELETE_SELF);
}

static const char* notifyNext(void* directory) {
	struct dirent* entry = readdir(directory);
	return entry ? entry->d_name : NULL;
}

static bool notifyReady(int fd, int timeoutMs) {
	struct pollfd poller = {fd, POLLIN, 0};
	return poll(&poller, 1, timeoutMs) > 0;
}

static int notifyRead(int fd, unsigned char* page, int capacity) {
	return (int)read(fd, page, (size_t)capacity);
}

struct NotifyFacts;
static void notifyDecode(const unsigned char* data, struct NotifyFacts* event);
#include "../FileWatchEvents.generated.h"
#include "InotifyPolicy.generated.h"

static void notifyDecode(const unsigned char* data, NotifyFacts* event) {
	struct inotify_event record;
	memcpy(&record, data, sizeof(record));
	event->descriptor = record.wd;
	event->length = record.len;
	event->directory = (record.mask & IN_ISDIR) != 0;
	event->overflow = (record.mask & IN_Q_OVERFLOW) != 0;
	event->removed = (record.mask & (IN_DELETE | IN_DELETE_SELF)) != 0;
	event->renamed = (record.mask & (IN_MOVED_FROM | IN_MOVED_TO)) != 0;
	event->arrived = (record.mask & IN_MOVED_TO) != 0;
	event->created = (record.mask & IN_CREATE) != 0;
	event->ignored = (record.mask & IN_IGNORED) != 0;
}

BtrcLinuxFileWatcher* btrcLinuxWatcherOpen(const char* rootPath) { return notifyStart(rootPath); }
void btrcLinuxWatcherClose(BtrcLinuxFileWatcher* watcher) { notifyClose(watcher); }

int btrcLinuxWatcherWaitCount(BtrcLinuxFileWatcher* watcher, int timeoutMs) {
	unsigned char page[16384];
	return notifyPoll(watcher, timeoutMs, page, sizeof(page), sizeof(struct inotify_event));
}

int btrcLinuxWatcherPop(BtrcLinuxFileWatcher* watcher, int* kind, int* directory, char* buffer,
		size_t capacity, size_t* length) {
	return watcher ? fileWatchPop(watcher->events, kind, directory, buffer, capacity, length, true) : 0;
}
