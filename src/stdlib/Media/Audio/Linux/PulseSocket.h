/* btrc-native-justification: abi - selects the socket, poll and Unix-domain
 * address headers for the Pulse binding and names struct sockaddr_un. */
#ifndef BTRC_AUDIO_LINUX_PULSE_SOCKET_H
#define BTRC_AUDIO_LINUX_PULSE_SOCKET_H
#include <sys/socket.h>
#include <sys/un.h>
#include <poll.h>
#include <unistd.h>
typedef struct sockaddr_un BtrcPulseAddress;
#endif
