/* btrc-native-justification: hardware - the kernel sequencer's ioctl numbers encode
 * the size of their argument records and its event union has no typed projection,
 * so each request is one adapter over scalars and byte spans. */
#ifndef BTRC_MIDI_LINUX_SEQUENCER_H
#define BTRC_MIDI_LINUX_SEQUENCER_H
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <sound/asequencer.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

/* AlsaSequencer.btrc reads and writes events as bytes at these offsets. */
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "sequencer words are read little-endian");
enum {
	BTRC_SEQ_EVENT_BYTES = sizeof(struct snd_seq_event),
	BTRC_SEQ_AT_TYPE = offsetof(struct snd_seq_event, type),
	BTRC_SEQ_AT_FLAGS = offsetof(struct snd_seq_event, flags),
	BTRC_SEQ_AT_QUEUE = offsetof(struct snd_seq_event, queue),
	BTRC_SEQ_AT_SOURCE_CLIENT = offsetof(struct snd_seq_event, source.client),
	BTRC_SEQ_AT_SOURCE_PORT = offsetof(struct snd_seq_event, source.port),
	BTRC_SEQ_AT_DEST_CLIENT = offsetof(struct snd_seq_event, dest.client),
	BTRC_SEQ_AT_DEST_PORT = offsetof(struct snd_seq_event, dest.port),
	BTRC_SEQ_AT_NOTE_CHANNEL = offsetof(struct snd_seq_event, data.note.channel),
	BTRC_SEQ_AT_NOTE_NOTE = offsetof(struct snd_seq_event, data.note.note),
	BTRC_SEQ_AT_NOTE_VELOCITY = offsetof(struct snd_seq_event, data.note.velocity),
	BTRC_SEQ_AT_CONTROL_CHANNEL = offsetof(struct snd_seq_event, data.control.channel),
	BTRC_SEQ_AT_CONTROL_PARAM = offsetof(struct snd_seq_event, data.control.param),
	BTRC_SEQ_AT_CONTROL_VALUE = offsetof(struct snd_seq_event, data.control.value),
	BTRC_SEQ_AT_EXT_LEN = offsetof(struct snd_seq_event, data.ext.len),
	BTRC_SEQ_NAME_BYTES = sizeof(((struct snd_seq_port_info *)0)->name),

	BTRC_SEQ_LENGTH_MASK = SNDRV_SEQ_EVENT_LENGTH_MASK,
	BTRC_SEQ_LENGTH_VARIABLE = SNDRV_SEQ_EVENT_LENGTH_VARIABLE,
	BTRC_SEQ_QUEUE_DIRECT = SNDRV_SEQ_QUEUE_DIRECT,
	BTRC_SEQ_SYSTEM_CLIENT = SNDRV_SEQ_CLIENT_SYSTEM,
	BTRC_SEQ_ANNOUNCE_PORT = SNDRV_SEQ_PORT_SYSTEM_ANNOUNCE,
	BTRC_SEQ_SUBSCRIBERS = SNDRV_SEQ_ADDRESS_SUBSCRIBERS,
	BTRC_SEQ_KERNEL_CLIENT = KERNEL_CLIENT,

	BTRC_SEQ_CAP_READ = SNDRV_SEQ_PORT_CAP_READ,
	BTRC_SEQ_CAP_WRITE = SNDRV_SEQ_PORT_CAP_WRITE,
	BTRC_SEQ_CAP_SUBSCRIBE_READ = SNDRV_SEQ_PORT_CAP_SUBS_READ,
	BTRC_SEQ_CAP_SUBSCRIBE_WRITE = SNDRV_SEQ_PORT_CAP_SUBS_WRITE,
	BTRC_SEQ_CAP_PRIVATE = SNDRV_SEQ_PORT_CAP_NO_EXPORT,

	BTRC_SEQ_NOTE_ON = SNDRV_SEQ_EVENT_NOTEON,
	BTRC_SEQ_NOTE_OFF = SNDRV_SEQ_EVENT_NOTEOFF,
	BTRC_SEQ_KEY_PRESSURE = SNDRV_SEQ_EVENT_KEYPRESS,
	BTRC_SEQ_CONTROLLER = SNDRV_SEQ_EVENT_CONTROLLER,
	BTRC_SEQ_PROGRAM = SNDRV_SEQ_EVENT_PGMCHANGE,
	BTRC_SEQ_CHANNEL_PRESSURE = SNDRV_SEQ_EVENT_CHANPRESS,
	BTRC_SEQ_PITCH_BEND = SNDRV_SEQ_EVENT_PITCHBEND,
	BTRC_SEQ_CONTROL14 = SNDRV_SEQ_EVENT_CONTROL14,
	BTRC_SEQ_NONREGISTERED = SNDRV_SEQ_EVENT_NONREGPARAM,
	BTRC_SEQ_REGISTERED = SNDRV_SEQ_EVENT_REGPARAM,
	BTRC_SEQ_SONG_POSITION = SNDRV_SEQ_EVENT_SONGPOS,
	BTRC_SEQ_SONG_SELECT = SNDRV_SEQ_EVENT_SONGSEL,
	BTRC_SEQ_QUARTER_FRAME = SNDRV_SEQ_EVENT_QFRAME,
	BTRC_SEQ_TUNE_REQUEST = SNDRV_SEQ_EVENT_TUNE_REQUEST,
	BTRC_SEQ_CLOCK = SNDRV_SEQ_EVENT_CLOCK,
	BTRC_SEQ_START = SNDRV_SEQ_EVENT_START,
	BTRC_SEQ_CONTINUE = SNDRV_SEQ_EVENT_CONTINUE,
	BTRC_SEQ_STOP = SNDRV_SEQ_EVENT_STOP,
	BTRC_SEQ_SENSING = SNDRV_SEQ_EVENT_SENSING,
	BTRC_SEQ_RESET = SNDRV_SEQ_EVENT_RESET,
	BTRC_SEQ_SYSEX = SNDRV_SEQ_EVENT_SYSEX,
	BTRC_SEQ_CLIENT_START = SNDRV_SEQ_EVENT_CLIENT_START,
	BTRC_SEQ_PORT_CHANGE = SNDRV_SEQ_EVENT_PORT_CHANGE,

	BTRC_SEQ_EINTR = EINTR,
	BTRC_SEQ_EAGAIN = EAGAIN,
	BTRC_SEQ_ENOSPC = ENOSPC,
	BTRC_SEQ_EPERM = EPERM,
	BTRC_SEQ_EACCES = EACCES,
	BTRC_SEQ_EBUSY = EBUSY,
	BTRC_SEQ_ENODEV = ENODEV,
	BTRC_SEQ_ENOENT = ENOENT
};

/* Every adapter returns a nonnegative result or -errno. */
static inline int btrcSeqFailure(void) { return errno > 0 ? -errno : -EIO; }

static inline int btrcSeqOpen(void) {
	int descriptor = open("/dev/snd/seq", O_RDWR | O_NONBLOCK | O_CLOEXEC);
	return descriptor >= 0 ? descriptor : btrcSeqFailure();
}

static inline int btrcSeqClientId(int descriptor) {
	int client = -1;
	return ioctl(descriptor, SNDRV_SEQ_IOCTL_CLIENT_ID, &client) == 0 ? client : btrcSeqFailure();
}

/* `name` holds at most BTRC_SEQ_NAME_BYTES - 1 bytes; the caller cuts it. */
static inline int btrcSeqNameClient(int descriptor, int client, const char *name) {
	struct snd_seq_client_info info;
	memset(&info, 0, sizeof info);
	info.client = client;
	if (ioctl(descriptor, SNDRV_SEQ_IOCTL_GET_CLIENT_INFO, &info) != 0) return btrcSeqFailure();
	memset(info.name, 0, sizeof info.name);
	strncpy(info.name, name, sizeof info.name - 1);
	return ioctl(descriptor, SNDRV_SEQ_IOCTL_SET_CLIENT_INFO, &info) == 0 ? 0 : btrcSeqFailure();
}

/* Returns the new port's number. */
static inline int btrcSeqCreatePort(int descriptor, int client, const char *name, unsigned int capability) {
	struct snd_seq_port_info info;
	memset(&info, 0, sizeof info);
	info.addr.client = (unsigned char)client;
	strncpy(info.name, name, sizeof info.name - 1);
	info.capability = capability;
	info.type = SNDRV_SEQ_PORT_TYPE_MIDI_GENERIC | SNDRV_SEQ_PORT_TYPE_APPLICATION;
	info.midi_channels = 16;
	return ioctl(descriptor, SNDRV_SEQ_IOCTL_CREATE_PORT, &info) == 0 ? info.addr.port : btrcSeqFailure();
}

static inline int btrcSeqDeletePort(int descriptor, int client, int port) {
	struct snd_seq_port_info info;
	memset(&info, 0, sizeof info);
	info.addr.client = (unsigned char)client;
	info.addr.port = (unsigned char)port;
	return ioctl(descriptor, SNDRV_SEQ_IOCTL_DELETE_PORT, &info) == 0 ? 0 : btrcSeqFailure();
}

static inline int btrcSeqSubscribe(int descriptor, int senderClient, int senderPort, int client, int port) {
	struct snd_seq_port_subscribe link;
	memset(&link, 0, sizeof link);
	link.sender.client = (unsigned char)senderClient;
	link.sender.port = (unsigned char)senderPort;
	link.dest.client = (unsigned char)client;
	link.dest.port = (unsigned char)port;
	return ioctl(descriptor, SNDRV_SEQ_IOCTL_SUBSCRIBE_PORT, &link) == 0 ? 0 : btrcSeqFailure();
}

/* The client after `after` (-1 for the first): its number, or -errno after the
 * last. `type` receives the client type and `name` its NUL-padded name. */
static inline int btrcSeqNextClient(int descriptor, int after, int *type, unsigned char *name, size_t capacity) {
	struct snd_seq_client_info info;
	memset(&info, 0, sizeof info);
	info.client = after;
	if (ioctl(descriptor, SNDRV_SEQ_IOCTL_QUERY_NEXT_CLIENT, &info) != 0) return btrcSeqFailure();
	*type = (int)info.type;
	memset(name, 0, capacity);
	memcpy(name, info.name, capacity < sizeof info.name ? capacity : sizeof info.name);
	return info.client;
}

/* The port of `client` after `after` (-1 for the first, which the kernel's
 * unsigned port number wraps to 0). */
static inline int btrcSeqNextPort(int descriptor, int client, int after, unsigned int *capability, unsigned char *name, size_t capacity) {
	struct snd_seq_port_info info;
	memset(&info, 0, sizeof info);
	info.addr.client = (unsigned char)client;
	info.addr.port = (unsigned char)after;
	if (ioctl(descriptor, SNDRV_SEQ_IOCTL_QUERY_NEXT_PORT, &info) != 0) return btrcSeqFailure();
	*capability = info.capability;
	memset(name, 0, capacity);
	memcpy(name, info.name, capacity < sizeof info.name ? capacity : sizeof info.name);
	return info.addr.port;
}

static inline int btrcSeqClientInfo(int descriptor, int client, int *type, unsigned char *name, size_t capacity) {
	struct snd_seq_client_info info;
	memset(&info, 0, sizeof info);
	info.client = client;
	if (ioctl(descriptor, SNDRV_SEQ_IOCTL_GET_CLIENT_INFO, &info) != 0) return btrcSeqFailure();
	*type = (int)info.type;
	memset(name, 0, capacity);
	memcpy(name, info.name, capacity < sizeof info.name ? capacity : sizeof info.name);
	return 0;
}

static inline int btrcSeqPortInfo(int descriptor, int client, int port, unsigned int *capability, unsigned char *name, size_t capacity) {
	struct snd_seq_port_info info;
	memset(&info, 0, sizeof info);
	info.addr.client = (unsigned char)client;
	info.addr.port = (unsigned char)port;
	if (ioctl(descriptor, SNDRV_SEQ_IOCTL_GET_PORT_INFO, &info) != 0) return btrcSeqFailure();
	*capability = info.capability;
	memset(name, 0, capacity);
	memcpy(name, info.name, capacity < sizeof info.name ? capacity : sizeof info.name);
	return 0;
}

static inline int btrcSeqRead(int descriptor, unsigned char *buffer, size_t capacity) {
	ssize_t got = read(descriptor, buffer, capacity);
	return got >= 0 ? (int)got : btrcSeqFailure();
}

static inline int btrcSeqWrite(int descriptor, const unsigned char *bytes, size_t length) {
	ssize_t wrote = write(descriptor, bytes, length);
	return wrote >= 0 ? (int)wrote : btrcSeqFailure();
}

/* Waits for events or the wake descriptor: 1 when events are ready, 0 to try
 * again, -1 once woken or when the sequencer failed. */
static inline int btrcSeqWait(int descriptor, int wake) {
	struct pollfd waits[2] = {{descriptor, POLLIN, 0}, {wake, POLLIN, 0}};
	if (poll(waits, 2, -1) < 0) return errno == EINTR ? 0 : -1;
	if (waits[1].revents) return -1;
	if (waits[0].revents & POLLIN) return 1;
	return waits[0].revents & (POLLERR | POLLHUP | POLLNVAL) ? -1 : 0;
}

/* Waits at most a millisecond for room to write. */
static inline void btrcSeqWaitWritable(int descriptor) {
	struct pollfd ready = {descriptor, POLLOUT, 0};
	(void)poll(&ready, 1, 1);
}

static inline int btrcSeqWakeOpen(void) {
	int descriptor = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
	return descriptor >= 0 ? descriptor : btrcSeqFailure();
}

static inline void btrcSeqWake(int descriptor) {
	while (eventfd_write(descriptor, 1) != 0 && errno == EINTR) {
	}
}

/* Readers stamp on their own thread, so they ask for an audio worker's
 * priority; without the privilege the thread keeps normal priority. */
static inline void btrcSeqRaisePriority(void) {
	struct sched_param priority;
	memset(&priority, 0, sizeof priority);
	priority.sched_priority = 10;
	(void)pthread_setschedparam(pthread_self(), SCHED_FIFO, &priority);
}
#endif
