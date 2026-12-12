/* Wrap only the platform inventory and virtual output hooks. The MIDI
 * registration, worker, snapshots and close path under test are real. */
#define _POSIX_C_SOURCE 200809L
#include "MidiCorePrivate.h"
#include <pthread.h>
#include <time.h>

static pthread_t owner;
static atomic_uint generation, stallAt;
static atomic_bool listing;
static unsigned initial;

static void tick(void) {
    struct timespec pause = {0, 1000000};
    nanosleep(&pause, NULL);
}

int __wrap_btrcPlatformMidiStart(void) {
    owner = pthread_self();
    return BTRC_MIDI_OK;
}

void __wrap_btrcPlatformMidiStop(void) {
    if (!pthread_equal(owner, pthread_self()) || atomic_load(&listing)) abort();
}

unsigned long long __wrap_btrcPlatformMidiChanges(void) {
    if (pthread_equal(owner, pthread_self()) && initial) abort();
    return atomic_load(&generation);
}

int __wrap_btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) {
    if (!initial) {
        if (!pthread_equal(owner, pthread_self())) abort();
        initial = 1;
        return BTRC_MIDI_OK;
    }
    if (pthread_equal(owner, pthread_self())) abort();
    unsigned current = atomic_load(&generation);
    if (!(current & 1u)) return BTRC_MIDI_OK;
    if (current == atomic_load(&stallAt)) {
        atomic_store(&listing, 1);
        for (int count = 0; count < 5000 && current == atomic_load(&generation); count++) tick();
        if (current == atomic_load(&generation)) abort();
        atomic_store(&listing, 0);
    }
    BtrcMidiDeviceRow row = {.id = "in:1", .name = "Keys", .input = 1, .isVirtual = 1};
    return btrcMidiAppend(inventory, &row) ? BTRC_MIDI_OK : BTRC_MIDI_FAILED;
}

int __wrap_btrcPlatformMidiOutputOpen(BtrcMidiOutputPort port, const char *id) {
    if (id || !pthread_equal(owner, pthread_self())) abort();
    int stall = strcmp(port->row.name, "stall") == 0;
    if (stall) atomic_store(&stallAt, atomic_load(&generation) + 1u);
    btrcMidiCopyText(port->row.id, sizeof port->row.id, "in:1");
    port->row.output = 1;
    port->row.isVirtual = 1;
    atomic_fetch_add(&generation, 1u);
    if (stall) {
        for (int count = 0; count < 5000 && !atomic_load(&listing); count++) tick();
        if (!atomic_load(&listing)) abort();
    }
    return BTRC_MIDI_OK;
}

void __wrap_btrcPlatformMidiOutputClose(BtrcMidiOutputPort port) {
    if (!port || !pthread_equal(owner, pthread_self())) abort();
    atomic_fetch_add(&generation, 1u);
}
