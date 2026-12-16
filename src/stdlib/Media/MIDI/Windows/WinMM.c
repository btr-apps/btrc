/* WinMM: the multimedia MIDI functions every Windows release carries. Each
 * open input runs the system's callback on a thread WinMM owns; the callback
 * stamps the message with the performance counter and queues it. */
#include <windows.h>
#include "../Native/MidiCorePrivate.h"
#include <stdbool.h>

static unsigned winCount(int input);
static int winName(unsigned index, int input, char *name);
static int winOpen(void *owner, int input, unsigned index, void *device);
static int winPrepare(void *device, int buffer);
static int winStart(void *device);
static void winStop(void *device);
static int winRetire(void *device, int buffer);
static void winRelease(void *device, int input);
static void winPause(void);
static int winLong(void *device, unsigned length);
static int winShort(void *device, unsigned packed);
static int winComplete(void *device);
static void winReset(void *device);
#include "WinMMPolicy.generated.h"

enum { SysexBufferBytes = 1024 };

typedef struct WinInput {
    HMIDIIN handle;
    struct BtrcMidiInputStorage *port;
    atomic_int closing;
    MIDIHDR headers[WIN_MIDI_BUFFERS];
    char buffers[WIN_MIDI_BUFFERS][SysexBufferBytes];
} WinInput;


typedef struct WinOutput {
    HMIDIOUT handle;
    MIDIHDR header;
    /* One fixed allocation. The last chunk may cross the flush boundary. */
    unsigned char pending[WIN_MIDI_FLUSH + PORT_PAYLOAD];
    unsigned length;
} WinOutput;

static atomic_ullong changes;
static atomic_ullong lastSignature;

int btrcPlatformMidiBackend(void) { return BTRC_MIDI_BACKEND_WINMM; }
int btrcPlatformMidiVirtualPorts(void) { return 0; }
int btrcPlatformMidiStart(void) { return BTRC_MIDI_OK; }
void btrcPlatformMidiStop(void) {}

unsigned long long btrcPlatformMidiNow(void) {
    static atomic_ullong cached;
    unsigned long long rate = atomic_load_explicit(&cached, memory_order_relaxed);
    if (!rate) {
        LARGE_INTEGER frequency;
        if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0) return 0;
        rate = (unsigned long long)frequency.QuadPart;
        atomic_store_explicit(&cached, rate, memory_order_relaxed);
    }
    LARGE_INTEGER time;
    QueryPerformanceCounter(&time);
    unsigned long long ticks = (unsigned long long)time.QuadPart;
    return midiPortTicks(ticks, 1000000000ULL, rate);
}

static void utf8Name(const WCHAR *wide, char *name) {
    if (WideCharToMultiByte(CP_UTF8, 0, wide, -1, name, WIN_MIDI_NAME, NULL, NULL) <= 0) name[0] = '\0';
    name[WIN_MIDI_NAME - 1] = '\0';
}

static int inputName(UINT index, char *name) {
    MIDIINCAPSW capabilities;
    if (midiInGetDevCapsW(index, &capabilities, sizeof capabilities) != MMSYSERR_NOERROR) return 0;
    utf8Name(capabilities.szPname, name);
    return 1;
}

static int outputName(UINT index, char *name) {
    MIDIOUTCAPSW capabilities;
    if (midiOutGetDevCapsW(index, &capabilities, sizeof capabilities) != MMSYSERR_NOERROR) return 0;
    utf8Name(capabilities.szPname, name);
    return 1;
}

static unsigned winCount(int input) { return input ? midiInGetNumDevs() : midiOutGetNumDevs(); }
static int winName(unsigned index, int input, char *name) { return input ? inputName(index, name) : outputName(index, name); }

int btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) { return winMidiList(inventory); }

unsigned long long btrcPlatformMidiChanges(void) {
    unsigned long long digest = winMidiSignature();
    if (atomic_exchange(&lastSignature, digest) != digest) atomic_fetch_add(&changes, 1);
    return atomic_load(&changes);
}

static int openStatus(MMRESULT result) {
    if (result == MMSYSERR_ALLOCATED) return BTRC_MIDI_BUSY;
    if (result == MMSYSERR_BADDEVICEID || result == MMSYSERR_NODRIVER) return BTRC_MIDI_MISSING;
    return BTRC_MIDI_FAILED;
}

/* ── input ──────────────────────────────────────────────────────────────── */

static void CALLBACK inputCallback(HMIDIIN handle, UINT message, DWORD_PTR instance, DWORD_PTR first,
                                   DWORD_PTR second) {
    (void)second;
    WinInput *input = (WinInput *)instance;
    if (message == MIM_DATA) {
        unsigned long long time = btrcPlatformMidiNow();
        if (!atomic_load(&input->closing)) winMidiReceive(input->port, (unsigned)first, time);
    } else if (message == MIM_LONGDATA || message == MIM_LONGERROR) {
        unsigned long long time = btrcPlatformMidiNow();
        MIDIHDR *header = (MIDIHDR *)first;
        /* A reset hands every buffer back; only a live input reuses them. */
        if (atomic_load(&input->closing)) return;
        if (message == MIM_LONGDATA && header->dwBytesRecorded > 0) {
            btrcMidiDeliverBytes(input->port, (const unsigned char *)header->lpData, header->dwBytesRecorded, time);
        }
        midiInAddBuffer(handle, header, sizeof *header);
    }
}

static int winOpen(void *owner, int input, unsigned index, void *device) {
    MMRESULT result;
    if (input) {
        WinInput *opened = device;
        opened->port = owner;
        atomic_init(&opened->closing, 0);
        result = midiInOpen(&opened->handle, index, (DWORD_PTR)inputCallback, (DWORD_PTR)opened, CALLBACK_FUNCTION);
    } else {
        result = midiOutOpen(&((WinOutput *)device)->handle, index, 0, 0, CALLBACK_NULL);
    }
    if (result == MMSYSERR_NOERROR) return BTRC_MIDI_OK;
    return openStatus(result);
}

static int winPrepare(void *device, int buffer) {
    WinInput *input = device;
    MIDIHDR *header = &input->headers[buffer];
    header->lpData = input->buffers[buffer];
    header->dwBufferLength = SysexBufferBytes;
    return midiInPrepareHeader(input->handle, header, sizeof *header) == MMSYSERR_NOERROR &&
           midiInAddBuffer(input->handle, header, sizeof *header) == MMSYSERR_NOERROR;
}

static int winStart(void *device) { return midiInStart(((WinInput *)device)->handle) == MMSYSERR_NOERROR; }

static void winStop(void *device) {
    WinInput *input = device;
    atomic_store(&input->closing, 1);
    midiInStop(input->handle);
    midiInReset(input->handle);
}

static int winRetire(void *device, int buffer) {
    WinInput *input = device;
    MIDIHDR *header = &input->headers[buffer];
    return !(header->dwFlags & MHDR_PREPARED) ||
           midiInUnprepareHeader(input->handle, header, sizeof *header) != MIDIERR_STILLPLAYING;
}

static void winPause(void) { Sleep(1); }

static int winComplete(void *device) {
    WinOutput *output = device;
    return !(output->header.dwFlags & MHDR_PREPARED) ||
           midiOutUnprepareHeader(output->handle, &output->header, sizeof output->header) == MMSYSERR_NOERROR;
}

static void winReset(void *device) { midiOutReset(((WinOutput *)device)->handle); }

static void winRelease(void *device, int input) {
    if (input) midiInClose(((WinInput *)device)->handle);
    else midiOutClose(((WinOutput *)device)->handle);
}

static int winLong(void *device, unsigned length) {
    WinOutput *output = device;
    MIDIHDR *header = &output->header;
    memset(header, 0, sizeof *header);
    header->lpData = (char *)output->pending;
    header->dwBufferLength = length;
    header->dwBytesRecorded = length;
    if (midiOutPrepareHeader(output->handle, header, sizeof *header) != MMSYSERR_NOERROR) return BTRC_MIDI_FAILED;
    return midiOutLongMsg(output->handle, header, sizeof *header) == MMSYSERR_NOERROR ? BTRC_MIDI_OK : BTRC_MIDI_FAILED;
}

static int winShort(void *device, unsigned packed) {
    return midiOutShortMsg(((WinOutput *)device)->handle, packed) == MMSYSERR_NOERROR ? BTRC_MIDI_OK : BTRC_MIDI_FAILED;
}

int btrcPlatformMidiInputOpen(struct BtrcMidiInputStorage *port, const char *id) {
    return midiPortOpen(id, 1, port, &port->row, &port->platform, sizeof(WinInput));
}

void btrcPlatformMidiInputClose(struct BtrcMidiInputStorage *port) {
    midiPortClose(&port->platform, 1);
}

int btrcPlatformMidiOutputOpen(struct BtrcMidiOutputStorage *port, const char *id) {
    return midiPortOpen(id, 0, port, &port->row, &port->platform, sizeof(WinOutput));
}

void btrcPlatformMidiOutputClose(struct BtrcMidiOutputStorage *port) {
    midiPortClose(&port->platform, 0);
}

int btrcPlatformMidiOutputSend(struct BtrcMidiOutputStorage *port, const BtrcMidiRecord *records, unsigned count,
                               int flush) {
    WinOutput *output = port->platform;
    WinMidiBatch batch = {output, output->pending, &output->length};
    return winMidiSend(&batch, records, count, flush);
}
