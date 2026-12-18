/* btrc-native-justification: abi - the Bluetooth radio calls take records that
 * the caller must stamp with dwSize before the call, which no output or record
 * projection does, so each such call is one adapter over scalars and spans.
 * Windows/BluetoothAdapterProvider.btrc owns every decision. */
#ifndef BTRC_BLUETOOTH_WINDOWS_RADIO_H
#define BTRC_BLUETOOTH_WINDOWS_RADIO_H
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bluetoothapis.h>
#include <stdint.h>
#include <string.h>

/* An open radio handle; CloseHandle releases it. */
typedef struct BtrcWinRadioStorage *BtrcWinRadio;

/* A radio enumeration holding the first radio until it is taken. */
typedef struct BtrcWinRadioSearchStorage {
    HBLUETOOTH_RADIO_FIND cursor;
    HANDLE first;
} *BtrcWinRadioSearch;

static inline void btrcWinRadioClose(BtrcWinRadio radio) {
    if (radio) CloseHandle((HANDLE)radio);
}

static inline void btrcWinRadioSearchClose(BtrcWinRadioSearch search) {
    if (!search) return;
    if (search->first) CloseHandle(search->first);
    BluetoothFindRadioClose(search->cursor);
    HeapFree(GetProcessHeap(), 0, search);
}

/* A search over the system's radios; null when there is none. */
static inline BtrcWinRadioSearch btrcWinRadioSearchOpen(void) {
    BLUETOOTH_FIND_RADIO_PARAMS params = {.dwSize = sizeof(params)};
    HANDLE first = NULL;
    HBLUETOOTH_RADIO_FIND cursor = BluetoothFindFirstRadio(&params, &first);
    if (!cursor) return NULL;
    BtrcWinRadioSearch search = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*search));
    if (!search) {
        CloseHandle(first);
        BluetoothFindRadioClose(cursor);
        return NULL;
    }
    search->cursor = cursor;
    search->first = first;
    return search;
}

/* The next radio, in the system's adapter order; null after the last. */
static inline BtrcWinRadio btrcWinRadioSearchNext(BtrcWinRadioSearch search) {
    if (search->first) {
        HANDLE first = search->first;
        search->first = NULL;
        return (BtrcWinRadio)first;
    }
    HANDLE found = NULL;
    return BluetoothFindNextRadio(search->cursor, &found) ? (BtrcWinRadio)found : NULL;
}

/* The radio's address in wire order, 6 bytes; 0 on success. */
static inline DWORD btrcWinRadioAddress(BtrcWinRadio radio, uint8_t *octets, int count) {
    BLUETOOTH_RADIO_INFO info = {.dwSize = sizeof(info)};
    if (count < 6) return ERROR_INVALID_PARAMETER;
    DWORD status = BluetoothGetRadioInfo((HANDLE)radio, &info);
    if (status == ERROR_SUCCESS) memcpy(octets, info.address.rgBytes, 6);
    return status;
}

/* The radio's name as NUL-terminated UTF-16; 0 on success. */
static inline DWORD btrcWinRadioName(BtrcWinRadio radio, WCHAR *name, int capacity) {
    BLUETOOTH_RADIO_INFO info = {.dwSize = sizeof(info)};
    if (capacity < 1) return ERROR_INSUFFICIENT_BUFFER;
    DWORD status = BluetoothGetRadioInfo((HANDLE)radio, &info);
    if (status != ERROR_SUCCESS) return status;
    size_t length = wcsnlen(info.szName, BLUETOOTH_MAX_NAME_SIZE);
    if (length >= (size_t)capacity) length = (size_t)capacity - 1;
    memcpy(name, info.szName, length * sizeof(WCHAR));
    name[length] = 0;
    return ERROR_SUCCESS;
}

/* A known peer's state: bit 0 bonded, bit 1 connected; -1 when the radio
 * does not know the peer. `octets` is the address in wire order. */
static inline int btrcWinRadioPeer(BtrcWinRadio radio, const uint8_t *octets, int count) {
    BLUETOOTH_DEVICE_INFO device = {.dwSize = sizeof(device)};
    if (count < 6) return -1;
    memcpy(device.Address.rgBytes, octets, 6);
    if (BluetoothGetDeviceInfo((HANDLE)radio, &device) != ERROR_SUCCESS) return -1;
    return (device.fAuthenticated ? 1 : 0) | (device.fConnected ? 2 : 0);
}

/* Removes a bonded peer; 0 on success. */
static inline DWORD btrcWinRadioForget(const uint8_t *octets, int count) {
    BLUETOOTH_ADDRESS peer = {0};
    if (count < 6) return ERROR_INVALID_PARAMETER;
    memcpy(peer.rgBytes, octets, 6);
    return BluetoothRemoveDevice(&peer);
}

static inline int btrcWinRadioPowered(BtrcWinRadio radio) {
    BOOL powered = FALSE;
    return GetDevicePowerState((HANDLE)radio, &powered) && powered;
}

static inline int btrcWinRadioDiscoverable(BtrcWinRadio radio) { return BluetoothIsDiscoverable((HANDLE)radio) != FALSE; }
static inline int btrcWinRadioConnectable(BtrcWinRadio radio) { return BluetoothIsConnectable((HANDLE)radio) != FALSE; }
static inline int btrcWinRadioSetDiscoverable(BtrcWinRadio radio, int on) { return BluetoothEnableDiscovery((HANDLE)radio, on ? TRUE : FALSE) != FALSE; }
static inline int btrcWinRadioSetConnectable(BtrcWinRadio radio, int on) { return BluetoothEnableIncomingConnections((HANDLE)radio, on ? TRUE : FALSE) != FALSE; }

#endif
