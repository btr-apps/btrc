"""Static regression coverage for destructive and stale build behavior."""

from __future__ import annotations

import fnmatch
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.harness.toolchains import TOOL_TIMEOUT, TRANSPILE_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "btrc.toml"
TASKS_SCRIPT = REPO_ROOT / ".github" / "ci" / "tasks.py"
# The canonical workspace tasks declared in root btrc.toml.
CANONICAL_TARGETS = (
    "all",
    "build",
    "package",
    "btrcc",
    "btrcc-dist",
    "gpu",
    "btrcc-test",
    "test",
    "test-suite",
    "test-fast",
    "test-e40",
    "test-nightly",
    "test-boundaries",
    "bootstrap",
    "test-c11",
    "generate",
    "compiler-codegen-check",
    "native-headers",
    "native-headers-check",
    "generated-check",
    "lint",
    "format",
    "format-check",
    "bench",
    "docs",
    "lsp-catalog",
    "extension",
    "linux-ci",
    "devcontainer",
    "clean",
)


def _manifest_tasks() -> dict[str, dict]:
    """Every `[task.<name>]` table declared in root btrc.toml."""
    return tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["task"]


def _build_sources() -> str:
    """Root btrc.toml plus .github/ci/tasks.py."""
    return MANIFEST.read_text(encoding="utf-8") + "\n" + TASKS_SCRIPT.read_text(encoding="utf-8")


FLAKE = REPO_ROOT / "flake.nix"
DEVCONTAINER_CONFIG = REPO_ROOT / "nix"


def _task_dry_run(*args: str) -> str:
    environment = os.environ.copy()
    for inherited in (
        "PYTEST_WORKERS",
        "PYTEST_ARGS",
        "PYTEST_SERIAL_ARGS",
        "PYTEST_FAST_ARGS",
        "FAST_WORKERS",
        "C11_CC",
        "C11_OPT",
        "C11_SET",
        "C11_CORPUS_C",
        "E40_FRONTEND",
        "E40_VARIANT",
        "E40_SESSION",
        "E40_BURST_REPETITIONS",
        "E40_GATE_BURST_REPETITIONS",
        "SUITE_DISTRIBUTION",
        "UNIT_GUI_DELEGATED",
        "UNIT_PARTITION",
        "BTRC_PARTITION",
        "GUI_PYTEST_WORKERS",
        "DEVCONTAINER_OUTPUT",
        "CI",
    ):
        environment.pop(inherited, None)
    task_args: list[str] = []
    for arg in args:
        if "=" in arg and not arg.startswith("-"):
            key, value = arg.split("=", 1)
            environment[key] = value
        else:
            task_args.append(arg)
    result = subprocess.run(
        [sys.executable, str(TASKS_SCRIPT), "--dry-run", "--with-deps", *task_args],
        cwd=REPO_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    return result.stdout


def test_btrc_toml_declares_every_canonical_and_ci_task():
    tasks = _manifest_tasks()
    for name in CANONICAL_TARGETS:
        assert name in tasks, name
        assert tasks[name].get("description"), f"[task.{name}] needs a description"
    assert "test-c11" in tasks and "test-e40" in tasks
    for target in (
        "test-shard-unit",
        "test-shard-btrc",
        "test-shard-corpus-python",
        "test-shard-corpus-btrc",
        "test-shard-bootstrap",
        "test-shard-gui",
        "test-shard-gui-macos",
        "test-native-gui",
        "test-c11-one",
        "test-c11-compiler",
        "test-e40-linux",
        "test-e40-macos",
        "skip-gate",
        "stdlib-dependencies",
        "bench-check",
        "btrcc-linux-x64",
        "btrcc-linux-arm64",
        "btrcc-macos-arm64",
        "btrcc-macos-x64",
        "btrcc-windows-x64",
    ):
        assert target in tasks, target


def test_all_does_not_install_extension_or_build_devcontainer():
    all_deps = _manifest_tasks()["all"]["depends_on"]

    assert "extension-install" not in all_deps
    assert "devcontainer" not in all_deps


def test_default_pytest_parallelism_is_bounded_and_configurable():
    default = _task_dry_run("test")
    constrained = _task_dry_run("test", "PYTEST_WORKERS=2")

    assert " -n 8" in default
    assert " -n auto" not in default
    assert " -n 2" in constrained


def test_fast_tier_runs_without_the_selfhost_compiler_or_a_display():
    output = _task_dry_run("test-fast")
    commands = [shlex.split(line) for line in output.splitlines() if "python3 -m pytest" in line]

    assert len(commands) == 1
    (command,) = commands
    # The session's display is taken away before pytest starts, so no GUI suite can reach a desktop.
    assert command[: command.index("python3")] == ["env", "-u", "DISPLAY", "-u", "WAYLAND_DISPLAY"]
    arguments = command[command.index("pytest") + 1 :]
    selected = [argument for argument in arguments if argument.startswith("tests/")]
    assert selected == ["tests/unit/python/", "tests/unit/lsp/", "tests/unit/formatter/", "tests/harness/runner.py"]
    assert "--fast" in arguments and "--compilers=python" in arguments
    assert arguments[arguments.index("-n") + 1] == "auto"
    assert arguments[arguments.index("--dist") + 1] == "worksteal"
    assert "--skip-report=build/skip-report-fast.json" in arguments
    gui = _task_dry_run("test-native-gui")
    gui_command = shlex.split(next(line for line in gui.splitlines() if "-m pytest " in line))
    gui_suites = {argument for argument in gui_command if argument.startswith("tests/")}
    assert gui_suites and {f"--ignore={path}" for path in gui_suites} <= set(arguments)
    # Nothing builds the self-hosted compiler, and a tier is not a gate.
    assert "src.compiler.build" not in output and "tests.harness.cache" not in output
    assert "skip-gate" not in output
    assert " -n 8" in _task_dry_run("test-fast", "FAST_WORKERS=8")


# Linux gates take the suite's compiler from its one cache. macOS shards keep the product
# build, whose entry point composes the SDK digest provider the hosted jobs qualify.
SUITE_COMPILER = (REPO_ROOT / ("bin/btrcc" if platform.system() == "Darwin" else "build/btrcc-test/btrcc")).resolve()
SUITE_COMPILER_BUILD = (
    "compile --input dist/btrcc-macos-native.c --output bin/btrcc"
    if platform.system() == "Darwin"
    else "tests.harness.cache ensure"
)


def test_unit_shard_builds_and_shares_the_selfhost_compiler():
    output = _task_dry_run("test-shard-unit")
    commands = output.splitlines()
    compiler = next(index for index, line in enumerate(commands) if SUITE_COMPILER_BUILD in line)
    tests = next(index for index, line in enumerate(commands) if "-m pytest " in line and " tests/" in line)

    assert compiler < tests
    assert f"BTRC_TEST_BTRCC={SUITE_COMPILER}" in commands[tests]
    assert "--ignore=tests/unit/btrc --ignore=tests/harness/runner.py --ignore=tests/targets" in output


@pytest.mark.parametrize(
    "target",
    [
        "test-shard-unit",
        "test-shard-btrc",
        "test-shard-corpus-btrc",
        "test-shard-gui",
        "test-native-gui",
        "test-c11-one",
        "test-c11",
        "test-e40-linux E40_FRONTEND=selfhost",
    ],
)
def test_every_gate_takes_its_selfhost_compiler_from_one_build(target):
    """On Linux that build is the suite's cache: no test target builds a second compiler into bin/."""

    output = _task_dry_run(*target.split())
    lines = output.splitlines()
    build = next(index for index, line in enumerate(lines) if SUITE_COMPILER_BUILD in line)
    if platform.system() != "Darwin":
        assert "src.compiler.build" not in output
    consumer = next(index for index, line in enumerate(lines) if "BTRC_TEST_BTRCC=" in line)
    assert build < consumer
    assert f"BTRC_TEST_BTRCC={SUITE_COMPILER}" in lines[consumer]


def test_the_main_gate_resolves_the_same_cache_through_its_fixture():
    # `btrc-build task test` hands pytest no compiler: the fixture builds or reuses the cache entry `btrcc-test` names.
    output = _task_dry_run("test")
    assert "BTRC_TEST_BTRCC" not in output and "src.compiler.build" not in output
    conftest = (REPO_ROOT / "tests/conftest.py").read_text()
    assert "SelfhostCompilerCache.configured().compiler_binary()" in conftest
    assert "src.compiler.python.main" not in conftest
    ensure = _task_dry_run("btrcc-test")
    assert "python3 -m tests.harness.cache ensure" in ensure


@pytest.mark.parametrize("inherited_delegation", ["0", "1"])
def test_separate_gui_shard_owns_exactly_the_unit_exclusions(monkeypatch, inherited_delegation):
    monkeypatch.setenv("UNIT_GUI_DELEGATED", inherited_delegation)

    def pytest_arguments(target, *options):
        output = _task_dry_run(target, *options)
        command = next(line for line in output.splitlines() if "-m pytest " in line)
        return shlex.split(command)

    standalone = pytest_arguments("test-shard-unit")
    separated = pytest_arguments("test-shard-unit", "UNIT_GUI_DELEGATED=1")
    gui = pytest_arguments("test-native-gui")
    original_ignores = {arg for arg in standalone if arg.startswith("--ignore=")}
    separated_ignores = {arg for arg in separated if arg.startswith("--ignore=")}
    selectors = {arg for arg in gui if arg.startswith("tests/")}

    assert original_ignores == {
        "--ignore=tests/unit/btrc",
        "--ignore=tests/harness/runner.py",
        "--ignore=tests/targets",
    }
    assert separated_ignores - original_ignores == {f"--ignore={path}" for path in selectors}
    assert selectors and all((REPO_ROOT / path).is_file() for path in selectors)


def test_linux_gui_shard_bounds_compile_concurrency():
    output = _task_dry_run("test-shard-gui", "PYTEST_WORKERS=4")
    assert "-n 4 -n 1 -m 'not e40_qualification'" in output
    custom = _task_dry_run("test-shard-gui", "GUI_PYTEST_WORKERS=2")
    assert "-n 8 -n 2 -m 'not e40_qualification'" in custom


def test_python_runtime_executes_native_callbacks() -> None:
    # Run out of process so a libffi trampoline abort is a test failure,
    # rather than a crash of the entire pytest worker.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import ctypes; "
            "callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)(lambda n: n + 1); "
            "assert callback(41) == 42",
        ],
        capture_output=True,
        text=True,
        timeout=TOOL_TIMEOUT,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_dev_shell_does_not_inject_fortify_into_strict_o0_tests() -> None:
    flake = FLAKE.read_text()
    assert 'hardeningDisable = [ "fortify" "fortify3" ];' in flake


def test_perf_target_pairs_the_host_c_and_cxx_drivers():
    # A clang build linked by GCC's c++ would mix two toolchains' runtimes.
    command = next(line for line in _task_dry_run("perf-self").splitlines() if "tests.benchmarks.perf" in line)
    cc, cxx = ("clang", "clang++") if platform.system() == "Darwin" else ("cc", "c++")
    assert f"--cc {cc} --cxx {cxx}" in command


def test_the_gate_runs_its_independent_stages_side_by_side_and_the_bursts_alone():
    output = _task_dry_run("test")
    lines = output.splitlines()
    commands = [shlex.split(line) for line in lines if "python3 -m pytest" in line]

    assert len(commands) == 3
    for command in commands:
        pytest_index = command.index("pytest")
        assert command[pytest_index - 2 : pytest_index] == ["python3", "-m"]
    parallel, serial_bootstrap, e40 = [command[command.index("pytest") + 1 :] for command in commands]
    assert "tests/" in parallel
    assert "--ignore=tests/unit/btrc/test_bootstrap.py" in parallel
    assert parallel[parallel.index("-m") + 1] == "not e40_qualification"
    assert parallel[parallel.index("-n") + 1] == "8"
    # An idle worker takes waiting tests from a busy one: the long tests of one file do not queue behind each other.
    assert parallel[parallel.index("--dist") + 1] == "worksteal"
    assert "tests/unit/" in e40
    assert e40[e40.index("-m") + 1] == "e40_qualification and not nightly"
    assert e40[e40.index("-n") + 1] == "0"
    # The bootstrap is one process of its own beside the suite's workers, never one of them.
    assert "tests/unit/btrc/test_bootstrap.py" in serial_bootstrap
    assert "tests/" not in serial_bootstrap
    assert "-n" not in serial_bootstrap
    assert "-m" not in serial_bootstrap

    burst_run = next(index for index, line in enumerate(lines) if "e40_qualification and not nightly" in line)
    assert all(
        index < burst_run for index, line in enumerate(lines) if "boundary-check" in line or "test_bootstrap" in line
    )
    assert lines[burst_run].startswith("env BTRC_E40_BURST_REPETITIONS=25 .github/ci/virtual-display.sh ")
    assert output.count("python3 -m src.compiler.codegen.main check") == 1
    # All three take the suite's one cached compiler: the check runs it, the bootstrap starts from it.
    # On macOS the shards' compiler is the product's host composition, which the cache does not hold, so the
    # check there builds its own as it always did.
    if platform.system() == "Darwin":
        assert "tests.harness.cache ensure" not in output and "--selfhost-compiler" not in output
        assert "boundary-check --report build/boundary-report.json" in output
    else:
        assert "python3 -m tests.harness.cache ensure" in output
        assert "boundary-check --report build/boundary-report.json --selfhost-compiler build/btrcc-test/btrcc" in output

    # Alone, the bursts repeat the qualification count, and so does the nightly set.
    alone = _task_dry_run("test-e40")
    assert "env BTRC_E40_BURST_REPETITIONS=100 .github/ci/virtual-display.sh " in alone
    nightly = _task_dry_run("test-nightly")
    assert "env BTRC_E40_BURST_REPETITIONS=100 .github/ci/virtual-display.sh " in nightly
    fairness = (REPO_ROOT / "tests/unit/python/test_native_ui2_fairness_linux.py").read_text()
    assert 'BURST_REPETITIONS = int(os.environ.get("BTRC_E40_BURST_REPETITIONS", "100"))' in fairness
    assert "str(BURST_REPETITIONS)]" in fairness and '"100"]' not in fairness
    # A cell's evidence is only ever the full count.
    assert 'report["repetitions"] != 100' in (REPO_ROOT / "tests/harness/gui.py").read_text()

    bootstrap = _task_dry_run("bootstrap")
    bootstrap_command = next(line for line in bootstrap.splitlines() if "python3 -m pytest" in line)
    assert "tests/unit/btrc/test_bootstrap.py" in bootstrap_command
    assert " -n " not in bootstrap_command


def _collected(*arguments: str) -> set[str]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(REPO_ROOT / "src/compiler/python/pyproject.toml"),
            "--rootdir=.",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            *arguments,
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    assert result.returncode in (0, 5), result.stdout + result.stderr
    return {line for line in result.stdout.splitlines() if "::" in line}


def test_sustained_loads_run_in_the_nightly_set_and_nothing_is_dropped():
    suite = "tests/unit/python/test_native_ui2_fairness_linux.py"
    qualification = _collected(suite, "-m", "e40_qualification")
    main_gate = _collected(suite, "-m", "e40_qualification and not nightly")
    nightly = _collected(suite, "-m", "e40_qualification and nightly")
    parallel = _collected(suite, "-m", "not e40_qualification")

    # Four ten-minute loads leave `make test`; the bursts and the ten-second form stay.
    assert nightly == {
        f"{suite}::test_linux_e40_sustained_load[{frontend}-{variant}]"
        for frontend in ("python", "selfhost")
        for variant in ("plain", "sanitized")
    }
    assert len(main_gate) == 64 and all("::test_linux_e40_repeated_bursts[" in node for node in main_gate)
    assert main_gate | nightly == qualification and not main_gate & nightly
    assert len(parallel) == 4 and all("::test_linux_e40_diagnostic[" in node for node in parallel)
    # Nothing else in the tree is nightly, so the two targets together run what `test-e40` ran.
    assert _collected("tests/unit/", "-m", "nightly") == nightly

    output = _task_dry_run("test-nightly")
    lines = output.splitlines()
    (run,) = [line for line in lines if "python3 -m pytest" in line and "e40_qualification and nightly" in line]
    command = shlex.split(run)
    assert command[0] == ".github/ci/virtual-display.sh"
    arguments = command[command.index("pytest") + 1 :]
    assert "tests/unit/" in arguments
    assert arguments[arguments.index("-m") + 1] == "e40_qualification and nightly"
    assert arguments[arguments.index("-n") + 1] == "0"
    assert "--skip-report=build/skip-report-nightly-e40.json" in arguments
    gate = next(index for index, line in enumerate(lines) if "skip-gate build/skip-report-nightly-e40.json" in line)
    assert gate > lines.index(run)


def test_main_gate_runs_portable_boundaries_and_keeps_observed_proof_explicit():
    portable = _task_dry_run("test-boundaries")
    assert "python3 -m src.compiler.codegen.main boundary-check" in portable
    assert "--require-observed" not in portable

    observed = _task_dry_run("test-boundaries-observed")
    assert "python3 -m src.compiler.codegen.main boundary-check --require-observed" in observed

    full = _task_dry_run("test")
    assert "--require-observed" not in full
    assert full.count("python3 -m src.compiler.codegen.main boundary-check") == 1


def test_podman_machine_matches_the_documented_host_capacity():
    assert "machine = { memory = 24576; cpus = 6; disk = 40; };" in FLAKE.read_text()
    assert "test_*.c" not in (REPO_ROOT / ".gitignore").read_text()


def test_container_builds_never_prune_global_podman_state():
    build_sources = _build_sources() + (DEVCONTAINER_CONFIG / "host.nix").read_text()

    assert "image prune" not in build_sources
    assert "volume prune" not in build_sources


def test_devcontainer_policy_and_generated_output_are_unambiguously_filtered():
    assert {path.name for path in DEVCONTAINER_CONFIG.glob("*.nix")} == {
        "attic-cache.nix",
        "containerfile.nix",
        "default.nix",
        "devcontainer.nix",
        "embedded-web-shell.nix",
        "fleet-agent.nix",
        "host.nix",
        # The .#platforms shell's additions, which the CI image never imports.
        "platforms.nix",
        "webview2-sdk-prebuilt.nix",
    }
    assert "files = import ./nix" in (REPO_ROOT / "flake.nix").read_text()
    assert "nix/ /tmp/flake/nix/" in (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()
    ignored = (REPO_ROOT / ".gitignore").read_text().splitlines()
    assert "/build/" not in ignored
    assert "/build/generated/" in ignored
    assert "/build/out/" in ignored


def test_devcontainer_context_excludes_repo_state_and_stages_lsp_runtime():
    ignored = (REPO_ROOT / ".dockerignore").read_text()
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()

    assert ignored.startswith("*\n")
    assert "!.git" not in ignored
    # The deny-all rule keeps build/ (generated C, test compilers, bundles)
    # out of the context; no rule may admit it back.
    assert "!build" not in ignored
    for local_state in (
        "**/.venv/",
        "**/.pytest_cache/",
        "**/.ruff_cache/",
        "**/.btrc-cache/",
        "**/.DS_Store",
    ):
        assert local_state in ignored
    for source in ("src/compiler/python/", "src/tools/lsp/", "src/language/", "src/stdlib/", "src/runtime/gpu/"):
        assert f"COPY --chown=${{uid}}:${{uid}} {source}" in containerfile
    assert "!src/compiler/**" not in ignored


def test_devcontainer_stages_the_gpu_runtime_its_dev_shell_builds():
    """The dev shell links btrc-gpu, built from gpuRuntimeSource inside the image's staged flake."""
    flake = FLAKE.read_text()
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()
    admitted = (REPO_ROOT / ".dockerignore").read_text().splitlines()
    subset = re.search(r"gpuRuntimeSource = sourceSubset \{\s*prefixes = \[(.*?)\];", flake, re.S)
    assert subset is not None
    prefixes = re.findall(r'"([^"]+)"', subset.group(1))

    assert prefixes
    for prefix in prefixes:
        assert f"COPY --chown=${{uid}}:${{uid}} {prefix} /tmp/flake/{prefix}" in containerfile
        assert f"!{prefix}**" in admitted
        parts = prefix.rstrip("/").split("/")
        for depth in range(1, len(parts) + 1):
            assert f"!{'/'.join(parts[:depth])}/" in admitted, prefix


def test_devcontainer_image_build_survives_a_flaky_binary_cache():
    """CI lost runs to cache.nixos.org HTTP/2 framing errors and 416s inside the image build."""
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()
    install = containerfile[containerfile.index("determinate-nix-installer.sh install") :]
    install = install[: install.index("rm -f /tmp/determinate-nix-installer.sh")]

    for setting in (
        "experimental-features = nix-command flakes",
        "http2 = false",
        "download-attempts = 10",
        "connect-timeout = 15",
        "fallback = true",
    ):
        assert f'--extra-conf "{setting}"' in install, setting
    evaluation = containerfile[containerfile.index("RUN cd /tmp/flake") :]
    evaluation = evaluation[: evaluation.index("rm -rf /tmp/flake")]
    assert "for attempt in 1 2 3; do" in evaluation
    assert 'nix print-dev-env ${cfg.devShell or "."} > ${home}/.nix-devshell.sh && break;' in evaluation
    # The last failure still fails the build rather than leaving an empty shell file.
    assert '[ "$attempt" -lt 3 ] || exit 1;' in evaluation


def test_devcontainer_external_tools_are_version_and_digest_pinned():
    flake = (REPO_ROOT / "flake.nix").read_text()
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()

    assert (
        'baseImage = "alpine:3.24.1@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b";'
    ) in flake
    assert 'nixInstallerVersion = "v3.21.5";' in flake
    assert ('nixInstallerSha256 = "c9368f4bbfbc78ace32bf018cb15534344b33c0161468deddbfcc8a04f7c9a01";') in flake
    assert 'claudeCode = { enable = true; version = "2.1.207"; };' in flake
    assert "FROM alpine:latest" not in containerfile
    assert "https://install.determinate.systems/nix |" not in containerfile
    assert "https://install.determinate.systems/nix/tag/${cfg.nixInstallerVersion}" in containerfile
    assert "${cfg.nixInstallerSha256}  /tmp/determinate-nix-installer.sh" in containerfile
    assert "sha256sum -c -" in containerfile


def test_optional_native_backends_only_skip_missing_dependencies():
    gpu_dry = _task_dry_run("gpu")
    flake = (REPO_ROOT / "flake.nix").read_text()

    assert "btrc_gpu.c" in gpu_dry and "btrc_gpu_spirv_fuse.c" in gpu_dry
    assert "libbtrc_gpu.a" in gpu_dry
    assert "GPU runtime skipped" not in _build_sources()
    assert "GUI window backend skipped" not in _build_sources()
    assert "GUI font backend skipped" not in _build_sources()
    # Fonts use first-party BTRC readers and rasterizers with no freetype2
    # pkg-config record, flake dev-shell package, or font build shell variables.
    assert 'name = "freetype2"' not in (REPO_ROOT / "src/stdlib/UI/Native/btrc.toml").read_text()
    assert 'name = "freetype2"' not in (REPO_ROOT / "src/stdlib/UI/Fonts/btrc.toml").read_text()
    assert " freetype" not in flake
    assert "FONT_CFLAGS" not in flake and "FONT_LDFLAGS" not in flake


def test_macos_shell_supplies_the_native_provider_and_proof_sdks():
    """The reader implements a compiler provider only on Apple hosts (src/compiler/native_readers/NativeHeaderReader.cpp)."""
    flake = FLAKE.read_text()
    shell = flake.split("devShells = ", 1)[1].split("packages = eachSystem", 1)[0]
    darwin_packages = flake.split("pkgs.lib.optionals pkgs.stdenv.hostPlatform.isDarwin [", 1)[1].split("]", 1)[0]
    darwin_environment = shell.split("lib.optionalAttrs isDarwin {", 1)[1].split("} //", 1)[0]

    assert "pugixml" in darwin_packages.split()
    wrapper = flake.split("nativePlan = pkgs.writeShellApplication {", 1)[1].split("nativeHeaderReader =", 1)[0]
    assert "lib.optionalString isDarwin" not in wrapper
    assert 'BTRC_NATIVE_PROVIDER_CC = "${pkgs.llvmPackages_21.stdenv.cc}/bin/clang";' in darwin_environment
    assert 'BTRC_NATIVE_PROVIDER_CXX = "${pkgs.llvmPackages_21.stdenv.cc}/bin/clang++";' in darwin_environment
    # The reader is built against the same drivers it accepts as a provider.
    assert "-DBTRC_NATIVE_CLANG_DRIVER='\"${pkgs.llvmPackages_21.stdenv.cc}/bin/clang\"'" in flake
    assert flake.count("BTRC_NATIVE_PROVIDER_CC") == 1


def test_dev_shell_supplies_the_native_gpu_archive_and_vulkan_loader():
    flake = FLAKE.read_text()
    shell = flake.split("devShells = ", 1)[1].split("packages = eachSystem", 1)[0]
    assert "self.packages.${system}.btrc-gpu" in shell
    assert 'BTRC_VULKAN_LOADER = "${pkgs.vulkan-loader}/lib"' in shell


def test_flake_exports_no_alias_outputs_or_unused_ports():
    flake = FLAKE.read_text()
    devcontainer = (DEVCONTAINER_CONFIG / "devcontainer.nix").read_text()

    assert "btrcpy = self.apps" not in flake
    assert (
        "inherit btrcpy btrcc btrc-format btrc-format-shell btrc-lsp btrcdoc btrc-build btrc-build-shell btrc-ui-preview btrc-goals;"
        in flake
    )
    assert "btrc-vscode-extension = btrc-vscode;" in flake
    assert re.search(r"\bports\s*=\s*\[", flake) is None and "forwardPorts" not in devcontainer


def test_ci_devcontainer_omits_claude_code():
    flake = FLAKE.read_text()
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()

    assert "claudeCode = cfg.claudeCode // { enable = false; };" in flake
    assert "share = cfg.share // { claude = false; };" in flake
    assert 'devcontainer-ci = devcontainerFiles "${cfg.name}-devcontainer-ci" ciFiles;' in flake
    assert 'devShell = ".#embedded-web";' in flake
    assert (DEVCONTAINER_CONFIG / "embedded-web-shell.nix").is_file()
    assert "COPY --chown=${uid}:${uid} nix/ /tmp/flake/nix/" in containerfile
    assert "!nix/*.nix" in (REPO_ROOT / ".dockerignore").read_text().splitlines()
    assert "lib.optionalString cfg.claudeCode.enable" in containerfile
    assert "'.#devcontainer-ci'" in _task_dry_run("devcontainer", "CI=true")
    assert "'.#devcontainer'" in _task_dry_run("devcontainer", "CI=")


def test_devcontainer_stages_the_packaged_formatter_and_build_tool_sources():
    """The shell's btrc-format and btrc-build are built from the staged flake, not the bind-mounted checkout."""
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()
    admitted = (REPO_ROOT / ".dockerignore").read_text().splitlines()

    assert "COPY --chown=${uid}:${uid} src/tools/formatter/ /tmp/flake/src/tools/formatter/" in containerfile
    assert "!src/tools/formatter/**" in admitted
    assert "COPY --chown=${uid}:${uid} src/tools/build/ /tmp/flake/src/tools/build/" in containerfile
    assert "!src/tools/build/**" in admitted
    assert "COPY --chown=${uid}:${uid} src/tools/goals/ /tmp/flake/src/tools/goals/" in containerfile
    assert "!src/tools/goals/**" in admitted


def test_devcontainer_entrypoint_loads_devshell_once_for_direct_commands(tmp_path):
    """Direct podman commands (btrc-build, python3, env) bypass BASH_ENV unless the image entrypoint enters the dev shell."""
    containerfile = (DEVCONTAINER_CONFIG / "containerfile.nix").read_text()
    assert 'ENTRYPOINT ["${home}/.local/bin/btrc-devcontainer-entrypoint"]' in containerfile
    assert "unset BASH_ENV" in containerfile

    # Execute the exact entrypoint script logic against a mock ~/.nix-devshell.sh.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    counter = tmp_path / "source-count"
    devshell = fake_home / ".nix-devshell.sh"
    devshell.write_text(
        f'echo x >> "{counter}"\n'
        'export IN_NIX_SHELL="impure"\n'
        'export BTRC_NATIVE_HEADER_READER="/nix/store/mock/bin/btrc-native-header"\n'
    )
    entrypoint = tmp_path / "btrc-devcontainer-entrypoint"
    entrypoint.write_text(
        "#!/bin/bash\n"
        'if [ -z "${IN_NIX_SHELL:-}" ] && [ -r "${HOME}/.nix-devshell.sh" ]; then\n'
        '  . "${HOME}/.nix-devshell.sh"\n'
        "fi\n"
        "unset BASH_ENV\n"
        '[ "$#" -gt 0 ] || set -- bash\n'
        'exec "$@"\n'
    )
    entrypoint.chmod(0o755)
    base_env = {"PATH": os.environ["PATH"], "HOME": str(fake_home), "BASH_ENV": str(devshell)}

    # 1. Direct non-bash command (like `podman run ... btrc-build task ...`) gets the devshell env once.
    direct = subprocess.run(
        [
            str(entrypoint),
            sys.executable,
            "-c",
            'import os; print(os.environ.get("BTRC_NATIVE_HEADER_READER", ""), os.environ.get("BASH_ENV", "UNSET"))',
        ],
        env=base_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert direct.stdout.strip() == "/nix/store/mock/bin/btrc-native-header UNSET"
    assert len(counter.read_text().splitlines()) == 1

    # 2. A child bash command (like `.github/ci/virtual-display.sh`) inherits the env without re-sourcing.
    counter.unlink()
    nested = subprocess.run(
        [str(entrypoint), "bash", "-c", 'printf "%s %s\\n" "${BTRC_NATIVE_HEADER_READER:-}" "${BASH_ENV:-UNSET}"'],
        env=base_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert nested.stdout.strip() == "/nix/store/mock/bin/btrc-native-header UNSET"
    assert len(counter.read_text().splitlines()) == 1

    # 3. Even when BASH_ENV is unset, the entrypoint still sources ~/.nix-devshell.sh once.
    counter.unlink()
    no_bash_env = {"PATH": os.environ["PATH"], "HOME": str(fake_home)}
    fallback = subprocess.run(
        [str(entrypoint), sys.executable, "-c", 'import os; print(os.environ.get("BTRC_NATIVE_HEADER_READER", ""))'],
        env=no_bash_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert fallback.stdout.strip() == "/nix/store/mock/bin/btrc-native-header"
    assert len(counter.read_text().splitlines()) == 1


def test_btrcc_c_rebuilds_for_every_input_category():
    if str(REPO_ROOT / ".github" / "ci") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / ".github" / "ci"))
    import tasks as workspace_tasks

    tracked_inputs = {p.relative_to(REPO_ROOT).as_posix() for p in workspace_tasks._btrcc_inputs(REPO_ROOT)}
    representative_inputs = [
        "src/compiler/python/ir/lowering/lowerer.py",
        "src/compiler/btrc/ir/lowering/Lowerer.btrc",
        "src/stdlib/Core/Collections/Vector.btrc",
        "src/language/grammar.ebnf",
        "src/language/ast.asdl",
        "src/compiler/python/syntax/ast/generated.py",
        "src/compiler/btrc/generated/ast/Node.btrc",
    ]
    for source in representative_inputs:
        assert source in tracked_inputs, source


def test_native_btrcc_rebuilds_from_changed_selfhost_source():
    output = _task_dry_run("btrcc")

    assert "python3 -m src.compiler.build transpile" in output
    generated = "dist/btrcc-macos-native.c" if platform.system() == "Darwin" else "dist/btrcc-linux-native.c"
    assert f"compile --input {generated} --output bin/btrcc --" in output


def test_windows_btrcc_builds_the_host_entrypoint_without_unix_reader():
    output = _task_dry_run("btrcc-windows-x64")
    assert "src/compiler/btrc/cli/WindowsMain.btrc" in output
    assert "src/compiler/btrc/BtrccMain.btrc" not in output
    assert "compile --input dist/btrcc-windows.c --output build/btrcc/windows-x64/btrcc.exe --" in output


def test_btrcc_checks_ast_dependencies_before_transpiling():
    output = _task_dry_run("btrcc-release-c-linux")

    generated_check = "python3 -m src.compiler.codegen.main check"
    transpile = "python3 -m src.compiler.build transpile"
    assert generated_check in output
    assert output.index(generated_check) < output.index(transpile)


def test_btrcc_release_targets_publish_bundles_not_raw_dist_binaries():
    linux = _task_dry_run("btrcc-linux-x64")
    windows = _task_dry_run("btrcc-windows-x64")

    assert "--output build/btrcc/linux-x64/btrcc --" in linux
    assert "--binary build/btrcc/linux-x64/btrcc --target linux-x64" in linux
    assert "--output build/btrcc/windows-x64/btrcc.exe --" in windows
    assert "--target windows-x64 --output-dir dist" in windows
    assert "src.compiler.codegen.main check" in linux + windows


# Each Unix bundle: its release C file, the row that file is generated for, the
# other row whose identity the gate proves, and the other OS's file it must not use.
RELEASE_C_BUNDLES = {
    "btrcc-linux-x64": ("dist/btrcc.c", "linux-x86_64", "linux-aarch64", "linux-x64", "dist/btrcc-macos.c"),
    "btrcc-linux-arm64": ("dist/btrcc.c", "linux-x86_64", "linux-aarch64", "linux-arm64", "dist/btrcc-macos.c"),
    "btrcc-macos-x64": ("dist/btrcc-macos.c", "macos-x86_64", "macos-aarch64", "macos-x64", "dist/btrcc.c"),
    "btrcc-macos-arm64": ("dist/btrcc-macos.c", "macos-x86_64", "macos-aarch64", "macos-arm64", "dist/btrcc.c"),
}


@pytest.mark.parametrize("bundle", sorted(RELEASE_C_BUNDLES))
def test_release_c_files_are_generated_for_their_rows_and_checked_per_row(bundle: str):
    """Each release C file is generated for an explicit row, never the host, and
    the gate proves it byte-identical for its other architecture through an
    incremental stamp."""

    c_file, row, checked_row, build, other_file = RELEASE_C_BUNDLES[bundle]
    output = _task_dry_run(bundle)
    stamp = f"build/btrcc/release-c/{checked_row}"

    assert f"BtrccMain.btrc --target {row} --output {c_file}" in output
    assert f"--target {checked_row} --output {stamp}.c" in output
    assert f"cmp -s {c_file} {stamp}.c" in output
    assert f"compile --input {c_file} --output build/btrcc/{build}/btrcc --" in output
    assert other_file not in output


def test_windows_release_c_and_samples_are_generated_for_windows_x86_64():
    windows = _task_dry_run("test-windows")

    assert "WindowsMain.btrc --target windows-x86_64 --output dist/btrcc-windows.c" in windows
    assert "--no-cache --target windows-x86_64 -o dist/win_sample.c" in windows
    assert "--no-cache --target windows-x86_64 -o dist/win_paths.c" in windows


def test_explicit_generation_target_forces_regeneration_without_aliases():
    output = _task_dry_run("generate")

    assert "python3 -m src.compiler.codegen.main generate" in output
    # One target regenerates every catalog; the per-AST aliases and the longer name were removed.
    tasks = _manifest_tasks()
    assert "ast-generate" not in tasks
    assert "compiler-codegen-generate" not in tasks


def test_clean_covers_generated_and_runtime_build_directories():
    output = _task_dry_run("clean")
    tasks_src = TASKS_SCRIPT.read_text(encoding="utf-8")

    for path in [
        "dist",
        "build/generated",
        "build/out",
        "build/btrcc",
        "coverage.json",
        "build/tools/vscode",
        "build/stdlib",
    ]:
        assert path in output, path
    assert "build/temp.*" in tasks_src
    assert ".coverage.*" in tasks_src
    assert '".dSYM"' in tasks_src
    assert '(".pyc", ".o")' in tasks_src
    assert "test_*.c" not in tasks_src


def test_linux_ci_script_defaults_to_the_workspace_targets_as_separate_words():
    script = (REPO_ROOT / ".github" / "ci" / "linux-ci.sh").read_text()
    tasks_src = TASKS_SCRIPT.read_text(encoding="utf-8")
    assert 'os.environ.get("LINUX_CI_TARGETS") or "gpu test"' in tasks_src

    assert '"${@:-' not in script
    assert "  set -- gpu test\n" in script
    assert script.rstrip().endswith('"$@"')
    assert "Four things differ" in script


def test_linux_ci_script_keeps_the_containers_bin_off_the_host_checkout():
    """A Linux bin/btrcc built in the container never replaces the host's (a Mach-O on the Mac)."""
    script = (REPO_ROOT / ".github" / "ci" / "linux-ci.sh").read_text()
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))

    assert 'mkdir -p "$private/bin"' in code
    assert 'mounts+=(-v "$private/bin:/workspace/bin")' in code
    # The private bin/ is mounted over the workspace, so it follows it.
    assert code.index('mounts=(-v "$repo:/workspace")') < code.index('"$private/bin:/workspace/bin"')


def test_ast_generation_is_validated_before_atomic_replacement():
    sources = _build_sources()
    verification = (REPO_ROOT / "src" / "compiler" / "codegen" / "verification.py").read_text()

    assert "tempfile.mkstemp" in verification
    assert "os.replace(temporary, target)" in verification
    assert "> src/compiler/python/syntax/ast/generated.py" not in sources
    assert "> src/compiler/btrc/generated/ast/Node.btrc" not in sources


def test_extension_build_uses_locked_dependencies():
    manifest_text = (REPO_ROOT / "src" / "tools" / "vscode" / "package.json").read_text()
    manifest = json.loads(manifest_text)
    output = _task_dry_run("extension")

    assert "node src/tools/vscode/packaging/prepare.js" in output
    assert "npm ci" in output and "npm test" in output and "npm run package" in output
    assert manifest["scripts"]["typecheck"] == "tsc --noEmit"
    assert manifest["scripts"]["test"] == (
        "npm run typecheck && npm run compile && npm run esbuild-test-modules "
        "&& node --test ../../../tests/unit/vscode/*.test.js"
    )
    assert manifest["engines"]["vscode"] == "^1.85.0"
    assert manifest["devDependencies"]["@types/vscode"] == "1.85.0"
    assert manifest["devDependencies"]["@types/node"].startswith("^18.")
    assert (REPO_ROOT / "src" / "tools" / "vscode" / "package-lock.json").exists()
    assert output.index("src.compiler.codegen.main check") < output.index("npm ci")
    assert "python3 -m src.compiler.codegen.main check" in output


def test_python_wheel_preserves_import_namespace_and_runtime_sources():
    config = tomllib.loads((REPO_ROOT / "src/compiler/python/pyproject.toml").read_text())
    setuptools = config["tool"]["setuptools"]
    discovery = setuptools["packages"]["find"]
    package_data = setuptools["package-data"]["*"]

    assert config["project"]["readme"] == "README.md"
    assert discovery["where"] == ["."]
    assert "src*" in discovery["include"]
    assert "src.tools.vscode*" in discovery["exclude"]
    assert {"*.asdl", "*.btrc", "*.ebnf", "btrc.headers", "btrc.lock", "btrc.symbols"} <= set(package_data)
    assert "exclude-package-data" not in setuptools
    # Every tracked runtime input under a packaged directory reaches the wheel.
    tracked = subprocess.run(
        ["git", "ls-files", "src"], cwd=REPO_ROOT, check=True, capture_output=True, text=True, timeout=TOOL_TIMEOUT
    ).stdout.split()
    unpackaged = [
        path
        for path in tracked
        if not path.startswith("src/tools/vscode/")
        and path != "src/compiler/python/pyproject.toml"
        and not path.endswith(".py")
        and not any(fnmatch.fnmatch(path.rsplit("/", 1)[-1], pattern) for pattern in package_data)
    ]
    assert unpackaged == []
    for target in ("wheel", "package"):
        output = _task_dry_run(target)
        check = next(line for line in output.splitlines() if line.startswith("check-wheel "))
        required = check.split(" dist/btrc-*.whl ", 1)[1].split()
        assert {"src/language/grammar.ebnf", "src/stdlib/btrc.lock", "src/stdlib/btrc.symbols"} <= set(required)
        assert {path for path in tracked if path.endswith("/btrc.headers")} <= set(required)
        # A required path the tree no longer tracks fails every packaging run.
        assert sorted(set(required) - set(tracked)) == []
    hosted_tables = REPO_ROOT / "src/compiler/btrc/generated/hosted_abi/Tables.btrc"
    assert hosted_tables.is_file()
    hosted_source = hosted_tables.read_text()
    assert "class GeneratedHostedAbi" in hosted_source
    assert '#include "' not in hosted_source


def test_nix_runtime_packages_use_the_filtered_runtime_source():
    flake = (REPO_ROOT / "flake.nix").read_text()

    assert 'export PYTHONPATH="${runtimeSource}' in flake
    # The compiler's package holds what the compiler imports and no more: every
    # program a consumer builds has it among its inputs, so the language server
    # in it would rebuild them all on an editor-only commit.
    compiler = flake[flake.index("btrcpy = pkgs.writeShellApplication") : flake.index("btrccExecutable = ")]
    assert 'export PYTHONPATH="${compilerSource}' in compiler and "runtimeSource" not in compiler
    prefixes = flake[flake.index("compilerPrefixes = [") : flake.index("runtimePrefixes = ")]
    assert '"src/compiler/python/"' in prefixes and "src/tools" not in prefixes
    imported = {
        line.split()[1].split(".")[1]
        for path in (REPO_ROOT / "src" / "compiler" / "python").rglob("*.py")
        for line in path.read_text().splitlines()
        if line.startswith(("from src.", "import src."))
    }
    assert imported <= {"compiler", "language", "runtime", "stdlib"}, imported
    assert "runtimeInputs = [ pkgs.python314 pkgs.git ];" in flake
    assert "runtimeInputs = [ lspPython pkgs.git ];" in flake
    assert '"src/compiler/python/"' in flake
    assert '"src/tools/lsp/"' in flake
    assert '"src/compiler/python/tests/"' not in flake
    assert '"src/tools/lsp/tests/"' not in flake


def test_wheel_target_removes_stale_setuptools_outputs_before_building():
    tasks_src = TASKS_SCRIPT.read_text(encoding="utf-8")
    output = _task_dry_run("wheel")

    assert '"build/lib", "build/python-package", "btrc.egg-info", "src/btrc.egg-info"' in tasks_src
    assert '"btrc-*.whl"' in tasks_src and '"btrc-*.tar.gz"' in tasks_src
    assert "src.compiler.codegen.main check" in output
    assert "python3 -m build --wheel --no-isolation" in output


def test_package_target_builds_wheel_from_sdist():
    tasks_src = TASKS_SCRIPT.read_text(encoding="utf-8")
    output = _task_dry_run("package")

    assert '"build/lib", "build/python-package", "btrc.egg-info", "src/btrc.egg-info"' in tasks_src
    assert "src.compiler.codegen.main check" in output
    # With no --wheel/--sdist selector, `build` creates the sdist first and
    # builds the wheel from that clean source artifact.
    assert "python3 -m build --no-isolation" in output


def test_strict_c11_target_treats_extensions_as_errors():
    output = _task_dry_run("test-c11-one", "C11_CC=clang", "C11_OPT=O2")
    assert "-std=c11 -pedantic-errors -Wall -Wextra -Werror -O2" in output


def test_gcc16_c11_executables_keep_strict_warnings_with_startup_tls():
    for opt in ("O0", "O1", "O2", "O3"):
        row = _task_dry_run("test-c11-one", "C11_CC=gcc-16", f"C11_OPT={opt}")
        assert f"-std=c11 -pedantic-errors -Wall -Wextra -Werror -{opt} -ftls-model=initial-exec" in row
    for other in ("clang", "gcc"):
        assert "-ftls-model=" not in _task_dry_run("test-c11-one", f"C11_CC={other}")


def _c11_cells(output: str) -> list[tuple[str, str]]:
    cells = re.findall(r"--skip-report=build/skip-report-c11-([a-z0-9-]+)-(O[0-3])\.json", output)
    failures = re.findall(r"--failure-report=build/failure-report-c11-([a-z0-9-]+)-(O[0-3])\.jsonl", output)
    assert failures == cells
    return cells


def test_c11_gate_runs_each_ci_configuration_through_the_shard_target():
    """test-c11 runs the CI c11 cells in order through one shared cell helper."""
    output = _task_dry_run("test-c11")
    compilers = ("gcc", "clang", "gcc-16") if platform.system() == "Linux" else ("gcc", "clang")

    assert _c11_cells(output) == [(cc, opt) for cc in compilers for opt in ("O0", "O2")]
    assert TASKS_SCRIPT.read_text(encoding="utf-8").count("-std=c11 -pedantic-errors -Wall -Wextra -Werror") == 1


def test_c11_cells_at_o1_and_o3_run_in_the_nightly_set_and_none_is_dropped():
    compilers = ("gcc", "clang", "gcc-16") if platform.system() == "Linux" else ("gcc", "clang")
    gate = _c11_cells(_task_dry_run("test-c11"))
    nightly = _c11_cells(_task_dry_run("test-nightly"))

    assert nightly == [(cc, opt) for cc in compilers for opt in ("O1", "O3")]
    assert sorted(gate + nightly) == sorted((cc, opt) for cc in compilers for opt in ("O0", "O1", "O2", "O3"))
    # A CI row is one C compiler's cells in sequence: the gate's, or the nightly ones.
    assert _c11_cells(_task_dry_run("test-c11-compiler", "C11_CC=clang")) == [("clang", "O0"), ("clang", "O2")]
    row = _task_dry_run("test-c11-compiler", "C11_CC=clang", "C11_SET=nightly")
    assert _c11_cells(row) == [("clang", "O1"), ("clang", "O3")]


def test_c11_cells_of_one_run_share_their_generated_c():
    shared = f"BTRC_TEST_CORPUS_C={(REPO_ROOT / 'build/corpus-c').resolve()}"
    for target in (("test-c11",), ("test-c11-compiler", "C11_CC=gcc"), ("test-nightly",)):
        output = _task_dry_run(*target)
        cells = [line for line in output.splitlines() if "BTRC_CFLAGS=" in line]
        assert len(cells) >= 2 and all(shared in line for line in cells), target
    # A cell run on its own, and every gate that is not a C11 cell, transpiles for itself.
    for target in ("test-c11-one", "test-shard-corpus-python", "test-shard-corpus-btrc", "test"):
        assert "BTRC_TEST_CORPUS_C" not in _task_dry_run(target), target


def test_plain_pytest_includes_debug_adapter_tests():
    config = tomllib.loads((REPO_ROOT / "src/compiler/python/pyproject.toml").read_text())

    assert "tests" in config["tool"]["pytest"]["ini_options"]["testpaths"]
    # No test module is named *_test.py; the glob only widened collection.
    assert config["tool"]["pytest"]["ini_options"]["python_files"] == ["test_*.py", "runner.py"]
    assert "src/tools/debug/tests" not in config["tool"]["pytest"]["ini_options"]["testpaths"]


def test_ci_builds_installable_artifacts_and_pins_external_actions():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    windows = (REPO_ROOT / ".github" / "workflows" / "windows.yml").read_text()

    assert "btrc-build task package extension" in ci
    assert (
        "nix build .#btrc .#btrc-lsp .#btrc-vscode-extension .#checks.x86_64-linux.gpu-runtime-package "
        ".#checks.x86_64-linux.native-package-plan .#checks.x86_64-linux.build-package "
        ".#checks.x86_64-linux.formatter-starts --no-link"
    ) in ci
    # After the release builds, the generator's own check and a clean tree
    # stand in for a hand-kept list of generated paths that went stale.
    verify = ci.split("Verify release builds did not mutate", 1)[1].split("\n\n", 1)[0]
    assert "nix develop --command btrc-build task generated-check" in verify
    assert 'test -z "$(git status --porcelain --untracked-files=all)"' in verify
    assert "paths=(" not in verify
    assert "@main" not in ci + windows
    assert "actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd" in ci
    assert "actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd" in windows
    assert "actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405" in windows
    assert "DeterminateSystems/determinate-nix-action@c70cb8ae92d68c66953db28a26a63db1665bc837" in ci
    assert "DeterminateSystems/magic-nix-cache-action@908b263ff629f4cc17666315b7fd3ec127c6244d" in ci
    assert '$ver = "0.16.0"' in windows
    assert "68659eb5f1e4eb1437a722f1dd889c5a322c9954607f5edcf337bc3684a75a7e" in windows
    assert "Get-FileHash -Algorithm SHA256 zig.zip" in windows
