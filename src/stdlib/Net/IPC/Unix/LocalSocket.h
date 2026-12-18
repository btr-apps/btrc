/* btrc-native-justification: abi - selects the BSD socket, poll and file-status declarations Net.IPC binds; the adapters below cover shapes no projection expresses yet: sockaddr_un records (G2), in/out socklen_t lengths, int[2] pairs and SCM_RIGHTS control messages. */
#ifndef BTRC_STDLIB_NET_IPC_UNIX_LOCAL_SOCKET_H
#define BTRC_STDLIB_NET_IPC_UNIX_LOCAL_SOCKET_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stddef.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <unistd.h>

/* G2: a sockaddr_un record from a NUL-terminated path. The btrc provider has
 * already checked that the path fits; a path that does not is EINVAL. */
static inline int btrcIpcUnixAddress(const char *path, struct sockaddr_un *address) {
	size_t length = strlen(path);
	if (length >= sizeof(address->sun_path)) {
		errno = EINVAL;
		return 0;
	}
	memset(address, 0, sizeof(*address));
	address->sun_family = AF_UNIX;
	memcpy(address->sun_path, path, length + 1);
	return 1;
}

/* G2: connect(2) with a sockaddr_un. */
static inline int btrcIpcUnixConnect(int descriptor, const char *path) {
	struct sockaddr_un address;
	if (!btrcIpcUnixAddress(path, &address)) { return -1; }
	return connect(descriptor, (struct sockaddr *)&address, (socklen_t)sizeof(address));
}

/* G2: bind(2) with a sockaddr_un. */
static inline int btrcIpcUnixBind(int descriptor, const char *path) {
	struct sockaddr_un address;
	if (!btrcIpcUnixAddress(path, &address)) { return -1; }
	return bind(descriptor, (struct sockaddr *)&address, (socklen_t)sizeof(address));
}

/* G2: the byte capacity of sun_path, terminator included. */
static inline int btrcIpcUnixPathCapacity(void) { return (int)sizeof(((struct sockaddr_un *)0)->sun_path); }

/* In/out socklen_t: SO_ERROR of a socket. */
static inline int btrcIpcSocketError(int descriptor, int *error) {
	int value = 0;
	socklen_t length = (socklen_t)sizeof(value);
	if (getsockopt(descriptor, SOL_SOCKET, SO_ERROR, &value, &length) != 0) { return -1; }
	if ((size_t)length != sizeof(value)) {
		errno = EIO;
		return -1;
	}
	*error = value;
	return 0;
}

#if defined(__linux__)
/* In/out socklen_t: the uid in SO_PEERCRED's struct ucred. */
static inline int btrcIpcPeerCredentialUser(int descriptor, unsigned long long *user) {
	struct ucred credentials;
	socklen_t size = (socklen_t)sizeof(credentials);
	if (getsockopt(descriptor, SOL_SOCKET, SO_PEERCRED, &credentials, &size) != 0) { return -1; }
	if ((size_t)size != sizeof(credentials)) {
		errno = EIO;
		return -1;
	}
	*user = (unsigned long long)credentials.uid;
	return 0;
}
#endif

/* int[2]: a connected Unix-domain stream pair. */
static inline int btrcIpcSocketPair(int *first, int *second) {
	int pair[2];
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) != 0) { return -1; }
	*first = pair[0];
	*second = pair[1];
	return 0;
}

/* int[2]: a pipe. */
static inline int btrcIpcPipe(int *reader, int *writer) {
	int pair[2];
	if (pipe(pair) != 0) { return -1; }
	*reader = pair[0];
	*writer = pair[1];
	return 0;
}

/* msghdr, iovec and cmsghdr: one gathered send of two byte ranges with
 * `count` descriptors attached as SCM_RIGHTS. */
static inline ssize_t btrcIpcSendDescriptors(int descriptor, const void *first, size_t firstLength, const void *second, size_t secondLength, const int *descriptors, size_t count, int flags) {
	struct iovec pieces[2];
	pieces[0].iov_base = (void *)first;
	pieces[0].iov_len = firstLength;
	pieces[1].iov_base = (void *)second;
	pieces[1].iov_len = secondLength;
	struct msghdr message;
	memset(&message, 0, sizeof message);
	message.msg_iov = pieces;
	message.msg_iovlen = secondLength > 0 ? 2 : 1;
	union {
		struct cmsghdr align;
		char bytes[CMSG_SPACE(sizeof(int) * 16)];
	} control;
	if (count > 16) {
		errno = EMSGSIZE;
		return -1;
	}
	if (count > 0) {
		memset(&control, 0, sizeof control);
		message.msg_control = control.bytes;
		message.msg_controllen = CMSG_SPACE(sizeof(int) * count);
		struct cmsghdr *header = CMSG_FIRSTHDR(&message);
		header->cmsg_level = SOL_SOCKET;
		header->cmsg_type = SCM_RIGHTS;
		header->cmsg_len = CMSG_LEN(sizeof(int) * count);
		memcpy(CMSG_DATA(header), descriptors, sizeof(int) * count);
	}
	return sendmsg(descriptor, &message, flags);
}

/* msghdr, iovec and cmsghdr: one receive. Every SCM_RIGHTS descriptor that
 * arrived is stored in `descriptors` (room for as many as one sendmsg can
 * carry) and counted in *count; *truncated reports MSG_CTRUNC. The btrc
 * provider closes what it cannot keep. */
static inline ssize_t btrcIpcReceiveDescriptors(int descriptor, void *buffer, size_t capacity, int *descriptors, size_t room, int *count, int *truncated, int flags) {
	struct iovec piece;
	piece.iov_base = buffer;
	piece.iov_len = capacity;
	union {
		struct cmsghdr align;
		char bytes[CMSG_SPACE(sizeof(int) * 253)];
	} control;
	struct msghdr message;
	memset(&message, 0, sizeof message);
	message.msg_iov = &piece;
	message.msg_iovlen = 1;
	message.msg_control = control.bytes;
	message.msg_controllen = sizeof control.bytes;
	*count = 0;
	*truncated = 0;
	ssize_t received = recvmsg(descriptor, &message, flags);
	if (received < 0) { return -1; }
	*truncated = (message.msg_flags & MSG_CTRUNC) != 0;
	for (struct cmsghdr *header = CMSG_FIRSTHDR(&message); header != NULL; header = CMSG_NXTHDR(&message, header)) {
		if (header->cmsg_level != SOL_SOCKET || header->cmsg_type != SCM_RIGHTS) { continue; }
		size_t bytes = header->cmsg_len - CMSG_LEN(0);
		for (size_t at = 0; at + sizeof(int) <= bytes; at += sizeof(int)) {
			int value = -1;
			memcpy(&value, CMSG_DATA(header) + at, sizeof(int));
			if ((size_t)*count < room) { descriptors[*count] = value; }
			else { close(value); *truncated = 1; }
			*count = *count + 1;
		}
	}
	return received;
}

#endif
