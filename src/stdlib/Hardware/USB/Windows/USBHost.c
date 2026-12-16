#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <setupapi.h>
#include <objbase.h>
#include <winusb.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <wchar.h>
#include "../Host.h"

#include <stdbool.h>

typedef struct {
    HDEVINFO devices, interfaces;
    SP_DEVINFO_DATA device;
    SP_DEVICE_INTERFACE_DATA item;
    GUID guid;
} Search;

static int winPrefixCompare(const wchar_t *text, const wchar_t *prefix, size_t count) {
    return _wcsnicmp(text, prefix, count);
}
static wchar_t *winDuplicate(const wchar_t *text) { return _wcsdup(text); }
static bool winDevices(Search *search, int vendor, int product, wchar_t *prefix) {
    swprintf(prefix, 32, L"USB\\VID_%04X&PID_%04X", (unsigned)vendor, (unsigned)product);
    search->devices = SetupDiGetClassDevsW(NULL, L"USB", NULL, DIGCF_ALLCLASSES | DIGCF_PRESENT);
    search->device.cbSize = sizeof(search->device);
    return search->devices != INVALID_HANDLE_VALUE;
}
static bool winNextDevice(Search *search, unsigned index) {
    return SetupDiEnumDeviceInfo(search->devices, index, &search->device) != FALSE;
}
static void winEndDevices(Search *search) { SetupDiDestroyDeviceInfoList(search->devices); }

static wchar_t *property(HDEVINFO devices, SP_DEVINFO_DATA *device, DWORD key, DWORD expected) {
    DWORD size = 0, type = 0;
    SetupDiGetDeviceRegistryPropertyW(devices, device, key, &type, NULL, 0, &size);
    if (!size) return NULL;
    wchar_t *value = calloc(1, (size_t)size + 2 * sizeof(wchar_t));
    if (value && SetupDiGetDeviceRegistryPropertyW(devices, device, key, &type, (BYTE *)value, size, NULL)
        && type == expected) return value;
    free(value);
    return NULL;
}

static bool winService(Search *search) {
    wchar_t *service = property(search->devices, &search->device, SPDRP_SERVICE, REG_SZ);
    bool supported = service && !_wcsicmp(service, L"WinUSB");
    free(service);
    return supported;
}
static wchar_t *winHardwareIds(Search *search) {
    return property(search->devices, &search->device, SPDRP_HARDWAREID, REG_MULTI_SZ);
}
static void *winKey(Search *search) {
    HKEY key = SetupDiOpenDevRegKey(search->devices, &search->device, DICS_FLAG_GLOBAL, 0, DIREG_DEV, KEY_READ);
    return key == INVALID_HANDLE_VALUE ? NULL : key;
}
static void winEndKey(HKEY key) { RegCloseKey(key); }
static wchar_t *winGuids(HKEY key, bool plural) {
    const wchar_t *name = plural ? L"DeviceInterfaceGUIDs" : L"DeviceInterfaceGUID";
    DWORD size = 0, type = 0;
    if (RegQueryValueExW(key, name, NULL, &type, NULL, &size) != ERROR_SUCCESS ||
        (type != REG_MULTI_SZ && type != REG_SZ)) return NULL;
    wchar_t *value = calloc(1, (size_t)size + 2 * sizeof(wchar_t));
    if (value && RegQueryValueExW(key, name, NULL, &type, (BYTE *)value, &size) == ERROR_SUCCESS &&
        (type == REG_MULTI_SZ || type == REG_SZ)) return value;
    free(value);
    return NULL;
}
static bool winPaths(Search *search, wchar_t *text) {
    if (FAILED(CLSIDFromString(text, &search->guid))) return false;
    search->interfaces = SetupDiGetClassDevsW(&search->guid, NULL, NULL, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
    search->item.cbSize = sizeof(search->item);
    return search->interfaces != INVALID_HANDLE_VALUE;
}
static bool winNextPath(Search *search, unsigned index) {
    return SetupDiEnumDeviceInterfaces(search->interfaces, NULL, &search->guid, index, &search->item) != FALSE;
}
static void *winPath(Search *search, const wchar_t **candidate) {
    DWORD size = 0;
    SetupDiGetDeviceInterfaceDetailW(search->interfaces, &search->item, NULL, 0, &size, NULL);
    if (size < sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W)) return NULL;
    SP_DEVICE_INTERFACE_DETAIL_DATA_W *detail = malloc(size);
    if (!detail) return NULL;
    detail->cbSize = sizeof(*detail);
    SP_DEVINFO_DATA node = {.cbSize = sizeof(node)};
    if (SetupDiGetDeviceInterfaceDetailW(search->interfaces, &search->item, detail, size, NULL, &node) &&
        node.DevInst == search->device.DevInst) *candidate = detail->DevicePath;
    return detail;
}
static void winEndPaths(Search *search) { SetupDiDestroyDeviceInfoList(search->interfaces); }
static char *winText(const wchar_t *path) {
    int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, -1, NULL, 0, NULL, NULL);
    char *utf8 = bytes ? malloc((size_t)bytes) : NULL;
    if (utf8 && !WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, -1, utf8, bytes, NULL, NULL)) {
        free(utf8);
        utf8 = NULL;
    }
    return utf8;
}
static int winNumber(void *claim) {
    USB_INTERFACE_DESCRIPTOR descriptor;
    return WinUsb_QueryInterfaceSettings(claim, 0, &descriptor) ? descriptor.bInterfaceNumber : -1;
}
static void *winAssociated(void *primary, int index) {
    WINUSB_INTERFACE_HANDLE claim = NULL;
    return WinUsb_GetAssociatedInterface(primary, (UCHAR)index, &claim) ? claim : NULL;
}
static bool usbDropInterface(void *claim) { return WinUsb_Free(claim) != FALSE; }
static void usbEndHost(void *device, void *primary) {
    WinUsb_Free(primary);
    CloseHandle(device);
}
static int winEndpoints(void *claim) {
    USB_INTERFACE_DESCRIPTOR descriptor;
    return WinUsb_QueryInterfaceSettings(claim, 0, &descriptor) ? descriptor.bNumEndpoints : 0;
}
static int winPipe(void *claim, int index, int *kind) {
    WINUSB_PIPE_INFORMATION pipe;
    if (!WinUsb_QueryPipe(claim, 0, (UCHAR)index, &pipe)) return -1;
    *kind = pipe.PipeType;
    return pipe.PipeId;
}
_Static_assert(UsbdPipeTypeBulk == 2 && UsbdPipeTypeInterrupt == 3, "USB transfer type ABI");
static void usbDropPipe(void *pipe) { (void)pipe; }
static int usbNoAccess(void) { return -EACCES; }
static int usbNoEndpoint(void) { return -ENOENT; }
static int usbInvalid(void) { return -EINVAL; }
static int usbIOError(void) { return -EIO; }

static int failure(DWORD code) {
    switch (code) {
    case ERROR_SEM_TIMEOUT: case ERROR_TIMEOUT: return -ETIMEDOUT;
    case ERROR_DEVICE_NOT_CONNECTED: case ERROR_NO_SUCH_DEVICE: return -ENODEV;
    case ERROR_GEN_FAILURE: return -EPIPE;
    case ERROR_ACCESS_DENIED: return -EACCES;
    case ERROR_INVALID_PARAMETER: return -EINVAL;
    default: return -EIO;
    }
}

static int winStarted(BOOL started) {
    if (started) return 1;
    DWORD error = GetLastError();
    return error == ERROR_IO_PENDING ? 0 : failure(error);
}
static int winWait(OVERLAPPED *operation, int timeout) {
    DWORD result = WaitForSingleObject(operation->hEvent, timeout ? (DWORD)timeout : INFINITE);
    if (result == WAIT_OBJECT_0) return 0;
    return result == WAIT_TIMEOUT ? -ETIMEDOUT : failure(GetLastError());
}
static void winCancel(void *device, OVERLAPPED *operation) { CancelIoEx(device, operation); }
static long long winResult(void *primary, OVERLAPPED *operation) {
    ULONG count = 0;
    return WinUsb_GetOverlappedResult(primary, operation, &count, TRUE) ? (long long)count : failure(GetLastError());
}
static void winEndOperation(OVERLAPPED *operation) { CloseHandle(operation->hEvent); }
#include "WinUsbPolicy.generated.h"

static long long usbRequest(void *device, void *primary, void *target, int type, int request, int value,
                            int index, unsigned char *data, int length, int timeout) {
    WINUSB_SETUP_PACKET setup = {.RequestType = type, .Request = request, .Value = value, .Index = index, .Length = length};
    OVERLAPPED ov = {.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL)};
    if (!ov.hEvent) return failure(GetLastError());
    ULONG count = 0;
    BOOL started = WinUsb_ControlTransfer(target, setup, data, (ULONG)length, &count, &ov);
    return winFinish(device, primary, &ov, winStarted(started), count, timeout);
}
static long long usbSend(void *device, void *primary, void *pipe, int endpoint, bool input, bool interrupt,
                         unsigned char *data, int length, int timeout) {
    (void)interrupt;
    OVERLAPPED ov = {.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL)};
    if (!ov.hEvent) return failure(GetLastError());
    ULONG count = 0;
    BOOL started = input ? WinUsb_ReadPipe(pipe, (UCHAR)endpoint, data, (ULONG)length, &count, &ov)
                         : WinUsb_WritePipe(pipe, (UCHAR)endpoint, data, (ULONG)length, &count, &ov);
    return winFinish(device, primary, &ov, winStarted(started), count, timeout);
}
#include "../Native/HostPolicy.generated.h"

int btrcUSBHostAvailable(void) { return 1; }
char *btrcUSBHostFind(int vendor, int product) {
    Search search = {0};
    return winFind(&search, vendor, product);
}
long long btrcUSBHostOpen(const char *location) {
    if (!location) return -1;
    int chars = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, location, -1, NULL, 0);
    wchar_t *path = chars ? calloc((size_t)chars, sizeof(*path)) : NULL;
    if (!path) return -1;
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, location, -1, path, chars)) { free(path); return -1; }
    HANDLE file = CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              NULL, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, NULL);
    free(path);
    if (file == INVALID_HANDLE_VALUE) return -1;
    WINUSB_INTERFACE_HANDLE primary;
    if (!WinUsb_Initialize(file, &primary)) { CloseHandle(file); return -1; }
    UsbHostState *host = usbOwn(file, primary, true);
    return host ? (long long)(intptr_t)host : -1;
}
int btrcUSBHostClaim(long long handle, int number) { return usbClaim((UsbHostState *)(intptr_t)handle, number); }
int btrcUSBHostUnclaim(long long handle, int number) { return usbUnclaim((UsbHostState *)(intptr_t)handle, number); }
void btrcUSBHostClose(long long handle) { usbClose((UsbHostState *)(intptr_t)handle); }
int btrcUSBHostControl(long long handle, int type, int request, int value, int index,
                       unsigned char *data, int length, int timeout) {
    return usbControl((UsbHostState *)(intptr_t)handle, type, request, value, index, data, length, timeout);
}
int btrcUSBHostTransfer(long long handle, int endpoint, unsigned char *data, int length, int timeout) {
    return usbTransfer((UsbHostState *)(intptr_t)handle, endpoint, data, length, timeout);
}
