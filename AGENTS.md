# btrc-next

The btrc compiler, rebuilt so the language is data. `language/*.btrd` defines types and core features; `compiler/python` is the engine that reads them (btrcpy). The btrc engine (btrcc) comes later and must emit byte-identical C.

- Nix supplies everything, pinned in `flake.lock` to the same nixpkgs as btrc. The engine uses only Python 3.14's standard library.
- Tests: `nix flake check`, or `nix develop -c python3 -m unittest discover -s tests` while working.
- Build and run a package: `nix run . -- run tests/corpus/Hello --trace`.
- A unit of work never reads another function's body, and every unit's output depends only on its inputs. Keep both true: they're what make the build parallel and cacheable.
