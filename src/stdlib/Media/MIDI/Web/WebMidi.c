/* The Web MIDI API. The page's JavaScript owns the MIDIAccess object and its
 * ports; this file asks it for the port list, opens ports, and receives each
 * `midimessage` event through btrcWebMidiDeliverFromJs, which parses the bytes
 * into the input's queue. A System Exclusive message is sent when its last
 * byte arrives, because MIDIOutput.send takes only whole messages. */
#include "WebMidi.h"
#include "../Native/MidiCorePrivate.h"

int btrcWebMidiJsRequest(void);
double btrcWebMidiJsChanges(void);
double btrcWebMidiJsNow(void);
int btrcWebMidiJsPortCount(void);
int btrcWebMidiJsPortIsInput(int index);
int btrcWebMidiJsPortText(int index, int field, char *text, int size);
int btrcWebMidiJsOpen(const char *id, int input, int handle);
void btrcWebMidiJsClose(int handle, int input);
int btrcWebMidiJsSend(int handle, const unsigned char *bytes, int length);

#include "WebMidiPolicy.generated.h"
static WebMidiPorts ports;

#ifdef __EMSCRIPTEN__
#include <emscripten.h>
#define BTRC_WEB_MIDI_KEEPALIVE EMSCRIPTEN_KEEPALIVE

/* Asks for access once, with System Exclusive and then without it if the
 * user or the browser refuses that. Returns the state without waiting. */
EM_JS(int, btrcWebMidiJsRequest, (void), {
    var g = globalThis;
    if (!g.__btrcMidi) {
        g.__btrcMidi = {state : 0, access : null, sysex : false, changes : 0, rows : [], inputs : {}, outputs : {}};
    }
    var m = g.__btrcMidi;
    if (m.state !== 0) return m.state;
    if (typeof navigator === "undefined" || typeof navigator.requestMIDIAccess !== "function") {
        m.state = 4;
        return 4;
    }
    var granted = function(access, sysex) {
        m.access = access;
        m.sysex = sysex;
        m.state = 2;
        m.changes++;
        access.onstatechange = function() { m.changes++; };
    };
    m.state = 1;
    try {
        navigator.requestMIDIAccess({sysex : true}).then(function(a) { granted(a, true); }, function() {
            navigator.requestMIDIAccess({sysex : false}).then(function(a) { granted(a, false); }, function() {
                m.state = 3;
                m.changes++;
            });
        });
    } catch (e) {
        m.state = 3;
    }
    return m.state;
})

EM_JS(double, btrcWebMidiJsChanges, (void), {
    var m = globalThis.__btrcMidi;
    return m ? m.changes : 0;
})

EM_JS(double, btrcWebMidiJsNow, (void), {
    return typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
})

/* Takes a snapshot of the connected ports and returns how many there are. */
EM_JS(int, btrcWebMidiJsPortCount, (void), {
    var m = globalThis.__btrcMidi;
    if (!m) return 0;
    m.rows = [];
    if (!m.access) return 0;
    var add = function(input) {
        return function(port) {
            if (port.state === "disconnected") return;
            m.rows.push({id : String(port.id || ""), name : String(port.name || ""), maker : String(port.manufacturer || ""), input : input});
        };
    };
    m.access.inputs.forEach(add(1));
    m.access.outputs.forEach(add(0));
    return m.rows.length;
})

EM_JS(int, btrcWebMidiJsPortIsInput, (int index), {
    var m = globalThis.__btrcMidi;
    return m && m.rows[index] ? m.rows[index].input : 0;
})

/* Writes one field of a snapshot row as UTF-8: 0 the id, 1 the name, 2 the maker. */
EM_JS(int, btrcWebMidiJsPortText, (int index, int field, char *text, int size), {
    var m = globalThis.__btrcMidi;
    var row = m ? m.rows[index] : null;
    var value = row ? (field === 0 ? row.id : field === 1 ? row.name : row.maker) : "";
    var bytes = new TextEncoder().encode(value);
    var count = Math.min(bytes.length, size - 1);
    while (count > 0 && count < bytes.length && (bytes[count] & 0xC0) === 0x80) count--;
    HEAPU8.set(bytes.subarray(0, count), text);
    HEAPU8[text + count] = 0;
    return count;
})

/* Opens the port with this id under `handle`. Returns 0 or a status. */
EM_JS(int, btrcWebMidiJsOpen, (const char *id, int input, int handle), {
    var m = globalThis.__btrcMidi;
    if (!m || !m.access) return 4;
    var wanted = UTF8ToString(id);
    var found = null;
    (input ? m.access.inputs : m.access.outputs).forEach(function(port) {
        if (!found && String(port.id) === wanted && port.state !== "disconnected") found = port;
    });
    if (!found) return 2;
    if (!input) {
        m.outputs[handle] = found;
        if (found.open) found.open().catch(function() {});
        return 0;
    }
    var listener = function(event) {
        var data = event.data;
        if (!data || !data.length || !Module._btrcWebMidiDeliverFromJs) return;
        var base = Module._btrcWebMidiScratch();
        var room = Module._btrcWebMidiScratchSize();
        var time = typeof event.timeStamp === "number" && event.timeStamp > 0 ? event.timeStamp : performance.now();
        if (data.length <= room) {
            HEAPU8.set(data, base);
            Module._btrcWebMidiDeliverFromJs(handle, data.length, time);
            return;
        }
        /* Large dumps reuse the scratch buffer without allocating per-piece views. */
        for (var at = 0; at < data.length; at += room) {
            var length = Math.min(room, data.length - at);
            for (var i = 0; i < length; i++) HEAPU8[base + i] = data[at + i];
            Module._btrcWebMidiDeliverFromJs(handle, length, time);
        }
    };
    m.inputs[handle] = {port : found, listener : listener};
    /* Adding a listener does not open the port by itself. */
    found.addEventListener("midimessage", listener);
    if (found.open) found.open().catch(function() {});
    return 0;
})

EM_JS(void, btrcWebMidiJsClose, (int handle, int input), {
    var m = globalThis.__btrcMidi;
    if (!m) return;
    if (input) {
        var entry = m.inputs[handle];
        if (entry) entry.port.removeEventListener("midimessage", entry.listener);
        delete m.inputs[handle];
    } else {
        delete m.outputs[handle];
    }
})

/* Sends whole messages. Returns 0, 3 when the page may not send System
 * Exclusive, 7 for a closed handle and 8 for anything else the browser throws. */
EM_JS(int, btrcWebMidiJsSend, (int handle, const unsigned char *bytes, int length), {
    var m = globalThis.__btrcMidi;
    var port = m ? m.outputs[handle] : null;
    if (!port) return 7;
    try {
        port.send(HEAPU8.slice(bytes, bytes + length));
        return 0;
    } catch (e) {
        return e && (e.name === "InvalidAccessError" || e.name === "NotAllowedError") ? 3 : 8;
    }
})

#else
#define BTRC_WEB_MIDI_KEEPALIVE

#include "WebMidiModel.generated.h"
static WebMidiModel model = {.answer = BTRC_WEB_MIDI_GRANTED, .sysex = 1};

void btrcWebMidiTestReset(void) {
    memset(&model, 0, sizeof model);
    memset(&ports, 0, sizeof ports);
    model.answer = BTRC_WEB_MIDI_GRANTED;
    model.sysex = 1;
}

void btrcWebMidiTestAnswer(int state) { model.answer = state; }
void btrcWebMidiTestAllowSysex(int allowed) { model.sysex = allowed; }
void btrcWebMidiTestSetNow(double milliseconds) { model.now = milliseconds; }

int btrcWebMidiTestAddPort(const char *id, const char *name, const char *manufacturer, int input) {
    return modelAdd(&model, id, name, manufacturer, input);
}

int btrcWebMidiTestRemovePort(const char *id) { return modelRemove(&model, id); }

int btrcWebMidiTestReceive(const char *id, const unsigned char *bytes, int length, double milliseconds) {
    return modelReceive(&model, id, bytes, length, milliseconds, ports.scratch, WEB_MIDI_SCRATCH);
}

int btrcWebMidiTestSent(const char *id, unsigned char *bytes, int size) {
    return modelSent(&model, id, bytes, size);
}

int btrcWebMidiJsRequest(void) { return modelRequest(&model); }
double btrcWebMidiJsChanges(void) { return model.changes; }
double btrcWebMidiJsNow(void) { return model.now; }
int btrcWebMidiJsPortCount(void) { return modelSnapshot(&model); }
int btrcWebMidiJsPortIsInput(int index) { return modelInput(&model, index); }

int btrcWebMidiJsPortText(int index, int field, char *text, int size) {
    return modelText(&model, index, field, text, size);
}

int btrcWebMidiJsOpen(const char *id, int input, int handle) { return modelOpen(&model, id, input, handle); }
void btrcWebMidiJsClose(int handle, int input) { modelClose(&model, handle, input); }

int btrcWebMidiJsSend(int handle, const unsigned char *bytes, int length) {
    return modelSend(&model, handle, bytes, length);
}
#endif

BTRC_WEB_MIDI_KEEPALIVE unsigned char *btrcWebMidiScratch(void) { return ports.scratch; }
BTRC_WEB_MIDI_KEEPALIVE int btrcWebMidiScratchSize(void) { return WEB_MIDI_SCRATCH; }

BTRC_WEB_MIDI_KEEPALIVE void btrcWebMidiDeliverFromJs(int handle, int length, double milliseconds) {
    webMidiReceive(&ports, handle, length, milliseconds);
}

int btrcPlatformMidiBackend(void) { return BTRC_MIDI_BACKEND_WEBMIDI; }
int btrcPlatformMidiVirtualPorts(void) { return 0; }
unsigned long long btrcPlatformMidiNow(void) { return webMidiNanoseconds(btrcWebMidiJsNow()); }
unsigned long long btrcPlatformMidiChanges(void) { return (unsigned long long)btrcWebMidiJsChanges(); }
int btrcPlatformMidiStart(void) { return webMidiStart(); }
void btrcPlatformMidiStop(void) {}

int btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) { return webMidiRows(inventory, NULL, 0, NULL); }

int btrcPlatformMidiInputOpen(struct BtrcMidiInputStorage *port, const char *id) {
    return webMidiOpen(&ports, id, 1, port, &port->row, &port->platform);
}

void btrcPlatformMidiInputClose(struct BtrcMidiInputStorage *port) { webMidiClose(&ports, 1, &port->platform); }

int btrcPlatformMidiOutputOpen(struct BtrcMidiOutputStorage *port, const char *id) {
    return webMidiOpen(&ports, id, 0, NULL, &port->row, &port->platform);
}

void btrcPlatformMidiOutputClose(struct BtrcMidiOutputStorage *port) { webMidiClose(&ports, 0, &port->platform); }

int btrcPlatformMidiOutputSend(struct BtrcMidiOutputStorage *port, const BtrcMidiRecord *records, unsigned count,
                               int flush) {
    return midiPortSend(port->platform, records, count, flush);
}
