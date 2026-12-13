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
