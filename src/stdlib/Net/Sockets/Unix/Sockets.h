/* btrc-native-justification: abi - selects the BSD socket declarations Net.Sockets binds, plus scalar adapters for the sockaddr_in records (G2), the addrinfo list, getsockopt's in/out length and socketpair's int[2], which no projection expresses yet. */
#ifndef BTRC_STDLIB_NET_SOCKETS_UNIX_H
#define BTRC_STDLIB_NET_SOCKETS_UNIX_H

#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

/* G2: an IPv4 socket address from a host-order address and port. */
static inline struct sockaddr_in btrcSocketAddressIPv4(uint32_t host, int port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	address.sin_family = AF_INET;
	address.sin_port = htons((uint16_t)port);
	address.sin_addr.s_addr = htonl(host);
	return address;
}

/* G2: bind() to a host-order IPv4 address and port. */
static inline int btrcSocketBindIPv4(int descriptor, uint32_t host, int port) {
	struct sockaddr_in address = btrcSocketAddressIPv4(host, port);
	return bind(descriptor, (const struct sockaddr*)&address, (socklen_t)sizeof(address));
}

/* G2: connect() to a host-order IPv4 address and port. */
static inline int btrcSocketConnectIPv4(int descriptor, uint32_t host, int port) {
	struct sockaddr_in address = btrcSocketAddressIPv4(host, port);
	return connect(descriptor, (const struct sockaddr*)&address, (socklen_t)sizeof(address));
}

/* G2: sendto() a host-order IPv4 address and port. */
static inline ssize_t btrcSocketSendToIPv4(int descriptor, const void* data, size_t length, int flags, uint32_t host, int port) {
	struct sockaddr_in address = btrcSocketAddressIPv4(host, port);
	return sendto(descriptor, data, length, flags, (const struct sockaddr*)&address, (socklen_t)sizeof(address));
}

/* G2: recvfrom() reporting the sender's host-order address and port. */
static inline ssize_t btrcSocketRecvFromIPv4(int descriptor, void* buffer, size_t capacity, uint32_t* host, int* port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	socklen_t length = (socklen_t)sizeof(address);
	ssize_t count = recvfrom(descriptor, buffer, capacity, 0, (struct sockaddr*)&address, &length);
	*host = ntohl(address.sin_addr.s_addr);
	*port = (int)ntohs(address.sin_port);
	return count;
}

/* G2: accept() reporting the peer's host-order address. */
static inline int btrcSocketAcceptIPv4(int descriptor, uint32_t* host) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	socklen_t length = (socklen_t)sizeof(address);
	int accepted = accept(descriptor, (struct sockaddr*)&address, &length);
	*host = ntohl(address.sin_addr.s_addr);
	return accepted;
}

/* G2: the local port getsockname() reports. */
static inline int btrcSocketLocalPort(int descriptor, int* port) {
	struct sockaddr_in address;
	memset(&address, 0, sizeof(address));
	socklen_t length = (socklen_t)sizeof(address);
	int status = getsockname(descriptor, (struct sockaddr*)&address, &length);
	*port = (int)ntohs(address.sin_port);
	return status;
}

/* In/out socklen_t: the pending SO_ERROR, or errno when it cannot be read. */
static inline int btrcSocketPendingError(int descriptor) {
	int failure = 0;
	socklen_t length = (socklen_t)sizeof(failure);
	return getsockopt(descriptor, SOL_SOCKET, SO_ERROR, &failure, &length) == 0 ? failure : errno;
}

/* int[2]: a connected AF_UNIX stream pair. */
static inline int btrcSocketPair(int* first, int* second) {
	int pair[2] = {-1, -1};
	int status = socketpair(AF_UNIX, SOCK_STREAM, 0, pair);
	*first = pair[0];
	*second = pair[1];
	return status;
}

/* addrinfo list (G2): the host-order IPv4 addresses of a stream lookup, in
 * resolver order, at most capacity of them; -1 when the lookup fails. */
static inline int btrcSocketResolveIPv4(const char* host, uint32_t* addresses, int capacity) {
	struct addrinfo hints;
	memset(&hints, 0, sizeof(hints));
	hints.ai_family = AF_INET;
	hints.ai_socktype = SOCK_STREAM;
	struct addrinfo* found = NULL;
	if (getaddrinfo(host, NULL, &hints, &found) != 0 || found == NULL) { return -1; }
	int count = 0;
	for (struct addrinfo* entry = found; entry != NULL && count < capacity; entry = entry->ai_next) {
		if (entry->ai_family != AF_INET || entry->ai_addr == NULL || entry->ai_addrlen < (socklen_t)sizeof(struct sockaddr_in)) { continue; }
		struct sockaddr_in address;
		memcpy(&address, entry->ai_addr, sizeof(address));
		addresses[count++] = ntohl(address.sin_addr.s_addr);
	}
	freeaddrinfo(found);
	return count;
}

#endif
