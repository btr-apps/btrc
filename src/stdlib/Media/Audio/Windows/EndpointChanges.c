/* The MMDevice API's reports for AudioDeviceWatcher: an IMMNotificationClient
 * that counts endpoints arriving, leaving, changing state, becoming a default,
 * and changing their name or engine format. Windows calls it on a thread of
 * its own. A held MTA usage keeps COM up between start and stop, which may
 * run on different watcher threads. */
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <mmdeviceapi.h>
#include "../Changes/AudioChangesPrivate.h"

/* Local copies, so this file defines no GUID another one also defines. */
static const GUID enumeratorClass = {0xBCDE0395, 0xE52F, 0x467C, {0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E}};
static const GUID enumeratorInterface = {0xA95664D2, 0x9614, 0x4F35, {0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6}};
static const GUID notificationInterface = {0x7991EEC9, 0x7E89, 0x4D85, {0x83, 0x90, 0x6C, 0x70, 0x3C, 0xEC, 0x60, 0xC0}};
static const GUID unknownInterface = {0x00000000, 0x0000, 0x0000, {0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}};
static const GUID engineFormatKeys = {0xF19F064D, 0x082C, 0x4E27, {0xBC, 0x73, 0x68, 0x82, 0xA1, 0xBB, 0x8E, 0x4C}};
static const GUID deviceNameKeys = {0xA45C254E, 0xDF1C, 0x4EFD, {0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0}};

static ULONG STDMETHODCALLTYPE changesAdd(IMMNotificationClient *self) {
    (void)self;
    return 1;
}
static ULONG STDMETHODCALLTYPE changesRelease(IMMNotificationClient *self) {
    (void)self;
    return 1;
}
static HRESULT STDMETHODCALLTYPE changesQuery(IMMNotificationClient *self, REFIID iid, void **object) {
    if (!object) return E_POINTER;
    *object = NULL;
    if (!IsEqualIID(iid, &unknownInterface) && !IsEqualIID(iid, &notificationInterface)) return E_NOINTERFACE;
    *object = self;
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE changesState(IMMNotificationClient *self, LPCWSTR id, DWORD state) {
    (void)self;
    (void)id;
    (void)state;
    btrcAudioChangesReport();
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE changesEndpoint(IMMNotificationClient *self, LPCWSTR id) {
    (void)self;
    (void)id;
    btrcAudioChangesReport();
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE changesDefault(IMMNotificationClient *self, EDataFlow flow, ERole role, LPCWSTR id) {
    (void)self;
    (void)flow;
    (void)id;
    /* The inventory reads the console default; the other roles would only
     * list the same snapshot again. */
    if (role == eConsole) btrcAudioChangesReport();
    return S_OK;
}
static HRESULT STDMETHODCALLTYPE changesProperty(IMMNotificationClient *self, LPCWSTR id, const PROPERTYKEY key) {
    (void)self;
    (void)id;
    if ((IsEqualGUID(&key.fmtid, &engineFormatKeys) && key.pid == 0) || (IsEqualGUID(&key.fmtid, &deviceNameKeys) && key.pid == 14))
        btrcAudioChangesReport();
    return S_OK;
}
static IMMNotificationClientVtbl changesMethods = {changesQuery,    changesAdd,      changesRelease, changesState,
                                                   changesEndpoint, changesEndpoint, changesDefault, changesProperty};
/* Static storage: Windows may still be inside a callback when unregistering
 * returns, so the client is never freed. */
static IMMNotificationClient client = {&changesMethods};
static IMMDeviceEnumerator *devices;
static CO_MTA_USAGE_COOKIE usage;

int btrcPlatformAudioChangesStart(void) {
    HRESULT initialized = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    if (FAILED(initialized) && initialized != RPC_E_CHANGED_MODE) return 0;
    int started = 0;
    if (SUCCEEDED(CoIncrementMTAUsage(&usage))) {
        if (SUCCEEDED(CoCreateInstance(&enumeratorClass, NULL, CLSCTX_ALL, &enumeratorInterface, (void **)&devices)) &&
            SUCCEEDED(IMMDeviceEnumerator_RegisterEndpointNotificationCallback(devices, &client)))
            started = 1;
        if (!started) {
            if (devices) IMMDeviceEnumerator_Release(devices);
            devices = NULL;
            CoDecrementMTAUsage(usage);
            usage = NULL;
        }
    }
    if (SUCCEEDED(initialized)) CoUninitialize();
    return started;
}

void btrcPlatformAudioChangesStop(void) {
    if (!devices) return;
    HRESULT initialized = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IMMDeviceEnumerator_UnregisterEndpointNotificationCallback(devices, &client);
    IMMDeviceEnumerator_Release(devices);
    devices = NULL;
    if (SUCCEEDED(initialized)) CoUninitialize();
    CoDecrementMTAUsage(usage);
    usage = NULL;
}
