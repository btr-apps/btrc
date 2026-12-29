# Build one or more btrc-next packages:
# `lib.buildPackage pkgs { name; src; package ? "."; packages ? null; binName ? name; profile ? "release"; ... }`
#
# When `packages` is null, builds the single package at `package` and installs its
# executable as `$out/bin/${binName}`. When `packages` is an attrset mapping each
# output binary name to its package directory relative to `src`, builds and installs
# every binary into `$out/bin/<binName>`.
#
# Optional macOS bundling/signing parameters (no-ops on non-Darwin or when omitted):
# - `macosAppName`: builds `$out/Applications/${macosAppName}.app/Contents/{MacOS,Info.plist}` and ad-hoc signs it.
# - `macosBundleId`: CFBundleIdentifier for Info.plist and codesign (defaults to `dev.btr.<sanitized macosAppName>`).
# - `macosInfoPlist`: attrset merged into default Info.plist keys (e.g. `{ NSMicrophoneUsageDescription = "..."; }`),
#   or a raw XML plist string or path.
# - `macosEntitlements`: attrset (e.g. `{ "com.apple.security.hypervisor" = true; }`), raw XML plist string, or path
#   passed to `codesign --force --sign - --entitlements`.
{ pkgs, btrc-build }:
{ name, src, package ? ".", packages ? null, binName ? name, profile ? "release"
, buildInputs ? [], runtimeInputs ? [], nativeBuildInputs ? []
, env ? {}, wrapperArgs ? [], postInstall ? ""
, macosAppName ? null, macosBundleId ? null, macosInfoPlist ? null, macosEntitlements ? null }:
let
  inherit (pkgs) lib;
  targets = if packages != null then packages else { ${binName} = package; };
  profileArgs = lib.optionals (profile != "") [ "--profile" profile ];
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
  wantMacosBundle = isDarwin && macosAppName != null;
  wantMacosSign = isDarwin && (macosAppName != null || macosEntitlements != null);
  primaryBin =
    if packages == null then binName
    else if packages ? ${binName} then binName
    else builtins.head (builtins.attrNames packages);
  bundleId =
    if macosBundleId != null then macosBundleId
    else if macosAppName != null then "dev.btr.${lib.strings.sanitizeDerivationName (lib.toLower macosAppName)}"
    else null;
  defaultInfoPlist = {
    CFBundleExecutable = primaryBin;
    CFBundleIdentifier = bundleId;
    CFBundleName = macosAppName;
    CFBundleDisplayName = macosAppName;
    CFBundlePackageType = "APPL";
    CFBundleShortVersionString = "1.0";
    CFBundleVersion = "1";
    NSHighResolutionCapable = true;
  };
  toPlistFile = fileName: value:
    if builtins.isPath value then value
    else if builtins.isAttrs value then pkgs.writeText fileName (lib.generators.toPlist { escape = true; } value)
    else pkgs.writeText fileName (toString value);
  infoPlistFile =
    if !wantMacosBundle then null
    else if macosInfoPlist == null then toPlistFile "${macosAppName}-Info.plist" defaultInfoPlist
    else if builtins.isAttrs macosInfoPlist then toPlistFile "${macosAppName}-Info.plist" (defaultInfoPlist // macosInfoPlist)
    else toPlistFile "${macosAppName}-Info.plist" macosInfoPlist;
  entitlementsFile =
    if !isDarwin || macosEntitlements == null then null
    else toPlistFile "${name}-entitlements.plist" macosEntitlements;
  codesignFlags =
    [ "--force" "--sign" "-" ]
    ++ lib.optionals (bundleId != null) [ "--identifier" bundleId ]
    ++ lib.optionals (entitlementsFile != null) [ "--entitlements" "${entitlementsFile}" ];
in pkgs.stdenv.mkDerivation ({
  inherit name src env postInstall;
  buildInputs = buildInputs ++ lib.optionals (isDarwin && pkgs ? apple-sdk_26) [ pkgs.apple-sdk_26 ];
  nativeBuildInputs = [ btrc-build pkgs.makeWrapper pkgs.pkg-config ]
    ++ lib.optionals wantMacosSign [ pkgs.darwin.sigtool ]
    ++ nativeBuildInputs;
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
    ${lib.optionalString wantMacosBundle ''
      app_contents="$out/Applications/"${lib.escapeShellArg "${macosAppName}.app"}"/Contents"
      mkdir -p "$app_contents/MacOS" "$app_contents/Resources"
      cp -a "$out/bin/." "$app_contents/MacOS/"
      install -m644 ${lib.escapeShellArg "${infoPlistFile}"} "$app_contents/Info.plist"
    ''}
    runHook postInstall
  '';
} // lib.optionalAttrs wantMacosSign {
  postFixup = ''
    sign_macho() {
      local target="$1"
      [ -f "$target" ] || return 0
      codesign ${lib.escapeShellArgs codesignFlags} "$target"
    }
    ${lib.optionalString wantMacosBundle ''
      app_macos="$out/Applications/"${lib.escapeShellArg "${macosAppName}.app"}"/Contents/MacOS"
      if [ -f "$app_macos/."${lib.escapeShellArg "${primaryBin}-wrapped"} ]; then
        sign_macho "$app_macos/."${lib.escapeShellArg "${primaryBin}-wrapped"}
      else
        sign_macho "$app_macos/"${lib.escapeShellArg primaryBin}
      fi
    ''}
    ${lib.optionalString (entitlementsFile != null) (lib.concatStringsSep "\n" (lib.mapAttrsToList (binary: _: ''
      if [ -f "$out/bin/."${lib.escapeShellArg "${binary}-wrapped"} ]; then
        sign_macho "$out/bin/."${lib.escapeShellArg "${binary}-wrapped"}
      else
        sign_macho "$out/bin/"${lib.escapeShellArg binary}
      fi
    '') targets))}
  '';
})
