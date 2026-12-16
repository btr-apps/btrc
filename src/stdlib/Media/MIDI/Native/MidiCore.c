/* Native records, atomics and typed provider calls for MidiPolicy.btrc. */
#include "MidiCorePrivate.h"

struct BtrcMidiWatchStorage {
    int open;
};

static atomic_flag backendLock = ATOMIC_FLAG_INIT;
static unsigned long long backendUsers;

static inline void lockBackend(void) {
    while (atomic_flag_test_and_set_explicit(&backendLock, memory_order_acquire)) {}
}

static inline void unlockBackend(void) { atomic_flag_clear_explicit(&backendLock, memory_order_release); }

static inline unsigned midiQueueOwn(void *word) {
    return atomic_load_explicit((atomic_uint *)word, memory_order_relaxed);
}

static inline unsigned midiQueuePublished(void *word) {
    return atomic_load_explicit((atomic_uint *)word, memory_order_acquire);
}

static inline void midiQueueAdvance(void *word, unsigned value) {
    atomic_store_explicit((atomic_uint *)word, value, memory_order_release);
}

static inline void midiQueueDropped(void *word) {
    atomic_fetch_add_explicit((atomic_ullong *)word, 1, memory_order_relaxed);
}

static inline void midiStoreRecord(void *slots, unsigned at, const void *record, unsigned flags) {
    BtrcMidiRecord *slot = &((BtrcMidiRecord *)slots)[at];
    *slot = *(const BtrcMidiRecord *)record;
    slot->flags = flags;
}

typedef struct MidiReceiver {
    BtrcMidiSink sink;
    void *context;
} MidiReceiver;

static inline void midiSendRecord(void *sink, unsigned long long timestamp, unsigned length,
                                  unsigned flags, const unsigned char *bytes) {
    MidiReceiver *receiver = sink;
    BtrcMidiRecord message = {timestamp, length, flags, {0}};
    memcpy(message.bytes, bytes, length);
    receiver->sink(receiver->context, &message);
}

static inline int midiSendBatch(void *port, void *records, unsigned count, int flush) {
    return btrcPlatformMidiOutputSend(port, records, count, flush);
}

static inline void midiInitQueue(void *port, void *slots, unsigned mask) {
    BtrcMidiQueue *queue = &((BtrcMidiInputPort)port)->queue;
    queue->slots = slots;
    queue->mask = mask;
    atomic_init(&queue->head, 0);
    atomic_init(&queue->tail, 0);
    atomic_init(&queue->dropped, 0);
}

static inline char *midiDeviceName(void *port, int input) {
    return input ? ((BtrcMidiInputPort)port)->row.name : ((BtrcMidiOutputPort)port)->row.name;
}

static inline int midiDeviceOpen(void *port, int input, const char *id) {
    return input ? btrcPlatformMidiInputOpen(port, id) : btrcPlatformMidiOutputOpen(port, id);
}

static inline void midiDeviceClose(void *port, int input) {
    if (input) btrcPlatformMidiInputClose(port);
    else btrcPlatformMidiOutputClose(port);
}

#include "MidiPolicy.generated.h"

_Static_assert(sizeof(BtrcMidiRecord) == MIDI_RECORD_BYTES, "struct MidiMessage is 32 bytes");
_Static_assert(offsetof(BtrcMidiRecord, bytes) == 16, "struct MidiMessage keeps its bytes at offset 16");
_Static_assert(sizeof(((BtrcMidiParser *)0)->chunk) == MIDI_CHUNK, "parser chunk ABI");
_Static_assert(sizeof(((BtrcMidiRecord *)0)->bytes) == MIDI_CHUNK, "message chunk ABI");
_Static_assert(sizeof(((BtrcMidiDeviceRow *)0)->name) == MIDI_NAME_BYTES, "device name ABI");
_Static_assert((int)MIDI_SUCCESS == (int)BTRC_MIDI_OK && (int)MIDI_INVALID == (int)BTRC_MIDI_INVALID &&
               (int)MIDI_UNSUPPORTED == (int)BTRC_MIDI_UNSUPPORTED && (int)MIDI_FAILED == (int)BTRC_MIDI_FAILED,
               "MIDI status ABI");
_Static_assert((int)MIDI_EXCLUSIVE == (int)BTRC_MIDI_SYSEX && (int)MIDI_START == (int)BTRC_MIDI_SYSEX_START &&
               (int)MIDI_END == (int)BTRC_MIDI_SYSEX_END && (int)MIDI_ABORTED == (int)BTRC_MIDI_SYSEX_ABORTED &&
               (int)MIDI_AFTER_OVERFLOW == (int)BTRC_MIDI_AFTER_OVERFLOW, "MIDI flags ABI");

int btrcMidiBackend(void) { return btrcPlatformMidiBackend(); }
int btrcMidiVirtualPorts(void) { return btrcPlatformMidiVirtualPorts(); }
unsigned long long btrcMidiNowNanoseconds(void) { return btrcPlatformMidiNow(); }

void btrcMidiCopyText(char *target, size_t size, const char *source) { midiCopyText(target, size, source); }

int btrcMidiQueuePop(void *opaque, void *message) {
    BtrcMidiQueue *queue = opaque;
    if (!queue || !message) return 0;
    return midiPop((unsigned char *)queue->slots, queue->mask, &queue->head, &queue->tail, message);
}

unsigned btrcMidiQueueLength(void *opaque) {
    BtrcMidiQueue *queue = opaque;
    if (!queue) return 0;
    unsigned head = midiQueuePublished(&queue->head);
    return midiQueuePublished(&queue->tail) - head;
}

unsigned long long btrcMidiQueueDropped(void *opaque) {
    BtrcMidiQueue *queue = opaque;
    return queue ? atomic_load_explicit(&queue->dropped, memory_order_relaxed) : 0ULL;
}

void btrcMidiParse(BtrcMidiParser *parser, const unsigned char *bytes, size_t length, unsigned long long timestamp,
                   BtrcMidiSink sink, void *context) {
    MidiParserFields fields = {&parser->status, &parser->have, &parser->need, &parser->inSysex,
                               &parser->sysexStarted, parser->data, parser->chunk, &parser->chunkLength};
    MidiReceiver receiver = {sink, context};
    midiParse(&fields, bytes, length, timestamp, &receiver);
}

void btrcMidiDeliverRecord(BtrcMidiInputPort port, const BtrcMidiRecord *record) {
    BtrcMidiQueue *queue = &port->queue;
    midiPush(queue->slots, queue->mask, &queue->head, &queue->tail,
             &queue->dropped, &queue->overflowed, record, record->flags);
}

static void deliverSink(void *context, const BtrcMidiRecord *record) {
    btrcMidiDeliverRecord(context, record);
}

void btrcMidiDeliverBytes(BtrcMidiInputPort port, const unsigned char *bytes, size_t length,
                          unsigned long long timestamp) {
    btrcMidiParse(&port->parser, bytes, length, timestamp, deliverSink, port);
}

int btrcMidiAppend(BtrcMidiInventory inventory, const BtrcMidiDeviceRow *row) {
    void *rows = midiAppendRow((unsigned char *)inventory->rows, &inventory->count, &inventory->capacity,
                               row, sizeof(*row), SIZE_MAX / sizeof(*row));
    if (!rows) return 0;
    inventory->rows = rows;
    return 1;
}

int btrcMidiEnumerate(BtrcMidiInventory *inventory) {
    if (!inventory) return BTRC_MIDI_INVALID;
    *inventory = NULL;
    int status;
    *inventory = midiInventory(&backendUsers, sizeof(**inventory), &status);
    return status;
}

void btrcMidiInventoryFree(BtrcMidiInventory inventory) {
    if (!inventory) return;
    free(inventory->rows);
    free(inventory);
}

int btrcMidiInventoryCount(BtrcMidiInventory inventory) { return inventory ? inventory->count : 0; }

int btrcMidiInventoryAt(BtrcMidiInventory inventory, int index, BtrcMidiDeviceRow *row) {
    if (!inventory || !row || index < 0 || index >= inventory->count) return BTRC_MIDI_INVALID;
    *row = inventory->rows[index];
    return BTRC_MIDI_OK;
}

int btrcMidiWatchOpen(BtrcMidiWatch *watch) {
    if (!watch) return BTRC_MIDI_INVALID;
    *watch = NULL;
    int status;
    *watch = midiWatch(&backendUsers, sizeof(**watch), &status);
    if (*watch) (*watch)->open = 1;
    return status;
}

unsigned long long btrcMidiWatchChanges(BtrcMidiWatch watch) { return watch ? btrcPlatformMidiChanges() : 0ULL; }

void btrcMidiWatchClose(BtrcMidiWatch watch) {
    if (!watch) return;
    midiRelease(&backendUsers);
    free(watch);
}

int btrcMidiInputOpen(const char *id, const char *name, unsigned capacity, BtrcMidiInputPort *port) {
    if (!port) return BTRC_MIDI_INVALID;
    *port = NULL;
    int status;
    *port = midiOpenPort(&backendUsers, 1, sizeof(**port), id, name, capacity, &status);
    return status;
}

void *btrcMidiInputQueue(BtrcMidiInputPort port) { return port ? &port->queue : NULL; }

int btrcMidiInputRow(BtrcMidiInputPort port, BtrcMidiDeviceRow *row) {
    if (!port || !row) return BTRC_MIDI_INVALID;
    *row = port->row;
    return BTRC_MIDI_OK;
}

void btrcMidiInputClose(BtrcMidiInputPort port) {
    if (port) midiClosePort(&backendUsers, port, 1, port->queue.slots);
}

int btrcMidiOutputOpen(const char *id, const char *name, BtrcMidiOutputPort *port) {
    if (!port) return BTRC_MIDI_INVALID;
    *port = NULL;
    int status;
    *port = midiOpenPort(&backendUsers, 0, sizeof(**port), id, name, 0U, &status);
    return status;
}

int btrcMidiOutputRow(BtrcMidiOutputPort port, BtrcMidiDeviceRow *row) {
    if (!port || !row) return BTRC_MIDI_INVALID;
    *row = port->row;
    return BTRC_MIDI_OK;
}

static void sendSink(void *context, const BtrcMidiRecord *record) {
    midiOutputRecord(context, record, record->length, record->flags);
}

int btrcMidiOutputSend(BtrcMidiOutputPort port, const char *bytes, int length) {
    if (!port || length < 0 || (length > 0 && !bytes)) return BTRC_MIDI_INVALID;
    BtrcMidiRecord records[MIDI_BATCH];
    MidiOutputBatch batch = {port, (unsigned char *)records, 0, BTRC_MIDI_OK};
    btrcMidiParse(&port->parser, (const unsigned char *)bytes, (size_t)length, 0ULL, sendSink, &batch);
    return midiOutputFlush(&batch);
}

void btrcMidiOutputClose(BtrcMidiOutputPort port) {
    midiClosePort(&backendUsers, port, 0, NULL);
}
