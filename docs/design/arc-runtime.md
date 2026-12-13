# ARC Runtime Invariants

This document defines the ownership counters and the concurrency seam used by
the cycle collector. The Python and self-hosted compilers must emit the same
ABI and the same ownership atoms.

## Object header

Every managed object starts with one real header member:

```c
/* src/runtime/core/cycles.c, helper __btrc_arc_callback_types */
typedef _Atomic int __btrc_arc_count;
typedef struct __btrc_arc_type __btrc_arc_type;
typedef struct __btrc_arc_incoming __btrc_arc_incoming;
typedef enum {
    __BTRC_ARC_LIVE = 1,
    __BTRC_ARC_QUEUED = 2,
    __BTRC_ARC_DESTROYING = 3
} __btrc_arc_state;
typedef struct __btrc_arc_header {
    __btrc_arc_count rc;
    __btrc_arc_count edge_rc;
    /* One current incoming-edge owner, or self as a full-snapshot sentinel. */
    _Atomic(void*) live_witness;
    const __btrc_arc_type* type;
    __btrc_arc_incoming* incoming;
    void* deferred_next;
    unsigned char suppress_hook;
    _Atomic unsigned char in_suspects;
    /* Bit 15: per-object edge spinlock; bits 0..14: active witness-walk pins. */
    _Atomic unsigned short pin_lock;
    _Atomic int state;
    /* Bit 0: proven live root; bit 1: on a cached liveness path. */
    _Atomic unsigned char witness_root;
    /* The liveness epoch in which a witness walk last proved this object. */
    _Atomic unsigned long long live_epoch;
} __btrc_arc_header;
struct __btrc_arc_incoming {
    void* owner;
    __btrc_arc_incoming* next;
};
```

`incoming` is the singly linked list of managed owners currently holding an
edge to a visitable object (acyclic leaf objects with `type->visit == NULL`
skip `incoming` allocation), with `live_witness` caching one of them (or the
object itself as a full-snapshot sentinel); `deferred_next` links the object
into the thread's deferred-destruction queue, `state` records whether it is
live, queued or being destroyed, `in_suspects` tracks suspect-table membership
for fast lock-free terminal release, `pin_lock` packs a per-object edge lock in
bit 15 and a witness-walk pin count in bits 0..14, `witness_root` and
`live_epoch` cache a witness walk's proof that the object is live until an
edge on the proven path is removed, and `suppress_hook` makes destruction skip
the type's hook. Construction abandon sets `suppress_hook` on the root of a
failed construction: the object was never constructed, so its hook never runs,
whether it is reclaimed at once or later.

`type` points to one immutable, process-lifetime descriptor for the object's
concrete type. It is never inferred from a base-typed release site. This keeps
terminal destruction and cycle visitation polymorphically correct without
changing source-language method dispatch.

`__btrc_arc_count` is `_Atomic int`. Generated code must access counters by
header member, not by casting an object to `int*` or assuming byte offsets.

## Exact-counter invariant

For every live managed object `o`:

- `R(o) = o->__arc.rc` is the total number of owned references.
- `E(o) = o->__arc.edge_rc` is the number of persistent, collector-visible
  managed slots whose current value is `o`.
- `X(o) = R(o) - E(o)` is the number of roots outside the managed object graph.
- `0 <= E(o) <= R(o)` always holds.

The only legal counter transitions are:

| Ownership operation | `rc` | `edge_rc` |
|---|---:|---:|
| Construct object | `1` | `0` |
| Retain local/argument/thread root | `+1` | unchanged |
| Release local/argument/thread root | `-1` | unchanged |
| Store into a managed field/collection slot | `+1` | `+1` |
| Erase from a managed field/collection slot | `-1` | `-1` |
| Move one persistent slot to another | unchanged | unchanged |
| Transfer an owned return value | unchanged | unchanged |

Persistent slots include class fields, property backing fields, generic class
fields, and managed elements/keys/values in `Array`, `List`, `Map`, `Set`, and
`Vector`. A lambda or thread capture held by a raw, non-visited C environment
is an external root and changes only `rc`.

Replacement evaluates and retains the new edge before publishing it, saves the
old value, removes the old slot from the visible graph, and then releases the
old edge. Erase saves the old value, clears the slot, then releases the edge.
Collection resize and compaction may move pointer bits without counter changes,
but no duplicate source slot may remain visible at a collector boundary.
A managed local holds either null or an owned external root. On a throw,
a lexical cleanup pad clears and releases each local in reverse declaration
order. Destructors release fields as edges. A destructor can catch its own
failure. If an error escapes the hook, the runtime reports it and exits with
status 1. During cleanup the runtime parks the original pending error so a
successful hook returns control to the pad with that error restored. A direct
manual destroy is a separate terminal operation.

Tests may enable runtime assertions that reject negative counters or
`edge_rc > rc` after every atom and before/after every collection.

## Why the fast path is sound

If `rc > edge_rc`, at least one owned reference comes from outside the managed
slot graph. The object cannot be reclaimed as cycle garbage, so a queued
candidate is discarded without a graph snapshot.

`rc == edge_rc` is necessary but not sufficient for reclamation: an incoming
edge may originate in a live object outside the candidate's reachable
subgraph. The collector therefore still snapshots every zero-external
candidate. For snapshot vertex set `S`, it computes `I_S(o)`, the number of
incoming edges from `S`. A vertex is initially live when `R(o) > I_S(o)`, and
liveness propagates along outgoing edges. Global edge counts narrow the set
of candidates. Trial deletion still verifies reachability.

An unreachable cycle can own resources that have no path back to it. For
example, a surface and its event sink can retain each other while their
textures share one device. The collector removes sinks from the unreachable
subgraph until every remaining vertex can reach a cycle. It detaches edges
between those remaining vertices before running their destructor hooks.
Ordinary ARC then releases the resources in ownership order, so each texture
can reach its storage and the device during cleanup.

This pass reuses the snapshot queue and reverses the adjacency lists in
place. Each vertex enters the queue at most once. It takes linear time in
the size of the snapshot and runs only when the snapshot contains garbage.

## Witness choice

A release that leaves `rc == edge_rc` asks whether some chain of owners
reaches an external root. The witness walk follows `live_witness` from owner to
owner and stops at the first object with `rc > edge_rc`. A walk that fails
costs an exclusive snapshot and a reverse search of `incoming` lists, or,
inside a topology scope, a suspect and a full collection when the scope ends.
Most failures come from two objects that are each other's witness, such as a
view and the node it owns that points back to it. The runtime avoids them in
three places:

- When an owner is registered and the current witness points straight back at
  the object, the new owner becomes the witness, unless it points back too.
  When the witness's edge is removed, the replacement prefers an owner that
  does not point back.
- A walk that meets a missing witness, an object it already visited, or a
  witness that points back takes a detour through the object's other
  `incoming` owners and repoints the witness to the owner it takes.
- When the reverse search proves an object live, it repoints the witness of
  every object on the path it found, so the next release along that path
  succeeds without a search.

Repointing a witness clears bit 1 of `witness_root` and advances the liveness
epoch when the object was on a cached path, because the cached proof no
longer follows the witness. A walk that still fails falls back as before; the
rules change only which owner is tried, never what counts as proof.

A collector drain that finds no queued terminal object, no suspect and no
pending topology flush returns before it claims a stripe or parks the error
state.

## Display frames

A cycle snapshot stops mutators on every thread. While any thread is between
`CycleCollector.frameBegin()` and `frameEnd()`, a drain leaves suspects queued
and records that collection is due. It clears the topology flush request so
new topology scopes can start. Objects that reach zero still drain.

The outermost `frameEnd()` gives pending work 200 microseconds after the
present. Later frame ends continue it. `CycleCollector.collect(budgetMicros)`
returns the number of suspects still queued. Passing zero or omitting the
argument requests a full drain. `UISurface.displayFrame` requests one when
it stops the display link.

With a positive budget the collector selects up to 32 suspects and checks
elapsed time every 32 object visits, even within one connected graph. It
always makes progress when it can acquire the snapshot gate. The budget is
soft. A visitor can scan many slots, and the final liveness test, sink
removal, edge detachment and destruction run to completion. Hosts without
a usable clock get one quantum per call.

A suspended scan leaves its seeds in the suspect table and releases the
snapshot gate. Between slices, changing an incoming edge of a visited or
queued vertex invalidates the scan before the target can be freed. The
same check runs when a temporary outside root drops and the object becomes
a candidate again. The barrier checks the frozen index by address, so an
unrelated write leaves the scan intact. Construction failure can borrow
the scratch space and restart the scan. At completion the collector checks
current root counts under the gate. A vector can move its slots without
changing counts, so a resumed scan visits dead owners again to find their
current slots before detaching edges.

## Snapshot pruning

The snapshot used to traverse every object whose count is all edges, so a
garbage row that pointed at a large live model walked the whole model on
every collection. Before it queues such an object it now follows the
object's witness chain (at most 64 hops, giving up on a repeat). Each
witness is a current owner, so a chain that ends at a live object with a
count beyond its edges proves the object live, and the snapshot stops
there. The world is stopped, so the chain cannot change during the check. A
failed proof costs those hops, and the snapshot traverses as before.

## Failed construction

When a constructor throws, the constructor's own reference is abandoned. The
runtime snapshots the graph reachable from the partial object, marks live
everything that a reference from outside the snapshot keeps alive, and cuts
and destroys the rest. If the partial object itself is live, because the
constructor stored `self` in an object something else owns (an action held by
a button attached to a live parent, for example), it loses only the
constructor's reference and keeps `suppress_hook`. It is destroyed, hook
skipped, when the last outside reference goes, or by the collector if that
leaves it in a dead cycle. The error propagates to the caller either way.

## Cross-thread design

The runtime uses C11 `stdatomic.h` directly so `--freestanding` builds require
no platform lock headers. The concurrency model separates fast mutator paths
from exclusive cycle snapshots with a strict lock hierarchy:

1. **Level 0 (Striped snapshot gate):** Each thread claims a 128-byte-aligned
   stripe in `__btrc_arc_shared.stripes[64]` (`active`, `topology`, `drains`,
   `unwinds`). Normal retains, acyclic releases, and edge updates increment
   their own stripe with `seq_cst` and read `__btrc_arc_snapshotting` (skipping
   `active` updates when already inside a thread-local topology scope). An
   exclusive cycle snapshot publishes `__btrc_arc_snapshotting = 1` with
   `seq_cst` first, then checks every `topology` stripe and drains every
   `active` stripe with `seq_cst` (Dekker ordering), guaranteeing that visitors
   observe a stable object graph without serializing mutators against one
   global lock. Stripes are claimed in order by a `seq_cst` increment of
   `next_stripe`, so the gate scans only the stripes claimed so far: a thread
   that claims one after the scan read the counter is ordered after the
   `snapshotting` store and sees it before touching the graph.
2. **Level 1 (Striped slot locks):** Slot transactions (`__btrc_arc_replace_edge`,
   `__btrc_arc_destroy_slot`, `__btrc_arc_destroy_edge`) lock at most one
   128-byte-aligned stripe in `__btrc_arc_shared.slot_locks[512]` hashed by the
   slot address.
3. **Level 2 (Inline per-object header locks):** Cyclic edge mutations acquire
   bit 15 of `header->pin_lock` in strictly ascending pointer-address order,
   eliminating cross-object lock collisions. Acyclic leaf objects
   (`type->visit == NULL`) take lock-free atomic `rc`/`edge_rc` paths and skip
   `incoming` node allocation.
4. **Level 3 (Suspect table lock):** Candidates live in one process-wide
   suspect table guarded by `__btrc_arc_shared.suspect_lock`, deduplicated with
   `header->in_suspects`. Witness walks pin the candidate in bits 0..14 of
   `header->pin_lock` and traverse `live_witness` hand-over-hand with Brent's
   cycle check before falling back to suspect insertion. The witness rules
   below keep that fallback rare.
5. **Lock-free terminal drains:** User destructors and hooks never run while
   any lock or snapshot gate is held. Objects reaching `rc == 0` enqueue onto
   the releasing thread's intrusive deferred FIFO, wait for any active witness
   pins to drop to zero, then run hooks and `destroy` unlocked.
6. **Thread and process cleanup:** Worker exit drains its thread-local deferred
   FIFO and abandon queue without tearing down shared process storage. Process
   exit sets `__btrc_arc_shutdown`, drains all mutator stripes, verifies zero
   active drains/unwinds/topology scopes, and frees process-wide collector
   tables.
7. **Sharded string registry:** Managed string ownership (`src/runtime/core/strings.c`)
   uses 256 128-byte-aligned shards with per-shard atomic live counts, letting
   string literals bypass locks completely and letting worker threads retain
   and release distinct strings in parallel.
