# `Library.Net.Sockets`

IPv4 addresses, host DNS resolution, TCP connections, and UDP datagram sockets. `import Library.Net.Sockets;` brings in the
whole group.

| Module | Owns |
|--------|------|
| `Library.Net.Sockets.IPv4Address` | `IPv4Address` and `IPv4Network`: parsed from and printed as dotted text, compared by number. No socket code, so it builds on every target. |
| `Library.Net.Sockets.DNSResolver` | Host IPv4 resolution via the system resolver: `resolveIPv4` and `resolveAllIPv4`, with a direct fast path for dotted IPv4 literals. |
| `Library.Net.Sockets.TCPStream` | A connected stream that owns its socket: `connect`, `connectHost`, `resolve`, bounded `read`/`readExactly`/`write`, `finishWriting`, and `detach` to hand the socket on. |
| `Library.Net.Sockets.TCPListener` | A listening socket: `listen` (port 0 lets the system choose), `port`, and `accept` with a timeout. |
| `Library.Net.Sockets.UDPSocket` | A bound IPv4 UDP datagram socket: `bind`/`open`, `port`, `setBroadcast`, nonblocking `trySendTo`/`trySendSliceTo`/`tryRecvFromInto`, bounded `sendTo`/`recvFrom`/`recvFromInto`, and `close`. |

Every wait takes a timeout in milliseconds and is bounded by one monotonic
deadline, however many partial reads or writes it takes. Sockets are
nonblocking and close-on-exec. Writes use `MSG_NOSIGNAL`, so a peer that went
away is a failed write and the process's `SIGPIPE` handling is never touched.
`read` returns a byte count or a `TCPStreamRead` value: closed, timed out or
failed. Failures to connect or listen throw the system's reason.

`setKeepAlive` turns probing of an idle connection on; `setKeepAliveTiming`
sets its pace (first probe, interval, how many may go unanswered), where a
system's own takes hours to notice a dead peer. `setUnacknowledgedTimeout`
drops a connection whose sent data stays unacknowledged, so a write to a peer
that is gone fails.

On the Unix systems every provider calls the SDK through `Unix/UnixSocket.btrc`,
which retries `EINTR` and turns each failure into a byte count, "would block"
or "failed". The option names that differ between Linux and Apple's systems
live in `Linux/TCPTuning.btrc` and `Apple/TCPTuning.btrc`. `Unix/Sockets.h`
only selects the SDK declarations, plus scalar adapters for the `sockaddr_in`
records, the `getaddrinfo` list, `SO_ERROR` and `socketpair` that no binding
projection expresses yet. glibc declares the resolver only under a feature
macro, so the manifest defines `_GNU_SOURCE` on Linux.

Linux, macOS, iOS, iPadOS, Android, and Windows all have socket providers (BSD sockets on Unix, Winsock on Windows).
IPv6 is not covered.

`tests/unit/python/test_network_runtime.py` runs
`tests/native/network/NetworkConformance.btrc` through both frontends with
gcc, clang and the sanitizers: a listener the system gives a port, streams in
both directions, deadlines, half-close, a peer that goes away, the resolver,
and a megabyte through a forked echo peer. `tests/unit/python/test_stdlib_ios_programs.py`
runs the same program as a process of an iPhone and an iPad simulator.
`tests/corpus/stdlib/NetworkAddress.btrc` covers the address values on every target.
