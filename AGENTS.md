# btrc-next

The btrc compiler, built as a compiler of compilers. The language and its targets are data: btrd
files in `spec/language/` and `spec/targets/`, written with the annotations and nodes that
`spec/schema.btrd` declares. The Python in `engine/python/btrc/` reads those files and knows no
language. btrcpy is this Python compiler. btrcc, the same compiler written in btrc in engine/btrc
(Step 17), comes later and must emit the same bytes.

Read this file before any change. The numbers are in `limits.toml`. This is the only rules file
here, so every harness reads the same thing. Don't add a CLAUDE.md or GEMINI.md: Claude Code
stops reading this file when a CLAUDE.md sits beside it.

## Rules

A line of Python must be the same for any language and any target. If it names a btrc keyword,
type or feature, or has any of the target's code in it, it is data and belongs in `spec/`.
`if word == "class"` in Python is wrong. A pattern in a `.btrd` file with `class` in it is right.

| Rule | What it means here | Checked by |
| --- | --- | --- |
| Declarative | A feature is one declaration: its pattern is the syntax, its parameter types are the type check, its body or template is what it becomes, its doc comment is the documentation. Python never handles a feature by name. | `words`, `unused`, `LanguageFiles` tests |
| Small | The Python stays inside its line limits however large the language gets. Code that doesn't fit means something general is missing. Never pack lines to fit. | `lines`, `file`, `width`, `packed` |
| Parallel | All work is jobs on the one scheduler: parse one file, check one declaration, compile one module. A job never reads another function's body. Only the link sees the whole program. | `Parallel` tests, `speedup` |
| Cached | A job's result depends only on what it read, and its cache key is the content of exactly that: no paths, times or environment. An edit reruns only the jobs that read what changed. The same source gives the same bytes on any machine with any number of jobs. | `Incremental`, `Cache`, `Parallel` tests |
| Fast | An edit costs the same however large the program is. The C compiler runs only for a module whose C changed. | `Scale` tests, `[speed]` |
| Many targets | C is one target. The GPU targets come the same way: Metal, Vulkan, Direct3D 12, WebGPU, CUDA. A target lives in `spec/targets/` (one main file plus optional companion files under `spec/targets/<target>/` listed in `limits.toml [target_text]`), and no other file has the target's code. The C is ISO C11 with no extensions, so gcc and MSVC take what clang takes. | `target_text`, `-pedantic-errors` |
| No native code | No hand-written C, C++, Objective-C, Java, JavaScript or shader source, here or in the runtime and standard library, which are btrc. A program can't write the target's code. What only the target can do is a function that the runtime package declares with `@native` and no code: the target's file has its code, and the number of them is a limit. | `native`, `target_text`, `supplied` |
| Truthful | Nothing is accepted and then ignored or miscompiled. What the compiler can't handle is an error that says so. If btrcpy accepts a program, the C compiler accepts its C. | `Errors` tests |
| Portable | The Python ports to btrc line for line: standard library only, no reflection. | `imports`, `reflection` |

The lower-case names are checks in `tests/test_limits.py`, against the limits in `limits.toml`.
`tests/benchmark.py` checks the ones under `[speed]`. The capitalised names are test classes in
`tests/test_build.py`, `tests/test_language.py` and `tests/test_language_files.py`. A part of the
language with many tests has a file of its own next to those, like `tests/test_optionals.py`. Each
`LanguageFiles` test adds a feature to a copy of the language by writing btrd only, and builds a
program that uses it.

## The compiler

Each phase is one file in `engine/python/btrc/`.

| Phase | File | What it does | What it reads from the language |
| --- | --- | --- | --- |
| Loader | reader.py, meta.py, loader.py, features.py | Reads the language's files into tables. Reports anything that `spec/schema.btrd` doesn't declare. | every file |
| Lexer | lexer.py | Source text to tokens. A list of annotations, `@(dsp, inline)`, gives the same tokens as `@dsp @inline`. | the symbols in the patterns, and `@list` |
| Parser | parser.py | Tokens to a syntax tree with one kind of node: a use of a feature, with what the program wrote for each of its parameters. | every pattern: declarations, statements, expressions, types |
| Symbol table | symbol_table.py, derived.py, interface.py, fields.py, synthesized.py, annotations.py, layout.py | What each name refers to. What a type gets from the values in it (`@derives`), and whether it can be a key, is in derived.py. The members that a type has without declaring them are made in synthesized.py. Each declaration's interface and the names it uses from other declarations are found in interface.py (after lowering.py expands structural reducible features at parse time); the signatures of those names are part of its check's cache key. fields.py finds the private fields that only constructors assign, which never change once the object is made. annotations.py looks up the annotations that a program declares (`annotation @network;`, `@effect(forbids = [@network]) annotation @audioSafe;`) where a module names them, and puts the effects that they stand for in the interface, so effects.py checks them as it checks the language's own. A member is looked up in a type, then in the types it extends, then in the ones those implement. layout.py computes value-type field layouts, value-cycle checking, static-initializer checking, and recursive value-lvalue roots. | what each feature declares, the scopes it opens, and what a type extends and implements |
| Types | types.py, inference.py, members.py, flow_analysis.py, closures.py | Overload resolution, member and operator dispatch, type inference, flow narrowing, and first-class callables, among them the lambda that an argument of a `@lazy` parameter becomes: picks the feature or function that each use means, gives every expression a type, resolves deferred lambdas and function values, and puts an expression inside a coercion feature where its type converts to the one expected. | parameter types, type parameters and their categories, the generic types, each number type's range, the coercion features, `@callable` and `@synthesized(cell)` features, which features are tests and where each feature's code runs |
| Lowering | lowering.py | Parses reducible bodies once at load time (rejecting cycles in structural reducible features) and replaces each expression or statement reducible use with its body, until only irreducible features are left. An expression that a body reads more than once is still evaluated once: it goes into a variable first. | reducible bodies, the feature that keeps a value in a variable for a statement |
| Rules | rules.py, captures.py, ownership.py, closes.py, exclusive.py, groups.py, inequalities.py, intervals.py, changes.py, bounds.py, loop_ends.py, workgroups.py, passed.py, effects.py | The checks that need a whole declaration or cross-module effect graph. Every path of a function returns a value. A constructor sets every field that has no initial value, after the constructor of the parent class has run. A value type does not contain itself by value. An exhaustive branch handles every variant or value without duplicates or unreachable defaults. A `@handles` statement has a handler or cleanup and no duplicate or shadowed handlers. A class replaces only a method that can be replaced, with matching parameters, result, access, `@closes`, `@range`, and effect guarantees, and has code for every virtual function unless it is abstract. captures.py finds what each closure captures, which captures live in a cell and which are weak (`@weak(x)`), and refuses a closure that is kept by an object that it keeps, where one function shows it; ownership.py checks `@weak` typing, cycle-edge reachability (including private fields on parent classes), borrowed non-reassigned RC locals, and non-escaping value-to-interface box devirtualization; closes.py tracks `@closes` resource obligations; groups.py tracks which variables can reach the same object, refuses a write while another thread uses its memory and requires `@exclusive` if an `@send` function stores a caller’s range in an object. read_only.py checks that a conversion to an interface preserves the restrictions on borrowed results; exclusive.py refuses a use of an object after it was handed over (`@exclusive`) or after its guard has ended; inequalities.py keeps what is known at one place in a function as sums of variables that are at most 0; changes.py says which fields a piece of code can change and whether it runs other code, which ends what is known; intervals.py and bounds.py validate `@range`/`@proven`, devirtualize `@inline` concrete calls, prove bounds and non-zero divisors to rewrite `@proven` fast paths, and remove statically dead branches; loop_ends.py finds which loops end, for a rule such as `@realtime` that forbids the others; workgroups.py keeps a wait for a GPU's workgroup, and memory that it shares, where every thread comes (`@workgroup`), and on the CPU moves what a thread keeps over a wait into the workgroup's memory; effects.py checks `@contract` conditions and summarizes direct/transitive `@effect` and `@forbids` across modules via BFS; passed.py says for each call which class of object it gives as an interface, so that only the methods of that class count. The same facts give a class its virtual table, which this phase adds to the class's declaration as nodes of the `@synthesized(virtualTable)` features. | annotations on irreducible features |
| Code generator | templates.py, code_generator.py, unwind.py, loop_reads.py, closure_emit.py, ownership.py, embedded.py | A checked declaration to the target's code, by filling the target's templates, which templates.py reads once. An irreducible feature can have one template for some types and one for the rest. A generic type's template is filled once for each instance. A call of a function that the target supplies is filled from that function's template. It retains a reference-counted object where a feature keeps it, and releases it where its variable ends. unwind.py emits structured error unwinding, throwing-call hoisting, `@handles` cleanup dispatch, and `@contract` checks from the target's named templates; closure_emit.py emits hoisted closures, function-value thunks, and mutable capture cells from `@callable` and `@synthesized(cell)` templates; ownership.py fills `@weak` load/store/release templates and filters release-free `@inline` effect hooks; For a target with a `@format`, embedded.py gives the text to `tools/shader-writer`, which writes the files. For `@format(words)` (used by `spirv`) it lowers control flow and writes one file. For `@format(bitstream)` (used by `dxil`) and `@format(text)` (used by `ptx`) it writes every call in place, makes scalars of vectors, matrices and structs, and writes a file for each entry point, of bits or of lines; what an entry point can't do there, such as a function that calls itself, is `E0143`. | the target's file, which values a feature keeps, where a block, loop, or handler exits |
| Build | build.py, run.py, queries.py, scheduler.py, store.py, installed.py, toolchain.py, embedded.py | Queries over a saved graph, a content-addressed cache, one scheduler (`probe`, `bind`, `parse`, `check`, `compile`, `link`), and the C compiler and linker. jobs.py, stages.py and program.py run the phases on it as jobs and queries, supporting target-defined build profiles (`default`, `debug`, `release`, `live`, `patch`) and relative `#line` directives. A generic function is generated once for each set of types that the program uses it with, and a method of a generic class for the sets that a call can reach it with: directly, through the parent class, or through an interface. The first check of a package begins with the graph of a check of the standard library, if a store has one: installed.py writes it, and an installed btrc has it beside its tools. Its parts stay in that file, and the package's own graph names those that it didn't change. | nothing |
| Bindings | conventions.py, bind_headers.py, bind_gen.py | Declarative SDK binding generator. The engine loads inherited convention families (`spec/conventions/` plus package-local `.btrd` files) and `@surface` templates (`spec/language/bindings.btrd`, `spec/language/callbacks.btrd`), picks the platform modules and binding entries of the target (`module` with `file` gives one module a file per system), makes a binding of another package for the first module that imports it (bind_gen.py), and has the C compiler of the build find the headers and expand their macros (bind_headers.py). All else is in btrc. `tools/binder` gets the text of the headers, the convention, the entry of the manifest and the language in one request, in a cached `bind` stage, and answers with the module. It reads C, Objective-C and SAL (Reader.btrc, Grammar.btrc), sorts each parameter and result into the role that the manifest, the headers and the convention give it, with `E0144` for a pointer that none of them explains (Classifier.btrc, Matching.btrc, Handles.btrc, Arguments.btrc, Values.btrc), gives memory that C hands out its length (Memory.btrc), makes classes and views of C's structs (Structs.btrc, StructText.btrc), callbacks, blocks, Objective-C delegates and COM objects (Closures.btrc), refuses what is newer than the oldest system of the target, unless its entry says `newer = true` (Rules.btrc), writes the text from the templates, with `@extern` features that only such modules can have (`E0123`), and puts checks into the module's C file that make it agree with what was read (Checks.btrc). `tools/declaration-readers` reads JVM `.class`/`.jar` binaries, Web IDL and the metadata of the Windows Runtime; the binder gets its answer in place of headers, a part for each kind of declaration with a line for each name. | `spec/conventions/`, `@surface` templates |
| Packages and libraries | manifest.py, packages.py, libraries.py, declarations.py | manifest.py checks a btrc.toml and a btrc.lock against `spec/manifest.toml`, which describes every table and key: anything else is an error (`E0144`, `E0145`) with its line. packages.py finds the packages that a package uses, in folders, in btrc's own stdlib or in git repositories, and keeps those from a repository in the store under the hash of their files. What it needs git for, and what `add` and `update` write into a btrc.toml, is in `tools/packages`. libraries.py links a program with the libraries that its packages name, compiles a package's C sources, and builds a package as a static or shared library with a C header (`--as`), which has the functions that are marked with `@exported`. declarations.py is `btrc-build bind`: it reads the headers, and `tools/declarations` writes the declarations that a binding uses into a file of the package, so that a build needs no header. | `@flags` of a target, `[kinds]` of the manifest |
| Tools | tools.py | Some parts of btrc are btrc programs, the packages in `tools/`. `tool(store, name)` gives the path of one, built for this computer when something first needs it and kept in the store. An installed btrc has them already, because `flake.nix` builds them, and a checkout never does. `ask(store, name, *parts)` is a request to one that stays open for all requests of a build, as `tools/shader-writer`, `tools/declaration-readers`, `tools/packages` and `tools/declarations` do; its side is `answerRequests` in `tools/tool-requests`. `BTRC_TOOL_STORE` names one store for the tools of all builds, which test suites set. A tool can need another one while it's built, as one with Library.System needs `tools/binder`, which reads its headers and writes its modules, but none that waits for it. So `tools/binder` uses only `stdlib/Core` and `tools/tool-requests`, which has the finished module of its own binding (`*.binding`), and no tool uses a package from a repository. |
| Tooling | recovery.py, ide.py, formatter.py, live.py, cli.py | Grammar-driven error-recovering parser (recovery.py), what an editor asks about texts that aren't saved, answered from the build's queries, a line of JSON each (ide.py; the language server that asks is `tools/btrc-editor`, in btrc), pattern-driven comment-preserving formatter (formatter.py backed by `tools/formatter`), Markdown doc generator and doc-sample runner (`tools/btrc-docs`), parallel test runner (`tools/btrc-test`), dev/bundle CLI (`tools/btrc-dev`), NixOS/VM test kit (`tools/testkit` and `nix/lib/`), target-driven live function hot-reload (live.py), and the `btrc-build` CLI (cli.py: `build`, `run`, `check`, `test`, `add`, `update`, `fmt`, `docs`, `docs-test`, `bind`, `queries`, `watch`, `bundle`, `debug`, `live`, `lsp`). | grammar patterns, `@entry`, target profiles |

The language is btrd files under `spec/language/`: `spec/language/btrc.btrd`, `spec/language/literals.btrd`,
`spec/language/operators.btrd`, `spec/language/properties.btrd`, `spec/language/tuples.btrd`, `spec/language/enums.btrd`,
`spec/language/errors.btrd`, `spec/language/effects.btrd`, `spec/language/functions.btrd`, `spec/language/ownership.btrd`,
`spec/language/concurrency.btrd`, `spec/language/bounds.btrd`, `spec/language/vectors.btrd`, `spec/language/gpu.btrd`, `spec/language/structs.btrd`, `spec/language/c_structs.btrd`, `spec/language/bindings.btrd`, `spec/language/callbacks.btrd`, `spec/language/conventions.btrd`, `spec/language/tests.btrd`, `spec/language/types.btrd`, and `spec/language/value_text.btrd` declare btrc: its nodes, its types
and its features. Foreign SDK binding conventions live in `spec/conventions/c.btrd`, `spec/conventions/posix.btrd`, `spec/conventions/apple.btrd`, `spec/conventions/windows.btrd`, `spec/conventions/winrt.btrd`, `spec/conventions/qt.btrd`, `spec/conventions/android.btrd`, and `spec/conventions/web.btrd`. An irreducible feature has a template in `spec/targets/c.btrd` (or its companion files `spec/targets/c/classes.btrd`, `spec/targets/c/runtime.btrd`, `spec/targets/c/shaders.btrd`, `spec/targets/c/structs.btrd`, `spec/targets/c/values.btrd`, `spec/targets/c/vectors.btrd`, and `spec/targets/c/bindings.btrd`), the default C target, extended by the seven OS target overlays (`spec/targets/macos.btrd`, `spec/targets/ios.btrd`, `spec/targets/ipados.btrd`, `spec/targets/linux.btrd`, `spec/targets/windows.btrd`, `spec/targets/android.btrd`, `spec/targets/web.btrd`), or in one of the `@partial` GPU targets (`spec/targets/gpu_clike.btrd`, `spec/targets/metal.btrd`, `spec/targets/wgsl.btrd`, `spec/targets/ptx.btrd`, `spec/targets/spirv.btrd`, `spec/targets/dxil.btrd`). Shared platform interop and standard library packages in safe btrc (with zero hand-written native source files) live under `stdlib/`: `stdlib/Core` (the runtime prelude plus opt-in `Collections`, `Pools`, `Bytes`, `Text`, `Data`, `Time`, `Math`, `Compression`, and `Reactive` subsystems), `stdlib/Commands`, `stdlib/Geometry`, `stdlib/Fonts`, `stdlib/Interop/` (`stdlib/Interop/Posix`, `stdlib/Interop/Apple`, `stdlib/Interop/Windows`, `stdlib/Interop/WindowsRuntime`, `stdlib/Interop/Qt`, `stdlib/Interop/Android`, `stdlib/Interop/Web`), `stdlib/System`, `stdlib/Net`, `stdlib/Crypto`, `stdlib/Scripting`, `stdlib/GPU`, `stdlib/Audio`, `stdlib/Image`, `stdlib/ML`, `stdlib/Hardware`, `stdlib/Game`, `stdlib/UI`, `stdlib/Testing`, and `stdlib/Testing/UI` (with the pure-btrc driver CLI in `tools/btrc-drive`). Nix package and VM test helpers live under `nix/lib/` (`nix/lib/build-package.nix`, `nix/lib/with-testkit.nix`, `nix/lib/vm-test.nix`). Editors use `tools/btrc-editor`: it speaks LSP with them, and packs the VS Code extension. A reducible feature has
a body written in btrc, which lowering puts in its place.

`spec/schema.btrd` declares everything those files can use: each annotation and each built-in
node, with a doc comment that says what it means. A language file that uses anything
else is an error.

A package is a folder with a btrc.toml and `.btrc` files, like `tests/corpus/Hello`. Each file
is a module. The `[package]` of its btrc.toml has the package's `name`, and in `stdlib` the names of
the packages that come with btrc and that it uses. Its `[dependencies]` have each other package, with
the `path` of its folder, as in `tests/corpus/Gallery`, or with the `git` address of its repository and
a `version`, which is a tag or a whole commit. A module imports from its own package and from the packages
that its package names there. A folder inside a package with a btrc.toml of its own is another package. A build reads the package's modules and the modules those import. A
module is named by its package, its folders and its file, and each of those is a name of the
language. A module can't declare the name of a module inside it.

The first build fetches a package from a repository and writes a btrc.lock with its commit and the hash of its
files; the lock belongs in the repository of the package that is built, and only that one counts.
After that a build needs no network. A program has one version of each package, so two packages that
want different ones are an error that names both. A package from a repository is untrusted: git only
brings its objects, nothing of it runs in a build, and its hash is checked before a file is written.
`btrc-build add` writes a dependency into the btrc.toml, and `btrc-build update` gives it another version.

A package's btrc.toml names the libraries that it needs. A program opens a library with `load` when it
runs and can ask whether the system has it; it is linked with the other kinds. The standard library
links only what every version of the system has, and opens the rest.
`spec/manifest.toml` describes every table and key.

A package with `prelude = true`, as `stdlib/Core` has, needs no `import`: every module of a
package that depends on it has imported all of its top-level modules (subfolders remain opt-in).

`stdlib/Core` is the standard library's runtime package. It has
`native = true` too, so its modules can declare a function with no code, for the target to supply:
`@native static T read<T>(Address<T> start, i64 index);`. The function's code is a `native`
template in the target's file, under the function's full name: its module, its class, then its
own name. A call is written with that template. Only such a package can name `Address<T>`. Every
other package reaches memory through its classes.

## Changing things

### Add a feature

1. Write the btrc a user would write and what it prints. Put the sample in the feature's doc
   comment, and the program with its output in `tests/test_language.py`, or in the file for its
   part of the language.
2. If plainer btrc can say it, it is a `@reducible` in `spec/language/btrc.btrd`. If only the target
   can say it, it is an `@irreducible` feature there, with its template in `spec/targets/c.btrd`. Where the
   target's code differs by type, the feature has a template with `@when` for those types and one
   for the rest. A helper function the code needs is a named value of the template, and code that
   many templates share is a `helper` declaration in the target's file. Either way it needs no
   Python.
3. Test what each misuse reports. The message says where and what.
4. If no declaration can express it, the compiler is missing something general. Stop: that is the
   owner's call.

### Fix a bug

1. Add the smallest program that shows it to `tests/test_known_bugs.py`, marked
   `expectedFailure`, and commit that before you fix anything.
2. Fix the layer that is wrong: the declaration if the data is wrong, the Python if the Python
   is. Fix it for every input of that kind, never for the one name in the report.
3. Find the same mistake elsewhere and fix it in the same commit. Then move the test to
   `tests/test_language.py`, `tests/test_build.py` or a file next to them, without the mark.

### Make it faster

1. Measure first, with the speed command below.
2. Try in this order: skip the work, do it once, do it on a worker, do less for each item.
   Tune code last.
3. Measure again the same way. Both tables, the machine and its load go in the commit message.
4. Lower the limit in `[speed]` to what you measured plus a tenth.

### Change the Python

Only to move a special case into data, to fix something for every input, or for something the
owner approved. Say what is needed without naming a btrc feature: "a pattern needs a part that a
program can leave out", not "the parser needs generic classes". Never branch on a name.

### Add a function that the target supplies

Only for what btrc can't say: memory, the operating system, the hardware. Everything else in the
runtime package is btrc.

1. Declare it in a module of the runtime package with `@native`, no body and a doc comment. Leave
   out `public`: the package's own classes call it, and programs use those.
2. Add its code to the target's file as a `native` template with `@emit`, under the function's
   full name. A slot is one of the function's parameters or type parameters. What a call is has
   a reference of its own, so a template that reads an object retains it, as the one for `read`
   does.
3. `supplied` in `limits.toml` counts these functions. Raising it is the owner's call.
4. Test it through the class that uses it, in `tests/test_native.py`.

### Make up a name in a template

A name that a template makes up ends with the target's separator, as `{name}__release__` and
`btrc__allocate__` do in `spec/targets/c.btrd`. No name of a program can end that way, so the name
is never one that a program declared.

### Add a target

One file (plus optional companion files under `spec/targets/<target>/`) listed under `[target_text]` in `limits.toml`. An OS target extends a base target with `@extends`, overrides only its flags (`@flags(..., stage = link)` for linker flags), probe guard, and OS-specific helpers, says in `@probe(..., compiler = ...)` who has a C compiler for it and what to set, respects `BTRC_CC`, and cross-emits cleanly when no native toolchain for that target is present. Select a target with `--target <name>` (or `target="<name>"` in `build()`); without it a build is for the computer that it runs on: the target whose `@default(system = ...)` has the name of its system, and else the one with a plain `@default`, which is `c`. A target that covers a subset of the language marks `@partial` so missing features or types report `E0143` instead of failing at load time, a binary target declares `@format(words)` or `@format(bitstream)`, and one that is written as the lines of an assembly language `@format(text)`. If a target needs
Python that knows it, the code generator is missing something general. Stop: that is the owner's
call.

### Add an annotation or a built-in node

The owner's call. Once approved, declare it in `spec/schema.btrd`, or in `spec/schema/targets.btrd` if it goes in a target's file, with its doc comment, say in `spec/schema/features.toml` which features it is for, use it
in `spec/`, and test it in `tests/test_language_files.py`, in the same commit: what it does, and
what each misuse reports.

## What to work on

Run `nix develop -c python3 -B tests/test_limits.py` to see every limit against today's code.
Then, in this order:

1. A failing test, or a check that is over its limit.
2. The bugs in `tests/test_known_bugs.py`.
3. Fenced doc samples checked via `btrc-build docs-test` / `btrc-build test` remain green across spec and packages.
4. New btrc features, in the order the owner gives.

The plan, the status, the open work and the agreed language are in one file outside this repo,
`~/Projects/btr-apps/btrc-next-design/plan.md`. Read its Part 1 before you start, search the rest for your topic,
and update it before you stop. Never edit its Part 5, the agreed language. The file `../btrc-next-design/soul.md` says what the work is for.
Write no other .md file for a plan, status, review, brief or handoff, here or anywhere else.

## The owner's calls

The shared rules say to decide without asking. In this repo, stop and ask before any of these:

- raising a limit in `limits.toml`, or deleting or weakening a test;
- adding an annotation, a built-in node or a form of pattern. Show the btrd an
  author would write with it;
- what a btrc feature looks like or means, when the owner hasn't said;
- adding an import, a dependency, or a file that isn't Python, btrc, btrd or Nix.

## Words

Code, comments, messages, replies and commit messages use the words in this file and in
`spec/schema.btrd`: lexer, parser, symbol table, types, rules, lowering, code generator;
feature, irreducible feature, reducible feature, pattern, parameter, node, category, target, template;
overload, precedence, literal, coercion, widening, narrowing, flow analysis;
declaration, a declaration's interface, job, cache, limit; constructor, destructor, method, field, reference
counted, retain, release, weak, cycle collector, closes, borrowed; class, interface, abstract class, parent class, inherit, extend, implement, override,
virtual function, virtual table, subtype; enum, variant, underlying type, spare value, tuple, binding, discard,
exhaustive switch; effect, contract, precondition, postcondition, handler; callable, closure, lambda, capture, capture cell, send, atomic, task, range, proven; generic function, generic class, generic type, variadic type parameter, type parameter, type argument, instance, optional, entry
point, package, prelude, a function that the target supplies. A test narrows a variable, and a program narrows a number when it writes `i32(count)`. If
something has a name in C, Swift or Go, use that name. Never coin a word, and that goes for the name of a function, a file or an
annotation too. Explain with btrc code.

## Done means

- `nix flake check` passes. It runs every test, the limits included.
- If Python changed, the speed command passes, and its table is in the commit message.
- This file still describes the repo. A commit that changes how things work changes this file.
- One small commit on `main`, with a clean tree. Never push upstream without the owner's explicit request.

## Commands

Nix supplies everything, pinned to the same nixpkgs as btrc. Start your session in this folder,
so your harness loads this file.

- All tests: `nix flake check`. While working: `nix develop -c python3 -B -m unittest discover -s tests`.
- What one check found: `nix develop -c python3 -B tests/test_limits.py words`.
- Speed, with nothing else running: `~/.cache/btrc/tools/withlock.sh bench nix develop -c python3 tests/benchmark.py --limits`.
- Build and run a package: `nix run . -- run tests/corpus/Hello --trace`, or `nix run .#btrc-build -- check tests/corpus/Hello`.
