# Virtualized image grids

`Library.UI.Collections.ThumbnailGrid` scrolls collections of any size at
the display's rate and far above it uncapped. Its frame does no allocation,
layout of the whole collection, decoding, locking or reference counting.
This document describes the layers it is built from, so other collection
views (filmstrips, timelines, contact sheets) can reuse them, and records
what was measured.

## The frame

One `update()` per frame:

1. Advances scroll and zoom motion to the frame's clock (`MotionDriver`,
   `ScrollBody`, platform `ScrollFeel`, overscroll optional).
2. Lays out at most `layoutItemsPerFrame` more items below the view, so a
   resize or zoom never lays out the whole collection in one frame.
3. Moves the visible and prefetch windows (`RingWindow`), weighted by
   velocity: a fast fling prefetches further ahead and asks only for the
   coarse stage.
4. Collects finished tiles: each result whose generation still matches its
   slot is committed; stale ones are dropped.
5. Submits new work to the `TaskScheduler`, visible first, then near, then
   prefetch, coarse stages before fine ones.
6. Writes one instance per visible cell into a persistent instance buffer.

`draw(pass)` issues one instanced draw per tile pool. Each cell draws the
finest stage resident for its item, else a placeholder colour, optionally
crossfading as a finer stage arrives.

## Layers

| Module | What it does |
|---|---|
| `Library.Core.Memory.SlotPool` | Fixed slots with a residency header per slot: item, stage, state, generation. Ring placement (slot = item mod capacity) or keyed clock eviction with a pinned range. `@alloc(none)`. |
| `Library.Core.Memory.RingWindow` | A window over item indices that reports the ranges entering and leaving as it moves, and the direction. |
| `Library.System.Concurrency.TaskScheduler` | A fixed pool of task records in priority lanes, CPU and I/O workers, cancellation by client, completions polled without allocation. No queue is sized by the collection. |
| `Library.System.Concurrency.WakeSignal` | A wait and wake pair for workers. |
| `Library.GPU.GPUTilePool` | A texture array of equal tiles with per-slot extents. `GPUTileTarget` writes a tile straight into a reserved span of the device's upload ring (`btrc_gpu_upload_reserve_texture`), so a decoded tile reaches the GPU with no further copy; `GPUTileScratch` is host memory for a stage that later stages derive from. |
| `Library.UI.Collections.GridLayout` | Uniform, justified and masonry layouts from a compact 16-bit aspect array. Incremental: lays out through an item, a bottom or a budget, keeps an anchor in place, reflows only below a change, and finds the visible window by binary search. |
| `Library.UI.Collections.ThumbnailSource` | `IThumbnailSource` draws an item into a `ThumbnailTile` on a worker; `writeImage`, `writeJPEG` (DCT-scaled, upright), `fill`, records for caches. `CachedThumbnailSource` answers from a `ContentCache`. |
| `Library.UI.Collections.ContentCache` | Content-keyed records in a fixed memory tier and an optional disk tier trimmed to a byte budget. |
| `Library.UI.Collections.ThumbnailGrid` | The component: stages, windows, scheduling, selection, hit testing, the viewer, instances and drawing. |
| `Library.UI.Collections.ThumbnailGridView` | Hosts the grid in a native window's `IGPUView`: display frames, uncapped mode with immediate presents, frame phase telemetry, input, accessibility. |
| `Library.UI.Collections.ThumbnailGridCommands` | `select`, `select-range`, `select-all`, `clear-selection`, `scroll-to`, `zoom` and `selection` through `Library.Core.Commands`, with undo for selection. |

## Residency

Residency lives only in slot headers. A stage's pool is a ring sized to
cover the visible cells plus prefetch at the smallest cell size, so its
memory is fixed by the view, never by the collection. Focus pools (the
viewer's stages) are keyed with a few slots. A slot's generation rises on
every lease; a worker's result commits only if the generation it was given
is still the slot's, checked with one compare-and-swap that also marks the
slot as being written, so the frame thread never sees a half-written tile
and never waits for one.

## Upload path

A worker reserves a texture span in the upload ring, draws or decodes into
it, and commits it to the tile's region. The device's next batch submits
the copies first. A span stays the worker's until it commits or cancels
(`btrc_gpu_upload_cancel`); the ring does not reuse a page while it has an
open span, which fixes a reuse race in the ring as first landed.

## Decoding

`JPEG.decodeScaled` makes half, quarter and eighth sizes from the DCT
coefficients: each output pixel is the mean of the pixels a full decode
would give. With `threaded`, restart intervals decode on the shared
`Parallel` pool, each with its own bit reader and DC predictors, and the
inverse transforms and colour conversion split into block and row bands.
The pixels equal the serial decoder's. A file without restart markers
still gets the parallel transform and colour stages.

## Measurements

`tests/benchmarks/ui/run_thumbnail_grid.py` builds
`tests/native/thumbnail_grid/ThumbnailGridBench.btrc` and runs fling,
pinch, cold start, rest, allocation and layout scenarios into an offscreen
3840x2160 target at scale 2, uncapped, with CPU times from the frame
thread's clock and GPU times from command-buffer timestamps. The final
report of the m2/virtual-grid branch carries the tables for the M1 Max and
the Ryzen 9 7950X with an RTX 4090.
