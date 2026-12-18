/* btrc-native-justification: hardware - LE L2CAP socket addresses and BT_SECURITY options are kernel records; LeSocketPolicy.btrc owns the decisions. */
#include "../LE.h"
#include "../Posix/LEPoll.h"
#include "BluetoothSockets.h"
#include <endian.h>
#include <stdlib.h>
#include "../Native/AddressPolicy.generated.h"

static bool leBind(int fd, int level) {
    struct BtrcBluetoothSecurity security = {.level = (uint8_t)level};
    struct BtrcL2CAPAddress local = {.family = AF_BLUETOOTH, .addressType = 1};
    return setsockopt(fd, BTRC_SOL_BLUETOOTH, BTRC_BT_SECURITY, &security, sizeof(security)) == 0 &&
           bind(fd, (struct sockaddr *)&local, sizeof(local)) == 0;
}
static int leConnectPeer(int fd, const unsigned char *address, int kind, int psm) {
    struct BtrcL2CAPAddress remote = {.family = AF_BLUETOOTH, .psm = htole16((uint16_t)psm), .addressType = (uint8_t)kind};
    memcpy(remote.address, address, sizeof(remote.address));
    if (connect(fd, (struct sockaddr *)&remote, sizeof(remote)) == 0) return 0;
    return errno == EINPROGRESS ? 1 : -1;
}
static int lePublish(int fd, int backlog) {
    struct BtrcL2CAPAddress address = {0};
    socklen_t length = sizeof(address);
    if (listen(fd, backlog) || getsockname(fd, (struct sockaddr *)&address, &length)) return -1;
    return le16toh(address.psm);
}
static int leAcceptPeer(int fd) { return accept4(fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC); }
static int leGetPeer(int fd, unsigned char *bytes) {
    struct BtrcL2CAPAddress address = {0};
    socklen_t length = sizeof(address);
    if (getpeername(fd, (struct sockaddr *)&address, &length)) return -1;
    memcpy(bytes, address.address, sizeof(address.address));
    return address.addressType;
}
static int leMtu(int fd) {
    /* BT_SNDMTU is the negotiated outgoing LE SDU size. */
    uint16_t mtu = 0;
    socklen_t size = sizeof(mtu);
    return getsockopt(fd, BTRC_SOL_BLUETOOTH, 12, &mtu, &size) ? 0 : mtu;
}
#include "LeSocketPolicy.generated.h"

static long long take(int fd) {
    LeSocket *stream = leAdopt(fd);
    return stream ? (long long)(intptr_t)stream : -1;
}
int btrcLEAvailable(void) { return leAvailable(); }
long long btrcLEConnect(const char *peer, int psm, int encryption, int timeout) {
    return take(leConnect(peer, psm, encryption != 0, timeout));
}
long long btrcLEListen(int encryption, int timeout, int *assigned) {
    (void)timeout;
    return take(leListen(encryption != 0, assigned));
}
long long btrcLEAccept(long long listener, int timeout) { return take(leAccept((LeSocket *)(intptr_t)listener, timeout)); }
char *btrcLEPeer(long long handle) { return lePeer((LeSocket *)(intptr_t)handle); }
int btrcLERead(long long handle, unsigned char *data, int capacity, int timeout) {
    return leRead((LeSocket *)(intptr_t)handle, data, capacity, timeout);
}
int btrcLEWrite(long long handle, unsigned char *data, int length, int timeout) {
    return leWrite((LeSocket *)(intptr_t)handle, data, length, timeout);
}
void btrcLEClose(long long handle) { leClose((LeSocket *)(intptr_t)handle); }
