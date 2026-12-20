# btrc-next

The btrc compiler, built as a compiler of compilers. Python holds a few generic mechanisms. A
language and its targets are data: btrd files, written in the words `compiler/meta.btrd` declares.
btrc's are in `language/`. btrcpy is the Python engine. btrcc, the same engine written in btrc,
comes later and must emit the same bytes.

Read this file before any change. The numbers are in `rails.toml`. This is the only rules file
here, so every harness reads the same thing. Don't add a CLAUDE.md or GEMINI.md: Claude Code
stops reading this file when a CLAUDE.md sits beside it.

## The law

A line of Python must be the same for any language and any target. If it names a btrc keyword,
type or feature, or anything a target spells, it is data and belongs in `language/`.
`if word == "class"` in Python is wrong. A pattern in a `.btrd` file that spells `class` is right.

| Rule | What it means here | Checked by |
| --- | --- | --- |
| Declarative | A feature is one declaration: its pattern is the syntax, its parameter types are the type check, its body or template is what it becomes, its doc comment is the documentation. Python never handles a feature by name. | `words`, `vocabulary`, `DataAlone` tests |
| Small | The engine stays inside its line limits however large the language gets. Code that doesn't fit means a mechanism is missing. Never pack lines to fit. | `lines`, `file`, `width`, `packed` |
| Parallel | All work is jobs on the one scheduler: parse one file, check one declaration, emit and compile one module. A job never reads another function's body. Only the link sees the whole program. | `Parallel` tests, `speedup` |
| Cached | A job's result depends only on what it read, and its key is the content of exactly that: no paths, times or environment. An edit reruns only the jobs that read what changed. The same source gives the same bytes on any machine at any job count. | `Incremental`, `Cache`, `Parallel` tests |
| Fast | An edit costs the same however large the program is. The target's compiler runs only for a module whose output changed. | `Scale` tests, `[speed]` |
| Many targets | C is one target. The GPU targets come the same way: Metal, Vulkan, Direct3D 12, WebGPU, CUDA. A target is one file, and nothing outside a target file spells target text. The C is ISO C11 with no extensions, so gcc and MSVC take what clang takes. | `target_text`, `-pedantic-errors` |
| No native code | No hand-written C, C++, Objective-C, Java, JavaScript or shader source, here or in the runtime and stdlib, which are btrc. A program can't write target text. | `native`, `target_text` |
| Truthful | Nothing is accepted and then ignored or miscompiled. What the engine can't handle is an error that says so. If btrcpy accepts a program, the target's compiler accepts the output. | `Errors` tests |
| Portable | The Python ports to btrc line for line: standard library only, no reflection. | `imports`, `reflection` |

The lower-case names are rails in `rails.toml`. `tests/test_rails.py` enforces them, and
`tests/benchmark.py` the ones under `[speed]`. The capitalised names are test classes in
`tests/test_build.py` and `tests/test_tally.py`.

The law has a test of its own: a second language. Tally is only data, in `tests/tally/language/`,
and `tests/test_tally.py` builds its programs with the same Python that builds btrc. Whatever the
engine can do, Tally uses: the rail `vocabulary` counts the words of `compiler/meta.btrd` that it
doesn't. So a change that only btrc could use has nowhere to go.

## The mechanisms

The engine is these and nothing else. Each is one file in `compiler/python/btrc/`, reads a
language's btrd files, and knows nothing more about any language.

| Mechanism | File | What it does | What it reads |
| --- | --- | --- | --- |
| Loader | loader.py | Reads the language files into tables. Refuses anything it doesn't understand. | every file |
| Lexer | lexer.py | Text to tokens. | the symbols the patterns spell |
| Parser | parser.py | Tokens to a tree with one kind of node: a feature, and what fills its holes. | every pattern: declarations, statements, expressions |
| Symbol table | symbol_table.py | Finds what each name means. The names a unit may need from other units are listed when it is parsed, and what they mean is part of its check's cache key. | what each feature declares, and the scopes it opens |
| Types | types.py | Picks the feature or function a use means, and gives every expression a type. | signatures, constraints, what each type says about itself |
| Lowering | lowering.py | Replaces each shorthand with its body until only core features are left. | shorthand bodies |
| Rules | rules.py | Facts about a whole function. Today: which paths return. To come: who owns each object and where its count changes, what a call can do. | facts declared on core features |
| Code generator | code_generator.py | Core features to target text. | the target's file |
| Build | build.py, run.py, queries.py, scheduler.py, store.py, toolchain.py | Queries over a saved graph, a store keyed by content, one scheduler, the toolchain runner. jobs.py and stages.py put the mechanisms on it as jobs and queries. | nothing: it knows jobs and keys |

`compiler/meta.btrd` is the list of everything a mechanism reads: each annotation and each kind
of hole, with a doc comment that says what it means. A language file that uses any other word is
refused.

The mechanisms build Tally today. btrc itself still builds with the language half they replace,
which is older than this shape: the files in `compiler/python/btrc/old/`, with their queries in
`compiler/python/btrc/pipeline.py` and `compiler/python/btrc/units.py`. Nothing new goes into any
of them: they may shrink or be deleted, never grow, and the rail `old` holds the folder's size.
`compiler/python/btrc/build.py` picks the half by the language folder: one laid out the old way,
with a `language/core.btrd`, builds with the old half. The build half stays: `[debt]` in
`rails.toml` counts what it still owes, and that only goes down.

## Changing things

### Add a feature

1. Write the btrc a user would write and what it prints. Put the sample in the feature's doc
   comment, and the program with its output in `tests/corpus/` and `tests/test_build.py`.
2. If plainer btrc can say it, it is a `@shorthand` in `language/features/`. If only the target
   can say it, it is a `@core` feature in `language/core.btrd`. Either way it needs no Python.
3. Test what each misuse reports. The message names the place and the problem.
4. If no declaration can express it, a mechanism is missing. Stop: that is the owner's call.

### Fix a bug

1. Add the smallest program that shows it to `tests/test_known_bugs.py`, marked
   `expectedFailure`, and commit that before you fix anything.
2. Fix the layer that is wrong: the declaration if the data is wrong, the mechanism if the
   Python is. Fix it for every input of that kind, never for the one name in the report.
3. Find the same mistake elsewhere and fix it in the same commit. Then move the test to
   `tests/test_build.py` without the mark.

### Make it faster

1. Measure first, with the speed command below.
2. Try in this order: skip the work, do it once, do it on a worker, do less for each item.
   Tune code last.
3. Measure again the same way. Both tables, the machine and its load go in the commit message.
4. Lower the limit in `[speed]` to what you measured plus a tenth.

### Change a mechanism

Only to move a special case into data, to fix it for every input, or for something the owner
approved. Say what is needed without naming a btrc feature: "patterns need optional parts", not
"the parser needs classes". Never branch on a name.

### Add a target

One file in `language/`, added to `[target_text]` in `rails.toml`. If it needs Python that knows
the target, the code generator is missing something. Stop: that is the owner's call.

### Add to what a mechanism reads

A new annotation, kind of hole or form of pattern is the owner's call. Once approved, declare it
in `compiler/meta.btrd` with its doc comment, use it in Tally, and test it in
`tests/test_tally.py`, in the same commit: what it does, and what each misuse reports.

## What to work on

Run `nix develop -c python3 -B tests/test_rails.py` to see every rail against today's code.
Then, in this order:

1. A failing test or a broken rail.
2. The check that doesn't exist yet, for truthful: every sample in a doc comment compiles and runs.
3. The new language half. The mechanisms are written and build Tally. Now write btrc's own
   language files in the words of `compiler/meta.btrd`, until every test in
   `tests/test_build.py` passes on the new path and the C for `tests/corpus/Hello` and
   `tests/corpus/Objects` matches the old path byte for byte. Whatever btrc needs that the
   mechanisms can't read yet is the owner's call, one word at a time. Then one commit switches
   the build over and deletes `compiler/python/btrc/old/`,
   `compiler/python/btrc/pipeline.py` and `compiler/python/btrc/units.py`. The bugs in
   `tests/test_known_bugs.py` that a mechanism owns go with it.
4. A second target, written without touching Python.
5. New features, only once `[debt]` is empty.

## The owner's calls

The shared rules say to decide without asking. In this repo, stop and ask before any of these:

- raising a limit or a `[debt]` number in `rails.toml`, or deleting or weakening a test;
- adding a mechanism, or anything a mechanism reads: an annotation, a kind of hole, a form of
  pattern. Show the btrd an author would write with it;
- what a btrc feature looks like or means, when the owner hasn't said;
- adding an import, a dependency, or a file that isn't Python, btrc or Nix.

## Writing to the owner

Replies, questions, write-ups and commit messages use standard compiler terms: lexer, parser,
symbol table, types, rules, lowering, code generator; constructor, method, field, lvalue,
reference count, retain, release, generic function, constraint, entry point, backend. If a thing
has a name in C, Swift or Go, use that name. Never coin a word, and that goes for a name you
propose for an annotation too. Explain with btrc code, never with Tally.

This file and the btrd files use a few words of their own. Don't hand them to the owner:

| Here | Say |
| --- | --- |
| mechanism | the compiler's Python, or the phase by its name |
| sort | a kind of syntax: a declaration, a statement, an expression |
| hole | a parameter of a feature |
| pattern | a feature's syntax |
| unit | one top-level declaration, which is checked by itself |
| rail, debt | a limit, and how far today's code is past it |
| the old half, the old path | the hand-written compiler in `compiler/python/btrc/old` |
| the new half, the new mechanisms | the data-driven compiler |

## Done means

- `nix flake check` passes. It runs every test, the rails included.
- If Python changed, the speed command passes, and its table is in the commit message.
- Debt you paid is lowered in `rails.toml` in the same commit.
- This file still describes the repo. A commit that changes how things work changes this file.
- One small commit on `main`, with a clean tree. This repo is local: never add a remote or push.

## Commands

Nix supplies everything, pinned to the same nixpkgs as btrc. Start your session in this folder,
so your harness loads this file.

- All tests: `nix flake check`. While working: `nix develop -c python3 -B -m unittest discover -s tests`.
- One rail's findings: `nix develop -c python3 -B tests/test_rails.py words`.
- Speed, with nothing else running: `~/.cache/btrc/tools/withlock.sh bench nix develop -c python3 tests/benchmark.py --rails`.
- Build and run a package: `nix run . -- run tests/corpus/Hello --trace`.
- The same for Tally: `nix run . -- run tests/tally/Sums --language tests/tally/language --trace`.
- Speed of the new mechanisms, on the same workload written in Tally: add `--tally` to the speed command.
