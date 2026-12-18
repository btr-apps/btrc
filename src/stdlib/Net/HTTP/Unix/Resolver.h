/* btrc-native-justification: abi - selects the resolver and BSD socket declarations Unix.HTTPResolver binds. */
#ifndef BTRC_STDLIB_HTTP_RESOLVER_H
#define BTRC_STDLIB_HTTP_RESOLVER_H

#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

/* The list getaddrinfo returns, released with freeaddrinfo. */
typedef struct addrinfo *BtrcHttpAddressList;

/* G2: getaddrinfo takes its hints as a record. Stream sockets of either
 * family and a numeric service; with numericHost only a literal address is
 * accepted and nothing is looked up. Null when nothing resolves. */
static inline BtrcHttpAddressList btrcHttpLookup(const char *host, const char *service, int numericHost) {
	struct addrinfo hints;
	memset(&hints, 0, sizeof(hints));
	hints.ai_family = AF_UNSPEC;
	hints.ai_socktype = SOCK_STREAM;
	hints.ai_flags = AI_NUMERICSERV | (numericHost ? AI_NUMERICHOST : 0);
	struct addrinfo *found = NULL;
	if (getaddrinfo(host, service, &hints, &found) != 0) { return NULL; }
	return found;
}

/* G2: the entries of a list are linked through ai_next and carry their
 * address as a family-specific sockaddr, so the calls below read entry
 * `index` of the list. */
static inline const struct addrinfo *btrcHttpAddressAt(BtrcHttpAddressList list, int index) {
	while (list != NULL && index > 0) {
		list = list->ai_next;
		index--;
	}
	return index == 0 ? list : NULL;
}

static inline int btrcHttpAddressCount(BtrcHttpAddressList list) {
	int count = 0;
	for (; list != NULL && count < 4096; list = list->ai_next) { count++; }
	return count;
}

/* Copies entry `index`'s 4-byte IPv4 or 16-byte IPv6 address into `bytes`;
 * returns how many bytes that is, or 0 for another family. */
static inline int btrcHttpAddressBytes(BtrcHttpAddressList list, int index, unsigned char *bytes, int capacity) {
	const struct addrinfo *entry = btrcHttpAddressAt(list, index);
	if (entry == NULL || entry->ai_addr == NULL) { return 0; }
	if (entry->ai_family == AF_INET && capacity >= 4 && entry->ai_addrlen >= (socklen_t)sizeof(struct sockaddr_in)) {
		memcpy(bytes, &((const struct sockaddr_in *)entry->ai_addr)->sin_addr, 4);
		return 4;
	}
	if (entry->ai_family == AF_INET6 && capacity >= 16 && entry->ai_addrlen >= (socklen_t)sizeof(struct sockaddr_in6)) {
		memcpy(bytes, &((const struct sockaddr_in6 *)entry->ai_addr)->sin6_addr, 16);
		return 16;
	}
	return 0;
}

/* A socket of entry `index`'s family, type and protocol. */
static inline int btrcHttpAddressSocket(BtrcHttpAddressList list, int index) {
	const struct addrinfo *entry = btrcHttpAddressAt(list, index);
	if (entry == NULL) {
		errno = EINVAL;
		return -1;
	}
	return socket(entry->ai_family, entry->ai_socktype, entry->ai_protocol);
}

/* Starts connecting `descriptor` to entry `index`'s address. */
static inline int btrcHttpAddressConnect(int descriptor, BtrcHttpAddressList list, int index) {
	const struct addrinfo *entry = btrcHttpAddressAt(list, index);
	if (entry == NULL || entry->ai_addr == NULL) {
		errno = EINVAL;
		return -1;
	}
	return connect(descriptor, entry->ai_addr, entry->ai_addrlen);
}

/* getsockopt passes the option's size through an in/out socklen_t pointer,
 * which no projection expresses yet. The connection's pending error, or the
 * call's own errno. */
static inline int btrcHttpPendingError(int descriptor) {
	int failure = 0;
	socklen_t length = (socklen_t)sizeof(failure);
	if (getsockopt(descriptor, SOL_SOCKET, SO_ERROR, &failure, &length) != 0) { return errno; }
	return failure;
}

#endif
