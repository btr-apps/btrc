# `Library.System.IPC`

Data planes between processes: memory that several processes map and pass
messages through without a system call per message.

| Module | Owns |
|--------|------|
| `Library.System.IPC.ShmRingBuffer` | `ShmRingBuffer`, one endpoint of a shared-memory ring; `ShmRingMode`, `ShmRingRole`, `ShmRingStatus`, `ShmRingPeerState`; `ShmRingMessage`, what a waiting read returns; `ShmRingCapabilities`. |
| `Library.System.IPC.ShmRecordRing` | `ShmRecordRing`, one end of a ring of fixed-size records with a doorbell. |
| `Library.System.IPC.ShmSnapshot` | `ShmSnapshot`, one record published to many readers (a seqlock). |

`RecordRing.h` and `SnapshotCell.h` are the raw C boundaries of the last
two: header-only C11 with no allocation and no btrc runtime, for code that
maps the region itself (an emulator core, a QEMU backend, code injected into
another process).

`import Library.System.IPC;` brings it in.

`Library.Net.IPC` is the other half of local IPC. It holds the request channel
over a Unix socket and the check of who the peer is. This package holds the
shared-memory data planes. A ring does not authenticate anyone, so a pair of
processes that do not already trust each other first meet over
`Library.Net.IPC`, agree on a ring there, and then stream through it.

## The ring

```btrc
ShmRingBuffer.remove("btremu-actions");
ShmRingBuffer producer = ShmRingBuffer.create("btremu-actions", 65536, SHM_RING_SINGLE_PRODUCER, SHM_RING_PRODUCER);
producer.tryWrite(record);                       // false when the ring is full; never waits

// In the other process:
ShmRingBuffer? opened = ShmRingBuffer.open("btremu-actions", SHM_RING_CONSUMER);
if (opened == null) { return; }                  // not created yet; try again later
ShmRingBuffer consumer = opened;
Bytes? next = consumer.tryRead();                // null when nothing is ready
ShmRingMessage got = consumer.read(250);         // waits up to 250 ms
Bytes buffer = Bytes();
consumer.tryReadInto(buffer);                    // the same, into a buffer kept across reads
```

`tryReadInto` and `readInto` copy a message straight from the shared memory
into a `Bytes` the caller keeps. The buffer grows once to the longest
message and is reused after that, so a reader that uses them allocates
nothing per message; `tryRead` and `read` return a new `Bytes` each time.

A ring has one consumer and either one producer (`SHM_RING_SINGLE_PRODUCER`)
or up to 64 (`SHM_RING_MULTI_PRODUCER`). A message is a `Bytes` of any length
up to `maxMessageBytes()`, which is half the capacity less 8 bytes. It arrives
whole and once, in the order it was written; with several producers each
producer's messages keep their order.

`tryWrite` and `tryRead` never wait. With one producer a write is a fixed
number of steps. With several, a producer repeats one compare-and-swap only
when another producer claimed the same place first. `write` and `read` take a
timeout and return a `ShmRingStatus`:

| Status | Meaning |
|--------|---------|
| `SHM_RING_OK` | The message was written, or one was read. |
| `SHM_RING_TIMEOUT` | The time ran out. |
| `SHM_RING_PEER_CLOSED` | The other side closed its endpoint. |
| `SHM_RING_PEER_GONE` | The other side's process ended without closing. |

A reader gets the two peer statuses only when the ring is empty, so what the
producers wrote before they left is still delivered. A writer gets them only
when the ring is full: with room in the ring a write succeeds whatever the
consumer does, and `tryWrite` on a full ring returns false at once. A read on
a ring no producer has ever attached to waits for the first one.

`peerState()` gives the same information without reading or writing:
`SHM_PEER_NEVER_ATTACHED`, `SHM_PEER_ALIVE`, `SHM_PEER_CLOSED`, `SHM_PEER_GONE`.
A consumer sees its producers as one peer: alive while any of them runs, gone
when none runs and at least one left without closing.

## Record rings

```btrc
// The consumer, say QEMU's input backend or the renderer:
ShmRecordRing events = ShmRecordRing.create(16, 1024, SHM_RING_SINGLE_PRODUCER);
// send events.region() and events.producerDoorbell() over a LocalSession

// The producer, in the process that received them:
ShmRecordRing input = ShmRecordRing.openProducer(region, doorbell);
input.tryWrite(event);                           // false when full; never waits or allocates

// The consumer drains on its own clock, or waits:
Bytes record = Bytes();
while (events.tryReadInto(record)) { handle(record); }
events.readInto(record, 250);                    // sleeps on the doorbell
```

A record ring carries records of one size, fixed when it is made (1 to
65536 bytes), in a power-of-two number of cells (2 to 16777216). Each cell
is the record and an 8-byte sequence word, the scheme of Dmitry Vyukov's
bounded queue. One consumer reads; one producer or up to 64 write, and with
several each producer's records keep their order.

Cost model:

- A write is one copy of the record. With one producer it is three atomic
  stores and two loads; with several, a compare-and-swap that is repeated
  only when another producer took the same cell first.
- A read of an empty ring is one atomic load (with several producers, two).
  A read is one copy and two atomic stores, into a `Bytes` the reader keeps.
- Nothing allocates, locks or calls the system, except the doorbell: a
  consumer that found the ring empty parks, and the first write after that
  rings its doorbell once. A busy consumer is never rung, so a burst costs
  one system call at most.
- A full ring makes `tryWrite` return false at once. A producer never waits.

The doorbell is an eventfd on Linux and Android, a pipe on macOS and iOS and
an auto-reset event on Windows. `readInto` sleeps on it and also wakes every
100 ms to check that a producer still runs, so it reports a producer that
closed or died. A consumer with its own run loop sleeps on
`consumerDoorbell()` instead: drain with `tryReadInto`, call `prepareWait`,
and when it returns true sleep; when the loop wakes, call `acknowledgeWake`
and drain again. That form wakes for nothing else.

A producer that dies before committing a record leaves a claimed cell. With
several producers each announces the index it claims in its slot, and the
consumer steps over a claim once the announcing process has ended, as the
message ring does. A single producer has nothing to step over; its
replacement starts where it stopped.

`epoch()` counts the producers that have attached, so a consumer can tell
that a writer restarted: when it moves, the consumer drops what it built from
the old writer's records (its cursor into them, resources they named). The
old writer's committed records still arrive first. It costs one atomic load,
and `btrcRecordRingEpoch` reads it from C.

`RecordRing.h` holds the layout and every operation as static inline C11.
Foreign C maps the region it was handed (`mmap` of the descriptor, or
`MapViewOfFile` of the section handle), calls `btrcRecordRingView`, attaches
with `btrcRecordRingAttachProducer` or `btrcRecordRingAttachConsumer`, and
then `btrcRecordRingTryWrite` (ringing `btrcRecordRingRingDoorbell` when it
returns `BTRC_RECORD_RING_WRITTEN_WAKE`) or `btrcRecordRingTryRead`.

Measured on the M1 Max (`tests/benchmarks/ipc/run_ipc.py`): 16-byte records
stream between two processes at 5.8 million a second; a record reaches a
consumer asleep on its doorbell in about 20 us at the median; a message ring
read into a kept buffer runs at 4 million 256-byte messages a second; every
case allocates nothing per iteration. On a 32-thread x86_64 Linux PC, measured
while other jobs kept its load near 11: 16 million records a second, a
3 us doorbell wake at the median (10 us at the 99th percentile), and 7.5
million 256-byte reads into a kept buffer a second.

## Snapshots

`ShmSnapshot` publishes one record of plain data, up to 1 MiB, to any number
of readers in threads or processes. The writer replaces it with `publish`;
a reader copies the latest with `readInto`, and `version()` tells it with
one atomic load whether anything changed. It is a seqlock in Hans Boehm's
C11 form: the record moves as relaxed 64-bit atomic words between the
sequence's acquire and release, so it is free of data races for the
language and for ThreadSanitizer. A reader whose copy overlapped a publish
copies again; after 1024 overlapping attempts (a writer that publishes
without pause, or one that died in the middle of a publish) `readInto`
returns -1. One writer publishes at a time.

A 64-byte publish takes about 90 ns and a read about 110 ns through the
btrc API on the M1 Max, and about 40 ns each on the Linux PC.
`SnapshotCell.h` is the raw boundary.

Within one process `Library.Media.Realtime.BankSwitch`, which `import
Library.System.Concurrency;` also brings in, publishes larger state in place:
the writer fills the bank readers do not see and switches with one atomic
store.

## Region handles

`ShmRecordRing.create` and `ShmSnapshot.create` make a region without a name
and give its handle with `region()`: a file descriptor on Unix (as
`ShmRingBuffer.createAnonymous`), an unnamed section handle on Windows. Send
it, and a record ring's `producerDoorbell()`, with a `LocalSession` message's
handles; the receiver passes the values it got to `openProducer` or
`openShared`, which work on duplicates. Named forms (`createNamed`,
`openNamed`) use the same names as `ShmRingBuffer`, and `ShmRingBuffer.remove`
removes them. The web has neither handles nor doorbells: a record ring there
is named, and read on the reader's clock.

## A process that dies

Each endpoint records its process id and the process's start time in the
ring. A waiter wakes at least every 50 ms and checks them.

- A producer that dies between two messages: the consumer reads what it wrote
  and then gets `SHM_RING_PEER_GONE`.
- A producer that dies in the middle of a write leaves a claim. The consumer
  waits behind a claim while its owner runs, since the message may still be
  committed. Once the owner is dead the consumer turns the claim into padding
  and reads on. The message being written is lost; nothing after it is.
- A consumer that dies leaves the unread messages for the next consumer. A
  message it had taken but not finished releasing is delivered again or
  dropped, depending on where it stopped; none is delivered damaged.
- A new process takes the place of a dead one by opening the ring with the
  same role. A live endpoint's role is refused to anyone else.

`abandonClaim` leaves a claim on purpose so that a test can exercise the
second case.

The endpoints must see the same process ids: a ring does not work across PID
namespaces, where a live peer would look dead. An endpoint belongs to one
thread at a time and does not survive `fork`.

## Platforms

`ShmRingBuffer.capabilities()` reports what the running system offers.

| System | Region | Named | By descriptor | Wait | Crash detection |
|--------|--------|-------|---------------|------|-----------------|
| macOS, iOS | `shm_open` + `mmap` | yes, until `remove` | yes | `os_sync_wait_on_address`, looked up when first needed (macOS 14.4, iOS 17.4); a 1 ms poll where it is missing | `kill(pid, 0)` and the process table |
| Linux | `shm_open` + `mmap` | yes, until `remove` | yes | `futex` | `kill(pid, 0)` and `/proc/<pid>/stat` |
| Android | `ASharedMemory_create` | no | yes | `futex` | as Linux |
| Windows | `CreateFileMappingW` in `Local\` | yes, while an endpoint is open | no | two named events | `OpenProcess` and `WaitForSingleObject` |
| Web | a block of the page's shared memory | yes, within the page | no | `emscripten_futex_wait` | none |

- A name is 1 to 30 letters, digits, `.`, `_` or `-`. macOS limits a POSIX
  shared-memory name to 31 bytes including the leading slash, and the same
  limit is applied everywhere so that a name works on every system.
- macOS sizes a shared-memory object once, so a ring's capacity is fixed when
  it is created.
- Linux reserves the ring's pages when it is created, so a full `/dev/shm`
  fails `create` instead of killing a process that later touches the ring.
- On macOS, iOS and Linux a named ring stays until `ShmRingBuffer.remove`,
  also after its creator crashed. A creator that restarts removes the old
  ring before it creates the new one, or opens the old one and carries on.
- A sandboxed iOS app can name shared memory only inside one of its
  application groups. There the name is `<group id>/<name>`, at most 31
  bytes in all, and is passed to `shm_open` unchanged.
- Android has no named shared memory. `createAnonymous` makes the ring and
  `descriptor()` gives the file descriptor to send over Binder or a Unix
  socket; the other process calls `openDescriptor`. The same two calls work
  on macOS, iOS and Linux. `create`, `open` and `remove` throw on Android.
- On Windows a ring reaches the processes of one logon session. It ends when
  its last endpoint closes, so there is nothing to remove and a ring whose
  only endpoint closed is gone with its unread messages.
- On the web a page is one process. A ring joins the workers of a page built
  with threads; `crossProcess` is false. Every endpoint reports the same
  process id, so a worker terminated without closing is never reported gone.
  Waiting needs shared memory, which a browser gives only to a cross-origin
  isolated page, and is refused on the browser's main thread: there
  `blockingWait` is false, and `write` and `read` throw instead of waiting.
  `tryWrite`, `tryRead` and a timeout of 0 work everywhere.

## Layout

The region is a 4096-byte header followed by the data, whose size is the
capacity rounded up to a power of two. Positions count bytes since the ring
was created and never wrap.

| Offset | Field |
|--------|-------|
| 0 | magic `BTSHMRG1`, stored last by the creator |
| 8 | version, header size, capacity, mode, message limit, producer slots (32 bits each) |
| 64 | write position (64 bits) |
| 128 | read position (64 bits) |
| 192 | data sequence and waiters, space sequence and waiters (32 bits each) |
| 256 | consumer slot |
| 320 | 64 producer slots |

A slot is 32 bytes: state and process id, the process's start time, and the
position a producer is claiming. Each record in the data starts on an 8-byte
boundary with one 64-bit word: zero for free space, `pid << 32 | -length`
while claimed, `1 << 32 | length` for a message and `2 << 32 | length` for
padding. A record never crosses the end of the data; a producer that would
cross it claims the rest as padding and starts at the beginning. A message
costs its length plus 8 bytes, rounded up to 8.

`ShmRing.c` is the ring and is the same on every system. `Unix/ShmRegion.c`,
`Windows/ShmRegion.c` and `Web/ShmRegion.c` supply the region, the wait and
the process check.

## Tests

`tests/native/shm_ring/ShmRingProcesses.btrc` runs the ring between
processes: exact order through thousands of wraps, six producer processes at
once, producers killed between messages and in the middle of a claim, a
killed and a closed consumer, timeouts, wake-up latency and descriptor
attach. `tests/native/shm_ring/ShmRingThreads.c` drives the C core from four
producer threads under ThreadSanitizer.
`tests/unit/python/test_native_shm_ring.py` builds and runs both.
`tests/native/shm_record/ShmRecordProcesses.btrc` runs record rings and
snapshots between processes and `ShmRingBuffer` reads into one buffer;
`tests/native/shm_record/RecordRingThreads.c` uses the raw headers from
threads under ThreadSanitizer and kills a producer that holds a claim;
`tests/unit/python/test_shm_record_runtime.py` runs both.

Both run on macOS and Linux, under gcc and clang, with AddressSanitizer
and ThreadSanitizer. The Android, Windows and iOS backends compile for their
targets and have not been run. The web backend's C ran as
WebAssembly under Node with the thread test; the BTRC module has not been
built for the web.
