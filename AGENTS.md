# btrc

The btrc language: specs in `src/language/`, the Python reference compiler and the
self-hosted compiler in `src/compiler/`, runtime, stdlib, and tools in `src/tools/`.

- Shell: `nix develop`. Packages: `nix build .#btrc` (or `.#btrcc`, `.#btrc-build`).
- Tests: `python3 -m pytest -c src/compiler/python/pyproject.toml --rootdir=. tests/`.
  Fast loop: add `--fast --compilers=python` and limit to `tests/unit/`.
- Regenerate generated sources: `python3 -m src.compiler.codegen.main generate`. Never
  edit a generated file; change the spec or the generator.
- Both compilers change together, with matching diagnostics and byte-identical C.
- Generated C is strict C11. The stdlib links no third-party native library.

## Pointer safety

- P-1 is tracked in btr-apps/btrc#412. The compiler, stdlib, runtime and
  their providers must never declare or call `@unsafe`, even with `--unsafe`.
  Keep only the smallest necessary bootstrap, hardware or platform primitives
  outside btrc. Document why each one cannot be expressed in safe btrc.
- All app implementation, tests and tools must use safe btrc. No native
  bindings, foreign source, raw pointers or `@unsafe`. Move missing capabilities
  into the SDK. Build the complete dependency graph without `--unsafe`.
- Use `Span<const T>` for borrowed input and `Span<T>` for writable buffers.
  Derive bounds from the owner. Keep the owner alive for the whole borrow and
  never keep a span across reset, resize or release.
- Only eligible external code can opt in to unsafe operations. Require both
  an explicit `--unsafe` flag and an `@unsafe` function or method. Keep the
  two compilers, imported interfaces and cache checks in sync.

## Machine rules

- Heavy work holds a lock in `~/.cache/btrc/locks/` (`gate`, `bench`, `linux-ci`,
  `guest`, `gui-capture`, `signing`, and the two-slot `btrcc-build` semaphore). Take one
  with `~/.cache/btrc/tools/withlock.sh <name> <cmd>`. The full suite and the
  bootstrap run alone; at most one agent build runs beside them.
- `origin` is GitHub. Gates run from a fresh clone under `~/.cache/btrc/`, never from a
  Google Drive checkout. Stop if free disk drops below 80 GB.
- CI jobs run locally through `.github/ci/btrci-job.sh` (jobs listed in
  `.github/ci/local.json`), each in a fresh clone of the commit.
- GUI tests and `btrc-drive` run apps with `BTRC_GUI_BACKGROUND=1` so windows never take
  focus; pass `--foreground` only when a human is watching.
- Reuse the shared podman machine as it is; never recreate, reset or resize it, and
  never disturb another project's VMs. Agents never change system settings.
- Benchmarks need every guest stopped and a workspace under
  `~/.cache/btrc/bench.noindex/`.
