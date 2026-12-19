# btrc-next

The btrc compiler, built as a compiler of compilers. Python holds a few generic mechanisms. The
language and every target are data in `language/`. btrcpy is the Python engine. btrcc, the same
engine written in btrc, comes later and must emit the same bytes.

Read this file before any change. The numbers are in `rails.toml`. This is the only rules file
here, so every harness reads the same thing. Don't add a CLAUDE.md or GEMINI.md: Claude Code
stops reading this file when a CLAUDE.md sits beside it.

## The law

A line of Python must be the same for any language and any target. If it names a btrc keyword,
type or feature, or anything a target spells, it is data and belongs in `language/`.
`if word == "class"` in Python is wrong. A pattern in a `.btrd` file that spells `class` is right.

| Rule | What it means here | Checked by |
| --- | --- | --- |
| Declarative | A feature is one declaration: its pattern is the syntax, its parameter types are the type check, its body or template is what it becomes, its doc comment is the documentation. Python never handles a feature by name. | `words` |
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
`tests/test_build.py`.

## The mechanisms

The engine is these and nothing else. Each reads `language/` and knows nothing more about btrc.

| Mechanism | What it does | What it reads |
| --- | --- | --- |
| Loader | Reads the language files into tables. Refuses anything it doesn't understand. | every file |
| Lexer | Text to tokens. | the symbols the patterns spell |
| Parser | Tokens to a tree with one kind of node: a feature, and what fills its holes. | every pattern: declarations, statements, expressions |
| Names | Finds what each name means. Records each lookup, which becomes the job's cache key. | what each feature declares, and the scopes it opens |
| Types | Picks the feature or function a use means, and gives every expression a type. | signatures, constraints, what each type says about itself |
| Lowering | Replaces each shorthand with its body until only core features are left. | shorthand bodies |
| Rules | Facts about a whole function: which paths return, who owns each object and where its count changes, what a call can do. | facts declared on core features |
| Emission | Core features to target text, and the commands that compile it. | the target's file |
| Build | Queries over a saved graph, a store keyed by content, one scheduler, the toolchain runner. | nothing: it knows jobs and keys |

Today's language half is older than this shape, so it is being replaced, not repaired. The old
files are in `compiler/python/btrc/old/`. Nothing new goes there: a file in it may shrink or be
deleted, never grow, and the rail `old` holds the folder's size. The mechanisms above are written
new, beside that folder, inside every limit from their first commit, so they add no debt. The
build half stays: `[debt]` in `rails.toml` counts what it still owes, and that only goes down.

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
the target, emission is missing something. Stop: that is the owner's call.

## What to work on

Run `nix develop -c python3 -B tests/test_rails.py` to see every rail against today's code.
Then, in this order:

1. A failing test or a broken rail.
2. The two checks that don't exist yet. For the law: a second, small language that is only data
   and builds with the same Python. For truthful: every sample in a doc comment compiles and runs.
3. The new language half. Write each mechanism as one new file and prove it on the small
   language from step 2. Then put btrc through them until every test in `tests/test_build.py`
   passes on the new path and the C for `tests/corpus/Hello` and `tests/corpus/Objects` matches
   the old path byte for byte. Then one commit switches the build over and deletes
   `compiler/python/btrc/old/`. The bugs in `tests/test_known_bugs.py` that a mechanism owns go
   with it.
4. A second target, written without touching Python.
5. New features, only once `[debt]` is empty.

## The owner's calls

The shared rules say to decide without asking. In this repo, stop and ask before any of these:

- raising a limit or a `[debt]` number in `rails.toml`, or deleting or weakening a test;
- adding a mechanism, or anything a mechanism reads: an annotation, a kind of hole, a form of
  pattern. Show the btrd an author would write with it;
- what a btrc feature looks like or means, when the owner hasn't said;
- adding an import, a dependency, or a file that isn't Python, btrc or Nix.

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
