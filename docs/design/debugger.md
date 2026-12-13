# Debugging btrc in VS Code

Set breakpoints, step through `.btrc` files and inspect variables in VS Code.

## How source locations reach LLDB

Both compilers emit C with `#line` directives under `--debug`. When the native
compiler builds that C with `-g`, its DWARF line table records the original
source filenames and lines. LLDB reads those locations directly.

```
foo.btrc ──btrcpy --debug──▶ foo.c (with #line directives) ──cc -g──▶ a.out
                                                                    │
                                              lldb (DWARF references foo.btrc)
                                                                    │
                              btrc DAP adapter ◀──DAP──▶ VSCode (breakpoints in foo.btrc)
```

### Statement locations

The lowerer records the source file, line and one-based column on each
statement marker. A lifted expression lambda uses its expression's location
for the implicit return. The emitter restores the enclosing location after
each block or switch case. This keeps the next case label and the code that
follows a nested block from inheriting the last statement inside it.
For a C-style `for` loop, each initializer declaration keeps its own location.
The loop header and closing brace use the position of the `for` keyword.

The C preprocessor advances the presumed line after each physical line.
When one statement expands to several C lines, the emitter repeats `#line`
as needed. It omits redundant directives and repeats a filename only when
the file changes.

C11 `#line` has no column operand. In debug builds the emitter starts a
mapped line at the statement's source column, up to column 256. Beyond
that limit it uses ordinary indentation to bound the extra output from
long single-line functions. The native compiler chooses which token to
record. A breakpoint can therefore point inside a lowered expression.
The first token's column alone cannot recover exact expression positions
in DWARF or CodeView.

### Generated code

For a top-level function, LLDB resolves a lookup by name to the declaration
in the `.btrc` file. The lowerer records that declaration separately from
the statement markers. Signatures without a declaration marker, unmapped
prologues and closing braces belong to the generated file.
The emitter records the indices of generated-file resets, then fills in
their line numbers after inserting the C prologue. Source strings and
filenames are never searched for placeholders.

For ordinary split output, each translation unit uses its own generated
C path. User statements keep their original source paths in whole,
split and module builds.

## Debug adapter

Run `python -m src.devex.debug` to serve the Debug Adapter Protocol over
standard input and output.

| package | owner |
|---|---|
| `protocol/adapter.py` | `BtrcDebugAdapter`, `ProcessEventLoop`, and client coordinates |
| `protocol/transport.py` | `DapReader` and `DapWriter` |
| `toolchain/build.py` | immutable `LaunchConfig`, `ProgramBuilder`, and `BuildArtifact` |
| `backend/lldb.py` | `LldbSession` manages targets, breakpoints, frames, variables and execution |
| `backend/values.py` | `BtrcValuePresenter` for strings, collections, and class fields |
| `runtime/bootstrap.py` | `LldbBootstrap`, including bounded LLDB discovery and re-exec |

The adapter supports conditional breakpoints, hit counts and logpoints with
`{expr}` interpolation. Use `stopOnEntry`, continue or step over, into and
out of calls. You can inspect threads, stack frames and scopes, expand
variables, evaluate expressions and read program output.

## Extension wiring

`package.json` contributes a `btrc` debugger and `breakpoints` for the language.
`ExtensionController` registers a `DebugLaunchResolver` as the
`DebugAdapterDescriptorFactory`. The adapter starts with `python3` and
locates an interpreter that can import LLDB. A `DebugConfigurationProvider`
detects the compiler. `ExtensionBundler` stages the adapter under
`build/devex/vscode` before writing `dist/btrc.vsix`.

## Start a session

Open a btrc project in VS Code with the extension installed. Open a
`.btrc` file, set breakpoints and press **F5**. The extension builds the
active file with debug information and starts the debugger.

To use LLDB directly, build the executable with the compiler's native link plan.

```sh
btrcpy foo.btrc --debug --emit-link-plan foo.plan.json -o foo.c
btrc-native-plan --plan foo.plan.json --generated-c foo.c --output foo --optimization 0 --debug-info
lldb ./foo
```

You need a C compiler and LLDB. The Xcode Command Line Tools include LLDB
on macOS. On Linux, use the `lldb` package.
