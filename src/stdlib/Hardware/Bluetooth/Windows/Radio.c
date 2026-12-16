#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bluetoothapis.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "../Radio.h"
#include "../Native/AddressPolicy.generated.h"

static void *btFirstRadio(void **radio) {
    BLUETOOTH_FIND_RADIO_PARAMS search = {.dwSize = sizeof(search)};
    return BluetoothFindFirstRadio(&search, radio);
}
static bool btNextRadio(void *cursor, void **radio) { return BluetoothFindNextRadio(cursor, radio) != FALSE; }
static void btFinishRadios(void *cursor) { BluetoothFindRadioClose(cursor); }
static void btReleaseRadio(void *radio) { CloseHandle(radio); }
static bool btInspectPeer(void *radio, const unsigned char *bytes, bool *bonded, bool *connected) {
    BLUETOOTH_DEVICE_INFO device = {.dwSize = sizeof(device)};
    memcpy(device.Address.rgBytes, bytes, 6);
    if (BluetoothGetDeviceInfo(radio, &device) != ERROR_SUCCESS) return false;
    *bonded = device.fAuthenticated;
    *connected = device.fConnected;
    return true;
}
static bool btRemovePeer(const unsigned char *bytes) {
    BLUETOOTH_ADDRESS peer = {0};
    memcpy(peer.rgBytes, bytes, 6);
    return BluetoothRemoveDevice(&peer) == ERROR_SUCCESS;
}
#include "WinRadioPolicy.generated.h"

long long btrcBluetoothRadioOpen(const char *name) {
    HANDLE radio = btOpenRadio(name);
    return radio ? (long long)(intptr_t)radio : -1;
}
int btrcBluetoothRadioAvailable(void) { return btAvailable(); }
void btrcBluetoothRadioClose(long long radio) { btReleaseRadio((HANDLE)(intptr_t)radio); }

char *btrcBluetoothRadioText(long long handle, const char *property) {
    BLUETOOTH_RADIO_INFO radio = {.dwSize = sizeof(radio)};
    if (BluetoothGetRadioInfo((HANDLE)(intptr_t)handle, &radio) != ERROR_SUCCESS) return NULL;
    int key = btProperty(property);
    if (key == BT_PROP_ADDRESS) return btOwnAddress(radio.address.rgBytes);
    if (key != BT_PROP_ALIAS) return NULL;
    int bytes = WideCharToMultiByte(CP_UTF8, 0, radio.szName, -1, NULL, 0, NULL, NULL);
    char *name = bytes ? malloc((size_t)bytes) : NULL;
    if (name && !WideCharToMultiByte(CP_UTF8, 0, radio.szName, -1, name, bytes, NULL, NULL)) {
        free(name);
        name = NULL;
    }
    return name;
}
int btrcBluetoothRadioFlag(long long handle, const char *property) {
    HANDLE radio = (HANDLE)(intptr_t)handle;
    int key = btProperty(property);
    if (key == BT_PROP_DISCOVERABLE) return BluetoothIsDiscoverable(radio);
    if (key == BT_PROP_PAIRABLE) return BluetoothIsConnectable(radio);
    if (key == BT_PROP_POWERED) {
        BOOL powered = FALSE;
        return GetDevicePowerState(radio, &powered) && powered;
    }
    return 0;
}
int btrcBluetoothRadioSetFlag(long long handle, const char *property, int value) {
    HANDLE radio = (HANDLE)(intptr_t)handle;
    int key = btProperty(property);
    if (key == BT_PROP_DISCOVERABLE) return BluetoothEnableDiscovery(radio, value != 0);
    if (key == BT_PROP_PAIRABLE) return BluetoothEnableIncomingConnections(radio, value != 0);
    return 0;
}
int btrcBluetoothRadioDeviceFlag(long long handle, const char *address, const char *property) {
    int key = btProperty(property);
    if (key != BT_PROP_BONDED && key != BT_PROP_CONNECTED) return 0;
    return btReadPeer((HANDLE)(intptr_t)handle, address, key == BT_PROP_CONNECTED, false);
}
int btrcBluetoothRadioForget(long long handle, const char *address) {
    return btReadPeer((HANDLE)(intptr_t)handle, address, false, true);
}
int btrcBluetoothRadioSetText(long long radio, const char *property, const char *value) {
    (void)radio; (void)property; (void)value; return 0;
}
