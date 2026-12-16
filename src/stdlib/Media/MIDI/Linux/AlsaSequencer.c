/* The kernel's ALSA sequencer, spoken directly through /dev/snd/seq: no ALSA
 * library is linked. One sequencer client serves the whole program. A reader
 * thread takes every event addressed to the client's ports, stamps it with
 * CLOCK_MONOTONIC and files it in the queue of the input that owns the port. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "../Native/MidiCorePrivate.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <sound/asequencer.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

enum { MaximumPorts = 256, ReadBytes = 65536 };

static struct {
    int fd, client, announcePort;
    int wake[2];
    pthread_t reader;
    _Atomic(void *) inputs[MaximumPorts];
    atomic_int reading[MaximumPorts];
} alsa = {.fd = -1, .wake = {-1, -1}};
static unsigned char readBuffer[ReadBytes];
static atomic_ullong changes;

int btrcPlatformMidiBackend(void) { return BTRC_MIDI_BACKEND_ALSA; }
int btrcPlatformMidiVirtualPorts(void) { return 1; }

unsigned long long btrcPlatformMidiChanges(void) { return atomic_load(&changes); }

struct AlsaCodes;
struct AlsaPacket;
struct AlsaMessage;
static inline const struct AlsaCodes* alsaCodes(void);
static inline void alsaChanged(void);
static inline void* alsaAcquire(int port);
static inline void alsaRelease(int port);
static inline int alsaClient(void *cursor);
static inline int alsaPort(void *cursor, BtrcMidiDeviceRow *row);
static inline int alsaRead(unsigned char *buffer, size_t capacity);
static inline void alsaDecode(const unsigned char* data, struct AlsaPacket* packet);
static inline int alsaEncode(void* output, const struct AlsaMessage* message, const unsigned char* bytes, unsigned int length);
static inline int alsaWrite(const unsigned char* wire, size_t length);
static inline void alsaWaitWritable(void);
static inline int alsaLookup(int client, int port, struct BtrcMidiDeviceRow* row);
static inline int alsaCreate(const char* name, int input, int shared);
static inline void alsaDrop(int port);
static inline void alsaBind(int port, void* input);
static inline int alsaSubscribe(int client, int source, int port);
static int alsaOpenClient(void);
static void alsaCloseClient(void);
static int alsaStartReader(int port);
static inline int alsaOwnClient(void) { return alsa.client; }
static inline int alsaSubscribers(void) { return SNDRV_SEQ_ADDRESS_SUBSCRIBERS; }
#include "AlsaSequencerPolicy.generated.h"

unsigned long long btrcPlatformMidiNow(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0ULL;
    return midiPortTime((unsigned long long)now.tv_sec, (unsigned long long)now.tv_nsec);
}

static inline const AlsaCodes *alsaCodes(void) {
    static const AlsaCodes codes = {
        .noteOn = SNDRV_SEQ_EVENT_NOTEON,
        .noteOff = SNDRV_SEQ_EVENT_NOTEOFF,
        .keyPress = SNDRV_SEQ_EVENT_KEYPRESS,
        .controller = SNDRV_SEQ_EVENT_CONTROLLER,
        .program = SNDRV_SEQ_EVENT_PGMCHANGE,
        .pressure = SNDRV_SEQ_EVENT_CHANPRESS,
        .bend = SNDRV_SEQ_EVENT_PITCHBEND,
        .control14 = SNDRV_SEQ_EVENT_CONTROL14,
        .nonRegistered = SNDRV_SEQ_EVENT_NONREGPARAM,
        .registered = SNDRV_SEQ_EVENT_REGPARAM,
        .songPosition = SNDRV_SEQ_EVENT_SONGPOS,
        .songSelect = SNDRV_SEQ_EVENT_SONGSEL,
        .quarterFrame = SNDRV_SEQ_EVENT_QFRAME,
        .tune = SNDRV_SEQ_EVENT_TUNE_REQUEST,
        .clock = SNDRV_SEQ_EVENT_CLOCK,
        .start = SNDRV_SEQ_EVENT_START,
        .resume = SNDRV_SEQ_EVENT_CONTINUE,
        .stop = SNDRV_SEQ_EVENT_STOP,
        .sensing = SNDRV_SEQ_EVENT_SENSING,
        .reset = SNDRV_SEQ_EVENT_RESET,
        .sysex = SNDRV_SEQ_EVENT_SYSEX,
        .clientStart = SNDRV_SEQ_EVENT_CLIENT_START,
        .portChange = SNDRV_SEQ_EVENT_PORT_CHANGE,
    };
    return &codes;
}

static inline void alsaChanged(void) { atomic_fetch_add(&changes, 1); }

/* One delivery thread. Sequential consistency orders its borrow with
 * retirement even if close and the first byte arrive together. */
static inline void *alsaAcquire(int port) {
    atomic_store(&alsa.reading[port], 1);
    return atomic_load(&alsa.inputs[port]);
}

static inline void alsaRelease(int port) { atomic_store(&alsa.reading[port], 0); }

static inline void alsaBind(int port, void *input) {
    atomic_store(&alsa.inputs[port], input);
    if (!input) {
        while (atomic_load(&alsa.reading[port])) sched_yield();
    }
}

/* Only the ABI adapter touches the kernel event union. */
static inline void alsaDecode(const unsigned char *data, AlsaPacket *packet) {
    struct snd_seq_event event;
    memcpy(&event, data, sizeof event);
    packet->destination = event.dest.port;
    packet->message.kind = event.type;
    packet->payload = 0;
    if ((event.flags & SNDRV_SEQ_EVENT_LENGTH_MASK) == SNDRV_SEQ_EVENT_LENGTH_VARIABLE) {
        packet->payload = event.data.ext.len;
    }
    if (alsaNoteEvent(event.type)) {
        packet->message.channel = event.data.note.channel;
        packet->message.parameter = event.data.note.note;
        packet->message.value = event.data.note.velocity;
    } else {
        packet->message.channel = event.data.control.channel;
        packet->message.parameter = event.data.control.param;
        packet->message.value = event.data.control.value;
    }
}

static inline int alsaRead(unsigned char *buffer, size_t capacity) {
    struct pollfd waits[2] = {{alsa.fd, POLLIN, 0}, {alsa.wake[0], POLLIN, 0}};
    if (poll(waits, 2, -1) < 0) return errno == EINTR ? 0 : -1;
    if (waits[1].revents) return -1;
    if (!(waits[0].revents & POLLIN)) return waits[0].revents & (POLLERR | POLLHUP | POLLNVAL) ? -1 : 0;
    ssize_t got = read(alsa.fd, buffer, capacity);
    if (got < 0) return errno == EAGAIN || errno == EINTR || errno == ENOSPC ? 0 : -1;
    return (int)got;
}

static void *readerThread(void *argument) {
    (void)argument;
    /* Stamps are taken on this thread, so ask for the priority an audio
     * worker has; without the privilege it keeps normal priority. */
    struct sched_param priority = {.sched_priority = 10};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &priority);
    alsaReader(readBuffer, sizeof readBuffer, sizeof(struct snd_seq_event), alsa.announcePort);
    return NULL;
}

/* ── the client ─────────────────────────────────────────────────────────── */

static int createPort(const char *name, unsigned capability) {
    struct snd_seq_port_info info;
    memset(&info, 0, sizeof info);
    info.addr.client = (unsigned char)alsa.client;
    btrcMidiCopyText(info.name, sizeof info.name, name);
    info.capability = capability;
    info.type = SNDRV_SEQ_PORT_TYPE_MIDI_GENERIC | SNDRV_SEQ_PORT_TYPE_APPLICATION;
    info.midi_channels = 16;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_CREATE_PORT, &info) != 0) return -1;
    return info.addr.port;
}

static inline void alsaDrop(int port) {
    struct snd_seq_port_info info;
    memset(&info, 0, sizeof info);
    info.addr.client = (unsigned char)alsa.client;
    info.addr.port = (unsigned char)port;
    ioctl(alsa.fd, SNDRV_SEQ_IOCTL_DELETE_PORT, &info);
}

static void alsaCloseClient(void) {
    if (alsa.fd >= 0) close(alsa.fd);
    if (alsa.wake[0] >= 0) close(alsa.wake[0]);
    if (alsa.wake[1] >= 0) close(alsa.wake[1]);
    alsa.fd = alsa.wake[0] = alsa.wake[1] = -1;
}

static int alsaOpenClient(void) {
    alsa.fd = open("/dev/snd/seq", O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (alsa.fd < 0) return errno == EACCES || errno == EPERM ? BTRC_MIDI_DENIED : BTRC_MIDI_UNAVAILABLE;
    struct snd_seq_client_info client;
    memset(&client, 0, sizeof client);
    if (pipe(alsa.wake) != 0 || ioctl(alsa.fd, SNDRV_SEQ_IOCTL_CLIENT_ID, &alsa.client) != 0) {
        return BTRC_MIDI_FAILED;
    }
    client.client = alsa.client;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_GET_CLIENT_INFO, &client) == 0) {
        btrcMidiCopyText(client.name, sizeof client.name, "btrc MIDI");
        ioctl(alsa.fd, SNDRV_SEQ_IOCTL_SET_CLIENT_INFO, &client);
    }
    return BTRC_MIDI_OK;
}

static int alsaStartReader(int port) {
    alsa.announcePort = port;
    return pthread_create(&alsa.reader, NULL, readerThread, NULL);
}

int btrcPlatformMidiStart(void) {
    return alsaStart(SNDRV_SEQ_CLIENT_SYSTEM, SNDRV_SEQ_PORT_SYSTEM_ANNOUNCE);
}

void btrcPlatformMidiStop(void) {
    char byte = 0;
    while (write(alsa.wake[1], &byte, 1) < 0 && errno == EINTR) {
    }
    pthread_join(alsa.reader, NULL);
    alsaCloseClient();
}

/* ── ports of other clients ─────────────────────────────────────────────── */

static void describe(const struct snd_seq_client_info *client, const struct snd_seq_port_info *port,
                     BtrcMidiDeviceRow *row) {
    unsigned readable = SNDRV_SEQ_PORT_CAP_READ | SNDRV_SEQ_PORT_CAP_SUBS_READ;
    unsigned writable = SNDRV_SEQ_PORT_CAP_WRITE | SNDRV_SEQ_PORT_CAP_SUBS_WRITE;
    alsaDescribe(row, port->addr.client, port->addr.port, (port->capability & readable) == readable,
                 (port->capability & writable) == writable, client->type != KERNEL_CLIENT,
                 client->name, port->name);
}

typedef struct AlsaCursor {
    struct snd_seq_client_info client;
    struct snd_seq_port_info port;
} AlsaCursor;

static inline int alsaClient(void *context) {
    AlsaCursor *cursor = context;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_QUERY_NEXT_CLIENT, &cursor->client) != 0) return -1;
    memset(&cursor->port, 0, sizeof cursor->port);
    cursor->port.addr.client = (unsigned char)cursor->client.client;
    cursor->port.addr.port = 255; /* QUERY_NEXT_PORT wraps to zero. */
    return cursor->client.client;
}

static inline int alsaPort(void *context, BtrcMidiDeviceRow *row) {
    AlsaCursor *cursor = context;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_QUERY_NEXT_PORT, &cursor->port) != 0) return -1;
    if (cursor->port.capability & SNDRV_SEQ_PORT_CAP_NO_EXPORT) return 0;
    describe(&cursor->client, &cursor->port, row);
    return 1;
}

int btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) {
    AlsaCursor cursor = {0};
    cursor.client.client = -1;
    return alsaList(inventory, &cursor, SNDRV_SEQ_CLIENT_SYSTEM);
}

static inline int alsaLookup(int client, int port, BtrcMidiDeviceRow *row) {
    struct snd_seq_client_info owner = {0};
    struct snd_seq_port_info source = {0};
    owner.client = client;
    source.addr.client = (unsigned char)client;
    source.addr.port = (unsigned char)port;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_GET_CLIENT_INFO, &owner) != 0 ||
        ioctl(alsa.fd, SNDRV_SEQ_IOCTL_GET_PORT_INFO, &source) != 0) return BTRC_MIDI_MISSING;
    describe(&owner, &source, row);
    return BTRC_MIDI_OK;
}

static inline int alsaCreate(const char *name, int input, int shared) {
    unsigned capability = input ? SNDRV_SEQ_PORT_CAP_WRITE : SNDRV_SEQ_PORT_CAP_READ;
    if (shared) capability |= input ? SNDRV_SEQ_PORT_CAP_SUBS_WRITE : SNDRV_SEQ_PORT_CAP_SUBS_READ;
    else capability |= SNDRV_SEQ_PORT_CAP_NO_EXPORT;
    return createPort(name, capability);
}

static inline int alsaSubscribe(int client, int source, int port) {
    struct snd_seq_port_subscribe link = {0};
    link.sender.client = (unsigned char)client;
    link.sender.port = (unsigned char)source;
    link.dest.client = (unsigned char)alsa.client;
    link.dest.port = (unsigned char)port;
    if (ioctl(alsa.fd, SNDRV_SEQ_IOCTL_SUBSCRIBE_PORT, &link) == 0) return BTRC_MIDI_OK;
    return errno == EPERM || errno == EACCES ? BTRC_MIDI_DENIED : errno == EBUSY ? BTRC_MIDI_BUSY : BTRC_MIDI_FAILED;
}

int btrcPlatformMidiInputOpen(struct BtrcMidiInputStorage *input, const char *id) {
    return midiPortOpen(id, 1, input, &input->row, &input->platform, 0);
}

void btrcPlatformMidiInputClose(struct BtrcMidiInputStorage *input) {
    midiPortClose(&input->platform, 1);
}

int btrcPlatformMidiOutputOpen(struct BtrcMidiOutputStorage *output, const char *id) {
    return midiPortOpen(id, 0, output, &output->row, &output->platform, sizeof(AlsaOutput));
}

void btrcPlatformMidiOutputClose(struct BtrcMidiOutputStorage *output) {
    midiPortClose(&output->platform, 0);
}

static inline int alsaWrite(const unsigned char *wire, size_t length) {
    ssize_t wrote = write(alsa.fd, wire, length);
    if (wrote == (ssize_t)length) return BTRC_MIDI_OK;
    if (wrote >= 0) return BTRC_MIDI_FAILED;
    if (errno == EINTR) return ALSA_INTERRUPTED;
    if (errno == EAGAIN) return ALSA_WOULD_BLOCK;
    return errno == ENODEV || errno == ENOENT ? BTRC_MIDI_MISSING : BTRC_MIDI_FAILED;
}

static inline void alsaWaitWritable(void) {
    struct pollfd ready = {alsa.fd, POLLOUT, 0};
    poll(&ready, 1, 1);
}

static inline int alsaEncode(void *output, const AlsaMessage *message, const unsigned char *bytes, unsigned length) {
    AlsaOutput *opened = output;
    struct snd_seq_event event;
    unsigned char wire[sizeof event + PORT_PAYLOAD];
    memset(&event, 0, sizeof event);
    event.queue = SNDRV_SEQ_QUEUE_DIRECT;
    event.source.client = (unsigned char)alsa.client;
    event.source.port = (unsigned char)opened->port;
    event.dest.client = (unsigned char)opened->client;
    event.dest.port = (unsigned char)opened->destination;
    event.type = (unsigned char)message->kind;
    if (event.type == SNDRV_SEQ_EVENT_SYSEX) {
        event.flags = SNDRV_SEQ_EVENT_LENGTH_VARIABLE;
        event.data.ext.len = length;
        memcpy(wire + sizeof event, bytes, length);
    } else if (alsaNoteEvent(event.type)) {
        event.data.note.channel = (unsigned char)message->channel;
        event.data.note.note = (unsigned char)message->parameter;
        event.data.note.velocity = (unsigned char)message->value;
    } else {
        event.data.control.channel = (unsigned char)message->channel;
        event.data.control.param = message->parameter;
        event.data.control.value = message->value;
    }
    memcpy(wire, &event, sizeof event);
    return alsaSendWire(wire, sizeof event + length);
}

int btrcPlatformMidiOutputSend(struct BtrcMidiOutputStorage *output, const BtrcMidiRecord *records, unsigned count,
                               int flush) {
    return midiPortSend(output->platform, records, count, flush);
}
