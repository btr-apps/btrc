# `Library.Net.IPC`

A bounded same-user request channel for a native application loop. The server
polls without blocking, delivers one request at a time and queues one response
per peer. The synchronous client uses one monotonic deadline for connection,
request and response.

`LocalSession` is the persistent channel between an application and its
helper or service: one connection for the life of a session, carrying
requests and replies in both directions, notices the server pushes without
being asked, and open descriptors (Unix) or handles (Windows) beside the
bytes. See "Sessions" below.

This package is the control side of local IPC: sockets, request channels and
the check of who the peer is. `Library.System.IPC` is the data side: its
`ShmRingBuffer` passes a stream of messages through shared memory, with no
system call per message and no check of the peer. Two processes that need
both meet here, agree on a ring's name or pass its descriptor, and stream
through the ring.

BTRC owns the listener, endpoint identity, client descriptors, partial frames,
response buffers, byte budgets and idle expiration. A managed identity token
rejects requests from another or reopened server without retaining the server.
Endpoint cleanup checks its recorded user/device/inode; a failed bind cannot
delete a colliding file. Interrupted nonblocking I/O yields to the event loop.

For a variable-length stream, call `LocalChannelSocket.readChunk(maximumBytes,
deadline)` with an absolute `MonotonicClock` deadline. Check the returned
`LocalChannelReadResult.kind`. `LOCAL_CHANNEL_READ_DATA` supplies owned
`bytes`, up to 16,384 per call. `LOCAL_CHANNEL_READ_EOF` follows the last
buffered byte. `LOCAL_CHANNEL_READ_TIMED_OUT` leaves unread bytes queued.
`LOCAL_CHANNEL_READ_FAILED` carries the system error in `nativeError`.
Use one reader per socket and wait for it to finish before closing.

The wire format is a four-byte big-endian payload length followed by the
payload. Empty and binary messages are valid. macOS and iOS use
`getpeereid`. Linux and Android use `getsockopt(SO_PEERCRED)`. The channel
checks both ends against the effective UID and opens its Unix socket in a
private directory. On Android, use an app-owned directory accessible to both
peers.

Windows exposes an account SID on a named pipe. After reading a client
message, pass the connected server HANDLE to
`LocalPeerCredentials.namedPipeClientSid`. It returns the full SID of the
message's token. It throws if Windows refuses the query. Winsock AF_UNIX
supplies no POSIX peer UID, so `peerUser` returns -1 and the private-directory
request channel remains available on Unix targets only.

An endpoint is a Unix socket's path, which the system limits to 103 bytes;
a longer one is refused as invalid. On iOS and iPadOS that is a real bound:
an app's own directories begin with its container's path, which leaves a few
dozen bytes for the rest, and a simulator's temporary directory is longer
than the limit already. The simulator rows
(`tests/unit/python/test_stdlib_ios_programs.py`) make their endpoint under
`/tmp`, and their program forks its client, which an app on a device may not:
they cover the channel on the system's sockets, not an app's use of it.

Both macOS frontends pass process exchange, partial/oversized/empty frames,
timeouts, stale requests, late responses, bind collisions, endpoint replacement
and descriptor cleanup, including ASan/UBSan (16 tests). Linux's reference path
passes nine channel/ABI checks with GCC, Clang and sanitizers. The naming, ABI,
build and package suite passes 117 tests. Reports are
`build/LocalChannelServerMigration.xml`, `build/LocalChannelServerLinux.xml` and
`build/LocalChannelServerFinalHygiene.xml`.

## Sessions

`LocalSession` frames each message with a 16-byte little-endian header:
payload length, type, id, kind (request, reply or notice) and the number of
handles it carries. The payload is opaque bytes; nothing on the path parses
text. A session stays connected until either side closes it, and the other
side's next receive reports `LOCAL_SESSION_CLOSED`, including when the peer
process is killed.

Cost model:

- A send is one `sendmsg` (Unix) or `WSASend` (Windows) of the header and the
  payload, under a lock so that any thread may send. It never allocates.
- A receive reads up to its buffer's free space per system call and hands out
  complete frames from it; with many small messages queued, one system call
  serves many receives. The buffer starts at 4 KiB and grows once to twice
  the message limit; the `LocalSessionMessage` a caller passes back in keeps
  its payload storage. A warmed session allocates nothing per message: the
  benchmark counts 0 heap allocations per call and per notice.
- `call` and `awaitReply` wait for one reply and leave the notices and
  requests that arrive meanwhile queued, in order, for the next `receive`.
- Handles: on Unix, descriptors ride in `SCM_RIGHTS` with the frame's first
  byte and the receiver assigns them to frames in order. On Windows, the
  sender duplicates each handle into the peer process (whose identity it
  checked when the session opened) and sends the values; the receiver owns
  them. Up to 16 per message, 4 by default.
- `LocalSessionServer` waits on its listener, its sessions and a wake
  descriptor with one `poll` (Unix) or `WSAPoll` (Windows); it serves up to
  62 sessions.

Both ends must belong to the same user: the server refuses other users'
connections and the client checks that the endpoint's directory and socket
are private to it. `LocalSession.pair` makes a connected pair for a thread
or a child process that inherits one end (`adopt` takes it back).

Measured on an M1 Max (macOS, `tests/benchmarks/ipc/run_ipc.py`): a 64-byte
call between two processes takes 8 to 10 us at the median and 14 to 26 us
at the 99th percentile; one-way 256-byte notices run at 1.2 to 1.5 million
a second. On a 32-thread x86_64 Linux PC, with other jobs keeping its load near
11, a call took 8.6 us at the median and 12 us at the 99th percentile, and
notices ran at 0.9 million a second.

Platforms: macOS, iOS, Linux and Android on Unix sockets; Windows 10 1803 and
later on Winsock's AF_UNIX. The web has no local sockets and no session.

### Serving a mix of clients

Keep session I/O on a worker. Use one receiver per connection. Send requests
with independent IDs and deliver unsolicited notices in arrival order. To
interrupt the receiver use `shutdown()`, then `close()` on its owner. To wake
a server's `next` call use `wake()`. The server checks the wake pipe even
when it already has a frame. At capacity it stops polling the listener until
a session leaves.

`call` shares a deadline across waiting behind other senders, writing the
request and receiving the reply. A timeout alone cannot establish whether
the peer applied a request. On reconnect, negotiate the application version
and fetch current state before issuing new actions. Use a distinct endpoint
for legacy fallback and decide before sending the first action.

Use `tryNotify` for bounded pushes from a single owner. It takes one sender
reservation without waiting and writes as long as the socket accepts bytes.
There is no application queue in the library. On `LOCAL_SESSION_TIMED_OUT`
no bytes of that notice were sent. Keep the latest state per subscriber or
queue ordered records up to a byte limit. If that limit is reached, request
a fresh snapshot or disconnect the subscriber. A partial write closes the
connection. Neither operation replays messages automatically.

When a state push times out, retain its latest value and call
`server.notifyWhenWritable(session)` from the thread that drives `next`.
The next writable event for this session clears the interest. Try the
latest value and rearm on another timeout. This also covers a peer that
resumed reading just before registration. Cancel interest with
`server.notifyWhenWritable(session, false)` when no work remains. A wake
does not consume the registration. Disconnect drops it with the peer.
