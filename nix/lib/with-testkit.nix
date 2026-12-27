# A source tree with the btrc-next Testkit package in it:
# `lib.withTestkit pkgs { name ? "source"; src; at ? "testkit"; }`.
#
# Copies `src` and places `tools/testkit` at `at` (relative to the root).
# A tree with no `btrc.toml` at its root receives a btrc-next manifest
# declaring `Testkit = { path = "${at}" }` so files below it can write
# `import Testkit.Check;`, `import Testkit.Lab;`, etc.
{ pkgs }:
{ name ? "source", src, at ? "testkit" }:
let
  manifest = pkgs.writeText "btrc.toml" ''
    [package]
    name = "TestkitConsumer"
    stdlib = ["Library.Core", "Library.Crypto", "Library.Image", "Library.Net", "Library.System"]

    [dependencies]
    Testkit = { path = "${at}" }
  '';
in pkgs.runCommand "${name}-with-testkit" { } ''
  mkdir -p "$out"
  cp -r ${src}/. "$out/"
  chmod -R u+w "$out"
  mkdir -p "$(dirname "$out/${at}")"
  cp -r ${../../tools/testkit} "$out/${at}"
  test -e "$out/btrc.toml" || cp ${manifest} "$out/btrc.toml"
''
