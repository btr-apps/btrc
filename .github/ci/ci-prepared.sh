#!/usr/bin/env bash
# What one CI run builds once and every Linux job of that run then takes: the
# devcontainer image and the suite's self-hosted compilers.
#
#   .github/ci/ci-prepared.sh save <directory>      # the prepare job, after `btrc-build task devcontainer` and `btrc-build task btrcc-test`
#   .github/ci/ci-prepared.sh restore <directory>   # every other Linux job, where it used to run `btrc-build task devcontainer`
#
# save writes two archives into <directory>, which the job uploads:
#
#   devcontainer.tar.gz   `podman save` of the image
#   test-btrcc.tar.gz     the compiler and driver binaries under build/test-btrcc
#
# restore loads the image when its archive is there and builds it with
# `btrc-build task devcontainer` when it is not, which is what a local job in a fresh clone
# does (.github/ci/btrci-job.sh; that script keeps compilers between clones
# itself). It then unpacks the compilers into build/test-btrcc. A compiler is
# used only when its key matches the tree and the toolchain that would build
# it (tests/harness/cache.py), so an archive from another commit costs a
# rebuild and can never supply a wrong compiler.
set -euo pipefail

image="${BTRC_LINUX_IMAGE:-btrc-devcontainer:latest}"
if (($# != 2)) || [[ "$1" != save && "$1" != restore ]]; then
  echo "usage: .github/ci/ci-prepared.sh save|restore <directory>" >&2
  exit 64
fi
action="$1"
directory="$2"
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

case "$action" in
  save)
    mkdir -p "$directory" build/test-btrcc
    podman save "$image" | gzip -1 > "$directory/devcontainer.tar.gz"
    # Include btrcc.c beside btrcc (~14 MB gzipped) so compiler_variant() tests
    # recompile C with -D flags instead of re-transpiling the whole compiler.
    (cd build && find test-btrcc -type f \( -name btrcc -o -name btrcc.c -o -name driver \) -print0 | tar --null -T - -cf -) |
      gzip -1 > "$directory/test-btrcc.tar.gz"
    ;;
  restore)
    if [[ -f "$directory/devcontainer.tar.gz" ]]; then
      gzip -dc "$directory/devcontainer.tar.gz" | podman load
    else
      if command -v btrc-build >/dev/null 2>&1; then
        btrc-build task devcontainer
      else
        nix develop --command btrc-build task devcontainer
      fi
    fi
    if [[ -f "$directory/test-btrcc.tar.gz" ]]; then
      mkdir -p build
      gzip -dc "$directory/test-btrcc.tar.gz" | tar -C build -xf -
    fi
    ;;
esac
