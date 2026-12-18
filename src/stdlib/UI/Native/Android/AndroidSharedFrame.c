/* btrc-native-justification: hardware — imports shared frames as AHardwareBuffer into the window through JNI and the NDK; it implements the shared Shim C ABI (../Shim) over Android views through JNI; a btrc provider needs the Shim API split into per-OS btrc providers plus Java projection support for class hierarchy, nested listener interfaces and running btrc on the main Looper thread, none of which exist yet (btrc#420). */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "AndroidShimPrivate.h"
#include "../SharedFrameLayout.h"
#include "../Shim/SharedFrame.h"
#include <android/hardware_buffer.h>
#include <android/hardware_buffer_jni.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

/* Only the wake target crosses threads. The application thread joins the
 * watcher before it releases the handle or closes its descriptors. */
typedef struct {
	int watch, stop;
	pthread_t watcher;
	bool watching;
	unsigned int id;
	atomic_uint window;
} AndroidFrameWatcher;

static void frameClose(int *fd) {
	if (*fd >= 0) { close(*fd); *fd = -1; }
}

static void frameWake(void *host) {
	AndroidFrameWatcher *frame = host;
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED;
	event.window = atomic_load(&frame->window);
	event.control = frame->id;
	btrcAndroidPush(&event, NULL);
}

static void *watchFrames(void *data) {
	AndroidFrameWatcher *frame = data;
	for (;;) {
		struct epoll_event event;
		int count = epoll_wait(frame->watch, &event, 1, -1);
		if (count < 0 && errno == EINTR) { continue; }
		if (count <= 0 || event.data.u32 == 0) { return NULL; }
		frameWake(frame);
	}
}

static void stopWatching(AndroidFrameWatcher *frame) {
	if (!frame->watching) { return; }
	uint64_t one = 1;
	while (write(frame->stop, &one, sizeof one) < 0 && errno == EINTR) { }
	pthread_join(frame->watcher, NULL);
	frameClose(&frame->watch);
	frameClose(&frame->stop);
	frame->watching = false;
}

/* Arm the socket the next frame arrives on for one report. */
static void frameArm(void *host, int fd) {
	AndroidFrameWatcher *frame = host;
	if (!frame->watching) { return; }
	struct epoll_event event = {.events = EPOLLIN | EPOLLRDHUP | EPOLLONESHOT, .data.u32 = 1};
	if (epoll_ctl(frame->watch, EPOLL_CTL_MOD, fd, &event) && errno == ENOENT) { epoll_ctl(frame->watch, EPOLL_CTL_ADD, fd, &event); }
}

static void frameWatch(void *host, bool active) {
	AndroidFrameWatcher *frame = host;
	if (!active) { stopWatching(frame); return; }
	if (frame->watching) { return; }
	frame->watch = epoll_create1(EPOLL_CLOEXEC);
	frame->stop = eventfd(0, EFD_CLOEXEC);
	struct epoll_event event = {.events = EPOLLIN, .data.u32 = 0};
	if (frame->watch < 0 || frame->stop < 0 || epoll_ctl(frame->watch, EPOLL_CTL_ADD, frame->stop, &event) ||
	    pthread_create(&frame->watcher, NULL, watchFrames, frame)) {
		frameClose(&frame->watch);
		frameClose(&frame->stop);
		return;
	}
	frame->watching = true;
}

/* Abstract namespace. The leading zero is part of the socket address. */
static int frameBind(const char *name, size_t length) {
	struct sockaddr_un address = {.sun_family = AF_UNIX};
	if (length >= sizeof address.sun_path) { return -1; }
	memcpy(address.sun_path + 1, name, length);
	int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
	if (fd < 0) { return -1; }
	if (bind(fd, (struct sockaddr *)&address, offsetof(struct sockaddr_un, sun_path) + 1 + length) ||
	    listen(fd, 4)) { close(fd); return -1; }
	return fd;
}

/* Take the next connection: 1 when it is the producer's, 0 when none waits,
 * -1 when one waited and was refused. */
static int frameAccept(int listener, int producer, int *peer) {
	*peer = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
	if (*peer < 0) { return errno == EAGAIN || errno == EWOULDBLOCK ? 0 : -1; }
	struct ucred credentials;
	socklen_t size = sizeof credentials;
	if (getsockopt(*peer, SOL_SOCKET, SO_PEERCRED, &credentials, &size) ||
	    size != sizeof credentials || credentials.pid != producer) {
		frameClose(peer);
		return -1;
	}
	return 1;
}

static int frameReady(int peer) {
	struct pollfd ready = {.fd = peer, .events = POLLIN};
	if (poll(&ready, 1, 0) <= 0) { return 0; }
	return (ready.revents & POLLIN) ? 1 : -1;
}

static void *frameReceive(int peer) {
	AHardwareBuffer *buffer = NULL;
	return AHardwareBuffer_recvHandleFromUnixSocket(peer, &buffer) == 0 ? buffer : NULL;
}

static bool presentBuffer(BtrcShimControl *control, AHardwareBuffer *buffer, int *width, int *height) {
	AHardwareBuffer_Desc desc;
	AHardwareBuffer_describe(buffer, &desc);
	if (!sharedFrameSampledRGBA(desc.width, desc.height, desc.stride, desc.layers,
		desc.format == AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM,
		(desc.usage & AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE) != 0,
		(desc.usage & AHARDWAREBUFFER_USAGE_PROTECTED_CONTENT) != 0)) { return false; }
	JNIEnv *env = btrcAndroidEnv();
	jobject handle = AHardwareBuffer_toHardwareBuffer(env, buffer);
	if (btrcAndroidFailed(env) || !handle) { return false; }
	jclass shim = btrcAndroidShimClass();
	jmethodID method = btrcAndroidMethod(env, shim, "sharedFrameSet", "(ILandroid/hardware/HardwareBuffer;)Z");
	jboolean shown = (*env)->CallStaticBooleanMethod(env, shim, method, (jint)control->handle, handle);
	(*env)->DeleteLocalRef(env, handle);
	if (btrcAndroidFailed(env) || !shown) { return false; }
	*width = (int)desc.width;
	*height = (int)desc.height;
	return true;
}

/* Consume the receive reference, even if validation or the JNI call fails. */
static bool frameShow(void *control, void *buffer, int *width, int *height) {
	bool shown = presentBuffer(control, buffer, width, height);
	AHardwareBuffer_release(buffer);
	return shown;
}

#include "AndroidSharedFramePolicy.generated.h"

typedef struct {
	AndroidFrameWatcher watcher;
	AndroidFrameChannel channel;
} BtrcAndroidFrame;

static void releaseFrame(void *data) {
	BtrcAndroidFrame *frame = data;
	disconnectFrameChannel(&frame->channel, &frame->watcher);
	free(frame);
}

const char *btrcShimFrameTransport(void) { return "ahardwarebuffer"; }

BtrcShimControl *btrcShimFrameCreate(unsigned int id) {
	BtrcAndroidFrame *frame = calloc(1, sizeof *frame);
	if (!frame) { return NULL; }
	frame->channel.listener = frame->channel.peer = -1;
	frame->watcher.watch = frame->watcher.stop = -1;
	frame->watcher.id = id;
	atomic_init(&frame->watcher.window, 0u);
	/* FRAME in Shim.java. */
	BtrcShimControl *control = btrcAndroidControlNew(12, id, "", "", false);
	if (!control) { free(frame); return NULL; }
	control->extension = frame;
	control->release = releaseFrame;
	return control;
}

void btrcShimFrameDisconnect(BtrcShimControl *control) {
	BtrcAndroidFrame *frame = control->extension;
	if (disconnectFrameChannel(&frame->channel, &frame->watcher)) { btrcShimPictureSet(control, NULL, 0, 0); }
}

const char *btrcShimFrameListen(BtrcShimControl *control, int producer) {
	btrcShimFrameDisconnect(control);
	BtrcAndroidFrame *frame = control->extension;
	return listenFrameChannel(&frame->channel, &frame->watcher, producer);
}

bool btrcShimFramePresent(BtrcShimControl *control) {
	BtrcAndroidFrame *frame = control->extension;
	return presentFrameChannel(&frame->channel, &frame->watcher, control);
}

void btrcShimFrameAnnounce(BtrcShimControl *control, bool announcing, unsigned int window) {
	BtrcAndroidFrame *frame = control->extension;
	atomic_store(&frame->watcher.window, announcing ? window : 0u);
	announceFrameChannel(&frame->channel, &frame->watcher, announcing);
}

bool btrcShimFrameTakeAnnouncement(BtrcShimControl *control) {
	BtrcAndroidFrame *frame = control->extension;
	return takeFrameAnnouncement(&frame->channel, &frame->watcher);
}

int btrcShimFrameWidth(BtrcShimControl *control) { return ((BtrcAndroidFrame *)control->extension)->channel.width; }
int btrcShimFrameHeight(BtrcShimControl *control) { return ((BtrcAndroidFrame *)control->extension)->channel.height; }
