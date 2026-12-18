/* btrc-native-justification: abi — C helpers the generated driver and telemetry policy headers include. */
#ifndef BTRC_NATIVE_DRIVER_SOCKET_H
#define BTRC_NATIVE_DRIVER_SOCKET_H

/* Private socket operations for the generated DriverChannel. Include
   after the provider. The host supplies locking, join and UI dispatch. */
#if defined(_WIN32)
typedef SOCKET BtrcShimSock;
#define BTRC_SHIM_INVALID_SOCK INVALID_SOCKET
static void btrcShimCloseSock(BtrcShimSock s) {
	if (s != INVALID_SOCKET) {
		closesocket(s);
	}
}
static void btrcShimSetNonBlocking(BtrcShimSock s) {
	u_long mode = 1u;
	(void)ioctlsocket(s, (long)FIONBIO, &mode);
}
#else
typedef int BtrcShimSock;
#define BTRC_SHIM_INVALID_SOCK (-1)
static void btrcShimCloseSock(BtrcShimSock s) {
	if (s >= 0) {
		close(s);
	}
}
static void btrcShimSetNonBlocking(BtrcShimSock s) {
	int flags = fcntl(s, F_GETFL, 0);
	if (flags >= 0) {
		(void)fcntl(s, F_SETFL, flags | O_NONBLOCK);
	}
}
#endif

typedef struct BtrcShimDriverState {
	BtrcDriverChannel channel;
	BtrcShimSock listenFd;
#if defined(_WIN32)
	HANDLE thread;
#else
	pthread_t thread;
	int wakePipe[2];
#endif
	void (*wakeCallback)(void);
} BtrcShimDriverState;

static BtrcShimDriverState gDriver = {
	.listenFd = BTRC_SHIM_INVALID_SOCK,
#if !defined(_WIN32)
	.wakePipe = {-1, -1},
#endif
};

static void driverWakeOnUi(void* context) {
	BtrcDriverChannel* channel = driverLock();
	void (*callback)(void) = driverPending(channel, (uintptr_t)context) ? gDriver.wakeCallback : NULL;
	driverUnlock();
	if (callback != NULL) { callback(); }
}

static void driverInterrupt(void) {
	gDriver.wakeCallback = NULL;
#if !defined(_WIN32)
	ssize_t written;
	do { written = write(gDriver.wakePipe[1], "q", 1u); } while (written < 0 && errno == EINTR);
#endif
}

static void driverRelease(uintptr_t socket) { btrcShimCloseSock((BtrcShimSock)socket); }

static void driverUnlink(const char* path) {
#if defined(_WIN32)
	(void)DeleteFileA(path);
#else
	(void)unlink(path);
#endif
}

static void driverClose(void) {
	btrcShimCloseSock(gDriver.listenFd);
	gDriver.listenFd = BTRC_SHIM_INVALID_SOCK;
#if !defined(_WIN32)
	for (int i = 0; i < 2; i++) {
		if (gDriver.wakePipe[i] >= 0) {
			close(gDriver.wakePipe[i]);
			gDriver.wakePipe[i] = -1;
		}
	}
#endif
	if (gDriver.channel.local) { driverUnlink(gDriver.channel.address); }
	gDriver.wakeCallback = NULL;
}

/* Descriptors stay live until the listener joins. A wake pipe interrupts
   POSIX poll without closing a descriptor from another thread. */
static int driverPoll(uintptr_t socket, bool writing, int timeoutMs) {
	BtrcShimSock fd = (BtrcShimSock)socket;
#if defined(_WIN32)
	fd_set ready;
	FD_ZERO(&ready);
	FD_SET(fd, &ready);
	struct timeval timeout = {timeoutMs / 1000, (timeoutMs % 1000) * 1000};
	return select(0, writing ? NULL : &ready, writing ? &ready : NULL, NULL, &timeout);
#else
	short events = writing ? POLLOUT : POLLIN;
	struct pollfd fds[2] = {{fd, events, 0}, {gDriver.wakePipe[0], POLLIN, 0}};
	int result;
	do { result = poll(fds, 2, writing ? timeoutMs : -1); } while (result < 0 && errno == EINTR);
	if (result <= 0) { return result; }
	return fds[1].revents == 0 && (fds[0].revents & events) != 0 ? 1 : -1;
#endif
}

static bool driverAccept(uintptr_t* socket) {
	BtrcShimSock client = accept(gDriver.listenFd, NULL, NULL);
	if (client == BTRC_SHIM_INVALID_SOCK) { return false; }
	btrcShimSetNonBlocking(client);
#if defined(SO_NOSIGPIPE)
	int enabled = 1;
	(void)setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof(enabled));
#endif
	*socket = (uintptr_t)client;
	return true;
}

/* Normalize a retryable nonblocking call to -2, distinct from EOF or failure. */
static int driverTransfer(int n) {
	if (n >= 0) { return n; }
#if defined(_WIN32)
	return WSAGetLastError() == WSAEWOULDBLOCK ? -2 : -1;
#else
	return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? -2 : -1;
#endif
}

static int driverRead(uintptr_t socket, char* data, unsigned int limit) {
	return driverTransfer((int)recv((BtrcShimSock)socket, data, (int)limit, 0));
}

static int driverWrite(uintptr_t socket, const char* data, int size) {
#if defined(MSG_NOSIGNAL)
	return driverTransfer((int)send((BtrcShimSock)socket, data, (size_t)size, MSG_NOSIGNAL));
#else
	return driverTransfer((int)send((BtrcShimSock)socket, data, size, 0));
#endif
}

#if defined(_WIN32)
static DWORD WINAPI btrcShimDriverThreadMain(LPVOID unused) {
#else
static void* btrcShimDriverThreadMain(void* unused) {
#endif
	(void)unused;
	driverLoop((uintptr_t)gDriver.listenFd);
	return 0;
}

static bool driverBind(const char* name, unsigned short* port) {
#if defined(_WIN32)
	static bool started = false;
	if (!started) {
		WSADATA wsa;
		if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) { return false; }
		started = true;
	}
#else
	if (pipe(gDriver.wakePipe) != 0) { return false; }
	(void)fcntl(gDriver.wakePipe[0], F_SETFL, O_NONBLOCK);
	(void)fcntl(gDriver.wakePipe[1], F_SETFL, O_NONBLOCK);
#endif
	if (port != NULL) {
		struct sockaddr_in addr = {0};
		addr.sin_family = AF_INET;
		addr.sin_port = htons(*port);
		if (inet_pton(AF_INET, name, &addr.sin_addr) != 1) { return false; }
		BtrcShimSock fd = gDriver.listenFd = socket(AF_INET, SOCK_STREAM, 0);
		if (fd == BTRC_SHIM_INVALID_SOCK) { return false; }
		int reuse = 1;
		(void)setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, (const char*)&reuse, (socklen_t)sizeof(reuse));
		socklen_t length = (socklen_t)sizeof(addr);
		if (bind(fd, (const struct sockaddr*)&addr, length) != 0) { return false; }
		if (getsockname(fd, (struct sockaddr*)&addr, &length) == 0) { *port = ntohs(addr.sin_port); }
		return true;
	}
#if defined(_WIN32) && !defined(BTRC_SHIM_WIN_HAS_AFUNIX)
	return false;
#else
	struct sockaddr_un addr = {0};
	size_t length = strlen(name);
	if (length >= sizeof(addr.sun_path)) { return false; }
	addr.sun_family = AF_UNIX;
	memcpy(addr.sun_path, name, length + 1u);
	BtrcShimSock fd = gDriver.listenFd = socket(AF_UNIX, SOCK_STREAM, 0);
	if (fd == BTRC_SHIM_INVALID_SOCK) { return false; }
	driverUnlink(name);
	if (bind(fd, (const struct sockaddr*)&addr, (socklen_t)sizeof(addr)) != 0) { return false; }
#if !defined(_WIN32)
	(void)chmod(name, 0600);
#endif
	return true;
#endif
}

static bool driverLaunch(int backlog) {
	btrcShimSetNonBlocking(gDriver.listenFd);
	if (listen(gDriver.listenFd, backlog) != 0) { return false; }
#if defined(_WIN32)
	gDriver.thread = CreateThread(NULL, 0u, btrcShimDriverThreadMain, NULL, 0u, NULL);
	return gDriver.thread != NULL;
#else
	return pthread_create(&gDriver.thread, NULL, btrcShimDriverThreadMain, NULL) == 0;
#endif
}

static bool driverOpen(const char* address, void (*wakeCallback)(void), bool bareLoopback) {
	if (wakeCallback == NULL) { return false; }
	BtrcDriverChannel* channel = driverLock();
	bool running = channel->running;
	bool started = driverStart(channel, address, bareLoopback);
	if (started && !running) { gDriver.wakeCallback = wakeCallback; }
	driverUnlock();
	return started;
}

#endif
