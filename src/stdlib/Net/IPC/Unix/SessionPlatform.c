/* Sessions on macOS, iOS, Linux and Android: Unix-domain stream sockets in a
 * directory private to the user, descriptors passed as SCM_RIGHTS, poll for
 * waiting and a pipe to wake a wait. The endpoint checks are Socket.h's, the
 * same ones LocalApplicationChannel makes. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif

#include "../Session.h"
#include "../SessionPlatform.h"
#include "../Socket.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

#if defined(__APPLE__)
#include "../Apple/PeerCredentials.h"
#else
#include "../LinuxKernel/PeerCredentials.h"
#endif

struct BtrcIpcLock {
	pthread_mutex_t mutex;
	pthread_cond_t available;
	int busy;
};

struct BtrcIpcListener {
	int descriptor;
	char *path;
	unsigned long long user;
	unsigned long long device;
	unsigned long long inode;
};

struct BtrcIpcWaitSet {
	int wake[2];
};

static int configure(int descriptor) {
	int flags = fcntl(descriptor, F_GETFL, 0);
	if (flags < 0 || fcntl(descriptor, F_SETFL, flags | O_NONBLOCK) != 0) { return 0; }
	if (fcntl(descriptor, F_SETFD, FD_CLOEXEC) != 0) { return 0; }
#if defined(SO_NOSIGPIPE)
	int on = 1;
	setsockopt(descriptor, SOL_SOCKET, SO_NOSIGPIPE, &on, (socklen_t)sizeof on);
#endif
	return 1;
}

static int peerIsUser(int descriptor) {
	unsigned long long user = 0;
	return btrcIpcPeerUser(descriptor, &user) == 0 && user == btrcIpcCurrentUser();
}

/* ---- endpoints ---- */

static int privateParent(const char *path, int *systemError) {
	const char *slash = strrchr(path, '/');
	size_t length = slash == path ? 1 : (size_t)(slash - path);
	char *parent = (char *)malloc(length + 1);
	if (parent == NULL) {
		*systemError = ENOMEM;
		return 0;
	}
	memcpy(parent, path, length);
	parent[length] = '\0';
	int checked = btrcIpcInspectPath(parent, 1, btrcIpcCurrentUser(), NULL, NULL, systemError);
	free(parent);
	return checked == 1;
}

BtrcIpcListener *btrcIpcListen(const char *path, int backlog, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	if (!btrcIpcPathFits(path)) {
		*errorKind = BTRC_IPC_ENDPOINT_INVALID;
		return NULL;
	}
	if (!privateParent(path, systemError)) {
		*errorKind = BTRC_IPC_ENDPOINT_INSECURE;
		return NULL;
	}
	unsigned long long user = btrcIpcCurrentUser();
	unsigned long long device = 0;
	unsigned long long inode = 0;
	int existing = btrcIpcCheckPrivateSockIgnoreMode(path, user, &device, &inode, systemError);
	if (existing < 0) {
		*errorKind = BTRC_IPC_ENDPOINT_CONFLICT;
		return NULL;
	}
	if (existing == 1) {
		int probe = btrcIpcCreateSocket();
		int answered = probe < 0 ? -1 : btrcIpcProbe(probe, path, systemError);
		if (probe >= 0) { close(probe); }
		if (answered != 0) {
			*errorKind = answered > 0 ? BTRC_IPC_ENDPOINT_RUNNING : BTRC_IPC_ENDPOINT_CONFLICT;
			return NULL;
		}
		if (btrcIpcUnlinkEndpoint(path, user, device, inode, systemError) != 0) {
			*errorKind = BTRC_IPC_ENDPOINT_CONFLICT;
			return NULL;
		}
	}
	BtrcIpcListener *listener = (BtrcIpcListener *)calloc(1, sizeof *listener);
	size_t length = strlen(path);
	char *copy = (char *)malloc(length + 1);
	int descriptor = btrcIpcCreateSocket();
	if (listener == NULL || copy == NULL || descriptor < 0 || !configure(descriptor)) {
		*systemError = descriptor < 0 ? errno : ENOMEM;
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		if (descriptor >= 0) { close(descriptor); }
		free(copy);
		free(listener);
		return NULL;
	}
	memcpy(copy, path, length + 1);
	if (btrcIpcBindAndSecure(descriptor, path, backlog, user, &device, &inode, systemError) != 0) {
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		close(descriptor);
		free(copy);
		free(listener);
		return NULL;
	}
	listener->descriptor = descriptor;
	listener->path = copy;
	listener->user = user;
	listener->device = device;
	listener->inode = inode;
	return listener;
}

void btrcIpcListenerClose(BtrcIpcListener *listener) {
	if (listener == NULL) { return; }
	int ignored = 0;
	close(listener->descriptor);
	btrcIpcUnlinkEndpoint(listener->path, listener->user, listener->device, listener->inode, &ignored);
	free(listener->path);
	free(listener);
}

int btrcIpcListenerDescriptor(const BtrcIpcListener *listener) { return listener->descriptor; }

int btrcIpcListenerAccept(BtrcIpcListener *listener, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	int peer = btrcIpcAccept(listener->descriptor, systemError);
	if (peer < 0) {
		if (*systemError != 0) { *errorKind = BTRC_IPC_ENDPOINT_SYSTEM; }
		return -1;
	}
	if (!configure(peer)) {
		*systemError = errno;
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		close(peer);
		return -1;
	}
	if (!peerIsUser(peer)) {
		*errorKind = BTRC_IPC_ENDPOINT_FOREIGN_PEER;
		close(peer);
		return -1;
	}
	return peer;
}

int btrcIpcConnect(const char *path, int timeoutMilliseconds, int *errorKind, int *systemError) {
	*errorKind = BTRC_IPC_ENDPOINT_OK;
	*systemError = 0;
	if (!btrcIpcPathFits(path)) {
		*errorKind = BTRC_IPC_ENDPOINT_INVALID;
		return -1;
	}
	if (!privateParent(path, systemError) || btrcIpcInspectPath(path, 0, btrcIpcCurrentUser(), NULL, NULL, systemError) != 1) {
		*errorKind = *systemError == ENOENT ? BTRC_IPC_ENDPOINT_ABSENT : BTRC_IPC_ENDPOINT_INSECURE;
		return -1;
	}
	int descriptor = btrcIpcCreateSocket();
	if (descriptor < 0 || !configure(descriptor)) {
		*systemError = errno;
		*errorKind = BTRC_IPC_ENDPOINT_SYSTEM;
		if (descriptor >= 0) { close(descriptor); }
		return -1;
	}
	int started = btrcIpcConnectStart(descriptor, path, systemError);
	if (started == 0) {
		int ready = btrcIpcPlatformWait(descriptor, 1, timeoutMilliseconds, systemError);
		started = ready == 1 && btrcIpcFinishConnect(descriptor, systemError) == 0 ? 1 : (ready == 0 ? -2 : -1);
	}
	if (started != 1) {
		*errorKind = started == -2 ? BTRC_IPC_ENDPOINT_TIMED_OUT : (*systemError == ECONNREFUSED || *systemError == ENOENT ? BTRC_IPC_ENDPOINT_ABSENT : BTRC_IPC_ENDPOINT_SYSTEM);
		close(descriptor);
		return -1;
	}
	if (!peerIsUser(descriptor)) {
		*errorKind = BTRC_IPC_ENDPOINT_FOREIGN_PEER;
		close(descriptor);
		return -1;
	}
	return descriptor;
}

int btrcIpcSessionPairDescriptors(int *first, int *second, int *systemError) {
	int pair[2];
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) != 0) {
		*systemError = errno;
		return -1;
	}
	if (!configure(pair[0]) || !configure(pair[1])) {
		*systemError = errno;
		close(pair[0]);
		close(pair[1]);
		return -1;
	}
	*first = pair[0];
	*second = pair[1];
	return 0;
}

void btrcIpcDescriptorClose(int descriptor) {
	if (descriptor >= 0) { close(descriptor); }
}

/* ---- the connected socket ---- */

int btrcIpcPlatformHandleBytes(void) { return 0; }

void *btrcIpcPlatformPeerOpen(int descriptor, int *failed, int *systemError) {
	*failed = !configure(descriptor);
	if (*failed) { *systemError = errno; }
	return NULL;
}

void btrcIpcPlatformPeerClose(void *peer) { (void)peer; }

int btrcIpcPlatformShareHandles(void *peer, const long long *handles, int count, uint64_t *wire, int *systemError) {
	(void)peer;
	(void)handles;
	(void)count;
	(void)wire;
	(void)systemError;
	return 0;
}

void btrcIpcPlatformUnshareHandles(void *peer, const uint64_t *wire, int count) {
	(void)peer;
	(void)wire;
	(void)count;
}

#if defined(MSG_NOSIGNAL)
#define SESSION_SEND_FLAGS MSG_NOSIGNAL
#else
#define SESSION_SEND_FLAGS 0
#endif

int btrcIpcPlatformSend(int descriptor, const char *first, int firstLength, const char *second, int secondLength, const long long *handles, int handleCount, int *systemError) {
	struct iovec pieces[2];
	pieces[0].iov_base = (void *)(uintptr_t)first;
	pieces[0].iov_len = (size_t)firstLength;
	pieces[1].iov_base = (void *)(uintptr_t)second;
	pieces[1].iov_len = (size_t)secondLength;
	struct msghdr message;
	memset(&message, 0, sizeof message);
	message.msg_iov = pieces;
	message.msg_iovlen = secondLength > 0 ? 2 : 1;
	union {
		struct cmsghdr align;
		char bytes[CMSG_SPACE(sizeof(int) * BTRC_IPC_SESSION_HANDLE_LIMIT)];
	} control;
	if (handleCount > 0) {
		memset(&control, 0, sizeof control);
		message.msg_control = control.bytes;
		message.msg_controllen = CMSG_SPACE(sizeof(int) * (size_t)handleCount);
		struct cmsghdr *header = CMSG_FIRSTHDR(&message);
		header->cmsg_level = SOL_SOCKET;
		header->cmsg_type = SCM_RIGHTS;
		header->cmsg_len = CMSG_LEN(sizeof(int) * (size_t)handleCount);
		int descriptors[BTRC_IPC_SESSION_HANDLE_LIMIT];
		for (int i = 0; i < handleCount; i++) { descriptors[i] = (int)handles[i]; }
		memcpy(CMSG_DATA(header), descriptors, sizeof(int) * (size_t)handleCount);
	}
	for (;;) {
		ssize_t sent = sendmsg(descriptor, &message, SESSION_SEND_FLAGS);
		if (sent >= 0) { return (int)sent; }
		if (errno == EINTR) { continue; }
		if (errno == EAGAIN || errno == EWOULDBLOCK) { return -2; }
		*systemError = errno;
		return -1;
	}
}

int btrcIpcPlatformReceive(int descriptor, char *buffer, int capacity, long long *handles, int handleRoom, int *handleCount, int *systemError) {
	*handleCount = 0;
	struct iovec piece;
	piece.iov_base = buffer;
	piece.iov_len = (size_t)capacity;
	/* Room for as many descriptors as one sendmsg can carry, so that the
	 * system never drops some for lack of space. */
	union {
		struct cmsghdr align;
		char bytes[CMSG_SPACE(sizeof(int) * 253)];
	} control;
	struct msghdr message;
	memset(&message, 0, sizeof message);
	message.msg_iov = &piece;
	message.msg_iovlen = 1;
	message.msg_control = control.bytes;
	message.msg_controllen = sizeof control.bytes;
	ssize_t count;
	for (;;) {
#if defined(MSG_CMSG_CLOEXEC)
		count = recvmsg(descriptor, &message, MSG_CMSG_CLOEXEC);
#else
		count = recvmsg(descriptor, &message, 0);
#endif
		if (count >= 0 || errno != EINTR) { break; }
	}
	if (count < 0) {
		if (errno == EAGAIN || errno == EWOULDBLOCK) { return -2; }
		*systemError = errno;
		return -1;
	}
	int overflow = (message.msg_flags & MSG_CTRUNC) != 0;
	for (struct cmsghdr *header = CMSG_FIRSTHDR(&message); header != NULL; header = CMSG_NXTHDR(&message, header)) {
		if (header->cmsg_level != SOL_SOCKET || header->cmsg_type != SCM_RIGHTS) { continue; }
		size_t received = (header->cmsg_len - CMSG_LEN(0)) / sizeof(int);
		for (size_t i = 0; i < received; i++) {
			int descriptorIn;
			memcpy(&descriptorIn, CMSG_DATA(header) + i * sizeof(int), sizeof descriptorIn);
#if !defined(MSG_CMSG_CLOEXEC)
			fcntl(descriptorIn, F_SETFD, FD_CLOEXEC);
#endif
			if (*handleCount < handleRoom) {
				handles[(*handleCount)++] = descriptorIn;
			} else {
				close(descriptorIn);
				overflow = 1;
			}
		}
	}
	if (overflow) {
		*systemError = EMSGSIZE;
		return -1;
	}
	return (int)count;
}

int btrcIpcPlatformWait(int descriptor, int writing, int timeoutMilliseconds, int *systemError) {
	struct pollfd entry;
	entry.fd = descriptor;
	entry.events = writing ? POLLOUT : POLLIN;
	entry.revents = 0;
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	for (;;) {
		int wait = timeoutMilliseconds;
		if (timeoutMilliseconds > 0) {
			uint64_t now = btrcIpcPlatformNowMilliseconds();
			wait = now >= deadline ? 0 : (int)(deadline - now);
		}
		int ready = poll(&entry, 1, wait);
		if (ready > 0) {
			if ((entry.revents & POLLNVAL) != 0) {
				*systemError = EBADF;
				return -1;
			}
			/* A hang-up or an error is reported by the read or write that
			 * follows. */
			return 1;
		}
		if (ready == 0) { return 0; }
		if (errno != EINTR) {
			*systemError = errno;
			return -1;
		}
	}
}

void btrcIpcPlatformShutdown(int descriptor) { shutdown(descriptor, SHUT_RDWR); }

void btrcIpcPlatformClose(int descriptor) {
	if (descriptor >= 0) { close(descriptor); }
}

void btrcIpcPlatformHandleClose(long long handle) {
	if (handle >= 0 && handle <= INT32_MAX) { close((int)handle); }
}

long long btrcIpcPlatformHandleDuplicate(long long handle) {
	if (handle < 0 || handle > INT32_MAX) { return -1; }
	return fcntl((int)handle, F_DUPFD_CLOEXEC, 0);
}

BtrcIpcLock *btrcIpcPlatformLockOpen(void) {
	BtrcIpcLock *lock = (BtrcIpcLock *)malloc(sizeof *lock);
	if (lock == NULL) { return NULL; }
	if (pthread_mutex_init(&lock->mutex, NULL) != 0) {
		free(lock);
		return NULL;
	}
	lock->busy = 0;
#if defined(__APPLE__)
	int error = pthread_cond_init(&lock->available, NULL);
#else
	pthread_condattr_t attr;
	int error = pthread_condattr_init(&attr);
	if (!error) {
		error = pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
		if (!error) { error = pthread_cond_init(&lock->available, &attr); }
		pthread_condattr_destroy(&attr);
	}
#endif
	if (!error) { return lock; }
	pthread_mutex_destroy(&lock->mutex);
	free(lock);
	return NULL;
}

void btrcIpcPlatformLockClose(BtrcIpcLock *lock) {
	if (lock == NULL) { return; }
	pthread_cond_destroy(&lock->available);
	pthread_mutex_destroy(&lock->mutex);
	free(lock);
}

/* Only the reservation bit is protected by the mutex. A blocked write
 * never owns it. Keep the deadline across spurious wakeups. */
int btrcIpcPlatformLock(BtrcIpcLock *lock, int timeoutMilliseconds) {
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	int error = timeoutMilliseconds == 0 ? pthread_mutex_trylock(&lock->mutex) : pthread_mutex_lock(&lock->mutex);
	if (error) { return 0; }
	while (lock->busy && !error && timeoutMilliseconds != 0) {
		if (timeoutMilliseconds < 0) {
			error = pthread_cond_wait(&lock->available, &lock->mutex);
			continue;
		}
#if defined(__APPLE__)
		uint64_t now = btrcIpcPlatformNowMilliseconds();
		if (now >= deadline) { break; }
		uint64_t end = deadline - now;
		struct timespec until = {(time_t)(end / 1000u), (long)((end % 1000u) * 1000000u)};
		error = pthread_cond_timedwait_relative_np(&lock->available, &lock->mutex, &until);
#else
		struct timespec until = {(time_t)(deadline / 1000u), (long)((deadline % 1000u) * 1000000u)};
		error = pthread_cond_timedwait(&lock->available, &lock->mutex, &until);
#endif
	}
	int acquired = !lock->busy && !error;
	if (acquired) { lock->busy = 1; }
	pthread_mutex_unlock(&lock->mutex);
	return acquired;
}

void btrcIpcPlatformUnlock(BtrcIpcLock *lock) {
	pthread_mutex_lock(&lock->mutex);
	lock->busy = 0;
	pthread_cond_signal(&lock->available);
	pthread_mutex_unlock(&lock->mutex);
}

uint64_t btrcIpcPlatformNowMilliseconds(void) {
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}

/* ---- waiting on several ---- */

BtrcIpcWaitSet *btrcIpcWaitSetOpen(void) {
	BtrcIpcWaitSet *set = (BtrcIpcWaitSet *)malloc(sizeof *set);
	if (set == NULL) { return NULL; }
	if (pipe(set->wake) != 0) {
		free(set);
		return NULL;
	}
	for (int i = 0; i < 2; i++) {
		fcntl(set->wake[i], F_SETFD, FD_CLOEXEC);
		fcntl(set->wake[i], F_SETFL, fcntl(set->wake[i], F_GETFL, 0) | O_NONBLOCK);
	}
	return set;
}

void btrcIpcWaitSetClose(BtrcIpcWaitSet *set) {
	if (set == NULL) { return; }
	close(set->wake[0]);
	close(set->wake[1]);
	free(set);
}

int btrcIpcWaitSetWait(BtrcIpcWaitSet *set, const int *descriptors, int count, int timeoutMilliseconds) {
	return btrcIpcWaitSetReady(set, descriptors, count, 0, timeoutMilliseconds);
}

int btrcIpcWaitSetReady(BtrcIpcWaitSet *set, const int *descriptors, int count, unsigned long long writable, int timeoutMilliseconds) {
	if (count < 0 || count > 63) { return -3; }
	struct pollfd entries[64];
	for (int i = 0; i < count; i++) {
		entries[i].fd = descriptors[i];
		entries[i].events = POLLIN;
		if (writable & (1ULL << i)) { entries[i].events |= POLLOUT; }
		entries[i].revents = 0;
	}
	entries[count].fd = set->wake[0];
	entries[count].events = POLLIN;
	entries[count].revents = 0;
	int ready;
	uint64_t deadline = btrcIpcPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	for (;;) {
		ready = poll(entries, (nfds_t)count + 1u, timeoutMilliseconds);
		if (ready >= 0 || errno != EINTR) { break; }
		if (timeoutMilliseconds < 0) { continue; }
		uint64_t now = btrcIpcPlatformNowMilliseconds();
		if (now >= deadline) { return -1; }
		timeoutMilliseconds = (int)(deadline - now);
	}
	if (ready < 0) { return -3; }
	if (ready == 0) { return -1; }
	if (entries[count].revents != 0) {
		char drained[64];
		while (read(set->wake[0], drained, sizeof drained) > 0) {}
		return -2;
	}
	for (int i = 0; i < count; i++) {
		if (entries[i].revents & (POLLERR | POLLHUP | POLLNVAL)) { return i; }
		if (entries[i].revents & POLLOUT) { return 64 + i; }
		if (entries[i].revents != 0) { return i; }
	}
	return -1;
}

void btrcIpcWaitSetWake(BtrcIpcWaitSet *set) {
	char one = 1;
	ssize_t written;
	do { written = write(set->wake[1], &one, 1); } while (written < 0 && errno == EINTR);
	(void)written; /* a full pipe already wakes the waiter */
}
