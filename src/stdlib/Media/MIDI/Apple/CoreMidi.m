/* btrc-native-justification: abi - CoreMIDI calls its receive block on its own thread
 * with an event-list pointer of variable length, which neither stored C registrations
 * nor realtime callbacks project. */
/* CoreMIDI for macOS, iOS and iPadOS, through the MIDI 1.0 protocol event-list
 * API. One thread owns the client and runs its run loop: CoreMIDI updates a
 * process's endpoint list and sends its notifications only through the run
 * loop of the thread that created the client. */
#import <CoreFoundation/CoreFoundation.h>
#import <CoreMIDI/CoreMIDI.h>
#import <Foundation/Foundation.h>
#import <mach/mach_time.h>
#import <pthread.h>
#import <unistd.h>
#include "../Native/MidiCorePrivate.h"

/* A gate's data object arrives owned from alloc/init. With automatic
 * reference counting the port's own hold on it has to be taken explicitly. */
#if __has_feature(objc_arc)
#define BTRC_MIDI_HOLD(object) ((void *)CFBridgingRetain(object))
#else
#define BTRC_MIDI_HOLD(object) ((void *)(object))
#endif

/* Stands between a CoreMIDI read block and the port it feeds. CoreMIDI does
 * not say when a disposed port's block stops running, so the block reaches
 * the port only through a gate it keeps alive itself: the gate lives in an
 * NSMutableData the block captures, which CoreMIDI's copy of the block
 * retains until that copy is destroyed. Close shuts the gate and waits for a
 * running delivery to leave; a later one finds the gate shut. */
typedef struct Gate {
    atomic_int inflight, closed;
    struct BtrcMidiInputStorage *port;
} Gate;

typedef struct AppleInput {
    MIDIPortRef port;
    MIDIEndpointRef source, destination;
    Gate *gate;
    void *gateOwner;
} AppleInput;

typedef struct AppleOutput {
    MIDIPortRef port;
    MIDIEndpointRef destination, source;
    int sysexOpen;
} AppleOutput;

static struct {
    MIDIClientRef client;
    atomic_int state; /* 0 not started or starting, 1 running, 2 failed */
} apple;
static atomic_ullong changes;

int btrcPlatformMidiBackend(void) { return BTRC_MIDI_BACKEND_COREMIDI; }
int btrcPlatformMidiVirtualPorts(void) { return 1; }

static size_t coreCount(int input);
static unsigned coreEndpoint(int input, size_t index);
static int coreIdentity(unsigned endpoint, int *uniqueId);
static void coreText(unsigned endpoint, int field, char *target);
static int coreVirtual(unsigned endpoint);
static unsigned coreFind(int uniqueId, int input);
static int coreConnect(void *owner, int input, unsigned *endpoint, const char *name, void *device);
static void coreDispose(void *platform, int input);
static int coreAdd(void *events, const unsigned *words, unsigned count);
static int coreFlush(void *events);
#include "CoreMidiPolicy.generated.h"

static unsigned long long hostNanoseconds(uint64_t ticks) {
    static atomic_ullong ratio;
    unsigned long long value = atomic_load_explicit(&ratio, memory_order_relaxed);
    if (!value) {
        mach_timebase_info_data_t timebase;
        if (mach_timebase_info(&timebase) != KERN_SUCCESS) return 0ULL;
        value = ((unsigned long long)timebase.numer << 32) | timebase.denom;
        atomic_store_explicit(&ratio, value, memory_order_relaxed);
    }
    unsigned numer = (unsigned)(value >> 32), denom = (unsigned)value;
    return midiPortTicks(ticks, numer, denom);
}

unsigned long long btrcPlatformMidiNow(void) { return hostNanoseconds(mach_absolute_time()); }

/* ── the client thread ──────────────────────────────────────────────────── */

/* CoreMIDI delivers a process's notifications, and refreshes its endpoint
 * list, on the run loop of the thread that created the process's first
 * client. A later client on another thread gets neither. So the first use
 * starts one thread that creates the client and runs a run loop, and both
 * last until the process exits. */
static void idlePerform(void *info) { (void)info; }

static void *clientThread(void *argument) {
    (void)argument;
    @autoreleasepool {
        OSStatus status = MIDIClientCreateWithBlock(CFSTR("btrc MIDI"), &apple.client, ^(const MIDINotification *note) {
          if (note->messageID == kMIDIMsgSetupChanged || note->messageID == kMIDIMsgObjectAdded ||
              note->messageID == kMIDIMsgObjectRemoved) {
              atomic_fetch_add(&changes, 1);
          }
        });
        /* MIDIServer exits about five seconds after its last client leaves.
         * A process whose first connection lands in that exit gets -304 here
         * and every later call fails the same way, MIDIRestart included, so
         * the process reports MIDI as unavailable for its whole life. */
        if (status != noErr) {
            atomic_store(&apple.state, 2);
            return NULL;
        }
        /* A run loop with no source returns at once; this one keeps it waiting. */
        CFRunLoopSourceContext context = {0};
        context.perform = idlePerform;
        CFRunLoopSourceRef idle = CFRunLoopSourceCreate(kCFAllocatorDefault, 0, &context);
        if (!idle) {
            MIDIClientDispose(apple.client);
            apple.client = 0;
            atomic_store(&apple.state, 2);
            return NULL;
        }
        CFRunLoopAddSource(CFRunLoopGetCurrent(), idle, kCFRunLoopDefaultMode);
        CFRelease(idle);
        atomic_store(&apple.state, 1);
        for (;;) {
            @autoreleasepool {
                CFRunLoopRunInMode(kCFRunLoopDefaultMode, 3600.0, false);
            }
        }
    }
    return NULL;
}

int btrcPlatformMidiStart(void) {
    if (atomic_load(&apple.state) == 1) return BTRC_MIDI_OK;
    atomic_store(&apple.state, 0);
    pthread_t thread;
    if (pthread_create(&thread, NULL, clientThread, NULL) != 0) return BTRC_MIDI_FAILED;
    while (atomic_load(&apple.state) == 0) usleep(200);
    if (atomic_load(&apple.state) == 2) {
        pthread_join(thread, NULL);
        return BTRC_MIDI_UNAVAILABLE;
    }
    pthread_detach(thread);
    return BTRC_MIDI_OK;
}

void btrcPlatformMidiStop(void) {}

unsigned long long btrcPlatformMidiChanges(void) { return atomic_load(&changes); }

/* iOS refuses a virtual endpoint to an application whose Info.plist does not
 * list `audio` under UIBackgroundModes; that is kMIDINotPermitted. */
static int statusOf(OSStatus status) {
    if (status == noErr) return BTRC_MIDI_OK;
    if (status == kMIDINotPermitted) return BTRC_MIDI_DENIED;
    if (status == kMIDIObjectNotFound || status == kMIDIInvalidPort) return BTRC_MIDI_MISSING;
    if (status == kMIDIServerStartErr || status == kMIDIInvalidClient) return BTRC_MIDI_UNAVAILABLE;
    return BTRC_MIDI_FAILED;
}

/* ── endpoints ──────────────────────────────────────────────────────────── */

static size_t coreCount(int input) { return input ? MIDIGetNumberOfSources() : MIDIGetNumberOfDestinations(); }
static unsigned coreEndpoint(int input, size_t index) { return input ? MIDIGetSource(index) : MIDIGetDestination(index); }

static int coreIdentity(unsigned endpoint, int *uniqueId) {
    SInt32 unique = 0, hidden = 0;
    if (MIDIObjectGetIntegerProperty(endpoint, kMIDIPropertyUniqueID, &unique) != noErr) return 0;
    if (MIDIObjectGetIntegerProperty(endpoint, kMIDIPropertyPrivate, &hidden) == noErr && hidden) return 0;
    *uniqueId = (int)unique;
    return 1;
}

static void coreText(unsigned endpoint, int field, char *target) {
    CFStringRef property = field == CORE_DISPLAY_NAME ? kMIDIPropertyDisplayName :
                           field == CORE_NAME ? kMIDIPropertyName : kMIDIPropertyManufacturer;
    CFStringRef text = NULL;
    if (MIDIObjectGetStringProperty(endpoint, property, &text) != noErr || !text) return;
    char buffer[1024];
    if (CFStringGetCString(text, buffer, sizeof buffer, kCFStringEncodingUTF8)) btrcMidiCopyText(target, PORT_TEXT, buffer);
    CFRelease(text);
}

static int coreVirtual(unsigned endpoint) {
    MIDIEntityRef entity = 0;
    return MIDIEndpointGetEntity(endpoint, &entity) != noErr || entity == 0;
}

int btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) { return coreMidiList(inventory); }

static unsigned coreFind(int uniqueId, int input) {
    MIDIObjectRef object = 0;
    MIDIObjectType type = kMIDIObjectType_Other;
    if (MIDIObjectFindByUniqueID((MIDIUniqueID)uniqueId, &object, &type) != noErr || !object) return 0;
    if (input && type != kMIDIObjectType_Source && type != kMIDIObjectType_ExternalSource) return 0;
    if (!input && type != kMIDIObjectType_Destination && type != kMIDIObjectType_ExternalDestination) return 0;
    return (MIDIEndpointRef)object;
}

static void deliverList(struct BtrcMidiInputStorage *port, const MIDIEventList *list) {
    const MIDIEventPacket *packet = &list->packet[0];
    for (UInt32 index = 0; index < list->numPackets; index++) {
        unsigned long long time = hostNanoseconds(packet->timeStamp ? packet->timeStamp : mach_absolute_time());
        coreMidiReceive(port, packet->words, packet->wordCount, time);
        packet = MIDIEventPacketNext(packet);
    }
}

static void closeInput(AppleInput *input) {
    if (input->source) MIDIPortDisconnectSource(input->port, input->source);
    if (input->port) MIDIPortDispose(input->port);
    if (input->destination) MIDIEndpointDispose(input->destination);
    if (input->gate) {
        atomic_store(&input->gate->closed, 1);
        while (atomic_load(&input->gate->inflight) != 0) usleep(100);
    }
    if (input->gateOwner) CFRelease((CFTypeRef)input->gateOwner);
}

static int connectInput(void *port, unsigned *endpoint, CFStringRef name, AppleInput *input) {
    NSMutableData *owner = [[NSMutableData alloc] initWithLength:sizeof(Gate)];
    if (!owner) return BTRC_MIDI_FAILED;
    Gate *gate = owner.mutableBytes;
    gate->port = port;
    input->gate = gate;
    input->gateOwner = BTRC_MIDI_HOLD(owner);
    /* These stores publish the gate and the port's queue: CoreMIDI's thread
     * touches the counter first, so everything written above comes before
     * anything it reads. */
    atomic_store(&gate->closed, 0);
    atomic_store(&gate->inflight, 0);
    /* CoreMIDI copies the block, and the copy retains `owner`, whose bytes
     * are the gate. */
    MIDIReceiveBlock receiver = ^(const MIDIEventList *list, void *connection) {
      (void)connection;
      (void)owner;
      atomic_fetch_add(&gate->inflight, 1);
      if (!atomic_load(&gate->closed)) deliverList(gate->port, list);
      atomic_fetch_sub(&gate->inflight, 1);
    };
    if (name) {
        OSStatus result = MIDIDestinationCreateWithProtocol(apple.client, name, kMIDIProtocol_1_0,
                                                             &input->destination, receiver);
        *endpoint = input->destination;
        return statusOf(result);
    }
    OSStatus result = MIDIInputPortCreateWithProtocol(apple.client, CFSTR("btrc MIDI input"),
                                                       kMIDIProtocol_1_0, &input->port, receiver);
    if (result != noErr) return statusOf(result);
    result = MIDIPortConnectSource(input->port, *endpoint, NULL);
    if (result == noErr) input->source = *endpoint;
    return statusOf(result);
}

static int connectOutput(unsigned *endpoint, CFStringRef name, AppleOutput *output) {
    if (name) {
        OSStatus result = MIDISourceCreateWithProtocol(apple.client, name, kMIDIProtocol_1_0, &output->source);
        *endpoint = output->source;
        return statusOf(result);
    }
    output->destination = *endpoint;
    return statusOf(MIDIOutputPortCreate(apple.client, CFSTR("btrc MIDI output"), &output->port));
}

static int coreConnect(void *owner, int input, unsigned *endpoint, const char *name, void *device) {
    CFStringRef title = NULL;
    if (!*endpoint) {
        title = CFStringCreateWithCString(kCFAllocatorDefault, name, kCFStringEncodingUTF8);
        if (!title) return BTRC_MIDI_FAILED;
    }
    int result = input ? connectInput(owner, endpoint, title, device) : connectOutput(endpoint, title, device);
    if (title) CFRelease(title);
    return result;
}

static void coreDispose(void *platform, int input) {
    if (input) {
        closeInput(platform);
        return;
    }
    AppleOutput *output = platform;
    if (output->port) MIDIPortDispose(output->port);
    if (output->source) MIDIEndpointDispose(output->source);
}

int btrcPlatformMidiInputOpen(struct BtrcMidiInputStorage *port, const char *id) {
    return midiPortOpen(id, 1, port, &port->row, &port->platform, sizeof(AppleInput));
}

void btrcPlatformMidiInputClose(struct BtrcMidiInputStorage *port) {
    midiPortClose(&port->platform, 1);
}

int btrcPlatformMidiOutputOpen(struct BtrcMidiOutputStorage *port, const char *id) {
    return midiPortOpen(id, 0, NULL, &port->row, &port->platform, sizeof(AppleOutput));
}

void btrcPlatformMidiOutputClose(struct BtrcMidiOutputStorage *port) {
    midiPortClose(&port->platform, 0);
}

typedef struct EventBatch {
    AppleOutput *output;
    MIDIEventList *list;
    MIDIEventPacket *packet;
    size_t size;
} EventBatch;

static int coreFlush(void *events) {
    EventBatch *batch = events;
    OSStatus sent = noErr;
    if (batch->list->numPackets > 0) {
        AppleOutput *output = batch->output;
        sent = output->source ? MIDIReceivedEventList(output->source, batch->list)
                              : MIDISendEventList(output->port, output->destination, batch->list);
    }
    batch->packet = MIDIEventListInit(batch->list, kMIDIProtocol_1_0);
    return sent == noErr ? BTRC_MIDI_OK : BTRC_MIDI_FAILED;
}

static int coreAdd(void *events, const unsigned *words, unsigned count) {
    EventBatch *batch = events;
    MIDIEventPacket *next = MIDIEventListAdd(batch->list, batch->size, batch->packet, 0, count, words);
    if (next) batch->packet = next;
    return next != NULL;
}

int btrcPlatformMidiOutputSend(struct BtrcMidiOutputStorage *port, const BtrcMidiRecord *records, unsigned count,
                               int flush) {
    (void)flush;
    AppleOutput *output = port->platform;
    UInt32 storage[1024];
    EventBatch events = {output, (MIDIEventList *)storage, NULL, sizeof storage};
    events.packet = MIDIEventListInit(events.list, kMIDIProtocol_1_0);
    CoreMidiBatch batch = {&events, &output->sysexOpen};
    /* The event list lives on this stack, so every call must drain it. */
    return midiPortSend(&batch, records, count, 1);
}
