# UI prefabs: app-defined, compiled once, recycled by index

Status: design, ready to model against (m2/ui-prefabs). Sections 1 to 4 are
the design; section 5 is today's code and section 6 the plan. Written with
the method in `BAR.md`: the experience, then the minimum work, then the data
and abstractions, then the gap.

A prefab is a named component with typed props, slots and commands, and a
native and a themed rendering. The stdlib ships the controls (Button,
Toggle, Switch, Slider, TextField, Select, List, Table, Toolbar, Split,
Inspector, Tabs, Dialog). Apps define their own the same way: BTRDAW's
TrackRow and MixerStrip, Photo Editor's GridCell, SVM's VMRow and
BTRSmith's AlbumCard, SongRow and PlayerHeader. Whatever repeats is a prefab
over an index-bound data source, and the simple way to write it is also the
fast way.

## 1. The experience

- **Instant.** A window with a 100,000-row table, or 1,024 tracks, shows its
  first frame with the visible rows complete. Opening costs the visible rows,
  never the row count. Rows whose data is still loading show the template's
  placeholder state and refine in place.
- **120 Hz and more, whatever the data.** Scrolling, resizing, zooming a
  timeline and pinching a gallery hold 120 Hz with no drops and run 500+ fps
  uncapped. 1,024 track rows with live meters cost under 1 ms of CPU per
  frame. A meter moving touches that one meter, nothing else.
- **Native where it matters.** Buttons, toggles, switches, sliders, fields
  and selects are the platform's own controls, with its focus, text input,
  accessibility and hit targets (34 px on Linux, 44 pt on iOS, 48 dp on
  Android, the HIG and Fluent sizes on macOS and Windows). Lists and tables
  scroll with the platform's physics.
- **One easy path.** `UI.list(tracks, "TrackRow")` over a source of a
  million rows is correct and fast without the app writing a pool, a ring,
  a cache or a diff.
- **Live editing.** Saving a `.prefab.toml` updates every visible instance,
  nested uses included, without losing scroll position, focus or selection.
- **Every action is a command,** so a track's mute button, a menu item, a
  keyboard shortcut and an MCP call do the same thing and undo the same way.

## 2. The minimum work

Per prefab **definition** (once, or on hot reload):
- parse and check the declaration;
- flatten it into a template: node table, layout program, draw program,
  accessibility program and command table;
- solve the layout for each size class.

Per **instance slot** (once per pooled slot, not per row):
- create the native parts the template keeps native, and its range in the
  drawn batch.

Per **bind** (a slot shows another row, or a row's data changed):
- for each prop: read the column at the row index and compare it with the
  slot's last value. Most props are unchanged, and an unchanged prop costs
  one compare;
- for a changed prop: one native setter, or one write to the slot's
  instance record in the drawn batch;
- only when a changed prop feeds a measurement: the measure from a cache
  keyed by (text id, style), then the slot's layout program rerun for the
  nodes that depend on it.

Per **frame**:
- the collection chooses the visible rows plus a margin, reusing the
  previous frame's choice when nothing moved;
- it binds rows that entered and the changed props of the rows that stayed,
  found from the sources' change ranges intersected with the visible window;
- it presents the damaged rectangles.

Nothing per frame allocates, solves a layout that did not change, walks rows
outside the window, retains or releases per row, or copies an observer list.

What can be skipped entirely:
- rows outside the window;
- unchanged props;
- the drawn batch's untouched instance records;
- native parts of rows that are neither focused nor hovered, when the
  template only needs them then (section 3.6).

## 3. The design

### 3.1 Declaring a prefab

A prefab is declared in a `.prefab.toml` file (the format of `TOMLPrefab`)
or in btrc with the same builder the TOML compiles to. Both produce one
`PrefabDefinition`, and the stdlib's own prefabs are declared the same way.

```toml
[prefab]
name = "TrackRow"
height = 56                 # the row's height in points; omit for measured rows
size-classes = [0, 420, 720]  # widths at which the layout changes

[props.name]
type = "string"
[props.color]
type = "color"
[props.level]
type = "level"              # 0..1 with peak hold; drawn
[props.muted]
type = "bool"
[props.armed]
type = "bool"
[props.track]
type = "key"                # the row's identity, passed to commands

[slots.inserts]
cap = 8                     # a nested repeat with a fixed cap

[body]
preset = "row"
gap = "space.s"
items = [
	{ draw = "swatch", color = "{color}", width = 4 },
	{ preset = "label", text = "{name}", grow = 1, truncate = "end" },
	{ preset = "toggle", label = "M", bind = "muted", command = "track.mute", args = ["{track}"], native = "always" },
	{ preset = "toggle", label = "R", bind = "armed", command = "track.arm", args = ["{track}"], native = "always" },
	{ draw = "meter", value = "{level}", width = 120, size-class = 1 },
	{ preset = "slot", slot = "inserts" },
]
```

A body is a tree of parts (3.2) built from stdlib layouts and prefabs and the
app's own prefabs. Size classes pick variants by container width: the meter
above shows only from the second size class.

The same prefab in btrc:

```btrc
var row = PrefabDefinition("TrackRow").height(56.0).sizeClasses([0.0, 420.0, 720.0])
	.prop("name", PREFAB_STRING).prop("color", PREFAB_COLOR).prop("level", PREFAB_LEVEL)
	.prop("muted", PREFAB_BOOL).prop("armed", PREFAB_BOOL).prop("track", PREFAB_KEY)
	.body(Parts.row("space.s", [
		Parts.draw("swatch").bind("color", "color").width(4.0),
		Parts.use("Label").bind("text", "name").grow(1.0).truncate(TRUNCATE_END),
		Parts.use("Toggle").set("label", "M").bind("checked", "muted").command("track.mute", ["track"]),
		Parts.use("Toggle").set("label", "R").bind("checked", "armed").command("track.arm", ["track"]),
		Parts.draw("meter").bind("value", "level").width(120.0).fromSizeClass(1),
	]));
PrefabLibrary.define(row);
```

`PrefabLibrary.define` and the TOML loader register definitions by name.
`UIPrefabRegistry` keeps resolving names as it does now, so a use is the same
whether the prefab is the stdlib's or the app's.

### 3.2 Parts

| Part | What it is | Native rendering | Themed rendering |
| --- | --- | --- | --- |
| layout | `row`, `column`, `grid`, `overlay`, `spacer`, with tokens for gaps and padding | arrangement of the slot's native parts | elements in the arena |
| control | a stdlib prefab use: Label, Button, Toggle, Switch, Slider, Select, TextField, Image | the platform control | its themed renderer, into the batch |
| draw | a drawn primitive: `rect`, `swatch`, `text`, `image`, `meter`, `waveform`, `badge`, `shimmer`, or an app `IPrefabPainter` | into the batch under the native parts | into the batch |
| use | another prefab, stdlib or app | inlined into the template (3.3) | inlined |
| slot | content the use supplies; `cap` makes it a nested repeat | as declared | as declared |
| when | a part shown when a bool prop is true | visibility bit | visibility bit |

An app-defined drawn part implements `IPrefabPainter`. It declares a fixed
record of floats per instance, and a GPU stage or a set of instanced stock
shapes that reads it. A painter never draws per instance on the CPU.

### 3.3 Templates, compiled once

`PrefabCompiler.compile(definition)` produces a `PrefabTemplate`, cached by
the definition's name and content hash. Every use of a prefab, nested ones
included, is inlined, so an instance is one flat template.

- **Node table.** Structure of arrays: kind, parent, first child, next
  sibling, part index, style index, and the prop each input reads. A node
  is an int and nothing is an object per node.
- **Layout program.** The layout is solved for each size class with every
  data-independent size folded in. What remains is a straight-line program
  over the slot's geometry arrays. Its inputs are the data-dependent
  measures:
  - text widths, from `UITextMeasureCache`, keyed by text id and style;
  - native fitting sizes, from `NativeMetricsCache`, keyed by control kind,
    font and text id, measured once per key on the platform;
  - image aspects.

  The template records which nodes depend on which measure. A row whose
  measures did not change keeps its geometry. A row where one did reruns the
  program from that node's first dependent, which is microseconds with no
  allocation. A template whose measures cannot change any geometry (fixed
  column widths with truncation, the common case for rows) shares one solved
  layout across all its instances.
- **Draw program.** The drawn parts become ops: shape kind, the geometry
  node, and the props that feed each instance field. Each op owns a fixed
  record stride, so a slot's drawn state is one contiguous range of instance
  records.
- **Accessibility program.** The role, label, value and actions of each
  accessible node, with the props that feed them, so a drawn part is as
  reachable as a native one (3.8).
- **Command table.** Each action becomes a command name and argument props.
  A press invokes `commands.invoke(name, args)` with values read from the
  row. There is no closure per instance.

### 3.4 Data: index-bound sources and columns

A collection reads rows from an `IPrefabSource`: a count, a stable key per
index, and change notices. Props bind to **columns**, never to an object per
row.

```btrc
/// Rows by index: how many, which is which, and what changed.
interface IPrefabSource {
	int count();
	/// A stable key: a row keeps its key when rows move, so focus, selection and measures follow it.
	long long key(int index);
	/// Structural changes (insert, remove, move) since `generation`, into `out`; returns the new generation.
	long long structure(long long generation, PrefabStructureChanges out);
}

/// One prop's values by row index, with the rows changed since a generation.
interface IPrefabColumn {
	long long changes(long long generation, ChangeRanges out);
}
interface IDoubleColumn extends IPrefabColumn { double at(int index); }
interface IIntColumn extends IPrefabColumn { int at(int index); }
interface IBoolColumn extends IPrefabColumn { bool at(int index); }
interface ITextColumn extends IPrefabColumn { TextRef at(int index); }
interface IImageColumn extends IPrefabColumn { ImageSlotRef at(int index); }
```

- **`ChangeRanges`** is a preallocated list of `[first, end)` ranges that
  merges as it fills and falls back to "everything" past its capacity. The
  collection intersects it with the visible window, so a change outside the
  window costs nothing until the row is shown.
- **`TextRef`** is an interned text id from a `TextTable`. Binding text
  compares two ints, and the measure and shaped-run caches key on the id,
  so a bind never retains a string. Columns of app strings intern once, when
  the data changes, not when the row binds.
- **`ImageSlotRef`** names a slot and a stage in a `SlotPool`, the
  progressive image residency of the stdlib plan (step 8).

Stock columns:

| Column | For | Change cost |
| --- | --- | --- |
| `DenseDoubleColumn`, `DenseIntColumn`, `DenseBoolColumn`, `DenseTextColumn` | app data in a preallocated array; `set(index, value)` records the range | one range append |
| `SharedFloatColumn` | a float array another thread writes, such as `MeterTap` levels | polled: the visible range is compared each frame, which is 1,024 compares for 1,024 meters |
| `CellColumn<T>` | a `StateCell<T>` the whole column follows | the whole column on change |
| `ConstantColumn<T>` | one value for every row | none |
| `ComputedColumn` | a pure function of the index and other columns | the union of its inputs' ranges |

`StateCell.set` skips unchanged values and notifies in place (3.10), and a
cell that a column follows reports a change range rather than rebuilding
anything.

### 3.5 Instances are recyclable slots

A collection keeps a **ring of slots**: the visible rows plus a margin, at
index mod capacity. Each slot holds one instance of a template:
- its last bound row and key;
- its last value per prop, in the ring's structure-of-arrays tables: one
  double, int or text-id column per prop, indexed by slot;
- its geometry, in arrays of the same shape;
- its range of drawn instance records;
- its native parts, created once with the slot.

Rows of different shapes (a header row and a track row, a folder and a file)
use a **reuse pool per template**. A slot only ever rebinds to a row of its
own template.

```btrc
/// A ring of slots, each holding native views, bound to rows by index.
interface IRecycledRows {
	int count();
	/// Which pool the row draws from.
	int kind(int index);
	/// The row's height, or -1 to measure it.
	double height(int index);
	/// A stable key, which slots and the scroll anchor follow.
	long long key(int index);
	/// Builds one slot of a kind, once per slot.
	IView create(int kind);
	/// Shows row `index` in a slot.
	@ui void bind(IView slot, int kind, int index);
	/// The slot leaves row `index`.
	@ui void unbind(IView slot, int kind, int index);
}
```

`RecycledViewList` (Library.UI.Native) is the stdlib primitive behind every
collection of native views. It is also usable directly, which is what
BTRDAW's ring of track-header rows becomes. It has two backends, chosen per
platform:
- **the platform's recycling list where it has one,** so scroll physics,
  selection and accessibility are native:
  - macOS: a view-based `NSTableView` reusing views by identifier;
  - iOS: `UICollectionView` with a list layout and cell registrations;
  - Android: `RecyclerView` with view holders;
  - GTK: `GtkListView` or `GtkColumnView` with a `GtkSignalListItemFactory`;
  - WinUI: `ItemsRepeater`;
  - web: a sized scroller with a window of rows and `aria-rowindex`.

  Each binds the platform's cell to a slot and calls `bind` and `unbind` as
  the platform reuses cells;
- **a first-party ring over a native scroll view** where the platform's
  list cannot host arbitrary views or does not recycle: Qt (whose item views
  do not recycle widgets), Win32 and the first-party Wayland toolkit. It
  positions slots by row offset from `ScrollExtents`, the stdlib's virtual
  engine, which lives in Library.UI.Layout so Library.UI.Native can use it,
  and anchors on edits the way `ScrollRows` does; the native scroll view
  scrolls. Until a platform has its backend, this ring is its list.

A `PrefabCollection` implements `IRecycledRows` for a template. Its `bind`
does the work of section 2: compare each prop with the slot's last value,
call native setters only for changes, write changed drawn records, and rerun
the layout program only when a measure changed. A bind of a 10-prop row
where nothing changed is ten compares.

### 3.6 Rendering: native stays native, drawn is one batch

- **Native parts** are the platform's controls inside the slot's view. Each
  native setter skips a value equal to the one it last set, with no native
  call and no relayout (3.10).
- **Drawn parts** of every visible instance go into the collection's one
  `UISurface` layer, behind the native parts. Each op of the draw program is
  one instanced draw for all visible instances, which is `UIGPURenderer`'s
  instanced SDF path with records addressed by slot. A bind writes only the
  changed fields of the slot's records into the upload ring.
- **Damage only.** The surface presents the rectangles of slots whose
  records changed. A scroll moves the layer. Rows that entered are drawn;
  rows that stayed are not redrawn.
- **Native only when needed.** A control part may say `native = "focus"` or
  `native = "hover"`: the part is drawn in the batch until its row is
  focused or hovered, when the slot materializes the native control from a
  small per-collection pool. BTRSmith's album card buttons and SongRow's
  favorite button are this case. `native = "always"` (the default for
  controls) keeps it native in every slot.

### 3.7 Collections and the one easy path

Every long shape is a `PrefabCollection` with a layout strategy, over the
same ring, columns and templates:

| Strategy | Rows | Built on |
| --- | --- | --- |
| list | vertical, fixed or measured heights | `ScrollRows` |
| grid | flow of cells, columns from width and density | `ScrollExtents` grid; replaces `UIGallery`'s per-card solve |
| table | rows by columns, sticky header, column virtualization, sort, selection | `VirtualTable`; native `ITableView` when every cell is text, symbol or check |
| tree | outline flattened into rows, expansion O(log n) by a Fenwick tree of subtree sizes | `VirtualTree` |
| log | append-only rows in a ring with a fixed-height fast path and follow-tail | `VirtualLog` |
| timeline | lanes by time, virtualized on both axes, zoom choosing a level of detail | `VirtualTimeline` |
| stack | a short fixed list, no scrolling, same binding | the slot table without a ring |

The declarative entry points compile to these:
- `UI.forEach(source, "TrackRow")`: a list;
- `UI.gallery(source, "GridCell")`: a grid;
- the `List` prefab with an item prefab: a list;
- the `Table` prefab, `UI.timeline(...)` and `UI.log(...)` likewise.

An app that writes the short form gets the ring, the pools, the change-only
binds, the batch and the platform's recycling list. There is no second, slow
way that builds a view per item: `UIForEach` over a vector becomes a list
over a `DenseColumn`, and the per-item reconciler goes away.

The virtual log is a list strategy whose source is an append-only
`RingWindow` of entries, so memory stays fixed. The timeline is lanes (rows
of the source) by time spans (a second, per-lane index of clips sorted by
start), with the zoom level choosing a `GPUTilePool` stage for waveforms and
peaks. BTRDAW's tracks, SVM's event lanes and BTRSmith's practice marks use
it.

### 3.8 Presentation, focus, keys and accessibility

- **Native and themed.** `presentation = "native" | "themed"` stays per app,
  window and use. In themed mode the control parts use their stdlib themed
  renderers, which emit into the same batch, so a themed collection is one
  surface. There is no longer a `UISurface` per prefab use.
- **Focus and keys.** The collection owns focus among its rows: the arrow
  keys and the platform's list keys move a focused row index, and keys go to
  the focused instance's focused part. Themed keys route to the host that
  has focus, not the last one pressed.
- **Focus rings.** Themed controls draw the platform's focus ring from theme
  tokens whenever they have keyboard focus.
- **Accessibility.** The collection exposes rows through the platform's
  virtual accessibility:
  - macOS: `NSAccessibility` rows;
  - iOS: `UIAccessibilityContainer` elements;
  - AT-SPI: a table;
  - UI Automation: an item container;
  - web: ARIA rows.

  Each row's element comes from the template's accessibility program and the
  slot's bound values. Rows outside the window are reported by count and
  built on request, so screen readers see the whole list without a view per
  row.
- **Hit targets.** `ControlMetrics.minimumHitTarget()` gives the platform's
  minimum. The template compiler checks every interactive part against it
  for each size class, and `PrefabAudit` names the parts that are smaller.

  | Platform | Minimum |
  | --- | --- |
  | Linux (GTK, Qt, Wayland) | 34 px |
  | macOS | 28 pt (HIG) |
  | iOS | 44 pt |
  | Android | 48 dp |
  | Windows | 40 epx (Fluent) |
  | Web | 44 CSS px |

### 3.9 Hot reload and nesting

The prefab loader watches the `.prefab.toml` files it loaded. It keeps a
graph of which definitions use which, so a change to an inner prefab
recompiles every template that inlines it. At the next frame boundary each
collection swaps in the new template:
- a template whose node table hash is unchanged (style, tokens, text)
  rebinds the visible slots;
- one whose structure changed drains its pool and rebuilds only the visible
  slots.

Scroll position, focus and selection are keyed by row key and survive both.
Themed prefabs nested inside other prefabs reload the same way, because
they are inlined into the same template.

### 3.10 Stdlib changes the design rests on

- **Native setters skip unchanged values** on every provider: text, title,
  value, checked, enabled, hidden, frame, font and tool tip. Each keeps its
  last value and returns before any native call or relayout. A test counts
  native calls through each provider's telemetry.
- **`StateCell.set`** skips equal values, notifies observers in place under
  a generation guard instead of copying the list, and coalesces to one
  invalidation per frame.
- **A native switch.** `ISwitch` and `GUI.createSwitch()`:
  - `NSSwitch` on macOS, `UISwitch` on iOS, a Material switch on Android,
    `GtkSwitch` on GTK, WinUI `ToggleSwitch`;
  - a check box with the switch role where the toolkit has no switch (Qt,
    Win32, the first-party Wayland toolkit);
  - `<input type="checkbox" role="switch">` on the web.

  The shim gains it as an appended `switch` family. A Switch prefab and a
  `type = "switch"` settings row use it.
- **Replay in the immediate-mode containers.** `VirtualList`,
  `LazyScrollPanel`, `VirtualGrid` and `ScrollSections` reuse a built item's
  solved subtree and recorded commands when its key and its input revision
  (`IScrollItems.itemRevision(index)`, new and optional) are unchanged. The
  arena copies the contiguous run. Today they rebuild every visible item
  every frame.
- **An allocation counter** in the runtime (`RuntimeCounters.allocations()`),
  so tests can gate on zero allocations per frame.

### 3.11 What app prefabs look like

These are the inventories in `evidence/audit/*`, read against this design:
- **BTRDAW TrackRow and MixerStrip:**
  - a list or a horizontal list of a template with native toggles and
    sliders;
  - drawn swatch, meter and waveform, with meters bound to a
    `SharedFloatColumn` fed by `MeterTap`;
  - the timeline strategy for clips.
- **Photo Editor GridCell:**
  - the grid strategy, with an all-drawn template: image from an
    `ImageSlotRef` column, badges and a selection ring;
  - one accessibility element per cell, and no native part except a
    focus-materialized rename field.
- **SVM VMRow:** a table or list template with a native switch, a drawn
  state badge and a sparkline, plus the log strategy for its console.
- **BTRSmith AlbumCard, SongRow, SettingsRow and PlayerHeader:**
  - AlbumCard is all drawn, with `native = "hover"` buttons;
  - SongRow uses a capped nested repeat for its arrangement pills;
  - SettingsRow uses native controls at the platform height;
  - PlayerHeader is a single instance whose size classes encode the
    single-row minimum from the native parts' fitting sizes.

### 3.12 Requests from the app tracks

These arrived after the design was first pushed. They are part of the design
and are not built yet.

- **Pager state (Photo Editor).** The gallery's pager exposes three things,
  with the same contract on every platform:
  - `pageOffset()`, a continuous fractional page index;
  - `pagerPhase()`, one of `PAGER_IDLE`, `PAGER_DRAGGING`, `PAGER_SETTLING`
    or `PAGER_ZOOMING`;
  - `onPagerChanged(handler)`, called once per frame while either changes.

  `isViewerInMotion()` stays and means "phase is not idle". Apps use the
  phase to tell a paging swipe from a zoom, and the offset to draw
  neighbours and the dismiss shade exactly.
- **Gallery virtualization (semu B3).** This is the grid strategy of 3.7:
  - only the visible rows plus a margin hold slots;
  - slots are fed from a dense index;
  - the layout is arithmetic, with columns and card size computed once per
    width and density, and a cell's rect is `(i % cols, i / cols)`.

  It replaces `UIGallery.solve` and `applyViewport` (AdaptivePresets.btrc)
  and the per-rect lookup in `AdaptiveLayoutSnapshot`.
- **TOML templates (semu B4).**
  - The gallery builder in `UITOMLTemplate.btrc` honours `bind`, so a
    gallery's items come from a column or provider.
  - Built modals get a present call (`MountedWindow.present(modalId)` and
    `dismiss(modalId)`), because `UITemplate.btrc` builds a modal that
    nothing shows.
- **Native by default (semu B5).** Templates and prefabs default to native
  presentation. The themed `studio-dark` theme applies only when an app,
  window or use asks for `presentation = "themed"`.
- **Hit targets (BTRSmith).** `ViewportMetrics.minHitTargetPt` follows the
  platform table in 3.8 rather than input modality, so it stops returning 24
  for pointer input on Linux and Windows. It reads
  `ControlMetrics.minimumHitTarget`.
- **A native search entry (BTRSmith).** `ISearchField` and
  `GUI.createSearchField()`:
  - `NSSearchField` on macOS and `UISearchBar` on iOS;
  - `SearchView` on Android;
  - `GtkSearchEntry` on GTK, and a `QLineEdit` with a search action and
    clear button on Qt;
  - `AutoSuggestBox` on WinUI, and an edit with a cue banner on Win32;
  - `<input type="search">` on the web.

  The shim gains it as an appended `search` family. It reports text changes
  and submit, and a Search prefab uses it.
- **BTRSmith's four prefab gaps** (`evidence/audit/btrsmith-prefabs.md`) are
  covered as follows:
  - the capped nested repeat is the slot `cap` of 3.1;
  - native parts only for the focused or hovered instance are
    `native = "focus"` and `native = "hover"` in 3.6;
  - layouts that consume native fitting sizes use `NativeMetricsCache` (3.3);
  - an accessibility element per drawn slot comes from the accessibility
    program (3.3, 3.8).
- **Drawn prefabs in a GPU host outside the stdlib (semu).** semu's renderer
  is built without the stdlib and draws its own overlay menu. A drawn-only
  template (all parts `draw`, no native or control parts) can be exported
  through a plain C contract:
  - `btrc_prefab_instances(template, slot range)` fills a caller-owned
    buffer of fixed-stride records, one array per draw op;
  - a header describes each op's shape kind and field offsets, so the
    host's shader reads the records directly;
  - hit testing and accessibility stay with the host.

  This is designed but not scheduled. Until it exists, a non-stdlib host
  draws its own overlay and is out of scope for the prefab system.

## 4. API summary

| Type | Module | Role |
| --- | --- | --- |
| `PrefabDefinition`, `Parts` | Library.UI.Declarative | declare props, slots, commands and the body in btrc |
| `PrefabLibrary.define`, `TOMLPrefab` | Library.UI.Declarative | register app prefabs by name; load and watch `.prefab.toml` |
| `PrefabCompiler`, `PrefabTemplate` | Library.UI.Declarative | compile a definition once into node, layout, draw, accessibility and command programs |
| `IPrefabSource`, `IPrefabColumn` and typed columns, `ChangeRanges`, `TextRef`, `TextTable` | Library.UI.Declarative (`TextTable` in Library.UI.Layout) | index-bound data with change ranges |
| `PrefabCollection` with `LIST`, `GRID`, `TABLE`, `TREE`, `LOG`, `TIMELINE`, `STACK` | Library.UI.Declarative | the ring of slots for a template over a source |
| `IRecycledRows`, `RecycledViewList` | Library.UI.Native | recycled native-view slots with a pool per kind; platform list or first-party ring |
| `IPrefabPainter` | Library.UI.Render | app-defined drawn parts as instanced records |
| `VirtualTable`, `VirtualTree`, `VirtualLog`, `VirtualTimeline` | Library.UI.Scroll | the strategies' engines on `ScrollRows` and `ScrollExtents` |
| `NativeMetricsCache`, `ControlMetrics.minimumHitTarget` | Library.UI.Native | cached fitting sizes and hit targets per platform |
| `ISwitch`, `GUI.createSwitch` | Library.UI.Native | the native switch |

`IUIPrefab` stays the interface of a prefab with hand-written renderers. A
definition compiles to a template that implements it, so `UIPrefabNode`,
`ThemedPrefabHost` and the registry keep working for single uses while
collections use templates directly.

## 5. Today's code, and the gap

What already meets the bar and is kept:
- `ScrollRows`, `ScrollExtents` and `ScrollBody`: measured rows, anchoring,
  overscan and physics;
- `UITextMeasureCache`;
- `UIGPURenderer`'s instanced SDF shapes;
- `Commands` with `CommandKeymap`;
- `PrefabSchema` and its typed props;
- `TOMLPrefab`'s parser and canonical writer;
- the presentation setting;
- the stdlib prefab library's native and themed renderers.

The gap:

1. **Per-item objects.**
   - `IUIPrefab.mount` builds a view tree, a `PrefabProps` map of
     `PrefabProp` objects and a `PrefabBindings` per use.
   - `UIForEach` (UINode.btrc) builds a subtree per item through
     `UIForEachReconciler`.
   - The `List` prefab builds a native view per item.
   - Plan step 4 replaces these.
2. **A surface per themed use.** `ThemedPrefabHost` creates a `UISurface`,
   bridges and observers for each themed prefab use. Plan step 5 replaces it
   with one surface per collection or window.
3. **UIGallery is O(n²) per pinch frame.**
   - `UIGallery.solve` (AdaptivePresets.btrc) allocates an `AdaptiveRect`
     and a formatted id string for every card.
   - `applyViewport` then finds each card's rect with
     `snap.findRect(f"gallery_card_{i}")`, a linear search per card.
   - All cards are mounted.
   - Plan step 4 makes it the grid strategy.
4. **Immediate-mode containers rebuild every visible item every frame.**
   `VirtualList` and `LazyScrollPanel` call `buildItem` for each visible
   item each frame, which is BTRDAW's finding. Plan step 6 adds replay.
5. **No recycled native list.**
   - `Library.UI.Native` has no recycled list of native views, so BTRDAW
     built its own ring of track-header rows.
   - The composite `ITableView` (m2/native-composites) holds text cells
     only.
   - Plan step 3 adds `RecycledViewList`.
6. **Setters and cells notify on equal values.**
   - `StateCell.set` notifies when the value is unchanged and copies its
     observer list on every notify (`Core/Reactive/StateCell.btrc`).
   - The audits report native setters that reach the platform for
     unchanged values.
   - Plan step 1 fixes both.
7. **No layout reuse across instances.**
   - Each use is measured and solved on its own.
   - There are no size classes per template and no measure dependencies.
   - Plan step 2 adds them.
8. **Hit targets are by input modality only.**
   `ViewportMetrics.minHitTargetPt` answers 44 or 24, not the platform's
   minimum. Plan step 1 adds `ControlMetrics`.
9. **No switch control.** IButton has no switch style. Plan step 1.
10. **Themed limitations from the first prefab round:**
    - no focus rings;
    - keys routed to the last pressed host;
    - nested themed uses that do not hot reload;
    - fonts loaded on the UI thread.

    Plan steps 1, 5 and 7 remove them. Fonts load on a background task at
    startup through `UIPresentations.useFonts`, and a themed collection
    draws its placeholder state until they arrive.

## 6. Plan

In order of what each step unblocks. Each step lands with its tests and
keeps both compilers byte-identical.

1. **Foundations** (small, every app):
   - native setters skip unchanged values on every provider;
   - `StateCell` equality, in-place notify and per-frame coalescing;
   - `ControlMetrics.minimumHitTarget`;
   - `ISwitch` with the shim `switch` family on AppKit and UIKit;
   - the runtime allocation counter;
   - themed focus rings and key routing to the focused host;
   - fonts off the UI thread.
2. **Templates:**
   - `PrefabDefinition`, `Parts` and the TOML compile path;
   - `PrefabCompiler` with inlining, size classes, the layout program with
     measure dependencies, `NativeMetricsCache`, and the draw,
     accessibility and command programs;
   - `TextTable` and `TextRef`.

   The stdlib prefabs are redeclared as definitions.
3. **Recycled native views:**
   - `IRecycledRows` and `RecycledViewList`, with the first-party ring
     backend everywhere;
   - the platform backends on macOS (`NSTableView`) and iOS
     (`UICollectionView`);
   - the Android and web backends with the composites hand-off, and GTK,
     Qt and WinUI with the toolkit agents, through an appended shim `list`
     family.

   BTRDAW's ring moves onto it.
4. **Collections and the easy path:**
   - `IPrefabSource`, the columns and `ChangeRanges`;
   - `PrefabCollection` with list, grid, table and stack;
   - `UIForEach`, `UIGallery` and the `List` prefab routed through it.
5. **One batch:**
   - drawn parts as instanced records per slot in one surface per
     collection, with damage-only present;
   - themed collections in the same surface;
   - `ThemedPrefabHost` reduced to single uses outside collections.
6. **Long shapes:**
   - `VirtualTree`, `VirtualLog` and `VirtualTimeline`;
   - replay in `VirtualList`, `LazyScrollPanel`, `VirtualGrid` and
     `ScrollSections`.
7. **Live editing:**
   - file watching, the dependency graph and template swap at frame
     boundaries;
   - `native = "focus"` and `native = "hover"` materialization;
   - virtual accessibility per platform.

## 7. Benchmarks and tests

Benchmarks gate: they fail rather than print. Timing runs only when the
machine's load is under 8, or measures CPU time. Each reports the fps it
reaches uncapped with `BTRC_UI_UNCAPPED=1`.

| Benchmark | Gate |
| --- | --- |
| 1,024 BTRDAW-like TrackRows, meters moving every frame from a `SharedFloatColumn` | under 1 ms CPU per frame at 120 Hz, zero allocations per frame, zero drops over 10 s |
| 100,000-row table: open, then fling, then drag the scroll bar end to end | first frame complete within one frame; 120 Hz with zero drops; resident memory independent of row count (measured at 1,000 and 100,000 rows, equal within the ring's size) |
| bind | ns per bind of a 10-prop row: all unchanged, one text changed, one level changed; and native calls per bind (zero when unchanged) |
| hot reload | time from file save to the new template on screen for 1,000 visible instances; scroll, focus and selection kept |
| gallery pinch | 10,000 cells pinched continuously: 120 Hz, no per-frame allocation, work proportional to visible cells |

Tests:
- corpus tests of the compiler (inlining, size classes, measure
  dependencies, command table) and of binding (unchanged props skip,
  change ranges outside the window cost nothing, pools per kind never mix);
- the native-call counter per provider;
- GUI checks on macOS and iOS, and on Linux under the headless session, of
  a collection that scrolls, rebinds, focuses a row, runs a command from a
  native part and reads its rows through accessibility.
