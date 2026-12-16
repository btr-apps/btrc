"""Tests for the pure-BTRC declarative `btrc-build` CLI (`src/tools/build/`).

Covers:
1. Compiling `src/tools/build/Main.btrc` into a real native binary with zero
   `-Wall -Wextra` warnings and `btrc-format check` compliance.
2. Extended `btrc.toml` parsing (workspace, defaults, multiple `[bin.*]`,
   glob + runner `[tests.*]`, `[checks]` pure + layering rules, `[task.*]`,
   comments, inline tables, arrays, and precise error diagnostics).
3. End-to-end execution on a multi-package sample BTRC workspace:
   - Parallel builds (`--jobs 2`) + `build/btrc-state` `0700` permissions
   - Globbed unit tests (including ASan+UBSan) + runner tests + `--filter`
   - Built-in `check` (pure-BTRC, package layering, `btrc-format`) passing on
     clean code (respecting `pure_allow_paths` and ignoring string/comment text)
     and catching synthetic raw-C, layering, and formatting violations
   - `run` with default args and `--` passthrough flags, `list`, `task`,
     `clean` / `clean --all`, and `--dry-run`
4. Prototype `btrdaw`-shaped workspace manifest validation (`list`, `--dry-run`,
   and `check --pure --layers`).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import platform
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT, TOOL_TIMEOUT, TRANSPILE_TIMEOUT

REPO = Path(__file__).resolve().parents[3]
BUILD_PKG_DIR = REPO / "src" / "tools" / "build"
BUILD_MAIN = BUILD_PKG_DIR / "Main.btrc"


def _repo_python_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO)
    env["BTRC_HOME"] = str(REPO / "src")
    env["BTRC_PYTHON"] = sys.executable
    env["NO_COLOR"] = "1"
    if compiler := env.get("BTRC_TEST_BTRCC"):
        env["BTRCC"] = compiler
    elif (REPO / "bin" / "btrcc").is_file():
        env.setdefault("BTRCC", str(REPO / "bin" / "btrcc"))
    fmt = shutil.which("btrc-format")
    if fmt:
        env["BTRC_FORMAT"] = fmt
    if extra:
        # The devcontainer's shell startup file resets PKG_CONFIG_PATH when
        # the pkg-config wrapper starts. Keep the fixture's explicit search path.
        if "PKG_CONFIG_PATH" in extra:
            env.pop("BASH_ENV", None)
        env.update(extra)
    return env


def _compile_btrc_build(output_dir: Path) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """Compile `src/tools/build/Main.btrc` with `btrcpy` + `btrc-native-plan`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_c = output_dir / "btrc-build.c"
    link_plan = output_dir / "btrc-build.plan.json"
    binary = output_dir / ("btrc-build.exe" if os.name == "nt" else "btrc-build")
    env = _repo_python_env()

    transpile = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--strict-imports",
            "--no-cache",
            "--emit-link-plan",
            str(link_plan),
            str(BUILD_MAIN),
            "-o",
            str(generated_c),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=TRANSPILE_TIMEOUT,
    )
    assert transpile.returncode == 0, f"btrcpy failed:\n{transpile.stdout}\n{transpile.stderr}"

    link = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "src.runtime.link_plan.native_plan",
            "--plan",
            str(link_plan),
            "--generated-c",
            str(generated_c),
            "--output",
            str(binary),
            "--compile-flag",
            "-Wall",
            "--compile-flag",
            "-Wextra",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=C_COMPILE_TIMEOUT,
    )
    assert link.returncode == 0, f"btrc-native-plan failed:\n{link.stdout}\n{link.stderr}"
    assert binary.is_file()
    # A standalone pytest run has no shard compiler or make-built bin/btrcpy.
    # Give btrc-build its normal sibling launcher in the fixture's own bin.
    if os.name == "posix":
        wrapper = output_dir / "btrcpy"
        wrapper.write_text(
            "#!/usr/bin/env python3\nfrom src.compiler.python.main import main\nraise SystemExit(main())\n"
        )
        wrapper.chmod(0o755)
    return binary, link


@pytest.fixture(scope="module")
def btrc_build_compile_result(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    return _compile_btrc_build(tmp_path_factory.mktemp("btrc-build-bin"))


@pytest.fixture(scope="module")
def btrc_build_bin(btrc_build_compile_result: tuple[Path, subprocess.CompletedProcess[str]]) -> Path:
    return btrc_build_compile_result[0]


def _run_cli(
    binary: Path,
    args: list[str],
    *,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = _repo_python_env(extra_env)
    return subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _format_paths(paths: list[Path]) -> None:
    fmt = shutil.which("btrc-format")
    cmd = (
        [fmt, "write", *[str(p) for p in paths]]
        if fmt
        else [
            sys.executable,
            "-m",
            "src.tools.formatter",
            "write",
            *[str(p) for p in paths],
        ]
    )
    res = subprocess.run(
        cmd, cwd=REPO, env=_repo_python_env(), capture_output=True, text=True, check=False, timeout=TOOL_TIMEOUT
    )
    assert res.returncode == 0, f"btrc-format write failed:\n{res.stdout}\n{res.stderr}"


def _create_sample_workspace(root: Path) -> Path:
    """Create a realistic multi-package BTRC workspace for end-to-end tests."""
    _write_text(
        root / "btrc.toml",
        """# Sample multi-package BTRC workspace manifest
manifest-version = 1

[package]
name = "sample_workspace"
exports = []

[dependencies]
sample_core = { path = "packages/core" }
sample_app = { path = "packages/app" }

[workspace]
members = ["packages/*"]
build_dir = "build"

[defaults]
strict_imports = true
module_units = false
jobs = "auto"
target = "host"

[bin.cli-alpha]
entry = "packages/app/src/AlphaMain.btrc"
module_units = false

[bin.cli-beta]
entry = "packages/app/src/BetaMain.btrc"
module_units = false
args = ["--default-tag"]
bundle_name = "SampleBeta"
bundle_id = "dev.sample.beta"
bundle_icon = "assets/AppIcon.icns"

[tests.unit]
glob = "tests/unit/Test*.btrc"
module_units = false
sanitizers = ["asan", "ubsan"]

[tests.smoke-runner]
run = "cli-beta"
args = ["--smoke"]
env = { SMOKE_MODE = "1", SMOKE_LABEL = "runner-ok" }
timeout_seconds = 30

[checks]
format = true
pure_btrc = true
pure_roots = ["packages", "tests"]
pure_allow_paths = ["tests/support/"]
layers = { core = [], app = ["core"] }

[task.say-hi]
description = "Print a greeting from task runner"
cmd = ["/bin/sh", "-c", "printf 'hello-from-task\\n'"]
""",
    )

    # Package 1: packages/core
    _write_text(
        root / "packages" / "core" / "btrc.toml",
        """manifest-version = 1

[package]
name = "sample_core"
exports = ["MathOps"]
""",
    )
    _write_text(
        root / "packages" / "core" / "src" / "MathOps.btrc",
        """//! Pure math helpers; comments like #include <stdio.h> and malloc(8) are ignored.

class MathOps {
\tclass int add(int a, int b) { return a + b; }

\tclass string docHint() { return "strings with extern, int*, malloc(1), and -> are safe"; }
}
""",
    )

    # Package 2: packages/app (depends on sample_core)
    _write_text(
        root / "packages" / "app" / "btrc.toml",
        """manifest-version = 1

[package]
name = "sample_app"
exports = ["AlphaMain", "BetaMain"]

[dependencies]
sample_core = { path = "../core" }
""",
    )
    _write_text(
        root / "packages" / "app" / "src" / "AlphaMain.btrc",
        """import Library.System.Terminal.Console;
import sample_core.MathOps;

int main() {
\tint sum = MathOps.add(20, 22);
\tConsole.log(f"alpha:{sum}");
\treturn sum == 42 ? 0 : 1;
}
""",
    )
    _write_text(
        root / "packages" / "app" / "src" / "BetaMain.btrc",
        """import Library.System.Platform;
import Library.System.Terminal.Console;
import sample_core.MathOps;

int main(Vector<string> args) {
\tstring mode = Environment.get("SMOKE_MODE", "0");
\tstring label = Environment.get("SMOKE_LABEL", "none");
\tConsole.log(f"beta:{MathOps.add(3, 4)} mode={mode} label={label} args={args.join(",")}");
\treturn 0;
}
""",
    )

    # Tests package
    _write_text(
        root / "tests" / "btrc.toml",
        """manifest-version = 1

[package]
name = "sample_tests"
exports = []

[dependencies]
sample_core = { path = "../packages/core" }
sample_app = { path = "../packages/app" }
""",
    )
    _write_text(
        root / "tests" / "unit" / "TestMath.btrc",
        """import sample_core.MathOps;

int main() {
\tif (MathOps.add(10, 5) != 15) { return 1; }
\tif (MathOps.docHint().isEmpty()) { return 1; }
\treturn 0;
}
""",
    )
    _write_text(
        root / "tests" / "unit" / "TestStrings.btrc",
        """int main() {
\tstring joined = ["btrc", "build"].join("-");
\treturn joined == "btrc-build" ? 0 : 1;
}
""",
    )
    # Allowed raw-C fixture under pure_allow_paths = ["tests/support/"]
    _write_text(
        root / "tests" / "support" / "AllowedShim.btrc",
        """// Allowed by pure_allow_paths so PureChecker skips raw-C rules here.
int main() {
\t// Intentional raw pointer syntax only in allow-listed support path:
\tvoid* allowed = null;
\treturn allowed == null ? 0 : 1;
}
""",
    )

    _format_paths([root / "packages", root / "tests"])
    return root


class TestBuildCliCompilationAndHygiene:
    def test_compiles_with_zero_wall_wextra_warnings_and_help(
        self, btrc_build_compile_result: tuple[Path, subprocess.CompletedProcess[str]]
    ) -> None:
        binary, link = btrc_build_compile_result
        assert "warning:" not in link.stderr.lower(), f"Unexpected C warnings:\n{link.stderr}"
        assert "warning:" not in link.stdout.lower(), f"Unexpected C warnings:\n{link.stdout}"

        res = _run_cli(binary, ["--help"], cwd=REPO)
        assert res.returncode == 0, res.stderr
        for subcmd in ("build", "test", "check", "run", "task", "clean", "list"):
            assert subcmd in res.stdout

    def test_tools_build_passes_format_check(self) -> None:
        fmt = shutil.which("btrc-format")
        cmd = (
            [fmt, "check", str(BUILD_PKG_DIR)]
            if fmt
            else [
                sys.executable,
                "-m",
                "src.tools.formatter",
                "check",
                str(BUILD_PKG_DIR),
            ]
        )
        res = subprocess.run(
            cmd, cwd=REPO, env=_repo_python_env(), capture_output=True, text=True, check=False, timeout=TOOL_TIMEOUT
        )
        assert res.returncode == 0, f"btrc-format check failed:\n{res.stdout}\n{res.stderr}"

    def test_tools_build_passes_its_own_pure_check(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        proto_manifest = tmp_path / "self-check.toml"
        _write_text(
            proto_manifest,
            """manifest-version = 1

[checks]
format = false
pure_btrc = true
pure_roots = ["src/tools/build"]
""",
        )
        res = _run_cli(
            btrc_build_bin,
            ["--manifest", str(proto_manifest), "--dir", str(REPO), "check", "--pure"],
            cwd=REPO,
        )
        assert res.returncode == 0, f"Self pure-BTRC check failed:\n{res.stdout}\n{res.stderr}"
        assert "PASSED" in res.stdout


class TestManifestParsingAndDiagnostics:
    def test_list_parses_full_extended_manifest(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = _create_sample_workspace(tmp_path / "ws")
        res = _run_cli(btrc_build_bin, ["list"], cwd=ws)
        assert res.returncode == 0, f"list failed:\n{res.stdout}\n{res.stderr}"
        assert "package:   sample_workspace" in res.stdout
        assert "build_dir: build" in res.stdout
        assert "members:   packages/*" in res.stdout
        assert "cli-alpha" in res.stdout
        assert "cli-beta" in res.stdout
        assert "bundle=SampleBeta" in res.stdout
        assert "unit" in res.stdout
        assert "sanitizers=address,undefined" in res.stdout
        assert "smoke-runner" in res.stdout
        assert "run=cli-beta" in res.stdout
        assert "layers:    core, app" in res.stdout
        assert "say-hi" in res.stdout

    @pytest.mark.parametrize(
        ("toml_body", "expected_fragment"),
        [
            ('[workspace]\nbuild_dir = "build"\n', "manifest-version"),
            ("manifest-version = 2\n", "unsupported manifest-version"),
            ("manifest-version = 1\n[bogus]\nx = 1\n", "unexpected key 'bogus'"),
            ("manifest-version = 1\n[workspace]\nunknown_opt = true\n", "unexpected key 'unknown_opt'"),
            ("manifest-version = 1\n[bin.app]\nmodule_units = true\n", "required key 'entry'"),
            ('manifest-version = 1\n[bin.app]\nentry = "../outside.btrc"\n', "must not escape"),
            ("manifest-version = 1\n[tests.empty]\ntimeout_seconds = 10\n", "either 'glob' or 'run'"),
            (
                'manifest-version = 1\n[bin.a]\nentry = "a.btrc"\n[tests.both]\nglob = "t/*.btrc"\nrun = "a"\n',
                "cannot declare both 'glob' and 'run'",
            ),
            ('manifest-version = 1\n[tests.badrun]\nrun = "missing-bin"\n', "unknown binary 'missing-bin'"),
            (
                'manifest-version = 1\n[tests.badsan]\nglob = "t/*.btrc"\nsanitizers = ["bogus"]\n',
                "unsupported sanitizer 'bogus'",
            ),
            ('manifest-version = 1\n[defaults]\njobs = "fast"\n', 'expected "auto" or a positive integer'),
            ("manifest-version = 1\n[defaults]\njobs = 0\n", "jobs must be between 1 and 64"),
            ('manifest-version = 1\n[defaults]\ntarget = "mars-mips"\n', "unsupported target 'mars-mips'"),
            ("manifest-version = 1\n[task.empty]\ncmd = []\n", "must not be empty"),
            ("manifest-version = 1\n[checks]\nmax_class_loc = -1\n", "expected a non-negative integer"),
            ("manifest-version = 1\n[checks]\nwarn_class_loc = -5\n", "expected a non-negative integer"),
            ("manifest-version = 1\n[bin.broken\n", "expected ']'"),
        ],
    )
    def test_invalid_manifest_diagnostics(
        self, btrc_build_bin: Path, tmp_path: Path, toml_body: str, expected_fragment: str
    ) -> None:
        manifest = tmp_path / "btrc.toml"
        _write_text(manifest, toml_body)
        res = _run_cli(btrc_build_bin, ["--manifest", str(manifest), "list"], cwd=tmp_path)
        assert res.returncode != 0, f"Expected failure for invalid manifest:\n{toml_body}\nstdout:\n{res.stdout}"
        assert expected_fragment in res.stderr, f"Expected {expected_fragment!r} in stderr:\n{res.stderr}"

    def test_unknown_flags_and_commands_rejected(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = _create_sample_workspace(tmp_path / "ws")
        bad_cmd = _run_cli(btrc_build_bin, ["deploy"], cwd=ws)
        assert bad_cmd.returncode == 2
        assert "unknown command" in bad_cmd.stderr

        bad_flag = _run_cli(btrc_build_bin, ["build", "--not-a-flag"], cwd=ws)
        assert bad_flag.returncode == 2
        assert "unknown option" in bad_flag.stderr

    def test_app_sdk_follows_only_local_mac_bundles(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = _create_sample_workspace(tmp_path / "ws")
        developer = "/nix/store/test-apple-sdk"
        layout = "/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"
        shell = {
            "IN_NIX_SHELL": "impure",
            "CI": "",
            "CC": "clang",
            "CXX": "clang++",
            "DEVELOPER_DIR": developer,
            "SDKROOT": developer + layout,
            "BTRC_NATIVE_SYSROOT": "",
        }

        def plan(*args: str, **overrides: str) -> str:
            result = _run_cli(btrc_build_bin, ["build", "--dry-run", *args], cwd=ws, extra_env=shell | overrides)
            assert result.returncode == 0, result.stderr
            return result.stdout

        assert "--ld-path=" not in plan("cli-alpha")
        assert "--ld-path=" not in plan("cli-beta", "--target", "linux-x86_64")
        assert "--ld-path=" not in plan("cli-beta", "--sanitize")
        for key in ("IN_NIX_SHELL", "CI", "CC", "SDKROOT", "BTRC_NATIVE_SYSROOT"):
            assert "--ld-path=" not in plan("cli-beta", **{key: "pinned"})
        if sys.platform != "darwin":
            assert "--ld-path=" not in plan("cli-beta")
            return

        env = {k: v for k, v in os.environ.items() if k not in {"DEVELOPER_DIR", "SDKROOT"}}
        selected = subprocess.run(
            ["/usr/bin/xcode-select", "-p"], env=env, capture_output=True, text=True, timeout=TOOL_TIMEOUT
        )
        if selected.returncode or not Path(selected.stdout.strip() + layout).is_dir():
            assert "--ld-path=" not in plan("cli-beta")
            return
        sdk = subprocess.check_output(
            ["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"], env=env, text=True, timeout=TOOL_TIMEOUT
        ).strip()
        legacy = plan("cli-beta")
        assert shlex.split(legacy).count(f"BTRC_NATIVE_SYSROOT={sdk}") == 2
        assert "--ld-path=" in legacy and "-nostdinc++" in legacy
        with (ws / "btrc.toml").open("a", encoding="utf-8") as manifest:
            manifest.write('\n[bundle]\nbin = "cli-beta"\nid = "dev.sample.beta"\nhelpers = ["cli-alpha"]\n')
        assert shlex.split(plan("cli-alpha", "cli-beta")).count(f"BTRC_NATIVE_SYSROOT={sdk}") == 4

    def test_dry_run_plans_flags_sanitizers_and_leaves_disk_clean(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = _create_sample_workspace(tmp_path / "ws")
        build_dir = ws / "build"
        assert not build_dir.exists()

        dev_res = _run_cli(btrc_build_bin, ["build", "--dry-run", "--target", "linux-x86_64", "--jobs", "2"], cwd=ws)
        assert dev_res.returncode == 0, dev_res.stderr
        assert "[dry-run] compile cli-alpha:" in dev_res.stdout
        assert "[dry-run] compile cli-beta:" in dev_res.stdout
        assert "--target linux-x86_64" in dev_res.stdout
        # Development builds compile at -O0 -g and hot units at -O1.
        assert "--optimization 0 --debug-info --hot-optimization 1 --workspace-path " in dev_res.stdout
        assert "--hot-path" not in dev_res.stdout
        assert not build_dir.exists()

        rel_res = _run_cli(btrc_build_bin, ["build", "cli-alpha", "--release", "--dry-run"], cwd=ws)
        assert rel_res.returncode == 0, rel_res.stderr
        assert "--optimization 2" in rel_res.stdout
        assert "--debug-info" not in rel_res.stdout
        assert "--hot-optimization" not in rel_res.stdout

        san_res = _run_cli(btrc_build_bin, ["build", "cli-alpha", "--sanitize", "--dry-run"], cwd=ws)
        assert san_res.returncode == 0, san_res.stderr
        assert "-fsanitize=address,undefined" in san_res.stdout
        assert "-fno-sanitize-recover=all" in san_res.stdout
        if platform.system() == "Darwin" and Path("/usr/bin/clang").is_file():
            assert "--cc /usr/bin/clang" in san_res.stdout
            assert "unset:SDKROOT" in san_res.stdout

        run_res = _run_cli(btrc_build_bin, ["run", "cli-beta", "--dry-run", "--", "--extra", "val"], cwd=ws)
        assert run_res.returncode == 0, run_res.stderr
        assert "[dry-run] run cli-beta:" in run_res.stdout
        assert "--default-tag --extra val" in run_res.stdout
        assert not build_dir.exists()

        manifest = ws / "btrc.toml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + '\n[build]\noptimize = ["nope"]\n', encoding="utf-8")
        unknown_res = _run_cli(btrc_build_bin, ["build", "--dry-run"], cwd=ws)
        assert unknown_res.returncode == 1
        assert "[build].optimize names no package 'nope'" in unknown_res.stderr


class TestPackageComposition:
    def test_list_includes_every_owned_stdlib_child_once(self, btrc_build_bin: Path) -> None:
        root = REPO / "src/stdlib"
        listing = _run_cli(btrc_build_bin, ["--manifest", str(root / "btrc.toml"), "list"], cwd=root)
        assert listing.returncode == 0, listing.stderr
        paths = [
            line.rsplit("(", 1)[-1].removesuffix(")")
            for line in listing.stdout.splitlines()
            if line.strip().startswith("child:")
        ]
        expected = [path.parent.relative_to(root).as_posix() for path in root.rglob("btrc.toml") if path.parent != root]
        assert sorted(paths) == sorted(expected)

    def test_membership_is_recursive_and_independent_of_dependencies(
        self, btrc_build_bin: Path, tmp_path: Path
    ) -> None:
        _write_text(
            tmp_path / "btrc.toml",
            """manifest-version = 1
[package]
name = "kit"
children = ["UI", "Core"]
[dependencies]
external = { path = "Vendor" }
[workspace]
members = ["UI/*"]
[build]
optimize = ["widget"]
[bin.demo]
entry = "Core/Main.btrc"
[checks]
pure_roots = ["Core"]
layers = { Core = [], Tray = [] }
""",
        )
        for directory, name, children in (
            ("UI", "ui", 'children = ["Native"]'),
            ("UI/Native", "native", 'children = ["Tray"]'),
            ("UI/Native/Tray", "widget", '[dependencies]\nparent = { path = ".." }'),
            ("Core", "core", ""),
            ("Vendor", "external", ""),
        ):
            _write_text(
                tmp_path / directory / "btrc.toml",
                f'manifest-version = 1\n[package]\nname = "{name}"\n{children}\n',
            )
            (tmp_path / directory / ".btrc-cache").mkdir()
        _write_text(tmp_path / "Core/Main.btrc", "import widget.Item;\nint main() { return 0; }\n")

        listing = _run_cli(btrc_build_bin, ["list"], cwd=tmp_path)
        assert listing.returncode == 0, listing.stderr
        assert listing.stdout.count("widget (UI/Native/Tray)") == 1
        assert "external (Vendor)" not in listing.stdout
        plan = _run_cli(btrc_build_bin, ["build", "--dry-run"], cwd=tmp_path)
        assert plan.returncode == 0, plan.stderr
        assert plan.stdout.count("--hot-path") == 1
        leaf = tmp_path / "UI/Native/Tray"
        assert any(f"--hot-path {path}" in plan.stdout for path in (leaf, leaf.resolve()))
        layers = _run_cli(btrc_build_bin, ["check", "--layers"], cwd=tmp_path)
        assert layers.returncode != 0
        assert "'Core' may not import 'Tray'" in layers.stderr
        clean = _run_cli(btrc_build_bin, ["clean", "--all", "--dry-run"], cwd=tmp_path)
        assert clean.returncode == 0, clean.stderr
        assert str(leaf.resolve() / ".btrc-cache") in clean.stdout
        assert "Vendor" not in clean.stdout

    @pytest.mark.parametrize(
        ("children", "diagnostic"),
        [
            ('["UI", "UI"]', "duplicates child 'UI'"),
            ('["UI/Native"]', "ASCII identifier"),
            ('[".."]', "ASCII identifier"),
            ('["Missing"]', "missing btrc.toml"),
            ('["UI", "Other"]', "duplicate package identity"),
        ],
    )
    def test_invalid_composition(
        self, btrc_build_bin: Path, tmp_path: Path, children: str, diagnostic: str
    ) -> None:
        _write_text(tmp_path / "btrc.toml", f'manifest-version = 1\n[package]\nname = "kit"\nchildren = {children}\n')
        for directory in ("UI", "Other"):
            _write_text(tmp_path / directory / "btrc.toml", 'manifest-version = 1\n[package]\nname = "ui"\n')
        result = _run_cli(btrc_build_bin, ["list"], cwd=tmp_path)
        assert result.returncode != 0
        assert diagnostic in result.stderr


class TestEndToEndMultiPackageWorkspace:
    def test_e2e_build_test_check_run_task_clean(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = _create_sample_workspace(tmp_path / "e2e-ws")

        # 1. Parallel build of 2 binaries (--jobs 2) + 0700 state dir verification.
        build_res = _run_cli(btrc_build_bin, ["build", "--jobs", "2"], cwd=ws)
        assert build_res.returncode == 0, f"build failed:\n{build_res.stdout}\n{build_res.stderr}"
        assert "Built cli-alpha in " in build_res.stdout
        assert "Built cli-beta in " in build_res.stdout
        assert "Total: 2/2 targets built in " in build_res.stdout

        alpha_bin = ws / "build" / "bin" / "cli-alpha"
        beta_bin = ws / "build" / "bin" / "cli-beta"
        assert alpha_bin.is_file()
        assert beta_bin.is_file()

        state_dir = ws / "build" / "btrc-state"
        assert state_dir.is_dir()
        if os.name != "nt":
            assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700

        alpha_out = subprocess.run([str(alpha_bin)], capture_output=True, text=True, check=True, timeout=RUN_TIMEOUT)
        assert alpha_out.stdout.strip() == "alpha:42"

        # 2. `run` with default args + `--` passthrough args (including `--help`-like flags).
        run_res = _run_cli(btrc_build_bin, ["run", "cli-beta", "--no-build", "--", "--user-flag", "abc"], cwd=ws)
        assert run_res.returncode == 0, f"run failed:\n{run_res.stdout}\n{run_res.stderr}"
        assert "beta:7 mode=0 label=none args=--default-tag,--user-flag,abc" in run_res.stdout

        # 3. Run all test suites (glob unit suite with ASan+UBSan + runner smoke suite).
        test_res = _run_cli(btrc_build_bin, ["test", "--jobs", "2"], cwd=ws)
        assert test_res.returncode == 0, f"test failed:\n{test_res.stdout}\n{test_res.stderr}"
        assert "PASS unit/TestMath" in test_res.stdout
        assert "PASS unit/TestStrings" in test_res.stdout
        assert "PASS smoke-runner/cli-beta" in test_res.stdout
        assert "Tests PASSED: 3/3 passed" in test_res.stdout

        # 4. `--filter` narrows glob suite cleanly.
        filtered = _run_cli(btrc_build_bin, ["test", "unit", "--filter", "Math"], cwd=ws)
        assert filtered.returncode == 0, f"filtered test failed:\n{filtered.stdout}\n{filtered.stderr}"
        assert "PASS unit/TestMath" in filtered.stdout
        assert "TestStrings" not in filtered.stdout
        assert "Tests PASSED: 1/1 passed" in filtered.stdout

        # 5. Full `check` (pure + layers + format) passes cleanly.
        check_ok = _run_cli(btrc_build_bin, ["check"], cwd=ws)
        assert check_ok.returncode == 0, f"check failed:\n{check_ok.stdout}\n{check_ok.stderr}"
        assert "Pure-BTRC & layering check PASSED" in check_ok.stdout
        assert "Format check PASSED" in check_ok.stdout

        # 6. `task` executes custom workspace task.
        task_res = _run_cli(btrc_build_bin, ["task", "say-hi"], cwd=ws)
        assert task_res.returncode == 0, f"task failed:\n{task_res.stdout}\n{task_res.stderr}"
        assert "hello-from-task" in task_res.stdout

        # 7. Synthetic pure-BTRC C leakage violation is caught with exact file:line!
        bad_c_file = ws / "packages" / "core" / "src" / "BadC.btrc"
        _write_text(
            bad_c_file,
            """#include <stdlib.h>
extern "C" void rawFn();
int main() {
\tint* p = (int*)malloc(4);
\tfree(p);
\treturn p->val;
}
""",
        )
        pure_fail = _run_cli(btrc_build_bin, ["check", "--pure"], cwd=ws)
        assert pure_fail.returncode != 0
        assert "BadC.btrc:1:" in pure_fail.stderr
        assert "#include" in pure_fail.stderr
        assert "extern" in pure_fail.stderr
        assert "malloc(" in pure_fail.stderr
        assert "int*" in pure_fail.stderr
        assert "->" in pure_fail.stderr
        bad_c_file.unlink()

        # 8. Synthetic package-layering violation (core importing app) is caught!
        bad_layer_file = ws / "packages" / "core" / "src" / "LayerLeak.btrc"
        _write_text(
            bad_layer_file,
            """import sample_app.AlphaMain;

class LayerLeak {}
""",
        )
        layer_fail = _run_cli(btrc_build_bin, ["check", "--layers"], cwd=ws)
        assert layer_fail.returncode != 0
        assert "LayerLeak.btrc:1:" in layer_fail.stderr
        assert "'core' may not import 'app'" in layer_fail.stderr
        bad_layer_file.unlink()

        # 9. `clean` removes `build/` and `clean --all` also removes `.btrc-cache`.
        member_cache = ws / "packages" / "core" / ".btrc-cache"
        member_cache.mkdir(parents=True)
        (member_cache / "entry.tmp").write_text("cached", encoding="utf-8")

        clean_res = _run_cli(btrc_build_bin, ["clean"], cwd=ws)
        assert clean_res.returncode == 0, clean_res.stderr
        assert not (ws / "build").exists()
        assert member_cache.exists()

        (ws / "build").mkdir()
        clean_all = _run_cli(btrc_build_bin, ["clean", "--all"], cwd=ws)
        assert clean_all.returncode == 0, clean_all.stderr
        assert not (ws / "build").exists()
        assert not member_cache.exists()


LIBRARY_MANIFEST = """manifest-version = 1

[package]
name = "library_workspace"
exports = []

[bin.app]
entry = "src/App.btrc"

[lib.demo]
entry = "src/Demo.btrc"

[lib.archive]
entry = "src/Demo.btrc"
kind = "static"
"""

LIBRARY_SOURCE = """int helper(int x) { return x * 3; }

@export("demo_triple")
@noThrow
int triple(int x) { return helper(x); }
"""


class TestLibraryTargets:
    @pytest.mark.parametrize(
        ("toml_body", "expected_fragment"),
        [
            ('manifest-version = 1\n[lib.core]\nkind = "shared"\n', "required key 'entry'"),
            ('manifest-version = 1\n[lib.core]\nentry = "a.btrc"\nkind = "dynamic"\n', 'must be "shared" or "static"'),
            ('manifest-version = 1\n[lib.core]\nentry = "a.btrc"\nsoname = "x"\n', "unexpected key 'soname'"),
            ('manifest-version = 1\n[lib.fx]\nentry = "a.btrc"\nextension = "../x"\n', "letters or digits"),
            ('manifest-version = 1\n[lib.fx]\nentry = "a.btrc"\nextension = "clap"\nkind = "static"\n', "requires a shared library"),
            ('manifest-version = 1\n[lib.fx]\nentry = "a.btrc"\n[lib.libfx]\nentry = "b.btrc"\nextension = "so"\n', "same output"),
            ('manifest-version = 1\n[lib."../core"]\nentry = "a.btrc"\n', "letters, digits, '_' and '-'"),
            (
                'manifest-version = 1\n[bin.core]\nentry = "a.btrc"\n[lib.core]\nentry = "a.btrc"\n',
                "has the name of a [bin] target",
            ),
        ],
    )
    def test_invalid_library_tables(
        self, btrc_build_bin: Path, tmp_path: Path, toml_body: str, expected_fragment: str
    ) -> None:
        manifest = tmp_path / "btrc.toml"
        _write_text(manifest, toml_body)
        res = _run_cli(btrc_build_bin, ["--manifest", str(manifest), "list"], cwd=tmp_path)
        assert res.returncode != 0
        assert expected_fragment in res.stderr, res.stderr

    def test_fixture_shared_by_test_suites(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        _write_text(tmp_path / "btrc.toml", LIBRARY_MANIFEST + """
[lib.Level]
entry = "src/Demo.btrc"
fixture = true
extension = "clap"

[tests.left]
run = "app"
depends_on = ["Level"]

[tests.right]
run = "app"
depends_on = ["Level", "app"]
""")
        _write_text(tmp_path / "src" / "Demo.btrc", LIBRARY_SOURCE)
        _write_text(tmp_path / "src" / "App.btrc", "int main() { return 0; }\n")
        default = _run_cli(btrc_build_bin, ["build", "--dry-run"], cwd=tmp_path)
        assert default.returncode == 0, default.stderr
        assert "Level.clap" not in default.stdout
        suites = _run_cli(btrc_build_bin, ["test", "left", "right", "--dry-run"], cwd=tmp_path)
        assert suites.returncode == 0, suites.stderr
        assert suites.stdout.count("[dry-run] compile Level:") == 1
        assert suites.stdout.count("[dry-run] compile app:") == 1
        assert f"{os.sep}fixtures{os.sep}Level.clap --library shared" in suites.stdout
        assert "[dry-run] compile archive:" not in suites.stdout

    def test_builds_shared_and_static_libraries(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = tmp_path / "libs"
        _write_text(ws / "btrc.toml", LIBRARY_MANIFEST)
        _write_text(ws / "src" / "Demo.btrc", LIBRARY_SOURCE)
        _write_text(ws / "src" / "App.btrc", "int main() { return 0; }\n")

        listed = _run_cli(btrc_build_bin, ["list"], cwd=ws)
        assert listed.returncode == 0, listed.stderr
        assert "Libraries (2)" in listed.stdout
        assert "archive  ->  src/Demo.btrc [static, single-unit, libarchive.a]" in listed.stdout

        planned = _run_cli(btrc_build_bin, ["build", "demo", "--target", "windows-x86_64", "--dry-run"], cwd=ws)
        assert planned.returncode == 0, planned.stderr
        assert "[dry-run] compile demo:" in planned.stdout
        assert "[dry-run] compile app:" not in planned.stdout
        assert f"{os.sep}lib{os.sep}demo.dll --library shared" in planned.stdout

        built = _run_cli(btrc_build_bin, ["build", "demo", "archive"], cwd=ws)
        assert built.returncode == 0, f"{built.stdout}\n{built.stderr}"
        assert "Total: 2/2 targets built in " in built.stdout
        assert not (ws / "build" / "bin" / "app").exists()
        archive = ws / "build" / "lib" / "libarchive.a"
        assert archive.is_file()
        shared = ws / "build" / "lib" / ("libdemo.dylib" if sys.platform == "darwin" else "libdemo.so")
        listing = (
            ["nm", "-gU", str(shared)] if sys.platform == "darwin" else ["nm", "-D", "--defined-only", str(shared)]
        )
        symbols = subprocess.run(listing, capture_output=True, text=True, check=True, timeout=TOOL_TIMEOUT).stdout
        assert [line.split()[-1].lstrip("_") for line in symbols.splitlines() if line.strip()] == ["demo_triple"]


class TestBtrdawPrototypeManifest:
    def test_btrdaw_prototype_list_dry_run_and_check(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Validate a prototype manifest matching `btrdaw`'s exact workspace schema."""
        proto = tmp_path / "btrdaw-proto"
        _write_text(
            proto / "btrc.toml",
            """manifest-version = 1

[workspace]
members = ["packages/*", "plugins/*"]
build_dir = "build"

[defaults]
strict_imports = true
module_units = true
jobs = "auto"
target = "host"

[build]
optimize = ["engine", "btrdaw_plugin_sdk"]

[bin.btrdaw-plugin-host]
entry = "packages/plugin-host/src/PluginHostWorkerMain.btrc"
module_units = false

[bin.btrdaw-relay]
entry = "packages/collab/src/RelayMain.btrc"
module_units = false

[bin.btrdaw-engine]
entry = "packages/engine/src/EngineMain.btrc"
module_units = false

[bin.btrdaw-mcp]
entry = "packages/mcp/src/Main.btrc"
module_units = false

[bin.btrdaw-ui]
entry = "packages/ui/src/Main.btrc"
module_units = true
args = []
bundle_name = "BTRDAW"
bundle_id = "dev.btrdaw.app"
bundle_icon = "assets/AppIcon.icns"
bundle_helpers = ["btrdaw-plugin-host", "btrdaw-relay"]

[tests.unit]
glob = "tests/unit/Test*.btrc"
module_units = false
sanitizers = ["asan", "ubsan"]
depends_on = ["btrdaw-plugin-host"]
unset_env = ["DISPLAY", "WAYLAND_DISPLAY"]

[tests.qa-ui]
run = "btrdaw-ui"
args = ["--qa-suite", "build/qa-report.json"]
env = { BTRC_GUI_BACKGROUND = "1", BTRC_UI_WATCHDOG_FAIL = "1" }
timeout_seconds = 180

[checks]
format = true
pure_btrc = true
pure_roots = ["packages", "plugins", "tests", "tools"]
pure_allow_paths = ["tests/support/"]
forbid_tokens = ["juce::", "JUCE"]
headless_layers = ["plugin-sdk", "plugin-host", "engine", "collab", "mcp"]
layers = { plugin-sdk = [], plugin-host = ["plugin-sdk"], engine = ["plugin-sdk"], collab = ["engine", "plugin-sdk"], mcp = ["engine", "collab", "plugin-host", "plugin-sdk"], ui = ["mcp", "plugin-sdk"] }

[task.clean-cache]
description = "Remove build artifacts"
cmd = ["rm", "-rf", "build"]
""",
        )

        # Populate matching minimal package tree for self-contained check verification.
        pkg_specs = [
            ("plugin-sdk", "btrdaw_plugin_sdk", "Sdk.btrc", "class Sdk {}\n"),
            (
                "plugin-host",
                "btrdaw_plugin_host",
                "PluginHostWorkerMain.btrc",
                "import btrdaw_plugin_sdk.Sdk;\nint main() { return 0; }\n",
            ),
            ("engine", "btrdaw_engine", "EngineMain.btrc", "import btrdaw_plugin_sdk.Sdk;\nint main() { return 0; }\n"),
            (
                "collab",
                "btrdaw_collab",
                "RelayMain.btrc",
                "import btrdaw_engine.EngineMain;\nint main() { return 0; }\n",
            ),
            (
                "mcp",
                "btrdaw_mcp",
                "Main.btrc",
                "import btrdaw_collab.RelayMain;\nimport btrdaw_engine.EngineMain;\nint main() { return 0; }\n",
            ),
            ("ui", "btrdaw_ui", "Main.btrc", "import btrdaw_mcp.Main;\nint main() { return 0; }\n"),
        ]
        for folder, pkg_name, file_name, code in pkg_specs:
            _write_text(
                proto / "packages" / folder / "btrc.toml",
                f'manifest-version = 1\n\n[package]\nname = "{pkg_name}"\nexports = []\n',
            )
            _write_text(proto / "packages" / folder / "src" / file_name, code)

        list_res = _run_cli(btrc_build_bin, ["list"], cwd=proto)
        assert list_res.returncode == 0, list_res.stderr
        assert "Binaries (5)" in list_res.stdout
        assert "btrdaw-ui" in list_res.stdout
        assert "bundle=BTRDAW" in list_res.stdout
        assert "qa-ui" in list_res.stdout
        assert "clean-cache" in list_res.stdout

        dry_res = _run_cli(btrc_build_bin, ["build", "btrdaw-ui", "--dry-run", "--jobs", "4"], cwd=proto)
        assert dry_res.returncode == 0, dry_res.stderr
        assert "--module-units --jobs 4" in dry_res.stdout
        # [build].optimize names packages by directory or by [package].name.
        real_proto = proto.resolve()
        for hot in ("engine", "plugin-sdk"):
            assert f"--hot-path {real_proto / 'packages' / hot}" in dry_res.stdout or (
                f"--hot-path {proto / 'packages' / hot}" in dry_res.stdout
            ), dry_res.stdout
        assert dry_res.stdout.count("--hot-path") == 2

        # The plan takes every job; the compiler's forked workers stop at eight.
        wide_res = _run_cli(btrc_build_bin, ["build", "btrdaw-ui", "--dry-run", "--jobs", "16"], cwd=proto)
        assert wide_res.returncode == 0, wide_res.stderr
        assert "--module-units --jobs 8 " in wide_res.stdout
        assert "--jobs 16" in wide_res.stdout

        check_res = _run_cli(btrc_build_bin, ["check", "--pure", "--layers"], cwd=proto)
        assert check_res.returncode == 0, f"btrdaw prototype check failed:\n{check_res.stdout}\n{check_res.stderr}"
        assert "Pure-BTRC & layering check PASSED (6 files" in check_res.stdout

        # Verify headless UI import prohibition and UI->engine bypass prohibition.
        _write_text(
            proto / "packages" / "engine" / "src" / "UiLeak.btrc",
            "import Library.UI.Native;\nclass UiLeak {}\n",
        )
        _write_text(
            proto / "packages" / "ui" / "src" / "Bypass.btrc",
            "import btrdaw_engine.EngineMain;\nclass Bypass {}\n",
        )
        fail_res = _run_cli(btrc_build_bin, ["check", "--layers"], cwd=proto)
        assert fail_res.returncode != 0
        assert "forbidden UI import in headless layer 'engine'" in fail_res.stderr
        assert "'ui' may not import 'engine'" in fail_res.stderr


def _make_class_source(class_name: str, total_lines: int, *, leading_lines: int = 0) -> str:
    """Generate a valid BTRC class spanning exactly `total_lines` lines."""
    assert total_lines >= 4
    lines = ["// leading comment" for _ in range(leading_lines)]
    lines.append(f"class {class_name} {{")
    # Include a string with '}' and a nested static `class` method to verify accurate brace/keyword tracking.
    lines.append('\tclass string tricky() { return "} class Fake { }"; }')
    filler_count = total_lines - 3
    for i in range(filler_count):
        lines.append(f"\tpublic int field{i} = {i}; // }}")
    lines.append("}")
    return "\n".join(lines) + "\n"


class TestClassLocGovernance:
    def _init_loc_workspace(self, root: Path, extra_checks: str = "") -> Path:
        _write_text(
            root / "btrc.toml",
            f"""manifest-version = 1

[checks]
format = false
pure_btrc = true
pure_roots = ["src"]
{extra_checks}
""",
        )
        return root

    def test_class_at_or_below_500_loc_has_zero_warnings_and_errors(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = self._init_loc_workspace(tmp_path / "loc-ok")
        _write_text(ws / "src" / "Compact.btrc", _make_class_source("Compact", 500))
        res = _run_cli(btrc_build_bin, ["check"], cwd=ws)
        assert res.returncode == 0, f"Unexpected failure:\n{res.stdout}\n{res.stderr}"
        assert "REVIEW:" not in res.stdout
        assert "REVIEW:" not in res.stderr
        assert "Review flags" not in res.stdout
        assert "PASSED" in res.stdout

    def test_class_between_501_and_2000_loc_emits_review_flag_and_exits_zero(
        self, btrc_build_bin: Path, tmp_path: Path
    ) -> None:
        ws = self._init_loc_workspace(tmp_path / "loc-warn")
        _write_text(ws / "src" / "Borderline.btrc", _make_class_source("Borderline", 501, leading_lines=2))
        _write_text(ws / "src" / "MaxAllowed.btrc", _make_class_source("MaxAllowed", 2000))

        # Default check emits REVIEW flags and exits 0.
        res = _run_cli(btrc_build_bin, ["check"], cwd=ws)
        assert res.returncode == 0, f"Review warnings should not fail default check:\n{res.stdout}\n{res.stderr}"
        assert "Review flags (classes > 500 LOC):" in res.stdout
        assert "REVIEW: src/Borderline.btrc:3: class Borderline is 501 LOC (warn_class_loc = 500)" in res.stdout
        assert "REVIEW: src/MaxAllowed.btrc:1: class MaxAllowed is 2000 LOC (warn_class_loc = 500)" in res.stdout

        # --strict-warnings promotes review flags to a non-zero exit code.
        strict = _run_cli(btrc_build_bin, ["check", "--strict-warnings"], cwd=ws)
        assert strict.returncode != 0
        assert "--strict-warnings" in strict.stderr

    def test_class_over_2000_loc_hard_fails_with_nonzero_exit(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = self._init_loc_workspace(tmp_path / "loc-fail")
        _write_text(ws / "src" / "Monolith.btrc", _make_class_source("Monolith", 2001, leading_lines=4))

        res = _run_cli(btrc_build_bin, ["check"], cwd=ws)
        assert res.returncode != 0
        assert "src/Monolith.btrc:5: class Monolith is 2001 LOC (max_class_loc = 2000)" in res.stderr
        assert "REVIEW: src/Monolith.btrc:5:" not in res.stdout

    def test_class_loc_allow_paths_grandfathers_legacy_files(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = self._init_loc_workspace(
            tmp_path / "loc-allow",
            extra_checks='class_loc_allow_paths = ["src/legacy/", "src/Grandfathered.btrc"]',
        )
        _write_text(ws / "src" / "legacy" / "OldGiant.btrc", _make_class_source("OldGiant", 2100))
        _write_text(ws / "src" / "Grandfathered.btrc", _make_class_source("Grandfathered", 750))
        _write_text(ws / "src" / "Clean.btrc", _make_class_source("Clean", 120))

        ok = _run_cli(btrc_build_bin, ["check"], cwd=ws)
        assert ok.returncode == 0, f"Grandfathered paths should pass:\n{ok.stdout}\n{ok.stderr}"
        assert "REVIEW:" not in ok.stdout
        assert "OldGiant" not in ok.stderr
        assert "Grandfathered" not in ok.stdout

        # A non-grandfathered oversized class in the same workspace still hard-fails.
        _write_text(ws / "src" / "NewGiant.btrc", _make_class_source("NewGiant", 2050))
        fail = _run_cli(btrc_build_bin, ["check", "--class-loc"], cwd=ws)
        assert fail.returncode != 0
        assert "src/NewGiant.btrc:1: class NewGiant is 2050 LOC (max_class_loc = 2000)" in fail.stderr
        assert "OldGiant" not in fail.stderr

    def test_enum_class_ignored_and_zero_thresholds_disable_rule(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = self._init_loc_workspace(tmp_path / "loc-enum")
        enum_lines = ["enum class LargeSum {"] + [f"\tVariant{i}," for i in range(600)] + ["}"]
        _write_text(ws / "src" / "LargeSum.btrc", "\n".join(enum_lines) + "\n")
        res = _run_cli(btrc_build_bin, ["check", "--class-loc"], cwd=ws)
        assert res.returncode == 0, f"enum class should not trigger class LOC rule:\n{res.stdout}\n{res.stderr}"
        assert "REVIEW:" not in res.stdout

        disabled_ws = self._init_loc_workspace(
            tmp_path / "loc-disabled",
            extra_checks="max_class_loc = 0\nwarn_class_loc = 0",
        )
        _write_text(disabled_ws / "src" / "Giant.btrc", _make_class_source("Giant", 2200))
        list_res = _run_cli(btrc_build_bin, ["list"], cwd=disabled_ws)
        assert list_res.returncode == 0
        assert "class_loc: disabled" in list_res.stdout
        ok = _run_cli(btrc_build_bin, ["check"], cwd=disabled_ws)
        assert ok.returncode == 0, f"Zero thresholds should disable class LOC rule:\n{ok.stdout}\n{ok.stderr}"
        assert "REVIEW:" not in ok.stdout


class TestTaskComposition:
    def test_task_depends_on_deduplicates_and_multi_task_runs_in_order(
        self, btrc_build_bin: Path, tmp_path: Path
    ) -> None:
        ws = tmp_path / "task-dag"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1

[task.prep]
description = "Shared setup"
cmd = ["python3", "-c", "print('prep')"]

[task.left]
depends_on = ["prep"]
cmd = ["python3", "-c", "print('left')"]

[task.right]
depends_on = ["prep"]
cmd = ["python3", "-c", "print('right')"]

[task.all]
description = "Composite task with no direct cmd"
depends_on = ["left", "right"]

[task.echo]
cmd = ["python3", "-c", "import sys; print(' '.join(sys.argv[1:]))"]
""",
        )

        # Dry-run of composite task expands transitive depends_on once in order.
        dry = _run_cli(btrc_build_bin, ["task", "--dry-run", "all"], cwd=ws)
        assert dry.returncode == 0, dry.stderr
        dry_lines = [line for line in dry.stdout.splitlines() if "[dry-run] task " in line]
        assert [line.split(":")[0] for line in dry_lines] == [
            "[dry-run] task prep",
            "[dry-run] task left",
            "[dry-run] task right",
        ]

        # Running multiple tasks shares visited prerequisites across the invocation.
        run = _run_cli(btrc_build_bin, ["task", "left", "right"], cwd=ws)
        assert run.returncode == 0, f"{run.stdout}\n{run.stderr}"
        lines = [line.strip() for line in run.stdout.splitlines() if line.strip() in {"prep", "left", "right"}]
        assert lines == ["prep", "left", "right"]

        # Extra arguments after '--' forward verbatim to a single task's command.
        extra = _run_cli(btrc_build_bin, ["task", "echo", "--", "--flag", "value"], cwd=ws)
        assert extra.returncode == 0, f"{extra.stdout}\n{extra.stderr}"
        assert "--flag value" in extra.stdout

        # Passing extra arguments with multiple task names or a composite task is rejected.
        bad_multi = _run_cli(btrc_build_bin, ["task", "left", "right", "--", "arg"], cwd=ws)
        assert bad_multi.returncode == 2
        assert "single task name" in bad_multi.stderr

        bad_comp = _run_cli(btrc_build_bin, ["task", "all", "--", "arg"], cwd=ws)
        assert bad_comp.returncode == 2
        assert "has no command" in bad_comp.stderr

        # Listing includes composite tasks cleanly.
        listing = _run_cli(btrc_build_bin, ["list"], cwd=ws)
        assert listing.returncode == 0, listing.stderr
        assert "all  ->  Composite task with no direct cmd" in listing.stdout

    def test_task_validation_rejects_unknown_dependency_and_cycle(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws_unknown = tmp_path / "task-unknown-dep"
        _write_text(
            ws_unknown / "btrc.toml",
            """manifest-version = 1

[task.build]
depends_on = ["missing"]
""",
        )
        res = _run_cli(btrc_build_bin, ["list"], cwd=ws_unknown)
        assert res.returncode != 0
        assert "references unknown task 'missing'" in res.stderr

        ws_cycle = tmp_path / "task-cycle"
        _write_text(
            ws_cycle / "btrc.toml",
            """manifest-version = 1

[task.a]
depends_on = ["b"]

[task.b]
depends_on = ["a"]
""",
        )
        res_cycle = _run_cli(btrc_build_bin, ["list"], cwd=ws_cycle)
        assert res_cycle.returncode != 0
        assert "dependency cycle" in res_cycle.stderr

    def test_task_on_controlling_pty_does_not_hang_on_sigttin(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Regression test for btr-apps/btrc#273: task child adopts the foreground pgrp on a TTY."""
        if sys.platform == "win32":
            pytest.skip("POSIX PTY test")
        import pty
        import select
        import signal
        import time

        ws = tmp_path / "task-pty"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1

[task.tty-probe]
cmd = ["python3", "-c", "import os, sys, termios; assert os.tcgetpgrp(0) == os.getpgrp(), (os.tcgetpgrp(0), os.getpgrp()); attrs = termios.tcgetattr(0); termios.tcsetattr(0, termios.TCSANOW, attrs); line = sys.stdin.readline().strip(); print('tty-' + line, flush=True)"]
""",
        )
        # Use pty.fork() so btrc-build genuinely acquires the slave PTY as its
        # controlling terminal (TIOCSCTTY), and clear any inherited signal mask
        # from container init so POSIX SIGTTIN/SIGTTOU job control applies.
        pid, master_fd = pty.fork()
        if pid == 0:
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, set())
                signal.signal(signal.SIGTTIN, signal.SIG_DFL)
                signal.signal(signal.SIGTTOU, signal.SIG_DFL)
                os.chdir(ws)
                os.execv(str(btrc_build_bin), [str(btrc_build_bin), "task", "tty-probe"])
            finally:
                os._exit(127)
        status = 0
        try:
            os.write(master_fd, b"ok\n")
            output = bytearray()
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master_fd], [], [], 0.1)
                if ready:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                else:
                    waited_pid, status = os.waitpid(pid, os.WNOHANG)
                    if waited_pid == pid:
                        pid = -1
                        break
            if pid > 0:
                # On Linux, do_exit() closes the slave PTY (causing EIO on
                # master_fd) before exit_notify() makes the child waitable.
                # Reap up to the remaining deadline before concluding it hung.
                while time.monotonic() < deadline:
                    waited_pid, status = os.waitpid(pid, os.WNOHANG)
                    if waited_pid == pid:
                        pid = -1
                        break
                    time.sleep(0.01)
            if pid > 0:
                os.kill(pid, signal.SIGKILL)
                _, status = os.waitpid(pid, 0)
                pid = -1
                pytest.fail(f"btrc-build task hung on controlling TTY (btr-apps/btrc#273); output={output!r}")
            code = os.waitstatus_to_exitcode(status)
            decoded = output.decode("utf-8", errors="replace")
            assert code == 0, decoded
            assert "tty-ok" in decoded, decoded
        finally:
            if pid > 0:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
                with contextlib.suppress(OSError):
                    os.waitpid(pid, 0)
            os.close(master_fd)

    def test_application_language_audit_is_independent_of_token_exclusions(self, btrc_build_bin, tmp_path):
        ws = tmp_path / "app"
        legacy = ws / "providers" / "Existing.h"
        _write_text(legacy, "int existing(void);\n")
        digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
        _write_text(
            ws / "btrc.toml",
            f"""manifest-version = 1

[checks]
btrc_only = true
pure_roots = ["src"]
pure_allow_paths = ["providers/"]

[checks.legacy_sources]
"providers/Existing.h" = "{digest}"

[bin.demo]
entry = "src/Main.btrc"
""",
        )
        _write_text(ws / "src" / "Main.btrc", "int main() { return 0; }\n")
        _write_text(ws / "build" / "output.c", "generated\n")
        _write_text(ws / "resources" / "Info.plist.in", "template\n")

        def check():
            return _run_cli(btrc_build_bin, ["check", "--pure"], cwd=ws)

        initial = check()
        assert initial.returncode == 0, initial.stdout + initial.stderr
        legacy.write_text("int changed(void);\n")
        blocked = _run_cli(btrc_build_bin, ["build", "demo"], cwd=ws)
        assert blocked.returncode != 0
        assert "frozen legacy source changed" in blocked.stdout + blocked.stderr
        additions = ["root.C", "providers/New.h", "tests/probe.mm", "tools/runner", "tools/fixture.py"]
        for path in additions:
            _write_text(ws / path, "new\n")
        result = check()
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert "providers/Existing.h: frozen legacy source changed" in output
        for path in additions:
            assert f"{path}: application source must be btrc" in output
            (ws / path).unlink()
        legacy.unlink()
        stale = check()
        assert stale.returncode != 0
        assert "providers/Existing.h: remove the unused entry" in stale.stdout + stale.stderr
        manifest = ws / "btrc.toml"
        manifest.write_text(manifest.read_text().replace(f'"providers/Existing.h" = "{digest}"', ""))
        assert check().returncode == 0
        legacy.write_text("int existing(void);\n")
        restored = check()
        assert restored.returncode != 0
        assert "providers/Existing.h: application source must be btrc" in restored.stdout + restored.stderr

    def test_native_digest_covers_paths_and_bytes(self, btrc_build_bin, tmp_path):
        ws = tmp_path / "sdk"
        _write_text(ws / "src" / "Main.btrc", "int main() { return 0; }\n")
        native = ws / "src" / "Provider.c"
        _write_text(native, "int provider(void);\n")
        record = f"{hashlib.sha256(native.read_bytes()).hexdigest()}  src/Provider.c\n"
        digest = hashlib.sha256(record.encode()).hexdigest()
        _write_text(ws / "btrc.toml", f'manifest-version = 1\n[checks]\nnative_source_hash = "{digest}"\n')
        ok = _run_cli(btrc_build_bin, ["check", "--sources"], cwd=ws)
        assert ok.returncode == 0, ok.stdout + ok.stderr
        template = native.with_name("Provider.c.in")
        template.write_bytes(native.read_bytes())
        extra = _run_cli(btrc_build_bin, ["check", "--sources"], cwd=ws)
        assert extra.returncode != 0
        assert "SDK native source changed" in extra.stdout + extra.stderr
        template.unlink()
        native.rename(native.with_name("Renamed.c"))
        bad = _run_cli(btrc_build_bin, ["check", "--sources"], cwd=ws)
        assert bad.returncode != 0
        assert "SDK native source changed" in bad.stdout + bad.stderr

    def test_pure_check_handles_nested_strings_in_fstrings(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Regression test for btr-apps/btrc#280: nested quotes inside f-string interpolations."""
        ws = tmp_path / "pure-fstring"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1

[checks]
format = false
pure_btrc = true
pure_roots = ["src"]
""",
        )
        _write_text(
            ws / "src" / "Clean.btrc",
            """class DisplayText {
\tclass string symbol(string unicode, string ascii) { return unicode; }
\tclass string fmtMap(Map<string, string> m) { return ""; }

\tpublic string label(bool empty, char ch) {
\t\tif (empty) { return f"VM shared/{DisplayText.symbol(" → ", " -> ")}/mnt/shared"; }
\t\tstring escaped = f"VM shared/{DisplayText.symbol(\\" → \\", \\" -> \\")}/mnt/shared";
\t\tstring nested = f"outer {f"inner {" -> "}"} tail";
\t\tstring braces = f"escaped {{ -> }} ok";
\t\tstring charBrace = f"ch={ch == '}' ? " -> " : "ok"}";
\t\tstring mapExpr = f"m={DisplayText.fmtMap({"k": " -> "})}";
\t\treturn escaped + nested + braces + charBrace + mapExpr;
\t}
}
""",
        )
        ok = _run_cli(btrc_build_bin, ["check", "--pure"], cwd=ws)
        assert ok.returncode == 0, f"expected clean pure check:\n{ok.stdout}\n{ok.stderr}"

        # Real raw C inside an f-string interpolation must still be caught on its exact line.
        _write_text(
            ws / "src" / "Leaky.btrc",
            """class Leaky {
\tpublic string bad(int x) {
\t\tstring a = f"val={x->field}";
\t\tstring b = f"mem={malloc(4)}";
\t\treturn a + b;
\t}
}
""",
        )
        bad = _run_cli(btrc_build_bin, ["check", "--pure"], cwd=ws)
        assert bad.returncode != 0
        combined = bad.stdout + bad.stderr
        assert "src/Leaky.btrc:3: forbidden raw pointer dereference: '->'" in combined
        assert "src/Leaky.btrc:4: forbidden raw C call: 'malloc('" in combined

    def test_glob_tests_sharing_basename_do_not_collide(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Regression test for btr-apps/btrc#291: multiple */Main.btrc tests get distinct artifacts and names."""
        ws = tmp_path / "shared-basename-tests"
        markers = tmp_path / "markers"
        markers.mkdir()
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1

[package]
name = "shared_basename"

[workspace]
build_dir = "build"

[tests.harness]
globs = ["tests/harness/*/Main.btrc", "tests/host-picker/Main.btrc"]
""",
        )
        entries = [
            ("tests/harness/runner/Main.btrc", "runner/Main", "runner.ok"),
            ("tests/harness/disabled/Main.btrc", "disabled/Main", "disabled.ok"),
            ("tests/harness/source-hash/Main.btrc", "source-hash/Main", "source-hash.ok"),
            ("tests/host-picker/Main.btrc", "host-picker/Main", "host-picker.ok"),
        ]
        for rel_path, _, marker_name in entries:
            marker_file = (markers / marker_name).as_posix()
            _write_text(
                ws / rel_path,
                f"""import Library.System.FileSystem;

int main() {{
\tFileSystem.writeText("{marker_file}", "{marker_name}");
\treturn 0;
}}
""",
            )

        res = _run_cli(btrc_build_bin, ["test", "harness", "-j", "4"], cwd=ws)
        assert res.returncode == 0, f"parallel glob tests failed:\n{res.stdout}\n{res.stderr}"

        for _, label, marker_name in entries:
            assert f"PASS harness/{label}" in res.stdout, res.stdout
            marker = markers / marker_name
            assert marker.is_file() and marker.read_text() == marker_name

        gen_dirs = [
            p for p in (ws / "build" / "generated" / "tests").iterdir() if p.is_dir() and not p.name.startswith(".")
        ]
        bins = [p for p in (ws / "build" / "bin").iterdir() if p.is_file() and not p.name.startswith(".")]
        assert len(gen_dirs) == 4, gen_dirs
        assert len(bins) == 4, bins

        filtered = _run_cli(btrc_build_bin, ["test", "harness", "-f", "source-hash", "-j", "2"], cwd=ws)
        assert filtered.returncode == 0, f"filtered glob test failed:\n{filtered.stdout}\n{filtered.stderr}"
        assert "PASS harness/source-hash/Main" in filtered.stdout
        assert "PASS harness/runner/Main" not in filtered.stdout

    def test_runnable_stages_share_the_job_budget(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """A lockfile prime can use idle workers. Its link shares them with the next compile."""
        ws = tmp_path / "apps"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1
[package]
name = "apps"
[defaults]
module_units = true
[bin.first]
entry = "src/First.btrc"
[bin.second]
entry = "src/Second.btrc"
""",
        )
        for name in ("First", "Second"):
            _write_text(ws / "src" / f"{name}.btrc", "int main() { return 0; }\n")
        shared = tmp_path / "modules"
        build = _run_cli(
            btrc_build_bin, ["build", "--verbose", "--jobs", "5"], cwd=ws,
            extra_env={"BTRC_MODULE_CACHE_DIR": str(shared)},
        )
        assert build.returncode == 0, build.stdout + build.stderr
        stages = [line for line in build.stdout.splitlines() if "--jobs " in line]
        assert len(stages) == 4, build.stdout
        assert "--module-units --jobs 5" in stages[0]
        assert "--jobs 3" in stages[1] and "--plan " in stages[1]
        assert "--module-units --jobs 2" in stages[2]
        assert (shared / "modules-v1").is_dir()
        assert not (ws / "build/btrc-cache/modules-v1").exists()
        assert (ws / "build/btrc-state").is_dir()

    @pytest.mark.skipif(os.name != "posix", reason="executable compiler probe")
    def test_single_unit_budget_and_ordered_failures(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Force the later package to fail first without relying on timing."""
        ws = tmp_path / "apps"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1
[defaults]
module_units = false
[bin.first]
entry = "first/Main.btrc"
[bin.second]
entry = "second/Main.btrc"
""",
        )
        for name in ("first", "second"):
            _write_text(ws / name / "btrc.toml", f'manifest-version = 1\n[package]\nname = "{name}"\n')
            _write_text(ws / name / "Main.btrc", "int main() { return 0; }\n")
        probe = tmp_path / "btrcc"
        _write_text(
            probe,
            f"""#!{sys.executable}
import sys, time
from pathlib import Path
name = next(Path(arg).parent.name for arg in sys.argv if arg.endswith("Main.btrc"))
jobs = sys.argv[sys.argv.index("--jobs") + 1]
if name == "first" and jobs != "1":
    limit = time.monotonic() + 10
    while not Path("second-reported").exists():
        if time.monotonic() > limit:
            raise SystemExit("targets did not overlap")
        time.sleep(0.01)
print(name, "jobs", jobs, file=sys.stderr, flush=True)
if name == "second":
    Path("second-reported").touch()
sys.exit(2)
""",
        )
        probe.chmod(0o755)
        for jobs in (1, 5):
            res = _run_cli(
                btrc_build_bin, ["build", "--jobs", str(jobs)], cwd=ws, extra_env={"BTRCC": str(probe)}
            )
            assert res.returncode != 0
            assert "Failed first (compile exit 2)" in res.stderr, res.stderr
            if jobs == 1:
                assert "first jobs 1" in res.stderr and "second jobs" not in res.stderr
            else:
                assert res.stderr.index("first jobs 3") < res.stderr.index("second jobs 2")
            assert not list((ws / "build/btrc-state").glob("diagnostics.*"))

    def test_parallel_test_build_primes_stale_dependency_lockfile(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        """Regression test for btr-apps/btrc#292: stale dependency manifest-hash serializes lock refresh."""
        if os.name != "posix":
            pytest.skip("POSIX wrapper script test")
        import hashlib
        import json

        ws = tmp_path / "stale-dep-lock"
        _write_text(
            ws / "btrc.toml",
            """manifest-version = 1

[workspace]
build_dir = "build"

[tests.unit]
globs = ["tests/btrc/Test*.btrc"]
""",
        )
        _write_text(
            ws / "src" / "btrc.toml",
            """manifest-version = 1

[package]
name = "app"
""",
        )
        _write_text(
            ws / "src" / "Helper.btrc",
            """class Helper {
\tclass int answer() { return 42; }
}
""",
        )
        _write_text(
            ws / "tests" / "btrc" / "btrc.toml",
            """manifest-version = 1

[package]
name = "app_tests"

[dependencies]
app = { path = "../../src" }
""",
        )
        for idx in range(4):
            _write_text(
                ws / "tests" / "btrc" / f"TestCase{idx}.btrc",
                f"""import app.Helper;

int main() {{
\treturn Helper.answer() == 42 ? 0 : {idx + 1};
}}
""",
            )

        # Prime the initial valid tests/btrc/btrc.lock with a serial run.
        first = _run_cli(btrc_build_bin, ["test", "unit", "-j", "1"], cwd=ws)
        assert first.returncode == 0, f"initial test run failed:\n{first.stdout}\n{first.stderr}"
        lock_path = ws / "tests" / "btrc" / "btrc.lock"
        assert lock_path.is_file()
        old_lock = json.loads(lock_path.read_text(encoding="utf-8"))
        old_app_hash = next(p["manifest-hash"] for p in old_lock["packages"] if p["name"] == "app")

        # Edit dependency manifest src/btrc.toml WITHOUT touching tests/btrc/btrc.toml,
        # and backdate tests/btrc/btrc.toml so an mtime-only check would miss staleness.
        dep_manifest = ws / "src" / "btrc.toml"
        dep_manifest.write_text(dep_manifest.read_text(encoding="utf-8") + "# dependency change\n", encoding="utf-8")
        new_expected_hash = hashlib.sha256(dep_manifest.read_bytes()).hexdigest()
        assert new_expected_hash != old_app_hash
        lock_mtime = lock_path.stat().st_mtime
        os.utime(ws / "tests" / "btrc" / "btrc.toml", (lock_mtime - 60, lock_mtime - 60))

        # Wrap the compiler to assert zero concurrent invocations while btrc.lock is still stale.
        active_dir = tmp_path / "active-compiles"
        active_dir.mkdir()
        wrapper = tmp_path / "btrcc-race-probe"
        wrapper.write_text(
            f"""#!{sys.executable}
import hashlib, json, os, sys, time
from pathlib import Path
from src.compiler.python.main import main

lock_path = Path({str(lock_path)!r})
dep_path = Path({str(dep_manifest)!r})
active_dir = Path({str(active_dir)!r})
marker = active_dir / f"{{os.getpid()}}"

def is_stale() -> bool:
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        app_hash = next(p["manifest-hash"] for p in data["packages"] if p["name"] == "app")
        return app_hash != hashlib.sha256(dep_path.read_bytes()).hexdigest()
    except Exception:
        return True

marker.write_text("running", encoding="utf-8")
try:
    if is_stale():
        time.sleep(0.15)
        peers = [p.name for p in active_dir.iterdir()]
        if len(peers) > 1:
            sys.stderr.write(f"RACE: concurrent btrcc while btrc.lock is stale: {{peers}}\\n")
            raise SystemExit(99)
    raise SystemExit(main())
finally:
    marker.unlink(missing_ok=True)
""",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)

        second = _run_cli(
            btrc_build_bin,
            ["test", "unit", "-j", "4"],
            cwd=ws,
            extra_env={"BTRCC": str(wrapper)},
        )
        assert second.returncode == 0, f"parallel run with stale dep lock failed:\n{second.stdout}\n{second.stderr}"
        for idx in range(4):
            assert f"PASS unit/TestCase{idx}" in second.stdout
        refreshed_lock = json.loads(lock_path.read_text(encoding="utf-8"))
        refreshed_app_hash = next(p["manifest-hash"] for p in refreshed_lock["packages"] if p["name"] == "app")
        assert refreshed_app_hash == new_expected_hash


def _seed_telemetry_db(db_path: Path) -> None:
    """Create a realistic SessionStore SQLite WAL database matching Library.System.Telemetry schema."""
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                app TEXT NOT NULL,
                kind TEXT NOT NULL,
                version TEXT NOT NULL,
                commit_sha TEXT NOT NULL,
                machine TEXT NOT NULL,
                display_hz INTEGER NOT NULL,
                started_ms INTEGER NOT NULL,
                ended_ms INTEGER NOT NULL,
                user_goal TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                session_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                ts_ms INTEGER NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                source TEXT NOT NULL,
                duration_us INTEGER NOT NULL,
                ok INTEGER NOT NULL,
                detail_json TEXT NOT NULL,
                PRIMARY KEY(session_id, seq),
                FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS check_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                variant TEXT NOT NULL,
                check_kind TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                artifact_path TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );
            """
        )
        conn.executemany(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            [
                (
                    "sess-eval-1",
                    "demoapp",
                    "eval",
                    "0.1.0",
                    "abc123",
                    "mac-studio",
                    120,
                    1000,
                    1500,
                    "journey:rate-flow",
                ),
                ("sess-user-1", "demoapp", "user", "0.1.0", "abc123", "mac-studio", 120, 2000, 2900, "cull library"),
                ("sess-other-1", "otherapp", "ci", "0.2.0", "def456", "linux-ci", 60, 3000, 3400, ""),
            ],
        )
        conn.executemany(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);",
            [
                ("sess-eval-1", 1, 1010, "action", "photo.rate", "SCRIPT", 120, 1, '{"stars":5}'),
                ("sess-eval-1", 2, 1100, "metric", "frame_ms", "INTERNAL", 0, 1, '{"value":6.2}'),
                ("sess-user-1", 1, 2050, "nav", "library.grid", "UI", 50, 1, "{}"),
                ("sess-user-1", 2, 2120, "action", "photo.rate", "MENU", 180, 1, '{"stars":4}'),
                ("sess-user-1", 3, 2240, "action", "photo.export", "MENU", 900, 1, "{}"),
                ("sess-user-1", 4, 2360, "action", "photo.secret_shortcut", "KEY", 40, 1, "{}"),
                ("sess-user-1", 5, 2480, "metric", "frame_ms", "INTERNAL", 0, 1, '{"value":24.5}'),
                ("sess-user-1", 6, 2600, "error", "export.disk_full", "INTERNAL", 0, 0, '{"code":"ENOSPC"}'),
                ("sess-user-1", 7, 2700, "marker", "goal.done", "UI", 0, 1, "{}"),
            ],
        )
        conn.executemany(
            "INSERT INTO check_results(session_id, node_id, variant, check_kind, status, summary, metrics_json, artifact_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
            [
                ("sess-eval-1", "rate-flow", "default", "truth", "pass", "rating persisted", '{"steps":2}', ""),
                ("sess-eval-1", "rate-flow", "default", "parity", "pass", "menu == mcp", "{}", ""),
                ("sess-eval-1", "rate-flow", "default", "undo", "pass", "undo/redo ok", "{}", ""),
                ("sess-eval-1", "rate-flow", "default", "craft", "pass", "diff ok", "{}", "artifacts/rate.png"),
                ("sess-eval-1", "rate-flow", "default", "budget", "pass", "6.2ms <= 8.33ms", '{"frame_ms":6.2}', ""),
                ("sess-eval-1", "photo.rate", "default", "truth", "pass", "ok", "{}", ""),
                ("sess-eval-1", "photo.rate", "default", "parity", "pass", "ok", "{}", ""),
                ("sess-eval-1", "photo.rate", "default", "undo", "pass", "ok", "{}", ""),
                ("sess-eval-1", "photo.rate", "default", "craft", "pass", "ok", "{}", ""),
                ("sess-eval-1", "photo.rate", "default", "budget", "pass", "ok", "{}", ""),
                ("sess-eval-1", "photo.export", "default", "truth", "fail", "missing ICC profile", "{}", ""),
            ],
        )
        conn.commit()
    finally:
        conn.close()


DEMO_GOALS_TOML = """schema = 1
app = "demoapp"
version = "0.1.0"

[scale]
target = "50000 photos"
items = 50000

[budget]
frame_ms = 8.33
first_frame_ms = 100.0
memory_mb = 512.0
zero_alloc_frame = true

[[goal]]
id = "cull-and-export"
title = "Cull and Export Library"
priority = "p0"
journeys = ["rate-flow"]

[[journey]]
id = "rate-flow"
title = "Rate and Export"
fixture = "fixtures/sample"
actions = ["photo.rate", "photo.export"]
variants = ["default"]

[[journey.steps]]
action = "photo.rate"
args = '{"stars": 5}'

[[action]]
id = "photo.rate"
title = "Rate Photo"
command = "photo.rate"
kind = "edit"
undoable = true

[[action]]
id = "photo.export"
title = "Export Photo"
command = "photo.export"
kind = "action"
undoable = false
"""


class TestGoalsAndTelemetryCLI:
    """End-to-end tests for `btrc-build goals` and `btrc-build telemetry` (#301)."""

    def test_goals_check_and_report_with_db_and_receipts(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        import json

        ws = tmp_path / "demoapp"
        goals_path = ws / "goals.toml"
        db_path = tmp_path / "telemetry.db"
        _write_text(goals_path, DEMO_GOALS_TOML)
        _seed_telemetry_db(db_path)

        # Help and missing-subcommand behavior.
        help_goals = _run_cli(btrc_build_bin, ["goals", "--help"], cwd=tmp_path)
        assert help_goals.returncode == 0
        assert "check" in help_goals.stdout and "report" in help_goals.stdout and "play" in help_goals.stdout
        missing_sub = _run_cli(btrc_build_bin, ["goals"], cwd=tmp_path)
        assert missing_sub.returncode == 2

        # Report works without a workspace btrc.toml and reflects seeded checks.
        rep_json = _run_cli(
            btrc_build_bin,
            ["goals", "report", "--manifest", str(goals_path), "--db", str(db_path), "--json"],
            cwd=tmp_path,
        )
        assert rep_json.returncode == 0, rep_json.stderr
        data = json.loads(rep_json.stdout)
        assert data["app"] == "demoapp"
        assert data["overall"]["pass"] == 11  # 5 journey + 5 photo.rate + 1 undo-exempt photo.export
        assert data["overall"]["fail"] == 1
        assert data["overall"]["gap"] == 3
        assert data["passPercent"] > 70.0

        rep_txt = _run_cli(
            btrc_build_bin,
            ["goals", "report", "--manifest", str(goals_path), "--db", str(db_path)],
            cwd=tmp_path,
        )
        assert rep_txt.returncode == 0
        assert "Goal cull-and-export" in rep_txt.stdout
        assert "Journey rate-flow" in rep_txt.stdout
        assert "T:F" in rep_txt.stdout

        # goals check fails because photo.export truth check is FAIL.
        chk_fail = _run_cli(
            btrc_build_bin,
            ["goals", "check", "--manifest", str(goals_path), "--db", str(db_path), "--json"],
            cwd=tmp_path,
        )
        assert chk_fail.returncode == 1
        assert json.loads(chk_fail.stdout)["ok"] is False

        # Receipt fallback works when DB has no rows yet, and --strict flags GAPs.
        receipt_path = ws / "build" / "goals" / "eval.json"
        _write_text(
            receipt_path,
            json.dumps(
                {
                    "checks": [
                        {
                            "nodeId": "photo.export",
                            "variant": "default",
                            "checkKind": "truth",
                            "status": "pass",
                            "summary": "receipt passed",
                        }
                    ]
                }
            ),
        )
        empty_db = tmp_path / "empty.db"
        chk_ok = _run_cli(
            btrc_build_bin,
            ["goals", "check", "--manifest", str(goals_path), "--db", str(empty_db)],
            cwd=tmp_path,
        )
        assert chk_ok.returncode == 0, chk_ok.stderr
        assert "Goals check PASSED" in chk_ok.stdout
        assert not empty_db.exists()  # read-only check never creates a stray DB file

        chk_strict = _run_cli(
            btrc_build_bin,
            ["goals", "check", "--manifest", str(goals_path), "--db", str(empty_db), "--strict"],
            cwd=tmp_path,
        )
        assert chk_strict.returncode == 1

        # Command coverage validation catches unmapped registered commands.
        cmds_file = tmp_path / "commands.json"
        _write_text(cmds_file, json.dumps(["photo.rate", "photo.export", "photo.unmapped"]))
        chk_cmds = _run_cli(
            btrc_build_bin,
            ["goals", "check", "--manifest", str(goals_path), "--db", str(empty_db), "--commands", str(cmds_file)],
            cwd=tmp_path,
        )
        assert chk_cmds.returncode == 1
        assert "UNMAPPED_COMMAND" in chk_cmds.stderr

        # Orphan action validation fails goals check.
        orphan_goals = tmp_path / "orphan.toml"
        _write_text(
            orphan_goals,
            DEMO_GOALS_TOML + '\n[[action]]\nid = "photo.orphan"\ntitle = "Orphan"\ncommand = "photo.orphan"\n',
        )
        chk_orphan = _run_cli(
            btrc_build_bin,
            ["goals", "check", "--manifest", str(orphan_goals), "--db", str(empty_db)],
            cwd=tmp_path,
        )
        assert chk_orphan.returncode == 1
        assert "UNREFERENCED_ACTION" in chk_orphan.stderr

    def test_goals_run_play_and_ui(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        goals_path = ws / "goals.toml"
        db_path = tmp_path / "telemetry.db"
        _write_text(goals_path, DEMO_GOALS_TOML)
        _write_text(
            ws / "btrc.toml",
            f"""manifest-version = 1

[workspace]
build_dir = "build"

[task.goals-run]
cmd = ["{sys.executable}", "-c", "import os, sys; print('RUN', os.environ.get('BTRC_TELEMETRY'), os.environ.get('BTRC_GOAL_ID'), sys.argv[1:])"]

[task.goals-play]
cmd = ["{sys.executable}", "-c", "import os, sys; print('PLAY', os.environ.get('BTRC_GOAL_PLAY'), os.environ.get('BTRC_GOAL_VARIANT'), os.environ.get('BTRC_GOAL_PACE_MS'), os.environ.get('BTRC_GUI_BACKGROUND', ''), sys.argv[1:])"]
""",
        )

        # Unknown ID rejected cleanly.
        bad_run = _run_cli(btrc_build_bin, ["goals", "run", "does-not-exist", "--manifest", str(goals_path)], cwd=ws)
        assert bad_run.returncode == 1

        # goals run executes [task.goals-run] with telemetry env vars.
        run_res = _run_cli(
            btrc_build_bin,
            ["goals", "run", "rate-flow", "--manifest", str(goals_path), "--db", str(db_path)],
            cwd=ws,
        )
        assert run_res.returncode == 0, f"{run_res.stdout}\n{run_res.stderr}"
        assert "RUN 1 rate-flow ['rate-flow']" in run_res.stdout
        assert "Goals Report: demoapp" in run_res.stdout

        # goals play --dry-run distinguishes headless vs --live --pace-ms.
        play_bg = _run_cli(
            btrc_build_bin,
            ["goals", "play", "rate-flow", "--variant", "default", "--dry-run", "--manifest", str(goals_path)],
            cwd=ws,
        )
        assert play_bg.returncode == 0, play_bg.stderr
        assert "mode=headless pace_ms=0" in play_bg.stdout
        assert "BTRC_GUI_BACKGROUND=1" in play_bg.stdout

        play_live = _run_cli(
            btrc_build_bin,
            ["goals", "play", "rate-flow", "--live", "--pace-ms", "250", "--dry-run", "--manifest", str(goals_path)],
            cwd=ws,
        )
        assert play_live.returncode == 0, play_live.stderr
        assert "mode=live pace_ms=250" in play_live.stdout
        assert "BTRC_GUI_BACKGROUND=1" not in play_live.stdout

        # Live execution of [task.goals-play].
        play_exec = _run_cli(
            btrc_build_bin,
            ["goals", "play", "rate-flow", "--variant", "default", "--manifest", str(goals_path), "--db", str(db_path)],
            cwd=ws,
        )
        assert play_exec.returncode == 0, play_exec.stderr
        assert "PLAY rate-flow default 0 1" in play_exec.stdout

        # goals ui --dry-run and real launch via BTRC_GOALS_BIN.
        ui_dry = _run_cli(btrc_build_bin, ["goals", "ui", str(ws), "--db", str(db_path), "--dry-run"], cwd=tmp_path)
        assert ui_dry.returncode == 0
        assert "[dry-run] launch btrc-goals:" in ui_dry.stdout
        if os.name == "posix":
            fake_ui = tmp_path / "fake-btrc-goals"
            _write_text(fake_ui, f"#!{sys.executable}\nimport sys; print('UI_ARGS', sys.argv[1:])\n")
            fake_ui.chmod(0o755)
            ui_run = _run_cli(
                btrc_build_bin,
                ["goals", "ui", str(ws), "--db", str(db_path)],
                cwd=tmp_path,
                extra_env={"BTRC_GOALS_BIN": str(fake_ui)},
            )
            assert ui_run.returncode == 0, ui_run.stderr
            assert "UI_ARGS" in ui_run.stdout and str(ws.resolve()) in ui_run.stdout

    def test_telemetry_sessions_inspect_gaps_and_prune(self, btrc_build_bin: Path, tmp_path: Path) -> None:
        import json

        ws = tmp_path / "demoapp"
        goals_path = ws / "goals.toml"
        db_path = tmp_path / "telemetry.db"
        _write_text(goals_path, DEMO_GOALS_TOML)
        _seed_telemetry_db(db_path)

        # telemetry sessions filters by app & kind.
        sess_res = _run_cli(
            btrc_build_bin,
            [
                "telemetry",
                "sessions",
                "--app",
                "demoapp",
                "--kind",
                "user",
                "--limit",
                "5",
                "--db",
                str(db_path),
                "--json",
            ],
            cwd=tmp_path,
        )
        assert sess_res.returncode == 0, sess_res.stderr
        sess_data = json.loads(sess_res.stdout)
        assert sess_data["count"] == 1
        assert sess_data["sessions"][0]["id"] == "sess-user-1"

        # telemetry inspect --last dumps chronological trace + hitch/error counts + goalsDiff.
        insp_res = _run_cli(
            btrc_build_bin,
            [
                "telemetry",
                "inspect",
                "--app",
                "demoapp",
                "--last",
                "--manifest",
                str(goals_path),
                "--db",
                str(db_path),
                "--json",
            ],
            cwd=tmp_path,
        )
        assert insp_res.returncode == 0, insp_res.stderr
        insp = json.loads(insp_res.stdout)
        assert insp["session"]["id"] == "sess-user-1"
        assert insp["eventCount"] == 7
        assert insp["errorCount"] == 1
        assert insp["hitchCount"] == 1
        assert set(insp["goalsDiff"]["matchedActions"]) == {"photo.rate", "photo.export"}
        assert insp["goalsDiff"]["unmappedActions"] == ["photo.secret_shortcut"]

        insp_txt = _run_cli(
            btrc_build_bin,
            ["telemetry", "inspect", "--session", "sess-eval-1", "--manifest", str(goals_path), "--db", str(db_path)],
            cwd=tmp_path,
        )
        assert insp_txt.returncode == 0
        assert "Session sess-eval-1" in insp_txt.stdout
        assert "photo.rate" in insp_txt.stdout
        assert "unexercised actions: 1 (photo.export)" in insp_txt.stdout

        # telemetry gaps reports 5-check gaps + user actions missing eval + undeclared user actions.
        gaps_res = _run_cli(
            btrc_build_bin,
            ["telemetry", "gaps", "--manifest", str(goals_path), "--db", str(db_path), "--json"],
            cwd=tmp_path,
        )
        assert gaps_res.returncode == 0, gaps_res.stderr
        gaps = json.loads(gaps_res.stdout)
        assert len(gaps["checkGaps"]) == 4  # 1 fail + 3 gaps
        assert gaps["userNotInEval"] == ["photo.export", "photo.secret_shortcut"]
        assert gaps["userNotInManifest"] == ["photo.secret_shortcut"]

        # telemetry prune shrinks older sessions when cap is below current DB size, keeping newest.
        prune_res = _run_cli(
            btrc_build_bin,
            ["telemetry", "prune", "--max-bytes", "1024", "--db", str(db_path), "--json"],
            cwd=tmp_path,
        )
        assert prune_res.returncode == 0, prune_res.stderr
        prune_data = json.loads(prune_res.stdout)
        assert prune_data["prunedSessions"] == 2
        after = json.loads(
            _run_cli(btrc_build_bin, ["telemetry", "sessions", "--db", str(db_path), "--json"], cwd=tmp_path).stdout
        )
        assert after["count"] == 1
        assert after["sessions"][0]["id"] == "sess-other-1"
