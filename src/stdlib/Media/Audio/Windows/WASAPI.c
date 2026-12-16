#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <initguid.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <avrt.h>
#include <functiondiscoverykeys_devpkey.h>
#include <ks.h>
#include <ksmedia.h>
#include "../Native/DevicePrivate.h"
#include <stdbool.h>
#include <wchar.h>

#define WAS_DEVICE_NOT_FOUND HRESULT_FROM_WIN32(ERROR_NOT_FOUND)
static inline int audioStatus(long result);

/* Keep SDK types and calling conventions at this boundary. The policy
   owns every successfully acquired handle, including partial opens. */
static int wasApartment(bool *changed) {
    HRESULT hr = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    *changed = hr == RPC_E_CHANGED_MODE;
    return audioStatus(hr);
}
static int wasEnumerator(void **devices) {
    return audioStatus(CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_ALL, &IID_IMMDeviceEnumerator, devices));
}
static void wasRelease(void *object) { IUnknown_Release((IUnknown *)object); }
static int wasDefault(void *devices, bool input, void **device) {
    return audioStatus(IMMDeviceEnumerator_GetDefaultAudioEndpoint(
        (IMMDeviceEnumerator *)devices, input ? eCapture : eRender, eConsole, (IMMDevice **)device));
}
static int wasList(void *devices, bool input, void **list) {
    return audioStatus(IMMDeviceEnumerator_EnumAudioEndpoints(
        (IMMDeviceEnumerator *)devices, input ? eCapture : eRender, DEVICE_STATE_ACTIVE, (IMMDeviceCollection **)list));
}
static int wasCount(void *list, unsigned *count) {
    return audioStatus(IMMDeviceCollection_GetCount((IMMDeviceCollection *)list, count));
}
static int wasItem(void *list, unsigned index, void **device) {
    return audioStatus(IMMDeviceCollection_Item((IMMDeviceCollection *)list, index, (IMMDevice **)device));
}
static int wasId(void *device, WCHAR **id) { return audioStatus(IMMDevice_GetId((IMMDevice *)device, id)); }
static bool wasUtf8(const WCHAR *wide, char *out) {
    return wide && WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, out, 512, NULL, NULL) > 0;
}
static void wasName(void *device, char *out) {
    IPropertyStore *props = NULL;
    PROPVARIANT name;
    PropVariantInit(&name);
    if (SUCCEEDED(IMMDevice_OpenPropertyStore((IMMDevice *)device, STGM_READ, &props)) &&
        SUCCEEDED(IPropertyStore_GetValue(props, &PKEY_Device_FriendlyName, &name)) && name.vt == VT_LPWSTR)
        wasUtf8(name.pwszVal, out);
    PropVariantClear(&name);
    if (props) IPropertyStore_Release(props);
}
static int wasActivate(void *device, void **client) {
    return audioStatus(IMMDevice_Activate((IMMDevice *)device, &IID_IAudioClient, CLSCTX_ALL, NULL, client));
}
static int wasMix(void *client, void **mix, int *channels, int *rate) {
    WAVEFORMATEX *format = NULL;
    HRESULT hr = IAudioClient_GetMixFormat((IAudioClient *)client, &format);
    *mix = format;
    if (SUCCEEDED(hr)) {
        *channels = format->nChannels;
        *rate = (int)format->nSamplesPerSec;
    }
    return audioStatus(hr);
}
static long long wasPeriod(void *client) {
    REFERENCE_TIME normal, minimum;
    return SUCCEEDED(IAudioClient_GetDevicePeriod((IAudioClient *)client, &normal, &minimum)) ? normal : 0;
}
static void *wasClient3(void *client) {
    void *low = NULL;
    return SUCCEEDED(IAudioClient_QueryInterface((IAudioClient *)client, &IID_IAudioClient3, &low)) ? low : NULL;
}
static bool wasCurrent(void *low, void **format, int *rate, unsigned *frames) {
    WAVEFORMATEX *current = NULL;
    HRESULT hr = IAudioClient3_GetCurrentSharedModeEnginePeriod((IAudioClient3 *)low, &current, frames);
    *format = current;
    if (SUCCEEDED(hr)) *rate = (int)current->nSamplesPerSec;
    return SUCCEEDED(hr);
}
static int wasCapacity(void *client, unsigned *frames) {
    return audioStatus(IAudioClient_GetBufferSize((IAudioClient *)client, frames));
}
static long long wasLatency(void *client) {
    REFERENCE_TIME latency;
    return SUCCEEDED(IAudioClient_GetStreamLatency((IAudioClient *)client, &latency)) ? latency : 0;
}
static void wasSetLatency(BtrcAudioSession session, bool input, int frames) {
    if (input) session->inputLatencyFrames = frames;
    else session->outputLatencyFrames = frames;
}
static int wasSetEvent(void *client, HANDLE event) {
    return audioStatus(IAudioClient_SetEventHandle((IAudioClient *)client, event));
}
static int wasCaptureService(void *client, void **capture) {
    return audioStatus(IAudioClient_GetService((IAudioClient *)client, &IID_IAudioCaptureClient, capture));
}
static int wasRenderService(void *client, void **render) {
    return audioStatus(IAudioClient_GetService((IAudioClient *)client, &IID_IAudioRenderClient, render));
}
static int wasClockService(void *client, void **clock) {
    return audioStatus(IAudioClient_GetService((IAudioClient *)client, &IID_IAudioClock, clock));
}
static int wasFrequency(void *clock, uint64_t *frequency) {
    return audioStatus(IAudioClock_GetFrequency((IAudioClock *)clock, frequency));
}

static inline bool wasWatching(const uint16_t *id, const uint16_t *input, const uint16_t *output);
typedef struct {
    IMMNotificationClient iface;
    LONG refs;
    WCHAR input[512], output[512];
    HANDLE removed;
} EndpointWatch;
static ULONG STDMETHODCALLTYPE watchAdd(IMMNotificationClient *self) {
    return (ULONG)InterlockedIncrement(&((EndpointWatch *)self)->refs);
}
static ULONG STDMETHODCALLTYPE watchRelease(IMMNotificationClient *self) {
    EndpointWatch *watch = (EndpointWatch *)self;
    LONG refs = InterlockedDecrement(&watch->refs);
    if (!refs) {
        if (watch->removed) CloseHandle(watch->removed);
        free(watch);
    }
    return (ULONG)refs;
}
static HRESULT STDMETHODCALLTYPE watchQuery(IMMNotificationClient *self, REFIID iid, void **object) {
    if (!object)
        return E_POINTER;
    *object = NULL;
    if (!IsEqualIID(iid, &IID_IUnknown) && !IsEqualIID(iid, &IID_IMMNotificationClient))
        return E_NOINTERFACE;
    watchAdd(self);
    *object = self;
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE watchRemoved(IMMNotificationClient *self, LPCWSTR id) {
    EndpointWatch *watch = (EndpointWatch *)self;
    if (wasWatching(id, watch->input, watch->output))
        SetEvent(watch->removed);
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE watchState(IMMNotificationClient *self, LPCWSTR id, DWORD state) {
    return (state & DEVICE_STATE_ACTIVE) ? S_OK : watchRemoved(self, id);
}
static HRESULT STDMETHODCALLTYPE watchAdded(IMMNotificationClient *self, LPCWSTR id) {
    (void)self;
    (void)id;
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE watchDefault(IMMNotificationClient *self, EDataFlow flow, ERole role, LPCWSTR id) {
    (void)self;
    (void)flow;
    (void)role;
    (void)id;
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE watchProperty(IMMNotificationClient *self, LPCWSTR id, const PROPERTYKEY key) {
    (void)self;
    (void)id;
    (void)key;
    return S_OK;
}
static IMMNotificationClientVtbl watchMethods = {watchQuery, watchAdd,     watchRelease, watchState,
                                                 watchAdded, watchRemoved, watchDefault, watchProperty};

static int wasDevice(void *devices, EndpointWatch *watch, bool input, void **device) {
    return audioStatus(IMMDeviceEnumerator_GetDevice((IMMDeviceEnumerator *)devices,
                       input ? watch->input : watch->output, (IMMDevice **)device));
}
static EndpointWatch *wasAllocateWatch(void) {
    EndpointWatch *watch = calloc(1, sizeof(*watch));
    if (watch) {
        watch->iface.lpVtbl = &watchMethods;
        watch->refs = 1;
    }
    return watch;
}
static bool wasWatchId(EndpointWatch *watch, bool input, const char *id) {
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, id, -1, input ? watch->input : watch->output, 512) > 0;
}
static void wasWatchEvent(EndpointWatch *watch, HANDLE removed) { watch->removed = removed; }
static void wasReleaseWatch(EndpointWatch *watch) { watchRelease(&watch->iface); }
static int wasRegister(void *devices, EndpointWatch *watch) {
    return audioStatus(IMMDeviceEnumerator_RegisterEndpointNotificationCallback((IMMDeviceEnumerator *)devices, &watch->iface));
}
static bool wasUnregister(void *devices, EndpointWatch *watch) {
    return SUCCEEDED(IMMDeviceEnumerator_UnregisterEndpointNotificationCallback((IMMDeviceEnumerator *)devices, &watch->iface));
}

static HRESULT wasGetInput(void *capture, void **bytes, unsigned *frames, uint64_t *position, unsigned *flags) {
    DWORD nativeFlags = 0;
    BYTE *buffer = NULL;
    HRESULT hr = IAudioCaptureClient_GetBuffer((IAudioCaptureClient *)capture, &buffer, frames, &nativeFlags, position, NULL);
    *flags = (unsigned)nativeFlags;
    *bytes = buffer;
    return hr;
}
static int wasReleaseInput(void *capture, unsigned frames) {
    return audioStatus(IAudioCaptureClient_ReleaseBuffer((IAudioCaptureClient *)capture, frames));
}
static int wasPadding(void *client, unsigned *frames) {
    return audioStatus(IAudioClient_GetCurrentPadding((IAudioClient *)client, frames));
}
static int wasGetOutput(void *render, unsigned frames, void **bytes) {
    return audioStatus(IAudioRenderClient_GetBuffer((IAudioRenderClient *)render, frames, (BYTE **)bytes));
}
static int wasReleaseOutput(void *render, unsigned frames, bool silent) {
    return audioStatus(IAudioRenderClient_ReleaseBuffer((IAudioRenderClient *)render, frames, silent ? AUDCLNT_BUFFERFLAGS_SILENT : 0));
}
static bool wasPosition(void *clock, uint64_t *position, uint64_t *ticks) {
    return IAudioClock_GetPosition((IAudioClock *)clock, position, ticks) == S_OK;
}
static uint64_t wasCounter(bool frequency) {
    LARGE_INTEGER value = {0};
    if (frequency) QueryPerformanceFrequency(&value);
    else QueryPerformanceCounter(&value);
    return (uint64_t)value.QuadPart;
}
static void wasRender(BtrcAudioSession session, const float *input, float *output, int frames, unsigned gaps,
                      unsigned long long inputFrame, unsigned long long outputFrame, unsigned long long host) {
    BtrcAudioPeriod period = {input, output, frames, session->inputs, session->outputs, gaps, inputFrame, outputFrame, host};
    btrcAudioRender(session, &period);
}
static int wasStartClient(void *client) { return audioStatus(IAudioClient_Start((IAudioClient *)client)); }
static void wasStopClient(void *client) { IAudioClient_Stop((IAudioClient *)client); }
static void wasFault(BtrcAudioSession session, int status) { atomic_store(&session->fault, status); }
static void *wasPriority(void) {
    DWORD task = 0;
    return AvSetMmThreadCharacteristicsW(L"Pro Audio", &task);
}

struct WasWave;
static bool wasSupports(void *, const struct WasWave *, bool);
static bool wasPeriods(void *, const struct WasWave *, uint32_t *, uint32_t *, uint32_t *);
static bool wasLowStart(void *, const struct WasWave *, uint32_t);
static int wasInitialize(void *, const struct WasWave *, bool, long long, bool *);
static void *wasThread(void *);
#include "WASAPIPolicy.generated.h"

_Static_assert((int)WAS_OK == AudioOK && (int)WAS_INVALID == AudioInvalid && (int)WAS_STALE == AudioStale &&
               (int)WAS_MISSING == AudioMissing && (int)WAS_FORMAT == AudioFormat && (int)WAS_DENIED == AudioDenied &&
               (int)WAS_UNAVAILABLE == AudioUnavailable && (int)WAS_WRONG_STATE == AudioWrongState &&
               (int)WAS_BUSY == AudioBusy && (int)WAS_FAILED == AudioFailed &&
               (int)WAS_INDETERMINATE == AudioIndeterminate && (int)WAS_INPUT_GAP == AudioInputGap &&
               (int)WAS_OUTPUT_GAP == AudioOutputGap && WAIT_OBJECT_0 == 0, "WASAPI status ABI");

/* Pack the selected native format without allocating or altering the driver's mix format. */
static WAVEFORMATEXTENSIBLE wasFormat(const WasWave *source) {
    const WAVEFORMATEX *mix = source->mix;
    WAVEFORMATEXTENSIBLE wave = {0};
    int extension = (int)(sizeof(wave) - sizeof(wave.Format));
    bool hasMask = mix->wFormatTag == WAVE_FORMAT_EXTENSIBLE && mix->cbSize >= extension;
    WasLayout layout = wasLayout(source, mix->nChannels, extension, hasMask,
                                 hasMask ? ((const WAVEFORMATEXTENSIBLE *)mix)->dwChannelMask : 0);
    wave.Format.wFormatTag = (WORD)layout.tag;
    wave.Format.nChannels = mix->nChannels;
    wave.Format.nSamplesPerSec = (DWORD)source->rate;
    wave.Format.wBitsPerSample = (WORD)source->bits;
    wave.Format.nBlockAlign = (WORD)layout.blockBytes;
    wave.Format.nAvgBytesPerSec = layout.bytesPerSecond;
    wave.Format.cbSize = (WORD)layout.extension;
    wave.Samples.wValidBitsPerSample = (WORD)source->validBits;
    wave.dwChannelMask = layout.mask;
    wave.SubFormat = source->pcm ? KSDATAFORMAT_SUBTYPE_PCM : KSDATAFORMAT_SUBTYPE_IEEE_FLOAT;
    return wave;
}
static bool wasSupports(void *client, const WasWave *source, bool exclusive) {
    WAVEFORMATEXTENSIBLE wave = wasFormat(source);
    WAVEFORMATEX *nearest = NULL;
    HRESULT hr = IAudioClient_IsFormatSupported((IAudioClient *)client,
        exclusive ? AUDCLNT_SHAREMODE_EXCLUSIVE : AUDCLNT_SHAREMODE_SHARED, &wave.Format, exclusive ? NULL : &nearest);
    CoTaskMemFree(nearest);
    return hr == S_OK;
}
static bool wasPeriods(void *low, const WasWave *source, uint32_t *step, uint32_t *minimum, uint32_t *maximum) {
    WAVEFORMATEXTENSIBLE wave = wasFormat(source);
    UINT32 normal;
    return SUCCEEDED(IAudioClient3_GetSharedModeEnginePeriod((IAudioClient3 *)low, &wave.Format, &normal, step, minimum, maximum));
}
static bool wasLowStart(void *low, const WasWave *source, uint32_t frames) {
    WAVEFORMATEXTENSIBLE wave = wasFormat(source);
    return IAudioClient3_InitializeSharedAudioStream((IAudioClient3 *)low,
        wasStreamFlags(false), frames, &wave.Format, NULL) == S_OK;
}
static int wasInitialize(void *client, const WasWave *source, bool exclusive, long long period, bool *align) {
    WAVEFORMATEXTENSIBLE wave = wasFormat(source);
    HRESULT hr = IAudioClient_Initialize((IAudioClient *)client,
        exclusive ? AUDCLNT_SHAREMODE_EXCLUSIVE : AUDCLNT_SHAREMODE_SHARED, wasStreamFlags(!exclusive), period, period, &wave.Format, NULL);
    *align = hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED;
    return audioStatus(hr);
}
static DWORD WINAPI runAudio(void *context) {
    wasWorker(context);
    return 0;
}
static void *wasThread(void *context) { return CreateThread(NULL, 0, runAudio, context, 0, NULL); }

int btrcPlatformAudioEnumerate(BtrcAudioInventory inventory) { return wasEnumerate(inventory); }
int btrcPlatformAudioOpen(BtrcAudioSession stream, const char *inputId, const char *outputId, int exclusive) {
    return wasOpen(&stream->platform, stream, inputId, outputId, stream->inputs, stream->outputs, stream->rate,
                   stream->frames, exclusive != 0);
}
int btrcPlatformAudioStart(BtrcAudioSession stream) { return wasStart(stream->platform); }
int btrcPlatformAudioStop(BtrcAudioSession stream) { return wasStop(stream->platform); }
int btrcPlatformAudioClose(BtrcAudioSession stream) { return wasClose(stream->platform); }
