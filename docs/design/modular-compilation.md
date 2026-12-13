# Design: modular compilation with interfaces

Status: **approved (December 11)**, with decisions R1 to R4 settled in
section 14. Stage M0 is done (results in 13.2); M1 is next.

This design replaces Stage B record-and-replay. It supersedes sections 5 to 9
of [`stage-b-reuse-keys.md`](stage-b-reuse-keys.md) (the consulted-fact keys,
the skip-unchanged journal, its counters and invalidation rows) and the Stage B
part of [`separate-compilation.md`](separate-compilation.md). It keeps that
document's compilation groups, ownership, linkage, naming, runtime unit,
worker contracts and publication rules. Steps 2b and 2c of the Stage B plan
are cancelled.

Owner decisions this design starts from:

1. Each import SCC group is compiled from its own sources plus its
   dependencies' interface files. Nothing reads another group's bodies.
2. Both compilers implement it, share every on-disk format, and produce
   byte-identical files, as they do today.

Paths are relative to `src/compiler/btrc/` for `.btrc` files and to
`src/compiler/python/` for `.py` files unless they start with `docs/` or
`src/`. Measurements are btrcc built from `LinuxMain` (hardware SHA-256) on
the PC (FRACTAL-NORTH) compiling btrdaw-ui unless a line says otherwise.

## 1. Why

A btrdaw-ui leaf edit (one function body in a leaf module) takes 7.4 s on the
PC at load 2 to 4. The phases sum to 7.11 s:

| Bucket | s | What it does on every edit |
| --- | ---: | --- |
| analysis | 3.48 | whole-program analysis, replaying 1,417 declarations' records |
| lex and parse | 1.00 | every file, stdlib included |
| stored unit records | 0.68 | load and check 448 records; the December 11 record changes in `compile-performance.md` cut it by 0.3 to 0.45 s at higher load |
| declarations lowering session | 0.68 | lowers every declaration in the program |
| native bindings | 0.48 | reads every native header binding |
| resolve and packages | 0.35 | import graph, package plan |
| visibility | 0.30 | strict-import checks for every file |

Stage B would have removed part of the analysis bucket and kept the rest:
every phase above is proportional to the whole program, because the compiler
still holds the whole program in memory to answer questions about it. The
target is under 2 s for a leaf edit without a resident daemon. That requires
an edit to cost work proportional to the edited group plus a small
whole-program step that reads summaries, never sources or bodies.

## 2. What other compilers do

| System | Unit | What a dependent reads | Cutoff | What we take |
| --- | --- | --- | --- | --- |
| Go | package | export data: types, signatures, inlinable and generic bodies ([gcexportdata](https://pkg.go.dev/golang.org/x/tools/go/gcexportdata)) | the build cache keys each action by a hash of its inputs and names each dependency by a content ID of its output ([build cache](https://pkg.go.dev/cmd/go#hdr-Build_and_test_caching), [buildid.go](https://go.dev/src/cmd/go/internal/work/buildid.go)) | package-sized units, a content-addressed action cache, generic bodies in the export data |
| Swift | module; jobs per file or batch | `.swiftmodule` (binary) or `.swiftinterface` (textual, stable), with `@inlinable` bodies ([library evolution](https://www.swift.org/blog/library-evolution/)) | per-file dependency graph with fine-grained "provides/depends" entries ([DependencyAnalysis.md](https://github.com/swiftlang/swift/blob/main/docs/DependencyAnalysis.md)) | per-entry hashes so a dependent reruns only if an entry it used changed (stage M6) |
| rustc | crate; queries inside it | crate metadata (`.rmeta`) with MIR for generic and `#[inline]` items ([libs and metadata](https://rustc-dev-guide.rust-lang.org/backend/libs-and-metadata.html)) | red-green: a recomputed query whose result fingerprint is unchanged stops propagation ([incremental in detail](https://rustc-dev-guide.rust-lang.org/queries/incremental-compilation-in-detail.html)) | early cutoff on result hashes, not input hashes; metadata written before code generation so dependents start early |
| Zig | whole program, one compilation | an intern pool of declarations, analyzed lazily on reference ([0.14 incremental compilation](https://ziglang.org/download/0.14.0/release-notes.html#Incremental-Compilation)) | per-declaration dependency tracking | demand-driven generic instances memoized by their arguments |

Generics in each:

- Go compiles instantiations in each using package, by GC shape with a
  dictionary, and the linker drops duplicates ([GC shape
  design](https://github.com/golang/proposal/blob/master/design/generics-implementation-gcshape.md)).
- Rust monomorphizes in the using crate and can reuse an upstream crate's
  instance ([monomorphization](https://rustc-dev-guide.rust-lang.org/backend/monomorph.html)).
- Swift runs unspecialized code through runtime type metadata and specializes
  only what it can see.

Generated btrc C is strict C11 with no weak or COMDAT symbols, so the linker
cannot drop a duplicate. Each instance must still have exactly one owner,
chosen by the compiler (section 9).

## 3. The compilation unit: the import SCC group

The unit is today's compilation group (`separate-compilation.md`,
"Compilation groups"): a strongly connected component of the resolved source
graph, with import edges directed and textual includes reciprocal. btrdaw-ui
has 448 groups plus the program unit and the runtime unit. Groups form a DAG.
Static calls follow imports, so a call cycle between functions is always
inside one group. Calls through interfaces, function values and overrides can
leave the group; section 5 handles them.

A group compile takes:

- the group's source files;
- the interface and summary files of every group in its import closure;
- the fixed context: compiler identity, target, options and mode;
- the projection of the program facts onto the group (section 6), for
  lowering only.

It produces:

- the **interface file** (section 4) with the group's summaries;
- the group's **C unit** and its **C header** (section 10);
- its **link-plan fragment**, as today.

Analysis of a group never needs anything outside these inputs. Lowering also
reads only these inputs. That is the whole contract, and every rule below
exists to keep it.

## 4. The interface file

One file per group, written after the group's analysis. It holds everything
an importing group's analysis or lowering may read, and nothing else.

### 4.1 Contents

| Section | Holds | In the interface hash |
| --- | --- | --- |
| header | format version, compiler identity, context, group identity, the interface and summary hashes of direct dependencies | yes |
| names | every exported declaration by kind and name, in canonical order (kind, then name, then ordinal, the G12 order) | yes |
| types | classes (parents, interfaces, fields with types and storage form, properties and their storage, methods), structs, typedefs, enums and their values, rich enums, interfaces | yes |
| callables | signatures with parameter types, ownership modifiers (`keep`, consumed), attributes (`@realtime`, `@blocking`, UI effect), body presence, hosted and trusted flags | yes |
| defaults and initializers | default argument and field initializer expressions, as AST, with their analysis annotations keyed by structural position | yes |
| templates | generic class and method templates: the full template AST, its template-local annotations, and its symbolic demand list (section 9) | yes |
| inline candidates | bodies a consumer may expand: none in stage M1; later, small leaf functions chosen by a size rule both compilers share | yes |
| macros and directives | `#define`/`#undef` the group exports, preprocessor directives a consumer's C needs | yes |
| native bindings | the group's native declarations, their contracts and the header identity they came from | yes |
| summaries | per-callable summaries (section 5) | no: own summary hash |
| positions | file-relative line and column for every exported node | no, except in debug builds |

Every analysis rewrite is applied before writing. That includes generic
argument upgrade, inferred `var` types of globals, prototype defaults merged
onto definitions, and woven aspects. A consumer never repeats them.

A group's lambdas, local types and non-template bodies are not exported.
Template bodies are, because instances are lowered from them. A lambda inside
a template member is rejected by both compilers today, and stays rejected.

### 4.2 Format

- Binary and little-endian, one header with a section table (offset, length,
  hash per section), then a string table, then the sections.
- Fixed-width records that refer to strings by offset, so a reader works
  directly on a `MappedFile` (`src/stdlib/System/FileSystem/MappedFile.btrc`
  already offers bounds-checked LE readers and pinned slices). The compiler
  does not use it yet.
- A sorted name index per section, so a consumer decodes only the entries it
  names (binary search), never the whole file.
- AST blobs in a pre-order encoding generated from `src/language/ast.asdl` by
  the same generator that writes both compilers' `Node` definitions
  (`src/compiler/codegen/ast.py`). One schema then yields both codecs, and the
  generator's contract test covers them like `AstCanonicalRenderer`.
- Canonical content: no addresses, no absolute line numbers, no hash-map
  order. Paths are group-relative.
- Hashing uses the fast digest both compilers already share
  (`BtrccFastDigest`, SHA-256). Hashes are taken per entry, per section and
  for the file. The **interface hash** covers every section marked "yes".
  The **summary hash** covers the summaries.

Both compilers write the same bytes. A corpus check like
`boundary-check` compares them for every group of every corpus program, and
CI runs it on every change to either writer.

### 4.3 Version 1, as stage M0 writes it

M0 writes a smaller file than 4.1 describes, so the codecs and the byte check
exist before anything reads them. Writers: `syntax/InterfaceFile.btrc` and
`syntax/ast/interface_file.py`; codec: `syntax/AstBinary.btrc`,
`syntax/ast/binary.py` and the generated `generated/ast/Codec.btrc` and
`syntax/ast/binary_schema.py` (from `src/compiler/codegen/ast_binary.py`).

- `BTRI`, a varint version (1), a varint section count, then per section a
  varint kind, offset and length and its SHA-256 as 64 hex digits. Sections:
  1 strings, 2 names, 3 declarations, 4 positions.
- The declarations are the group's declarations as parsed, the same set
  today's `validation-interface-v3` header renders. Non-template callable
  bodies are elided to that header's summary (`defined consumed=...`).
  Analysis results are not in the file yet; M1 adds summaries as their own
  section.
- Node encoding: the node kind as a varint tag, bool fields packed into one
  varint, strings as string-table indexes, integers zigzag varints, floats as
  binary64, lists as a count and items. `IntegerLiteral.value` is stored only
  when `raw` is empty. Positions go to their own stream, so the declaration
  bytes do not change when only lines move. `source_file` is not stored.
- The names section is varint records ordered by (kind, name bytes,
  ordinal), each pointing at its declaration's node and position offsets.
- Version 1 uses varints and the parser's line numbers. The reader supports
  this format while the fixed-width records and file-relative positions in
  section 4.2 remain planned.
- The module store holds text and rejects NUL bytes in both compilers, so
  M0 stores the file base64-encoded as an `interface-file-v1` record next to
  the group's validation interface. M2 moves it to a binary child of the
  entry.

`tests/unit/python/test_interface_files.py` checks that both compilers store
the same files for a multi-group program, and `test_ast_binary_codec.py`
checks that both codecs write the same streams for a sample of compiler and
stdlib sources and that decoding then re-encoding gives the same bytes. The
grouped interface tests in `test_module_record_interchange.py` compare
btrcc's stored records with btrcpy's, interface files included.

## 5. Per-function summaries

Each pass that reads another declaration's body today gets a summary. A
group's summaries are computed after its own analysis. They read only the
group's bodies plus the summaries of its dependencies, so they are computed
bottom-up over the group DAG. Inside a group, they are computed over the
group's own call graph SCCs, also bottom-up, with a stated rule for cycles.
The rule must not depend on visit order. Several passes do depend on it
today, and those are flagged for the owner.

### 5.1 Analysis passes that read other bodies

| Fact today | Summary | Bottom-up computation | Cycle rule | Language rule change? |
| --- | --- | --- | --- | --- |
| Raw-borrow proofs. btrcc `validation/Borrows.btrc:489,638`; btrcpy `analyzer/ownership.py:1558,1894`. Python reads the callee's `node_types`. | `borrowOnly`: one bool per raw parameter | Prove each callee in the group from its body and its callees' summaries. | Today a parameter in a call cycle gets a provisional `false`. Results computed under it are cached, so the answer depends on visit order. Proposed: solve the SCC as a greatest fixed point (assume borrow-only, remove what escapes). | **Yes, flag R1.** The greatest fixed point accepts some programs that today are rejected only in some visit orders. The least fixed point (all `false` in a cycle) rejects some that are accepted today. Owner picks; the default proposal is greatest. |
| Consuming parameters (`owned_transfer_param_indices`; btrcc `analyzer/Declarations.btrc:1165`) | set of consumed parameter indices | local: the callee's leading statements only, after aspect weaving | none | no; already in today's interface hash |
| Native-invocation locality (btrcc `Borrows.btrc:31,96`; btrcpy `ownership.py:899,975`) | `capabilityLocal`: one bool per capability parameter of a `@realtime` callable | from the body and callees' summaries | a cycle is `false`, a hard reject, as today | no |
| Divergence of static calls and functions (`flow.py:387`; btrcc `ControlFlow.btrc:2154`) | `diverges`: bool per callable | least fixed point inside the group's SCCs, as today | non-exiting mutual recursion does not diverge, as today | no |
| Divergence of dispatched calls (`self.m()`, `self.field.m()`, which need every override in every subclass; btrcc `ControlFlow.btrc:2298`) | none possible: a subclass in a later group can add a returning override | | | **Yes, flag R2.** Proposal: a dispatched call diverges only if the method is declared `@noreturn`. Every override is then checked to diverge in its own group, which has the base's interface. Today's inference over subclasses goes away. |
| Realtime analysis (btrcpy `realtime.py:126`; btrcc `Realtime.btrc:321`) | per callable: safe or unsafe; the first effect and its witness path (as names); an "in a recursive SCC" bit; the bounded-loop keys lowering needs | scan every callable of the group (btrcpy already scans all); close unsafe backwards over the group's edges, then over dependencies' summaries | recursive SCC is unsafe, as today | no. Calls already resolve to the static receiver's method only. |
| Generic closure (btrcpy `generics.py:272`; btrcc `Generics.btrc:540,3061`) | per template: its symbolic demand list (section 9) | computed once in the template's group from the template body | the closure over the symbolic lists is a fixed point over substitutions, with the same growth limit as today | no |
| Callee defaults and field initializers | not a summary: the expression and its annotations are exported in the interface (4.1) | caller analyzes and lowers them in its own context, as today | | no |
| Rules keyed on body presence (prototypes, hosted and FFI routing, trusted prototypes, required bodies, auto-property storage, `__del__` claims, aspect targets) | body-presence bit, hosted and trusted flags, storage form, in the interface | local to the declaring group | | no |
| Node-keyed tables (`genericConstructorTypes`, `hostedCallKeys`, `constantArrayBoundKeys`, `arrayIterationCapacityKeys`; btrcpy `hosted_call_ids`) | exported for exported nodes only (defaults, initializers, templates, array-bound type nodes), keyed by structural position | local | | no. btrcpy's `node_types` aliasing of other declarations' type nodes becomes a reference to the interface's type entry. |
| AST rewrites seen by other declarations | applied before the interface is written | local | | no |
| Aspect weaving across groups (btrcc `Declarations.btrc:1419`; btrcpy `analyzer.py:167`) | the advice body is exported like a template | the target's group weaves it | | **Flag R3.** An aspect declared in a dependency then puts its advice body in the interface hash: editing the advice reanalyzes every target group. No semantic change. |
| UI-effect and verifiability dispatch tables (btrcc `Realtime.btrc:1614,2717`; btrcpy `realtime.py:1164,2021`), which need every implementor and override | per callable: its effects; must-close and borrowing-return facts | local plus dependencies | | **Yes, flag R4.** Proposal: a base method or interface method declares its effects, and each override or implementation is checked against them in its own group. Today's inference from all implementors goes away. |

### 5.2 Lowering facts that are program-wide

| Fact today | Replacement | Kind |
| --- | --- | --- |
| Error-effect clauses and the program solve (`ir/optimization/exceptions/Effects.btrc:347-414`; `pipeline/ModuleUnits.btrc:2558-2603`) | each group writes its clauses in its summary; the program step solves them | program fact (section 6), already projected per unit today |
| Cycle metadata over every subclass (`analyzer/ownership/Cycles.btrc:83-112,306-353`) | the program step computes cyclability per class from interfaces (field types and parents), never bodies | program fact |
| `weak T` anywhere changes `T`'s destructor (`classNeedsWeakDetach`; btrcpy `ownership.py:601`) | the program step collects weak targets from interfaces | program fact |
| `__btrc_flush_cycles` boundary: OR of every unit's `releasesCyclableValues` (`ModuleUnits.btrc:2547-2556`) | one bit per group summary; the program step ORs them | program fact, read only by the entry's group |
| Stdlib reachability (`analyzer/Reachability.btrc`) | stages M1 to M4: a program fact computed from summaries' reference lists; stage M5: the stdlib is prebuilt (section 11) and unreferenced code is dropped by the C linker | program fact, then gone |
| Generic instance tables and kept members (`demandInstances`, `ModuleUnits.btrc:1592-1666`) | the instance store (section 9) | program step |
| Realtime verifier across units (`proveRealtime`, `ModuleUnits.btrc:2226,2401`) | already composed from unit proofs; becomes the realtime summary | summary |
| Per-session counters (lambdas, cleanup pads, GPU dispatch, default helpers) | one lowering session per group, as Stage A does | local |
| Tuple shapes in discovery order (btrcpy `translation_unit.py:557-619`) | canonical order by shape identity, like G12 | local |

No language rule changes are needed for lowering.

## 6. Program facts

Some facts are open-world. A group cannot know them, because a later group
can add a subclass, an implementor, a `weak T` or a throwing override. Those
facts are:

- cyclability per class;
- weak targets;
- error-effect atoms for interface calls (`I:d`);
- the cycle-boundary bit;
- kept generic instance members;
- stdlib reachability until stage M5.

The program step computes them from all groups' interfaces and summaries,
never from bodies. Its cost is proportional to interface size. It runs on
every build, after the groups. Then, for each group, it projects the facts
onto the names that group mentions, as today's `globalEffects.project`
does. The group's **lowering** key includes the projection's digest.

Analysis never reads a program fact. That is why rules R2 and R4 above are
needed. One analysis check reads cyclability today: generated-symbol claims
include a class's visitor only when the class needs one
(`publishKnownGeneratedSymbols`, `validation/Names.btrc`). Visitor names use
the reserved prefix, so that claim moves to the program step, which checks
the final visitor set for collisions. If the owner rejects them, divergence through dispatch and the UI
effect tables become program facts that analysis reads. Then an edit that
adds an override reanalyzes every group that dispatches to the base method.
That is correct but expensive, and it needs a reverse index.

A changed projection relowers the group without reanalyzing it. Lowering
reads the group's analyzed program, which stage M2 keeps on disk as the
group's own analysis record. Projections change rarely. A body edit changes a
projection only when it adds or removes a throw that an interface call can
observe, or a cyclable release.

## 7. Keys and early cutoff

Every group has two keys:

- the **analysis key**: context, group sources, and for each group in the
  import closure its interface hash and summary hash;
- the **lowering key**: the analysis key's result (the group's own interface
  and summary hashes plus its analysis record hash) and its program-fact
  projection digest.

A build recomputes keys in DAG order. A group whose analysis key is unchanged
is not parsed, analyzed or lowered. Its interface stays in the store, mapped
when a dependent needs it.

A group whose analysis key changed is reanalyzed. If its new interface hash
and summary hash equal the old ones, the build stops there for analysis:
dependents' analysis keys are unchanged. This is rustc's red-green early
cutoff, applied per group.

A body-only edit changes the group's source digest. It usually leaves the
interface and summaries unchanged, so only that group is reanalyzed and
relowered. Its C unit changes, and nothing else does.

A signature edit changes the interface hash, so every group that imports the
edited group directly is reanalyzed. Their own interfaces are usually
unchanged, and the cutoff stops there. Stage M6 narrows this to the groups
that used the changed entries, as Swift's fine-grained dependencies do: each
group records the entry hashes it decoded, and its key holds those instead of
whole interface hashes.

Corrupt or missing files are misses. A miss rebuilds and never yields a stale
success. Clean and incremental builds are compared unit for unit, as today.

## 8. Scheduling

- The owner process computes keys, then runs stale groups in DAG order on a
  ready queue. Each worker is a forked process (Stage C's pool). The cap is
  today's: `--jobs`, else one per online CPU up to 4
  (`WorkerPoolProvider.btrc:433-439`; btrcpy `cli/compiler.py:373`).
- A group becomes ready when every dependency's interface is final. A
  dependency that hit early cutoff is final at once.
- One stale group, the leaf edit, runs in the owner without forking.
- Output never depends on the schedule. A group's files depend only on its
  key's inputs. The owner writes the program step's outputs and assembles the
  link plan in canonical group order. Records are written by the owner after
  a group finishes, as today.
- Large groups keep today's sharding for lowering. Analysis of a group is not
  sharded in this design.

## 9. Generics

**Template interface.** A template's entry holds its AST and template-local
annotations. It also holds a **symbolic demand list**: every instance the
template body demands, written as type expressions over the template's
parameters (for example `Vector<T>` or `Map<string, Pair<K, V>>`). Method
generic instances and class-callable instances are recorded the same way.
The list is computed once, in the template's group.

**Closure without rescans.** The program step closes the demanded set by
substitution. It starts from every group's concrete demand (from its
summary), substitutes into each demanded template's symbolic list, and repeats
until the set stops growing. The growth limit and the error are the same as
today. No template body is rescanned. The set's contents do not depend on
order, and it is stored sorted by mangled symbol, the order lowering already
uses (`ir/lowering/Generics.btrc:44-65`).

**Instance key.** An instance is keyed by its template's entry hash plus the
canonical identity of each type argument, which includes that type's own
interface entry hash. Equal keys are the same instance, so two groups that
demand `Vector<Track>` share it.

**Owner and placement.** C11 has no COMDAT, so each instance needs one owner.
Today the template's group owns every instance of its templates, and that is
kept. The instance store holds each lowered instance as a C fragment under its
key. The template group's unit is its own code followed by its instances'
fragments in mangled order. A change in demand then re-concatenates the
template group's unit from stored fragments; it does not relower the group or
its instances. A new instance is lowered alone, in a fresh session, so its
fragment depends only on its key. Each instance also gets its own summaries
(realtime payload checks, effect clauses), computed from the template's
summaries under substitution.

The template's group reanalyzes only when the template itself changes. That
changes the template's entry hash, so every instance of it misses.

## 10. C emission: headers and precompiled headers

Today each unit repeats the declarations it needs, merged from the
declarations-only session (`ModuleUnitDeclarations.mergeInto`,
`ModuleUnits.btrc:945-1035`). The coordinator's measurement puts that at about
34 MB of btrdaw-ui's 99 MB of unit C. Stage M0 measures it again with this
design's counters.

The change:

- Each group emits a C header, `<unit>.h`, with its exported structs,
  typedefs, enums, prototypes and externs in canonical order. The header
  `#include`s its dependencies' headers and is include-guarded by its
  interface hash. The header is a pure function of the interface, so a body
  edit leaves it byte-identical, and the native object cache keeps every
  dependent object.
- A unit includes the runtime header, then its direct dependencies' headers,
  then defines its own code. Private declarations (static helpers, lambdas,
  session-numbered adapters) stay in the unit.
- A package (the stdlib, or any path package) also gets an aggregate header
  that includes all its groups' headers. The native plan precompiles it once
  per package, with clang's `-emit-pch` ([PCH
  internals](https://clang.llvm.org/docs/PCHInternals.html)) or GCC's `.gch`
  ([precompiled headers](https://gcc.gnu.org/onlinedocs/gcc/Precompiled-Headers.html)).
  This extends today's prelude accelerator (`src/runtime/link_plan/native_plan.py`,
  `_PreludeAccelerator`). That accelerator stops at native includes because
  btrc declarations differ per unit today. With headers they do not.
- The declarations-only lowering session goes away. Its job, the
  declarations a unit needs, is the dependency headers.

The prelude stays an accelerator only. Object keys and receipts come from the
unaltered command, and a failed PCH compile falls back to the plain compile.

## 11. The stdlib as prebuilt modules

Stdlib files are ordinary groups. Today the inline core stdlib is one blob
owned by the program unit (`ir/lowering/Context.btrc:384-391`). That ends, and
the core stdlib splits into groups by file like `Library.*`. Their
interfaces, summaries, headers, units and objects are built once per
(compiler identity, target, options) in the shared store, and optionally
shipped with the toolchain. A user build maps their interfaces and never
parses or analyzes stdlib sources.

Stdlib reachability, which decides today which stdlib bodies are analyzed and
lowered, is replaced by two things:

- generic instances of stdlib templates, which remain demand-driven
  (section 9);
- the C linker dropping unreferenced stdlib objects (archive members, or
  `-ffunction-sections` with `--gc-sections` or `-dead_strip`).

Analyzing every stdlib body once is a one-time cost. It also reports errors
in stdlib code that no program reaches, which the stdlib's own tests should
catch anyway.

`precompiled-stdlib.md`'s archive and manifest become a special case: a
package whose groups are all prebuilt. The archive's limitation ("does not yet
deserialize an analyzed stdlib symbol table") is exactly what interfaces
remove.

## 12. Byte identity

Three invariants, each checked in CI:

1. **btrcc and btrcpy write identical files**: interfaces, summaries, units,
   headers, link plans and records. This is the existing boundary contract,
   extended to the new formats.
2. **Clean equals incremental.** For any edit sequence, worker count and
   schedule, the published outputs equal a clean build's. Today's `ab2`-style
   comparison runs in the tests on small corpora and on btrdaw-ui per stage.
3. **Modular equals whole-program in behavior.** The full language corpus
   runs both ways.

Modular C is not byte-identical to today's `--module-units` C, and cannot be,
because:

- declarations move into headers;
- instances are lowered one per session (fragment order and local numbering
  change);
- rules R1, R2 and R4 change some analysis answers;
- stdlib code moves out of the program unit.

Each difference is safe for the same reasons as today's module units. Every
definition still has one owner. Names with program-wide meaning are external
and unique. Session-numbered helpers are `static`. Program facts are computed
once and projected. The single-file whole-program mode (`-o` without
`--emit-units`) stays as it is and stays the semantic reference until stage M6
retires record-and-replay. After that it still serves `--emit c` users, but it
is no longer a performance path.

## 13. Migration stages

Each stage ships on its own, keeps both compilers identical, and is measured
on the PC (LinuxMain build, btrdaw-ui) for a leaf edit, a signature edit, and
a cold build.

| Stage | What ships | Removes from a leaf edit |
| --- | --- | --- |
| M0 (done December 11) | AST and interface codecs generated from `ast.asdl` for both compilers; interface files written after today's whole-program analysis, not yet read; corpus byte check; repeated-declaration counter | nothing (adds the write of one group's interface) |
| M1 | summaries computed per group inside whole-program analysis and written; a differential mode that checks every summary-composed answer against whole-program analysis across the corpus; rules R1 to R4 as the owner decides | nothing |
| M2 | modular analysis: a stale group is analyzed from its sources and its closure's interfaces; unchanged groups are not parsed or analyzed; analysis records per group; the program-facts step; early cutoff on interface and summary hashes; Stage B validation records and the replay journal deleted | lex and parse, visibility, most of analysis, record loading |
| M3 | the instance store and symbolic closure | generic closure and instance relowering |
| M4 | per-group headers, package headers with PCH; the declarations-only session deleted | the declarations session; native compile of dependents |
| M5 | the stdlib as prebuilt groups; reachability replaced by linker GC | stdlib front end on cold builds |
| M6 | per-entry used-hash keys; parallel cold scheduling tuned | signature edits narrowed to real consumers |

Native bindings ride along. A group's native declarations are part of its
interface (4.1), keyed by header identity, include paths and target, so they
are read again only when that group's key changes. That is the header cache
from the earlier plan, folded into M2. The parse cache is not needed:
unchanged groups are never parsed.

### 13.1 Expected leaf edit per stage

Estimates for the btrdaw-ui leaf edit on the PC, low load. "Keeps" lists what
still runs. Each estimate has a range. A stage that lands outside its range
by more than half is the signal to stop and re-plan.

| After | Expected | Keeps |
| --- | ---: | --- |
| today, with the December 11 record changes | 7.0 to 7.2 s; measured 7.58 to 7.77 s at load 5 to 6 (13.2) | everything in section 1, with cheaper records |
| M0 | 7.0 to 7.3 s; measured 7.49 to 7.67 s at load 5 to 6, the same as the compiler before it (13.2) | as today, plus one interface write |
| M1 | 7.0 to 7.4 s | as today, plus summaries |
| M2 | 1.4 to 2.6 s | resolve (0.2 to 0.35), key checks over 448 groups (0.1 to 0.2), one group's front end and analysis with mapped dependency interfaces (0.3 to 0.6), generic closure over stored demand, rescanning templates only for new demand (0.2 to 0.6), one group's lowering (0.1 to 0.2), its declarations from a session over its closure's interfaces (0.2 to 0.3), program step (0.1 to 0.2), publication (0.1 to 0.2) |
| M3 | 1.2 to 1.8 s | the closure becomes substitution over stored lists (0.05 to 0.15) |
| M4 | 1.0 to 1.5 s | the declarations session is gone; dependents' objects are kept |
| M5 | no leaf change | cold builds stop analyzing the stdlib |

The 2 s target is first in reach at M2 and expected at M3. M2 has the widest
range because of two unknowns. One is the cost of decoding dependency
interfaces on demand. The other is how many groups' interfaces a typical
group's analysis touches. M0 measures both before M2 starts: decode time per
entry, and the closure sizes of btrdaw-ui's groups.

Signature and cold builds have no baseline in this design yet. M0 records
both today. Expectations to check against:

- a signature edit in a module imported by a handful of groups costs the leaf
  edit plus about one group's analysis per direct importer, divided across
  the workers;
- a cold build does the same total analysis as today plus interface writes,
  spread over up to four workers along the DAG. The longest dependency chain
  bounds it. M0 measures that chain on btrdaw-ui.

### 13.2 Stage M0 results (December 11)

All numbers are from the PC, btrcc built from `cli/LinuxMain.btrc` with
gcc -O2 (`-DBTRC_SINGLE_THREADED=1 -DBTRC_BATCH_FAST_RUNTIME=1`),
`--module-units --jobs 4`, linux-x86_64. The PC is shared and its load
average did not drop below about 5 during these runs, so none of them is a
low-load number. BTRSmith is commit `b42b9b1` built from a scratch copy with
two local changes to match this branch's stdlib: the `UITOMLTemplate`
spelling in `AdaptiveUiSpec.btrc` and three `IGPUView` delegations in
`PlayerRenderer.btrc`. The leaf edit changes a label in btrdaw's
`AbletonLayout.btrc` (BTRSmith: `AudioSettingsForm.btrc`); the signature edit
adds a public method to a class many groups import (btrdaw:
`UiAudioDeviceItem` in `EngineModels.btrc`; BTRSmith: `PlaybackSpeed` in
`PlaybackClock.btrc`, imported by 20 files). Each edit is new to every cache.

**What M0 costs.** Interleaved A/B on btrdaw-ui, the M0 compiler against the
one before it (item 2 of the record changes), six leaf edits each, load 5.3 to
5.8:

| | before M0 | M0 |
| --- | ---: | ---: |
| leaf edit, mean of 6 | 7.69 s | 7.58 s |
| leaf edit, range | 7.58 to 7.77 s | 7.49 to 7.67 s |
| no-op | 1.07 to 1.10 s | 1.07 to 1.09 s |

The interface write is not measurable at this noise level, and the output is
byte-identical (incremental equals clean, 471 files, 98,956,765 bytes, for
both). The leaf edit is above the 7.0 to 7.3 s estimate by about 0.3 s, but
the compiler before M0 measures the same in the same session: the estimate
assumed a low-load PC that was not available.

**Baselines with the M0 compiler:**

| | btrdaw-ui | BTRSmith |
| --- | ---: | ---: |
| groups | 449 | 619 |
| source lines in the program | 192,955 | 190,421 |
| cold build (fresh cache) | 19.6 s | 20.6 to 21.1 s |
| no-op | 1.07 to 1.15 s | 1.38 to 1.43 s |
| leaf edit (4 runs) | 7.48 to 8.01 s | 8.22 to 8.50 s |
| signature edit (4 runs) | 11.5 to 11.7 s, 52 groups lowered | 13.4 to 14.1 s, 223 groups lowered |

BTRSmith's signature edit lowers 223 groups for a class 20 files import,
because today's keys cover every group in a group's closure. That is the cost
M6's used-hash keys remove.

**Dependency closures** (each group's transitive imports, itself included;
btrcc's new `group-closure` timing note, and the same numbers from btrcpy's
group graph):

| | btrdaw-ui | BTRSmith |
| --- | --- | --- |
| groups per closure | median 23, p90 366, max 449, mean 75 | median 26, p90 126, max 619, mean 60 |
| longest dependency chain | 44 groups (`Main` to `Strings`) | 47 groups |
| source lines on the heaviest chain | 40,371 | 29,775 |

Half the groups read fewer than 30 other groups' interfaces. A tenth of
btrdaw-ui's groups reach more than 80 % of the program, so M2's interface
reading has to be lazy (the names index) for those.

**Interface decode cost.** Every file of the program parsed, encoded as M0
writes interfaces (non-template bodies elided), then all of them decoded into
`Node` trees, the upper bound on what one group's analysis could read:

| | btrdaw-ui | BTRSmith |
| --- | ---: | ---: |
| files | 455 | 629 |
| source bytes | 8.5 MB | 9.0 MB |
| encoded bytes | 2.96 MB | 3.33 MB |
| btrcc, decode all | 171 ms | 230 ms |
| btrcpy, decode all | 599 ms | 756 ms |

(Load 10.6 for btrdaw-ui and 16 for BTRSmith; the decode benchmark is
`AstBinaryDriver bench`.) At btrcc's rate a median closure decodes in about
9 ms and a p90 btrdaw-ui closure in about 140 ms. That fits inside M2's
0.3 to 0.6 s budget for one group's front end and analysis even before lazy
decoding.

**Repeated declarations in unit C** (top-level C chunks that appear in more
than one unit; a chunk in k units counts k - 1 times):

| | btrdaw-ui | BTRSmith |
| --- | ---: | ---: |
| unit C | 98.8 MB | 105.2 MB |
| repeated | 28.1 MB | 29.9 MB |
| of which types (struct, union, enum, typedef) | 18.3 MB | 17.5 MB |
| prototypes | 4.3 MB | 5.9 MB |
| macros | 3.8 MB | 5.0 MB |

This is a lower bound for what M4's headers remove: a declaration that
differs in any byte between units is not counted.

### 13.3 Stage M1 (December 11)

`--emit-summaries DIR`, with `--module-units`, writes one summary file per
group (`program.bts` for the program group, `unit-<slug>-<hash>.bts` for the
others), from today's whole-program analysis. Both compilers write the same
bytes. The format uses the interface file's container
with magic `BTRS`, a string table, then per callable with an analyzed body,
in label order:

- the blocking category its body reaches (R4's inference);
- its first realtime witness (category, operation, the call path's labels),
  computed for every callable whether or not a `@realtime` root reaches it;
- whether no call to it returns;
- the owned parameters it consumes;
- its raw-carrier parameters proven borrow-only (R1's fixed point), for
  reached, non-generic callables.

Each property exports separate `Class.property.get` and
`Class.property.set` rows for the accessors it provides. A managed
auto-property has an ARC effect even though its accessors have no source body.
Compound assignments, increments and decrements call both accessors. A
plain assignment calls only the setter.

**Checking mode.** With `BTRC_CHECK_SUMMARIES=1`, btrcpy recomputes each
group's realtime and blocking verdicts, divergence and borrow proofs from the
group's own bodies, answering every call into another group from that
callee's summary, and prints each fact that differs from whole-program
analysis. It counts calls with missing exported effects and borrow proofs
that still need another group's body (generic callees). Prototypes and
native calls use their declarations. Both compilers share a summary format,
so one checker covers both.

**Moved out of M1:**

- Error-effect clauses and the cycle-boundary bit are lowering facts. They
  already sit in each unit's module-unit record, where the program step
  reads them. In the summary they would change every dependent's analysis
  key whenever a body adds a throw.
- Capability locality needs no bit. A capability parameter that is not
  local is an error in its own group, and call cycles cannot cross groups, so
  a caller in another group may assume it.
- Generic symbolic demand lists move to M3, where the substitution closure
  consumes and checks them. btrcpy records template dependencies during
  analysis; btrcc closes generics by walking each instance body, so the lists
  mean new btrcc code at each of btrcpy's recording sites, and nothing can
  check them until the closure by substitution exists. M2's estimate
  already assumes today's closure over stored demand.

**Parity bug found:** btrcpy named a throw, try, delete, keep, release or
collection literal in `@realtime` diagnostics by its AST class (`ThrowStmt`),
btrcc in prose (`exception operation`). btrcpy now uses the prose.

### 13.4 M2 cache admission

A strict module build with `--emit-summaries DIR` can reuse a complete
generation after resolving the inputs. The compiler keys this generation
separately from ordinary builds. A hit restores the C, diagnostics and
summary bytes and skips parsing, analysis and lowering. The summary output
directory can change between runs.

The `summary-generation-v1` receipt has one row per group, including the
program group. In group name order, each row contains the SHA-256 digests
of the output file name, BTRS summary and BTRI interface, each written as
64 hex digits. Even a group with no declarations has an empty interface.
The module store keys each file by kind, group and content digest, so two
generations can share unchanged files. Both readers check section digests
and bounds. The BTRI reader verifies the sorted index and decodes individual
declarations by kind, name and ordinal on demand.

Summary builds use a separate `group-interface-file-v1` record. Each line
number is its one-based ordinal among the current group's resolved lines.
When an imported file grows, the consumer's interface retains its content
key. The inverse map uses the current resolution order, preserving the
identity of two files in a cycle that both declare something on line one.
The ordinary `interface-file-v1` records keep their merged line numbers.

If a referenced file is missing or damaged, the compiler rebuilds. Admission
is limited to 16,384 groups and 64 MiB of decoded files per generation.
`--no-cache` bypasses reuse. `BTRC_CHECK_SUMMARIES=1` forces analysis for the
checking pass.

On a generation miss, a strict summary build can reuse the declarations
before the root file's final run of lines. The lexer still reads the full
source. A complete parse must have seen the first root token at a top-level
boundary immediately after a function's closing brace. Only prefixes of
free functions with bodies, imports and typedefs qualify. GPU, DSP and
decorated functions are excluded. Native declarations, documentation
comments or a separate stdlib source also disable this path.

The `parsed-imports-input-v1` key binds the root path and the exact path,
line number and resolved text of each preceding line. A `BTRP` v1 file
contains its input key, string table, AST with bodies and positions. The
reader checks the input receipt, file digest, section bounds and digests
before restoring the declarations. The prefix is limited to 4,096 lines,
4,096 tokens and 256 KiB of UTF-8 paths and text. The file limit is 1 MiB.
Only a verified generation can publish a new input receipt.

On a hit the parser resumes at the first root token. Both frontends report
`parsed-imports-reused` with the number of declarations they restored.
The compiler stamps source locations again and checks visibility and
semantics on the combined program. An unsupported or damaged entry falls
back to parsing the full token stream.

After an edit, a summary build can reuse an unchanged group's BTRI file.
The `group-interface-input-v1` key combines the target and import settings,
the group's resolved source digest, and the position-free headers and
native declarations in its import closure. A body edit usually needs one
new encoding. A signature edit also invalidates indexes in groups that
import the changed group, including transitive imports.

Each record stores the BTRI digest followed by the SHA-256 of the key
and digest together. The reader verifies this binding and checks the
referenced file against its digest and remaining byte budget. After
successful lowering the owner stores the files, writes the generation
receipt and verifies that the store accepted it. Only then does it publish
input records. An interruption can leave unreferenced files. Python's
`--profile` and btrcc's `BTRC_TIMING=1` report how many nonempty indexes
were encoded and reused on a generation miss.

The compiler then checks BTRS files in dependency order. A
`group-summary-input-v1` record binds the interface input key, the program
summary hash, every imported group's name and summary hash in sorted order,
and the labels of reached callables. An edit that changes an inferred
effect can invalidate a consumer's BTRS even when its BTRI is reusable.
If the edited group still exports the same facts, its consumers can reuse
their summary files. The program group is always encoded first and
excluded from the `group-summaries-encoded` and reuse counts.

An edit still enters whole-program analysis. The compiler checks every
cached row against the current labels, blocking category, realtime witness,
divergence and ownership proofs. A mismatch forces a fresh encoding.
The existing lowering key still controls C reuse.

One part of summary analysis can now reuse previous answers. In a strict
program made up of free functions with bodies and typedefs, the compiler
can reuse a positive borrow-only proof for a pointer parameter. The
program must have no native declarations, classes, decorators, DSP or GPU
functions. A `group-borrow-input-v1` key includes the whole program's
position-free header digest and the exact source inputs of each group
in the import closure that declares a function with parameters. A borrow
proof follows an argument to a callee parameter. Changing a parameterless
helper's body alone therefore preserves the proof if every function in
that group is parameterless. The compiler still follows all imports through
that group. Typedef edits change the program digest.

The reader requires a verified BTRI for every group whose source it keys and
reads the named function's BTRS row under a separate bound of 64 MiB.
Only reached functions with matching pointer positions and current raw
carrier types can use those facts. Unknown and negative answers go through
the regular solver. The `borrow-proofs` counter reports how many positive
summary answers the compiler actually used. Validation of call arguments
and recursive borrow components never consults these records. Skipping
other analysis needs the remaining per-group records in section 7.

## 14. Decisions for the owner

Decided December 11:

- **R1:** greatest fixed point per call-graph SCC.
- **R2:** `@noreturn` declared on the method; every override is checked to
  diverge. Landed: `docs/design/compiler-parity.md` (nullable flow) states the
  rule, its checks and the migration hint.
- **R3:** as proposed.
- **R4:** effects declared on base and interface methods; every override and
  implementation is checked against them. Landed: `docs/design/compiler-parity.md`
  (effects of dispatched calls) states the rule, its checks and the hints. A
  base class method with a body also covers the blocking category its own
  body is inferred to block in, a fact of the base's group.

R2 and R4 land in stage M1 with their migration in the same stage:

- A program that relied on the old inference gets a diagnostic that names the
  method and the exact annotation to add (for example "add `@noreturn` to
  `Base.fail`", or "declare `@ui` on `Panel.draw`, which `MainPanel.draw`
  requires").
- Every site in the stdlib, the compilers and the test corpus is fixed in
  that stage.
- Application repositories that need the same annotations are listed in the
  stage report and are not edited.

The table below is the proposal as reviewed.

| Flag | Rule today | Proposal | Effect of saying no |
| --- | --- | --- | --- |
| R1 | raw-borrow proofs in call cycles depend on visit order | greatest fixed point per SCC (least is the alternative) | none: one of the two must be picked, since order-dependence cannot survive modular analysis |
| R2 | a dispatched call diverges if every override in the program diverges | only a `@noreturn` method's calls diverge; overrides are checked | divergence through dispatch becomes a program fact read by analysis, with reanalysis of dispatching groups when an override is added |
| R3 | aspect advice is woven from anywhere | unchanged semantics; advice bodies are exported, so editing advice reanalyzes targets | none |
| R4 | UI effects and verifiability are inferred from all implementors and overrides | effects declared on base and interface methods, checked at each override and implementation | same as R2, for those analyzers |

Other open questions, each with a default:

- **Inline candidates.** Default: none until M4 measures native time. Then
  small leaf functions are exported as `static inline` in headers, by a size
  rule both compilers share.
- **Interface files in the toolchain.** Default: built on first use into the
  shared store; shipping them is a packaging decision.
- **Debug builds.** Positions enter the interface hash only in debug mode, so
  a debug edit that shifts lines invalidates importers' `#line` output. This
  matches today's debug keys.
