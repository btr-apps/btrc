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
#include <stdbool.h>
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

/* ---- endpoints ---- */

static size_t pathCapacity(void) { return sizeof(((struct sockaddr_un *)0)->sun_path); }
static size_t pathUnit(void) { return 1; }
static bool privateDirectoryRequired(void) { return true; }
static int memoryError(void) { return ENOMEM; }

static int checkPath(const char *path, size_t parentLength, int listening, int *systemError);
static int nativePath(BtrcIpcListener *listener, const char *path, size_t size, int *systemError);
static int listenerInspect(BtrcIpcListener *listener, int *systemError);
static int listenerRemove(BtrcIpcListener *listener, int *systemError);
static int listenerBind(BtrcIpcListener *listener, int64_t socketId, const char *path, int backlog, int *systemError);

static int64_t openProbe(int *systemError) {
	(void)systemError;
	return btrcIpcCreateSocket();
}

static int probeEndpoint(int64_t probe, const char *path, int *systemError) {
	return btrcIpcProbe((int)probe, path, systemError);
}

static int64_t acceptSocket(int64_t listener, int *systemError);
static int64_t openSocket(int *systemError);
static void closeSocket(int64_t socketId) { close((int)socketId); }

static int startConnection(int64_t socketId, const char *path, int *systemError) {
	return btrcIpcConnectStart((int)socketId, path, systemError);
}

static int finishConnection(int64_t socketId, int *systemError) {
	return btrcIpcFinishConnect((int)socketId, systemError);
}

static int endpointAbsent(int code) { return code == ECONNREFUSED || code == ENOENT; }

static int checkPeer(int64_t socketId, int *systemError) {
	(void)systemError;
	unsigned long long user = 0;
	return btrcIpcPeerUser((int)socketId, &user) == 0 && user == btrcIpcCurrentUser()
		? BTRC_IPC_ENDPOINT_OK : BTRC_IPC_ENDPOINT_FOREIGN_PEER;
}

static int openPair(int *first, int *second, int *systemError) {
	int pair[2];
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) != 0) {
		*systemError = errno;
		return -1;
	}
	*first = pair[0];
	*second = pair[1];
	return 0;
}

/* ---- the connected socket ---- */

int btrcIpcPlatformHandleBytes(void) { return 0; }

static int configurePeer(int descriptor, int *systemError) {
	if (configure(descriptor)) { return 0; }
	*systemError = errno;
	return 1;
}

static void *peerProcess(int descriptor) { (void)descriptor; return NULL; }

void btrcIpcPlatformPeerClose(void *peer) { (void)peer; }

/* SCM_RIGHTS transfers descriptors atomically with the first byte. */
static int shareDenied(void) { return EACCES; }
static int shareHandle(void *peer, long long handle, uint64_t *remote, int *systemError) {
	(void)peer;
	(void)handle;
	(void)remote;
	(void)systemError;
	return 0;
}
static void unshareHandle(void *peer, uint64_t remote) { (void)peer; (void)remote; }

static int transferError(void) { return errno; }
static bool transferInterrupted(int error) { return error == EINTR; }
static bool transferBlocked(int error) { return error == EAGAIN || error == EWOULDBLOCK; }
static bool transferEnded(int error) { (void)error; return false; }
static void receivedDescriptor(int descriptor) {
#if defined(MSG_CMSG_CLOEXEC)
	(void)descriptor;
#else
	fcntl(descriptor, F_SETFD, FD_CLOEXEC);
#endif
}

static inline bool packDescriptors(unsigned char *destination, const long long *handles, int count);
static inline bool collectDescriptors(const unsigned char *data, size_t bytes, long long *handles, int room, int *count);

#if defined(MSG_NOSIGNAL)
#define SESSION_SEND_FLAGS MSG_NOSIGNAL
#else
#define SESSION_SEND_FLAGS 0
#endif

static int socketSend(int descriptor, const char *first, int firstLength, const char *second, int secondLength, const long long *handles, int handleCount) {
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
		if (!packDescriptors(CMSG_DATA(header), handles, handleCount)) {
			errno = EMSGSIZE;
			return -1;
		}
	}
	return (int)sendmsg(descriptor, &message, SESSION_SEND_FLAGS);
}

static int socketReceive(int descriptor, char *buffer, int capacity, long long *handles, int handleRoom, int *handleCount) {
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
#if defined(MSG_CMSG_CLOEXEC)
	ssize_t count = recvmsg(descriptor, &message, MSG_CMSG_CLOEXEC);
#else
	ssize_t count = recvmsg(descriptor, &message, 0);
#endif
	if (count < 0) { return -1; }
	int overflow = (message.msg_flags & MSG_CTRUNC) != 0;
	for (struct cmsghdr *header = CMSG_FIRSTHDR(&message); header != NULL; header = CMSG_NXTHDR(&message, header)) {
		if (header->cmsg_level != SOL_SOCKET || header->cmsg_type != SCM_RIGHTS) { continue; }
		if (!collectDescriptors(CMSG_DATA(header), header->cmsg_len - CMSG_LEN(0), handles, handleRoom, handleCount)) {
			overflow = 1;
		}
	}
	if (overflow) {
		errno = EMSGSIZE;
		return -1;
	}
	return (int)count;
}

void btrcIpcPlatformShutdown(int descriptor) { shutdown(descriptor, SHUT_RDWR); }

void btrcIpcPlatformHandleClose(long long handle) {
	if (handle >= 0 && handle <= INT32_MAX) { close((int)handle); }
}

long long btrcIpcPlatformHandleDuplicate(long long handle) {
	if (handle < 0 || handle > INT32_MAX) { return -1; }
	return fcntl((int)handle, F_DUPFD_CLOEXEC, 0);
}

static size_t lockBytes(void) { return sizeof(BtrcIpcLock); }
static int lockInit(BtrcIpcLock *lock) {
	if (pthread_mutex_init(&lock->mutex, NULL) != 0) { return -1; }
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
	if (error) { pthread_mutex_destroy(&lock->mutex); }
	return error;
}

static void lockDestroy(BtrcIpcLock *lock) {
	pthread_cond_destroy(&lock->available);
	pthread_mutex_destroy(&lock->mutex);
}

static int waitForWriter(BtrcIpcLock *lock, int timeoutMilliseconds, uint64_t deadline) {
	if (timeoutMilliseconds < 0) { return pthread_cond_wait(&lock->available, &lock->mutex); }
#if defined(__APPLE__)
	uint64_t now = btrcIpcPlatformNowMilliseconds();
	if (now >= deadline) { return ETIMEDOUT; }
	deadline -= now;
#endif
	struct timespec until = {(time_t)(deadline / 1000u), (long)((deadline % 1000u) * 1000000u)};
#if defined(__APPLE__)
	return pthread_cond_timedwait_relative_np(&lock->available, &lock->mutex, &until);
#else
	return pthread_cond_timedwait(&lock->available, &lock->mutex, &until);
#endif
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

/* ---- pipe and poll ABI ---- */

static int openWake(int *reader, int *writer);

static bool configureWake(int descriptor) {
	int flags = fcntl(descriptor, F_GETFL, 0);
	return flags >= 0 && fcntl(descriptor, F_SETFD, FD_CLOEXEC) >= 0 && fcntl(descriptor, F_SETFL, flags | O_NONBLOCK) >= 0;
}

static void signalWake(int writer) {
	char one = 1;
	ssize_t written;
	do { written = write(writer, &one, 1); } while (written < 0 && errno == EINTR);
	(void)written; /* a full pipe already wakes the waiter */
}

static int readWake(int reader, char *buffer, int length) { return (int)read(reader, buffer, (size_t)length); }

static void pollEntry(void *entries, int index, int64_t descriptor, bool reading, bool writing) {
	struct pollfd *entry = (struct pollfd *)entries + index;
	entry->fd = (int)descriptor;
	entry->events = (short)((reading ? POLLIN : 0) | (writing ? POLLOUT : 0));
	entry->revents = 0;
}

static int pollRun(void *entries, int count, int timeoutMilliseconds, int *systemError) {
	int ready = poll(entries, (nfds_t)count, timeoutMilliseconds);
	if (ready >= 0) { return ready; }
	if (errno == EINTR) { return -2; }
	*systemError = errno;
	return -1;
}

static int pollInvalid(void *entry, int *systemError) {
	if ((((struct pollfd *)entry)->revents & POLLNVAL) == 0) { return 0; }
	*systemError = EBADF;
	return 1;
}

static int pollEvents(void *entries, int index) { return ((struct pollfd *)entries)[index].revents; }
static int pollErrors(void) { return POLLERR | POLLHUP | POLLNVAL; }
static int pollWritable(void) { return POLLOUT; }

#include "../SessionPlatformPolicy.generated.h"

static int openWake(int *reader, int *writer) {
	int wake[2];
	if (pipe(wake) != 0) { return -1; }
	return publishPair(wake[0], wake[1], configureWake(wake[0]) && configureWake(wake[1]), reader, writer);
}

int btrcIpcPlatformLock(BtrcIpcLock *lock, int timeoutMilliseconds) {
	uint64_t deadline = waitDeadline(timeoutMilliseconds);
	int error = timeoutMilliseconds == 0 ? pthread_mutex_trylock(&lock->mutex) : pthread_mutex_lock(&lock->mutex);
	if (error) { return 0; }
	int result;
	while ((result = reserveWriter(&lock->busy, timeoutMilliseconds, error)) == WRITER_WAIT) {
		error = waitForWriter(lock, timeoutMilliseconds, deadline);
	}
	pthread_mutex_unlock(&lock->mutex);
	return result;
}

static int64_t acceptSocket(int64_t listener, int *systemError) {
	int peer = btrcIpcAccept((int)listener, systemError);
	return peer < 0 ? -1 : configuredDescriptor(peer, systemError);
}

static int64_t openSocket(int *systemError) {
	return configuredDescriptor(btrcIpcCreateSocket(), systemError);
}

static int checkPath(const char *path, size_t parentLength, int listening, int *systemError) {
	char parent[sizeof(((struct sockaddr_un *)0)->sun_path)];
	if (!copyEndpoint(parent, sizeof parent, path, parentLength)) { return BTRC_IPC_ENDPOINT_INVALID; }
	unsigned long long user = btrcIpcCurrentUser();
	int status = btrcIpcInspectPath(parent, 1, user, NULL, NULL, systemError);
	if (status == 1 && !listening) { status = btrcIpcInspectPath(path, 0, user, NULL, NULL, systemError); }
	return inspectionResult(status, listening);
}

static int nativePath(BtrcIpcListener *listener, const char *path, size_t size, int *systemError) {
	(void)systemError;
	if (!copyEndpoint(listener->path, size, path, size - 1)) { return -1; }
	listener->user = btrcIpcCurrentUser();
	return 0;
}

static int listenerInspect(BtrcIpcListener *listener, int *systemError) {
	return btrcIpcCheckPrivateSockIgnoreMode(listener->path, listener->user, &listener->device, &listener->inode, systemError);
}

static int listenerRemove(BtrcIpcListener *listener, int *systemError) {
	return btrcIpcUnlinkEndpoint(listener->path, listener->user, listener->device, listener->inode, systemError);
}

static int listenerBind(BtrcIpcListener *listener, int64_t socketId, const char *path, int backlog, int *systemError) {
	return btrcIpcBindAndSecure((int)socketId, path, backlog, listener->user, &listener->device, &listener->inode, systemError);
}

int btrcIpcPlatformWait(int descriptor, int writing, int timeoutMilliseconds, int *systemError) {
	struct pollfd entry;
	return waitOnSocket(&entry, descriptor, writing, timeoutMilliseconds, systemError);
}

int btrcIpcWaitSetReady(BtrcIpcWaitSet *set, const int *descriptors, int count, unsigned long long writable, int timeoutMilliseconds) {
	struct pollfd entries[WAIT_SLOTS];
	return waitOnSet(entries, set, descriptors, count, writable, timeoutMilliseconds);
}
