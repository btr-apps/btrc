{
  description = "btrc-next: the btrc compiler, with the language defined in btrd files";

  # The same nixpkgs as btrc: unstable on Linux, the 26.05 Darwin branch on macOS.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  inputs.nixpkgs-darwin.url = "github:NixOS/nixpkgs/nixpkgs-26.05-darwin";

  outputs = { self, nixpkgs, nixpkgs-darwin }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      # A binding can only have what Apple's SDK declares, so it's the newest one. The oldest macOS that a program runs on
      # is the target's, in spec/targets/macos.btrd.
      appleSdk = pkgs: pkgs.apple-sdk_26;
      # Where native bindings find the C library's headers on Linux. On macOS the SDK's own hook sets it.
      sdkRoot = pkgs: lib.optionalString pkgs.stdenv.hostPlatform.isLinux "${pkgs.stdenv.cc.libc.dev}";
      # The same with the headers of ALSA and PipeWire, for the tests of programs that open a sound device.
      soundRoot = pkgs: pkgs.runCommand "btrc-next-headers" { } ''
        mkdir -p $out/include
        for from in ${pkgs.stdenv.cc.libc.dev}/include ${pkgs.alsa-lib.dev}/include \
            ${pkgs.pipewire.dev}/include/pipewire-0.3 ${pkgs.pipewire.dev}/include/spa-0.2; do
          cp -rsn --no-preserve=mode $from/. $out/include
        done
      '';
      wrapSdkRoot = pkgs: lib.optionalString pkgs.stdenv.hostPlatform.isLinux "--set-default SDKROOT ${sdkRoot pkgs}";
      # An installed btrc has no hook either. Its C compiler has an SDK of its own for when none is set.
      installedCC = pkgs: if pkgs.stdenv.hostPlatform.isLinux then pkgs.stdenv.cc else pkgs.wrapCCWith {
        inherit (pkgs.stdenv.cc) cc bintools libcxx;
        apple-sdk = appleSdk pkgs;
      };
      each = body: lib.genAttrs systems (system:
        body (if lib.hasSuffix "-darwin" system then nixpkgs-darwin else nixpkgs).legacyPackages.${system});

      # The compiler finds the language's files beside it, so they ship together.
      source = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.unions [ ./engine ./spec ./stdlib ./tests ./tools ];
      };
      # What the tests read besides: the limits they enforce, and the rules whose paths they check.
      checked = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.unions [ ./engine ./spec ./stdlib ./tests ./tools ./nix ./flake.nix ./limits.toml ./AGENTS.md ];
      };
      buildPackageWith = { pkgs, btrc-build ? self.packages.${pkgs.stdenv.hostPlatform.system}.btrc-build }:
        import ./nix/lib/build-package.nix { inherit pkgs btrc-build; };
      withTestkit = pkgs: import ./nix/lib/with-testkit.nix { inherit pkgs; };
      buildPackage = pkgs: buildPackageWith { inherit pkgs; };
      vmTest = pkgs: import ./nix/lib/vm-test.nix {
        inherit pkgs;
        buildPackage = buildPackage pkgs;
        withTestkit = withTestkit pkgs;
      };
    in {
      lib = {
        testkit = ./tools/testkit;
        inherit withTestkit buildPackage buildPackageWith vmTest;
      };

      packages = each (pkgs: rec {
        # The engine with its bytecode compiled ahead, checked by hash rather than by the store's
        # fixed timestamps, so starting it never compiles Python. The tools in btrc are built here, from nothing
        # and by this engine, so that nobody's first build waits for them.
        engine = pkgs.runCommand "btrc-next-engine" {
          nativeBuildInputs = [ pkgs.python314 pkgs.stdenv.cc ];
          buildInputs = lib.optionals pkgs.stdenv.hostPlatform.isDarwin [ (appleSdk pkgs) ];
          SDKROOT = sdkRoot pkgs;
        } ''
          cp -r ${source} $out
          chmod -R u+w $out
          python3 -m compileall -q --invalidation-mode unchecked-hash $out/engine/python
          mkdir $out/built
          for tool in binder declaration-readers packages declarations shader-writer formatter \
              btrc-docs btrc-editor btrc-dev btrc-test; do
            program=$(PYTHONPATH=$out/engine/python python3 -B -S -c \
              'import sys; from btrc.tools import tool; print(tool(*sys.argv[1:]))' $TMPDIR/store $tool)
            cp $program $out/built/$tool
          done
          # What a check of the standard library finds, so that a program's first check does only its own work.
          PYTHONPATH=$out/engine/python python3 -B -S -c \
            'import sys; from btrc import installed; sys.exit("\n".join(installed.make(*sys.argv[1:])) or 0)' \
            $TMPDIR/store $out/built/store
          PYTHONPATH=$out/engine/python python3 -B -S -c \
            'import sys; from btrc import formatter; formatter.command(sys.argv[1])' \
            $out/built/store
        '';
        # `btrcpy build <package>` and `btrcpy run <package>`, with the C compiler appended to PATH
        # so an ambient stdenv.cc wins inside Nix derivations while standalone runs still find cc.
        btrcpy = pkgs.runCommand "btrcpy" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${pkgs.python314}/bin/python3 $out/bin/btrcpy \
            --suffix PATH : ${lib.makeBinPath [ (installedCC pkgs) ]} ${wrapSdkRoot pkgs} \
            --set PYTHONPATH ${engine}/engine/python \
            --add-flags "-B -S -m btrc"
        '';
        btrcc-bin = pkgs.runCommand "btrcc-bin" {
          nativeBuildInputs = [ pkgs.python314 pkgs.stdenv.cc ];
          buildInputs = lib.optionals pkgs.stdenv.hostPlatform.isDarwin [ (appleSdk pkgs) ];
          SDKROOT = sdkRoot pkgs;
        } ''
          cp -r ${engine}/engine/btrc $TMPDIR/btrcc-src
          chmod -R u+w $TMPDIR/btrcc-src
          PYTHONPATH=${engine}/engine/python python3 -B -S -m btrc build $TMPDIR/btrcc-src \
            --profile release --store $TMPDIR/store --language ${engine}/spec
          mkdir -p $out/bin
          target=$(cat $TMPDIR/btrcc-src/build/default-target)
          cp "$TMPDIR/btrcc-src/build/bin/$target-release/Btrcc" $out/bin/btrcc
        '';
        btrcc = pkgs.runCommand "btrcc" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrcc-bin}/bin/btrcc $out/bin/btrcc \
            --suffix PATH : ${lib.makeBinPath [ (installedCC pkgs) ]} ${wrapSdkRoot pkgs} \
            --set-default BTRC_SPEC ${engine}/spec \
            --set-default BTRC_SHARED_STORE ${engine}/built/store
        '';
        btrc-build = pkgs.runCommand "btrc-build" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${pkgs.python314}/bin/python3 $out/bin/btrc-build \
            --suffix PATH : ${lib.makeBinPath [ (installedCC pkgs) ]} ${wrapSdkRoot pkgs} \
            --set PYTHONPATH ${engine}/engine/python \
            --add-flags "-B -S -m btrc.cli"
        '';
        btrc-format = pkgs.runCommand "btrc-format" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrc-build}/bin/btrc-build $out/bin/btrc-format \
            --add-flags "fmt"
        '';
        btrc-lsp = pkgs.runCommand "btrc-lsp" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrc-build}/bin/btrc-build $out/bin/btrc-lsp \
            --add-flags "lsp"
        '';
        btrc-editor = pkgs.runCommand "btrc-editor" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${engine}/built/btrc-editor $out/bin/btrc-editor \
            --set-default BTRC_ENGINE '["${btrc-build}/bin/btrc-build"]'
        '';
        btrcdoc = pkgs.runCommand "btrcdoc" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrc-build}/bin/btrc-build $out/bin/btrcdoc \
            --add-flags "docs"
        '';
        btrc-test = pkgs.runCommand "btrc-test" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrc-build}/bin/btrc-build $out/bin/btrc-test \
            --add-flags "test"
        '';
        btrc-dev = pkgs.runCommand "btrc-dev" { nativeBuildInputs = [ pkgs.makeBinaryWrapper ]; } ''
          makeBinaryWrapper ${btrc-build}/bin/btrc-build $out/bin/btrc-dev
        '';
        btrc = pkgs.symlinkJoin {
          name = "btrc";
          paths = [ btrcpy btrcc btrc-build btrc-format btrc-lsp btrc-editor btrcdoc btrc-test btrc-dev ];
        };
        default = btrcpy;
      });

      checks = each (pkgs: {
        tests = pkgs.runCommand "btrc-next-tests" {
          nativeBuildInputs = [ pkgs.python314 pkgs.stdenv.cc pkgs.git ];
          buildInputs = lib.optionals pkgs.stdenv.hostPlatform.isDarwin [ (appleSdk pkgs) ];
          SDKROOT = sdkRoot pkgs;
        } ''
          cp -r ${checked} work
          chmod -R u+w work
          cd work
          python3 -B -m unittest discover -s tests
          touch "$out"
        '';
      });

      devShells = each (pkgs: {
        default = pkgs.mkShell ({
          packages = [ pkgs.python314 ] ++ lib.optional pkgs.stdenv.hostPlatform.isLinux pkgs.lldb;  # Xcode has it on a Mac
        } // lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin {
          buildInputs = [ (appleSdk pkgs) ];
        } // lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
          buildInputs = [ pkgs.alsa-lib pkgs.pipewire ];
          LD_LIBRARY_PATH = lib.makeLibraryPath [ pkgs.alsa-lib pkgs.pipewire ];
          SDKROOT = soundRoot pkgs;
          NIX_CFLAGS_COMPILE = "-idirafter ${soundRoot pkgs}/include";
          # For the tests that need clang beside gcc. As a package it would take the name `cc`.
          BTRC_CLANG = "${pkgs.llvmPackages.clang}/bin/clang";
          BTRC_LLVM_PROFDATA = "${pkgs.llvmPackages.llvm}/bin/llvm-profdata";
          # The store of GNOME, which tests/test_system_secrets.py runs in a home of its own.
          BTRC_KEYRING = "${pkgs.gnome-keyring}/bin/gnome-keyring-daemon";
        });
      });
    };
}
