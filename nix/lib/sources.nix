# Include the entry point, exported modules, providers, native bindings and
# their relative imports. A typed native import needs both its C header and the
# description in btrc.headers when the build has no native header reader.
{ lib }: root: entry:
let
  manifest = builtins.fromTOML (builtins.readFile (root + "/btrc.toml"));
  # The compiler selects a provider for the target after source filtering.
  named = (manifest.package.exports or [ ])
    ++ map (provider: provider.implementation) (manifest.package.providers or [ ])
    ++ map (binding: binding.module) (manifest.native.bindings or [ ]);
  module = name: root + "/${lib.replaceStrings [ "." ] [ "/" ] name}.btrc";
  imported = file: lib.concatMap (line:
    let found = builtins.match "import (\\.[^ ;]+\\.btrc).*" line;
    in lib.optional (found != null) (dirOf file + "/${builtins.head found}"))
    (lib.splitString "\n" (builtins.readFile file));
  item = file: { key = toString file; inherit file; };
  reached = builtins.genericClosure {
    startSet = map item ([ (root + "/${entry}") ] ++ map module named);
    operator = from: map item (imported from.file);
  };
in lib.fileset.unions (map (found: found.file) reached
  ++ [ (lib.fileset.fileFilter (file:
    file.hasExt "h" || builtins.elem file.name [ "btrc.toml" "btrc.lock" "btrc.headers" ]
  ) root) ])
