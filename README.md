# btrc

btrc is a programming language that compiles to strict C11 (and WebAssembly) and
ships native apps on macOS, iOS, iPadOS, Windows, Android, Linux and the web. It
has ARC memory management without GC pauses, `@gpu` shaders that emit Metal,
Vulkan, CUDA and WebGPU, direct C/C++/Objective-C/Java/COM header bindings, and a
standard library with no third-party native dependencies.

Source: https://github.com/btr-apps/btrc

## Layout

- `src/language/`: the grammar, AST and ABI specs both compilers are generated from
- `src/compiler/`: the Python reference compiler (`btrcpy`) and the self-hosted one (`btrcc`)
- `src/runtime/`, `src/stdlib/`: the C runtime and the standard library
- `src/tools/`: `btrc-build`, `btrc-format`, `btrcdoc`, the LSP, debugger, VS Code extension and `btrc-drive`
- `tests/`: unit suites, the language corpus, native and target tests, benchmarks

## Build and run

```bash
git clone https://github.com/btr-apps/btrc.git
cd btrc
nix develop
nix build .#btrc            # btrcpy, btrcc, btrc-build, btrc-format, btrcdoc
python3 -m src.compiler.python.main tests/corpus/basics/Hello.btrc -o hello.c
cc -std=c11 hello.c -o hello -lm -lpthread && ./hello
```

Projects are built with `btrc-build`, driven by their `btrc.toml`.

## Test

```bash
python3 -m pytest -c src/compiler/python/pyproject.toml --rootdir=. tests/
```

Documentation is generated from the `///` comments in the source with `btrcdoc`.

## License

MIT. See [LICENSE](LICENSE).
