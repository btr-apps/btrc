# A NixOS VM test whose scenario is a btrc-next program:
# `lib.vmTest pkgs { name; nodes; scenario; extraFiles ? []; settings ? {}; graphical ? false; root ? null; testkit ? "testkit"; }`.
#
# `scenario` may be either:
# - a btrc-next package directory containing `btrc.toml`, or
# - a `.btrc` entry file (optionally with `extraFiles` and `root`); if no
#   `btrc.toml` sits beside it, a manifest depending on `Testkit` and the
#   standard libraries is synthesized automatically.
{ pkgs, buildPackage, withTestkit }:
{ scenario, extraFiles ? [], settings ? {}, graphical ? false, root ? null, testkit ? "testkit", ... }@definition:
let
  inherit (pkgs) lib;
  testing = import (pkgs.path + "/nixos/lib/testing") { inherit lib; };
  evaluated = (testing.evalTest {
    imports = [ (removeAttrs definition [ "scenario" "extraFiles" "settings" "graphical" "root" "testkit" ]) ];
    hostPkgs = pkgs;
    node.pkgs = pkgs;
    testScript = "";
    skipLint = true;
    skipTypeCheck = true;
  }).config;
  descriptor = pkgs.writeText "vm-lab.json" (builtins.toJSON {
    settings = if builtins.isFunction settings then settings evaluated.nodes else settings;
    inherit (evaluated.driverConfiguration) vlans;
    vms = lib.mapAttrs (name: vm: vm // {
      headless = !lib.any (option: lib.hasPrefix "-display " option) evaluated.nodes.${name}.virtualisation.qemu.options;
    }) evaluated.driverConfiguration.vms;
  });
  isPackageDir = lib.pathIsDirectory scenario;
  manifestBeside = if isPackageDir then scenario + "/btrc.toml" else dirOf scenario + "/btrc.toml";
  hasManifestBeside = builtins.pathExists manifestBeside;
  files = [ scenario ] ++ extraFiles ++ lib.optional (!isPackageDir && hasManifestBeside) manifestBeside;
  directories = map (file: lib.splitString "/" (toString (if lib.pathIsDirectory file then file else dirOf file))) files;
  shared = lib.foldl' lib.lists.commonPrefix (builtins.head directories) (builtins.tail directories);
  base = if root != null then root else /. + lib.concatStringsSep "/" shared;
  stagedSrc =
    if isPackageDir && extraFiles == [] && root == null then
      scenario
    else
      lib.fileset.toSource { root = base; fileset = lib.fileset.unions files; };
  scenarioRelDir =
    if isPackageDir && extraFiles == [] && root == null then
      "."
    else
      let
        target = if isPackageDir then toString scenario else toString (dirOf scenario);
        rel = lib.removePrefix (toString base) target;
        trimmed = lib.removePrefix "/" rel;
      in if trimmed == "" then "." else trimmed;
  packageDir = if hasManifestBeside then scenarioRelDir else ".";
  program = buildPackage {
    name = "${evaluated.name}-scenario";
    src = withTestkit {
      name = "${evaluated.name}-scenario";
      src = stagedSrc;
      at = testkit;
    };
    package = packageDir;
    binName = "scenario";
  };
  runner = pkgs.writeShellApplication {
    name = "btrc-vm-test";
    runtimeInputs = [ pkgs.socat pkgs.vde2 pkgs.coreutils pkgs.bash ] ++ lib.optional graphical pkgs.tesseract;
    text = ''
      export out="$1"
      mkdir -p "$out"
      exec ${program}/bin/scenario ${descriptor} "$out"
    '';
  };
in pkgs.runCommand evaluated.name {
  nativeBuildInputs = [ pkgs.socat pkgs.vde2 pkgs.coreutils pkgs.bash ];
  requiredSystemFeatures = [ "kvm" ];
  passthru = { inherit descriptor program runner; nodes = evaluated.nodes; };
} ''
  mkdir -p "$out"
  ${runner}/bin/btrc-vm-test "$out"
''
