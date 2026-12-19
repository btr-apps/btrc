{
  description = "btrc-next: the btrc compiler, with the language defined in btrd files";

  # The same nixpkgs as btrc: unstable on Linux, the 26.05 Darwin branch on macOS.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  inputs.nixpkgs-darwin.url = "github:NixOS/nixpkgs/nixpkgs-26.05-darwin";

  outputs = { self, nixpkgs, nixpkgs-darwin }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      each = body: lib.genAttrs systems (system:
        body (if lib.hasSuffix "-darwin" system then nixpkgs-darwin else nixpkgs).legacyPackages.${system});

      # The engine finds the language, runtime and stdlib beside it, so they ship together.
      source = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.unions [ ./compiler ./language ./runtime ./stdlib ./tests ];
      };
    in {
      packages = each (pkgs: rec {
        # `btrcpy build <package>` and `btrcpy run <package>`, with the C compiler on its path.
        btrcpy = pkgs.writeShellApplication {
          name = "btrcpy";
          runtimeInputs = [ pkgs.python314 pkgs.stdenv.cc ];
          text = ''
            PYTHONPATH=${source}/compiler/python exec python3 -B -m btrc "$@"
          '';
        };
        default = btrcpy;
      });

      checks = each (pkgs: {
        tests = pkgs.runCommand "btrc-next-tests" {
          nativeBuildInputs = [ pkgs.python314 pkgs.stdenv.cc ];
        } ''
          cp -r ${source} work
          chmod -R u+w work
          cd work
          python3 -B -m unittest discover -s tests
          touch "$out"
        '';
      });

      devShells = each (pkgs: {
        default = pkgs.mkShell {
          packages = [ pkgs.python314 ];
        };
      });
    };
}
