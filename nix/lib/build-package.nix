# Build one or more btrc-next packages:
# `lib.buildPackage pkgs { name; src; package ? "."; packages ? null; binName ? name; profile ? "release"; ... }`
#
# When `packages` is null, builds the single package at `package` and installs its
# executable as `$out/bin/${binName}`. When `packages` is an attrset mapping each
# output binary name to its package directory relative to `src`, builds and installs
# every binary into `$out/bin/<binName>`.
{ pkgs, btrc-build }:
{ name, src, package ? ".", packages ? null, binName ? name, profile ? "release"
, buildInputs ? [], runtimeInputs ? [], nativeBuildInputs ? []
, env ? {}, wrapperArgs ? [], postInstall ? "" }:
let
  inherit (pkgs) lib;
  targets = if packages != null then packages else { ${binName} = package; };
  profileArgs = lib.optionals (profile != "") [ "--profile" profile ];
in pkgs.stdenv.mkDerivation {
  inherit name src env postInstall buildInputs;
  nativeBuildInputs = [ btrc-build pkgs.makeWrapper pkgs.pkg-config ] ++ nativeBuildInputs;
  CPATH = lib.makeSearchPath "include" (map lib.getDev buildInputs);
  dontConfigure = true;
  buildPhase = ''
    runHook preBuild
    export HOME="$TMPDIR"
    chmod -R u+w .
    ${lib.concatStringsSep "\n" (lib.mapAttrsToList (_: pkgDir: ''
      rm -rf ${lib.escapeShellArg "${pkgDir}/build"}
      btrc-build build ${lib.escapeShellArg pkgDir} \
        --store "$TMPDIR/store" \
        --jobs "''${NIX_BUILD_CORES:-1}" \
        ${lib.escapeShellArgs profileArgs}
    '') targets)}
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin"
    ${lib.concatStringsSep "\n" (lib.mapAttrsToList (binary: pkgDir: ''
      pkg_dir=${lib.escapeShellArg pkgDir}
      pkg_name=$(awk '
        /^[[:space:]]*\[package\][[:space:]]*$/ { in_pkg = 1; next }
        /^[[:space:]]*\[/ { in_pkg = 0 }
        in_pkg && /^[[:space:]]*name[[:space:]]*=/ {
          sub(/^[[:space:]]*name[[:space:]]*=[[:space:]]*/, "")
          if (substr($0, 1, 1) == "\"") {
            sub(/^"/, ""); sub(/".*$/, ""); print; exit
          } else if (substr($0, 1, 1) == "\x27") {
            sub(/^\x27/, ""); sub(/\x27.*$/, ""); print; exit
          }
        }
      ' "$pkg_dir/btrc.toml")
      if [ -z "$pkg_name" ]; then
        echo "buildPackage: could not read [package].name from $pkg_dir/btrc.toml" >&2
        exit 1
      fi
      built_bin=$(find "$pkg_dir/build/bin" -mindepth 2 -maxdepth 2 -type f -name "$pkg_name" | head -n 1)
      if [ -z "$built_bin" ] || [ ! -f "$built_bin" ]; then
        echo "buildPackage: built binary '$pkg_name' not found under $pkg_dir/build/bin" >&2
        exit 1
      fi
      install -m755 "$built_bin" "$out/bin/"${lib.escapeShellArg binary}
      bin_dir=$(dirname "$built_bin")
      for extra in "$bin_dir"/*; do
        [ -e "$extra" ] || continue
        base=$(basename "$extra")
        [ "$base" = "$pkg_name" ] && continue
        cp -r "$extra" "$out/bin/$base"
      done
      ${lib.optionalString (runtimeInputs != [] || wrapperArgs != []) ''
        wrapProgram "$out/bin/"${lib.escapeShellArg binary} ${lib.escapeShellArgs (
          lib.optionals (runtimeInputs != []) [ "--prefix" "PATH" ":" (lib.makeBinPath runtimeInputs) ] ++ wrapperArgs
        )}
      ''}
    '') targets)}
    runHook postInstall
  '';
}
