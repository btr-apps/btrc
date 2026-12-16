"""Workspace task implementations invoked by ``btrc-build task`` (root ``btrc.toml``).

Uses only the Python standard library so it works inside minimal shells such as
``. #macos-release`` as well as the full dev shell and Linux devcontainer.
Pass ``--dry-run`` to print every planned command without executing it.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
PYPROJECT = "src/compiler/python/pyproject.toml"
PYTHON_PATHS = ("src/", "tests/", ".github/ci/")
BTRC_FORMAT_PATHS = ("src", "tests")
# Deliberately noncanonical fixtures: ImportGroups tests import-group sorting,
# and Main/TracePoint pin exact multiline tab/column offsets for debug tests.
BTRC_FORMAT_EXCLUDES = (
    "--exclude",
    "tests/unit/formatter/fixtures/ImportGroups.btrc",
    "--exclude",
    "tests/native/debug/Main.btrc",
    "--exclude",
    "tests/native/debug/TracePoint.btrc",
)
NATIVE_CFLAGS = ("-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic")
PYTEST_DURATIONS = ("--durations=25", "--durations-min=1.0")
WIN_COMPAT = ("-I", "src/runtime/windows-posix", "-include", "src/runtime/windows-posix/btrc_win_compat.h")
WHEEL_REQUIRED_BASE = (
    "src/language/grammar.ebnf",
    "src/stdlib/btrc.lock",
    "src/stdlib/btrc.symbols",
)


def _wheel_required(repo: Path) -> tuple[str, ...]:
    headers = sorted(path.relative_to(repo).as_posix() for path in (repo / "src/stdlib").rglob("btrc.headers"))
    return (*WHEEL_REQUIRED_BASE, *headers)


BTRCDOC_STDLIB = ("--base", "src/stdlib", "--targets", "src/language/targets.toml")
BTRCDOC_CATALOG = "src/tools/lsp/catalog/docs.toml"
BTRCDOC_COMPILER_ROOTS = ("src/compiler/btrc", "src/runtime", "src/tools")
C11_GATE_LEVELS = ("O0", "O2")
C11_NIGHTLY_LEVELS = ("O1", "O3")

_STATIC_NATIVE_GUI_TESTS = (
    "tests/unit/python/test_native_gui_runtime.py",
    "tests/unit/python/test_native_gui_appkit.py",
    "tests/unit/python/test_native_pointer_runtime.py",
    "tests/unit/python/test_native_control_sizing_runtime.py",
    "tests/unit/python/test_native_font_runtime.py",
    "tests/unit/python/test_native_app_runtime.py",
    "tests/unit/python/test_native_tray_runtime.py",
    "tests/unit/python/test_native_linux_providers.py",
    "tests/unit/python/test_native_linux_call_shapes.py",
    "tests/unit/python/test_native_gpu_imports.py",
    "tests/unit/python/test_native_gpu_child.py",
    "tests/unit/python/test_native_gpu_view_configuration.py",
    "tests/unit/python/test_first_party_wayland_window.py",
    "tests/unit/python/test_linux_portal_picker.py",
    "tests/unit/python/test_gui_shared_frame_view.py",
    "tests/unit/python/test_gui_grapheme.py",
    "tests/unit/python/test_gui_line_break.py",
)
_NATIVE_GUI_GLOBS = (
    "tests/unit/python/test_native_ui_*.py",
    "tests/unit/python/test_native_ui2_*.py",
    "tests/unit/python/test_wayland_*.py",
    "tests/unit/python/test_ui_*_gui.py",
    "tests/unit/python/test_ui_*_wayland.py",
    "tests/unit/python/test_ui_*_web.py",
)

# Source categories whose changes invalidate transpiled dist/btrcc*.c outputs.
BTRCC_INPUT_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("src/compiler/python", (".py",)),
    ("src/compiler/btrc", (".btrc",)),
    ("src/stdlib", (".btrc", ".toml", ".h")),
    ("src/language", (".ebnf", ".asdl", ".toml")),
    ("src/runtime/core", (".btrc", ".c", ".h", ".toml")),
    ("src/runtime/windows-win32", (".c", ".h", ".toml")),
    ("src/runtime/windows-posix", (".c", ".h")),
    ("src/compiler/codegen", (".py",)),
)
BTRCC_EXTRA_INPUTS = (
    "src/compiler/build.py",
    "btrc.toml",
)


def is_darwin() -> bool:
    return platform.system() == "Darwin"


def is_linux() -> bool:
    return platform.system() == "Linux"


def host_cc() -> str:
    return "clang" if is_darwin() else "cc"


def host_cxx() -> str:
    return "clang++" if is_darwin() else "c++"


def host_ar() -> str:
    return "/usr/bin/ar" if is_darwin() else "ar"


def test_btrcc_relpath() -> str:
    return "bin/btrcc" if is_darwin() else "build/btrcc-test/btrcc"


def test_btrcc_path(repo: Path = REPO) -> str:
    override = os.environ.get("TEST_BTRCC", "").strip()
    if override:
        return str((repo / override).resolve()) if not os.path.isabs(override) else override
    return str((repo / test_btrcc_relpath()).resolve())


def native_gui_tests(repo: Path = REPO) -> list[str]:
    """Return the exact ordered list of native GUI test selectors."""
    discovered: set[str] = set()
    for pattern in _NATIVE_GUI_GLOBS:
        for match in glob.glob(str(repo / pattern)):
            discovered.add(os.path.relpath(match, repo))
    return [*_STATIC_NATIVE_GUI_TESTS, *sorted(discovered)]


def _pytest_cmd(*extra: str) -> list[str]:
    return ["python3", "-m", "pytest", "-c", PYPROJECT, "--rootdir=.", *extra]


def _pytest_workers(default: str = "8") -> str:
    return os.environ.get("PYTEST_WORKERS") or default


def _pytest_args(workers: str | None = None) -> list[str]:
    return ["-q", "-rs", *PYTEST_DURATIONS, "-n", workers or _pytest_workers()]


def _pytest_serial_args() -> list[str]:
    return ["-q", "-rs", *PYTEST_DURATIONS]


def _skip_gate_cmd(*args: str) -> list[str]:
    return ["python3", "-m", "tests.harness.skips", "skip-gate", *args]


def _btrcc_inputs(repo: Path = REPO) -> list[Path]:
    inputs: list[Path] = []
    for root_rel, suffixes in BTRCC_INPUT_CATEGORIES:
        root = repo / root_rel
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in {"__pycache__", "tests"})
            for name in sorted(filenames):
                if name.endswith(suffixes):
                    inputs.append(Path(dirpath) / name)
    for rel in BTRCC_EXTRA_INPUTS:
        candidate = repo / rel
        if candidate.is_file():
            inputs.append(candidate)
    return inputs


def _newest_mtime(paths: Sequence[Path]) -> float:
    newest = 0.0
    for path in paths:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime > newest:
            newest = mtime
    return newest


def _is_stale(output: Path, inputs: Sequence[Path], *extra_required: Path) -> bool:
    for required in (output, *extra_required):
        if not required.is_file():
            return True
    try:
        out_mtime = output.stat().st_mtime
    except OSError:
        return True
    return out_mtime < _newest_mtime(inputs)


def _format_cmd(
    argv: Sequence[str],
    *,
    env_set: Mapping[str, str] | None = None,
    env_unset: Sequence[str] = (),
    cwd: Path | None = None,
) -> str:
    parts: list[str] = []
    if env_unset or env_set:
        parts.append("env")
        for key in env_unset:
            parts.extend(("-u", key))
        if env_set:
            for key, value in env_set.items():
                parts.append(f"{key}={value}")
    parts.extend(argv)
    rendered = " ".join(shlex.quote(part) for part in parts)
    if cwd is not None and cwd != REPO:
        return f"(cd {shlex.quote(str(cwd))} && {rendered})"
    return rendered


class Runner:
    """Executes or prints commands for workspace tasks."""

    def __init__(self, *, dry_run: bool = False, force: bool = False, repo: Path = REPO) -> None:
        self.dry_run = dry_run
        self.force = force
        self.repo = repo

    def run(
        self,
        argv: Sequence[str],
        *,
        env_set: Mapping[str, str] | None = None,
        env_unset: Sequence[str] = (),
        cwd: Path | None = None,
        check: bool = True,
    ) -> int:
        workdir = cwd or self.repo
        if self.dry_run:
            print(_format_cmd(argv, env_set=env_set, env_unset=env_unset, cwd=workdir))
            return 0
        env = os.environ.copy()
        for key in env_unset:
            env.pop(key, None)
        if env_set:
            env.update(env_set)
        result = subprocess.run(list(argv), cwd=workdir, env=env, check=False)
        if check and result.returncode != 0:
            raise SystemExit(result.returncode)
        return result.returncode

    def _host_target(self) -> str:
        if self.dry_run:
            arch = platform.machine().lower()
            norm_arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)
            os_name = "macos" if is_darwin() else "linux"
            return f"{os_name}-{norm_arch}"
        from src.compiler.python.artifacts.archive import TargetCatalog

        return TargetCatalog().host_target()

    def _ensure_transpiled(self, entry: str, target: str, output_rel: str) -> None:
        out_path = self.repo / output_rel
        receipt = Path(f"{out_path}.compiler-build")
        if self.dry_run or self.force or _is_stale(out_path, _btrcc_inputs(self.repo), receipt):
            if not self.dry_run:
                out_path.parent.mkdir(parents=True, exist_ok=True)
            self.run(
                [
                    "python3",
                    "-m",
                    "src.compiler.build",
                    "transpile",
                    "--entry",
                    entry,
                    "--target",
                    target,
                    "--output",
                    output_rel,
                ]
            )

    def _verify_row_identity(self, c_file: str, row_label: str) -> None:
        stamp = self.repo / "build/btrcc/release-c" / f"{row_label}.ok"
        c_path = self.repo / c_file
        if self.dry_run or self.force or _is_stale(stamp, [*_btrcc_inputs(self.repo), c_path]):
            out_rel = f"build/btrcc/release-c/{row_label}.c"
            if not self.dry_run:
                stamp.parent.mkdir(parents=True, exist_ok=True)
            self.run(
                [
                    "python3",
                    "-m",
                    "src.compiler.build",
                    "transpile",
                    "--entry",
                    "src/compiler/btrc/BtrccMain.btrc",
                    "--target",
                    row_label,
                    "--output",
                    out_rel,
                ]
            )
            if self.dry_run:
                print(f"cmp -s {shlex.quote(c_file)} {shlex.quote(out_rel)}")
                return
            if (self.repo / c_file).read_bytes() != (self.repo / out_rel).read_bytes():
                print(
                    f"error: {c_file} differs for {row_label}; that row needs its own release C file",
                    file=sys.stderr,
                )
                raise SystemExit(1)
            stamp.touch()

    # ── Packaging & wrappers ─────────────────────────────────────────────

    def cmd_build(self) -> None:
        wrapper = self.repo / "bin/btrcpy"
        if self.dry_run:
            print("write bin/btrcpy (executable Python compiler wrapper)")
            return
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, os\n"
            "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"
            "from src.compiler.python.main import main\n"
            "main()\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        print("Built bin/btrcpy")

    def _build_python_dist(self, *, wheel_only: bool) -> None:
        for stale in ("build/lib", "build/python-package", "btrc.egg-info", "src/btrc.egg-info"):
            path = self.repo / stale
            if not self.dry_run and path.exists():
                shutil.rmtree(path)
        if not self.dry_run:
            for bdist in (self.repo / "build").glob("bdist.*"):
                shutil.rmtree(bdist, ignore_errors=True)
            for artifact in (self.repo / "dist").glob("btrc-*.whl"):
                artifact.unlink(missing_ok=True)
            for artifact in (self.repo / "dist").glob("btrc-*.tar.gz"):
                artifact.unlink(missing_ok=True)
        self.run(["python3", "-m", "src.compiler.build", "stage-package", "build/python-package"])
        build_cmd = ["python3", "-m", "build", "--no-isolation", "--outdir", "dist", "build/python-package"]
        if wheel_only:
            build_cmd.insert(3, "--wheel")
        self.run(build_cmd)
        required = _wheel_required(self.repo)
        if self.dry_run:
            print(f"check-wheel dist/btrc-*.whl {' '.join(required)}")
            return
        wheels = sorted((self.repo / "dist").glob("btrc-*.whl"))
        if not wheels:
            print("error: no wheel produced under dist/", file=sys.stderr)
            raise SystemExit(1)
        for wheel in wheels:
            with zipfile.ZipFile(wheel) as archive:
                names = set(archive.namelist())
            missing = [item for item in required if item not in names]
            if missing:
                print(f"{wheel} lacks {missing}", file=sys.stderr)
                raise SystemExit(1)

    def cmd_package(self) -> None:
        self._build_python_dist(wheel_only=False)

    def cmd_wheel(self) -> None:
        self._build_python_dist(wheel_only=True)

    # ── Self-hosted compiler (btrcc) ─────────────────────────────────────

    def cmd_btrcc(self) -> None:
        if is_darwin():
            entry, c_file = "src/compiler/btrc/cli/MacOSMain.btrc", "dist/btrcc-macos-native.c"
        else:
            entry, c_file = "src/compiler/btrc/cli/LinuxMain.btrc", "dist/btrcc-linux-native.c"
        self._ensure_transpiled(entry, self._host_target(), c_file)
        binary = self.repo / "bin/btrcc"
        c_path = self.repo / c_file
        receipt = Path(f"{c_path}.compiler-build")
        if self.dry_run or self.force or _is_stale(binary, [c_path, receipt, self.repo / "btrc.toml"]):
            if not self.dry_run:
                binary.parent.mkdir(parents=True, exist_ok=True)
            self.run(
                [
                    "python3",
                    "-m",
                    "src.compiler.build",
                    "compile",
                    "--input",
                    c_file,
                    "--output",
                    "bin/btrcc",
                    "--",
                    host_cc(),
                    *NATIVE_CFLAGS,
                    "-O2",
                    "{input}",
                    "-o",
                    "{output}",
                    "-lm",
                    "-lpthread",
                ]
            )
            if not self.dry_run:
                print(f"Built bin/btrcc (native {platform.system()} {platform.machine()})")

    def cmd_test_btrcc(self) -> None:
        if is_darwin():
            self.cmd_btrcc()
        else:
            self.run(["python3", "-m", "tests.harness.cache", "ensure"])

    def cmd_btrcc_release_c_linux(self) -> None:
        self._ensure_transpiled("src/compiler/btrc/BtrccMain.btrc", "linux-x86_64", "dist/btrcc.c")
        self._verify_row_identity("dist/btrcc.c", "linux-aarch64")

    def cmd_btrcc_release_c_macos(self) -> None:
        self._ensure_transpiled("src/compiler/btrc/BtrccMain.btrc", "macos-x86_64", "dist/btrcc-macos.c")
        self._verify_row_identity("dist/btrcc-macos.c", "macos-aarch64")

    def cmd_btrcc_bundle(self, target: str) -> None:
        specs = {
            "macos-arm64": ("dist/btrcc-macos.c", "aarch64-macos", "btrcc", ()),
            "macos-x64": ("dist/btrcc-macos.c", "x86_64-macos", "btrcc", ()),
            "linux-x64": ("dist/btrcc.c", "x86_64-linux-gnu", "btrcc", ()),
            "linux-arm64": ("dist/btrcc.c", "aarch64-linux-gnu", "btrcc", ()),
            "windows-x64": ("dist/btrcc-windows.c", "x86_64-windows-gnu", "btrcc.exe", WIN_COMPAT),
        }
        if target not in specs:
            raise SystemExit(f"unknown btrcc bundle target: {target}")
        c_file, zig_target, exe_name, extra_flags = specs[target]
        if target == "windows-x64":
            self._ensure_transpiled("src/compiler/btrc/cli/WindowsMain.btrc", "windows-x86_64", c_file)
        out_bin = f"build/btrcc/{target}/{exe_name}"
        if not self.dry_run:
            (self.repo / out_bin).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / "dist").mkdir(parents=True, exist_ok=True)
            if target == "windows-x64":
                (self.repo / "dist/btrcc-windows-x64.exe").unlink(missing_ok=True)
            stale_file = self.repo / f"dist/btrcc-{target}"
            if stale_file.exists() and not stale_file.is_dir():
                stale_file.unlink()
        self.run(
            [
                "python3",
                "-m",
                "src.compiler.build",
                "compile",
                "--input",
                c_file,
                "--output",
                out_bin,
                "--",
                "zig",
                "cc",
                "-target",
                zig_target,
                *NATIVE_CFLAGS,
                "-O2",
                *extra_flags,
                "{input}",
                "-o",
                "{output}",
                "-lm",
            ]
        )
        self.run(
            [
                "python3",
                "-m",
                "src.compiler.python.main",
                "bundle",
                "--binary",
                out_bin,
                "--target",
                target,
                "--output-dir",
                "dist",
                "--source-root",
                ".",
            ]
        )

    def cmd_btrcc_dist_list(self) -> None:
        if self.dry_run:
            print("list dist/btrcc-*.{tar.gz,zip,sha256}")
            return
        print("Relocatable btrcc archives:")
        dist = self.repo / "dist"
        if dist.is_dir():
            for path in sorted(dist.iterdir()):
                if (
                    path.is_file()
                    and path.name.startswith("btrcc-")
                    and path.name.endswith((".tar.gz", ".zip", ".sha256"))
                ):
                    print(f"dist/{path.name}")

    def cmd_test_windows(self) -> None:
        if not self.dry_run:
            (self.repo / "dist").mkdir(parents=True, exist_ok=True)
            (self.repo / "build/btrcc/windows-x64").mkdir(parents=True, exist_ok=True)
        self.run(
            [
                "python3",
                "-m",
                "src.compiler.python.main",
                "tests/corpus/strings/BracesInCodeGen.btrc",
                "--no-cache",
                "--target",
                "windows-x86_64",
                "-o",
                "dist/win_sample.c",
            ]
        )
        self.run(
            [
                "zig",
                "cc",
                "-target",
                "x86_64-windows-gnu",
                *NATIVE_CFLAGS,
                "-O2",
                *WIN_COMPAT,
                "dist/win_sample.c",
                "-o",
                "dist/win_sample.exe",
                "-lm",
            ]
        )
        self.run(
            [
                "python3",
                "-m",
                "src.compiler.python.main",
                "tests/corpus/stdlib/PathWindowsLexical.btrc",
                "--no-cache",
                "--target",
                "windows-x86_64",
                "-o",
                "dist/win_paths.c",
            ]
        )
        self.run(
            [
                "zig",
                "cc",
                "-target",
                "x86_64-windows-gnu",
                *NATIVE_CFLAGS,
                "-O2",
                "-I",
                "src/runtime/core",
                "-I",
                "src/runtime/windows-win32",
                "-c",
                "src/runtime/windows-win32/windows_os.c",
                "-o",
                "build/btrcc/windows-x64/windows_os.o",
            ]
        )
        self.run(
            [
                "zig",
                "cc",
                "-target",
                "x86_64-windows-gnu",
                *NATIVE_CFLAGS,
                "-O2",
                *WIN_COMPAT,
                "dist/win_paths.c",
                "build/btrcc/windows-x64/windows_os.o",
                "-o",
                "dist/win_paths.exe",
                "-lm",
                "-lkernel32",
                "-ladvapi32",
            ]
        )
        if self.dry_run:
            return
        wine = shutil.which("wine64") or shutil.which("wine")
        if not wine:
            print("SKIP: test-windows execution (install wine, or run on Windows/CI to execute)")
            return
        out = subprocess.run([wine, "dist/win_sample.exe"], cwd=self.repo, capture_output=True, text=True, check=False)
        paths = subprocess.run([wine, "dist/win_paths.exe"], cwd=self.repo, capture_output=True, text=True, check=False)
        if not any(line.startswith("PASS:") for line in out.stdout.splitlines()) or not any(
            line.startswith("PASS:") for line in paths.stdout.splitlines()
        ):
            print("FAIL: test-windows (unexpected sample output)", file=sys.stderr)
            raise SystemExit(1)
        print(f"PASS: test-windows (ran on Windows via {wine})")

    # ── GPU static archive ───────────────────────────────────────────────

    def cmd_gpu(self) -> None:
        cc = os.environ.get("CC") or host_cc()
        thread_flags = (
            shlex.split(os.environ["GPU_THREAD_FLAGS"])
            if "GPU_THREAD_FLAGS" in os.environ
            else ([] if os.name == "nt" else ["-pthread"])
        )
        out_dir = self.repo / "build/stdlib/GPU"
        archive = out_dir / "libbtrc_gpu.a"
        if not self.dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            archive.unlink(missing_ok=True)
        try:
            objects = ["build/stdlib/GPU/btrc_gpu.o", "build/stdlib/GPU/btrc_gpu_spirv_fuse.o"]
            self.run([cc, *thread_flags, *NATIVE_CFLAGS, "-O2", "-c", "src/runtime/gpu/btrc_gpu.c", "-o", objects[0]])
            self.run(
                [
                    cc,
                    *thread_flags,
                    *NATIVE_CFLAGS,
                    "-O2",
                    "-c",
                    "src/runtime/gpu/btrc_gpu_spirv_fuse.c",
                    "-o",
                    objects[1],
                ]
            )
            if is_darwin():
                metal_obj = "build/stdlib/GPU/metal_driver.o"
                self.run(
                    [
                        cc,
                        *thread_flags,
                        *NATIVE_CFLAGS,
                        "-Isrc/runtime/gpu",
                        "-O2",
                        "-c",
                        "src/stdlib/GPU/Metal/MetalDriver.m",
                        "-o",
                        metal_obj,
                    ]
                )
                objects.append(metal_obj)
            else:
                vk_obj = "build/stdlib/GPU/vulkan_driver.o"
                cu_obj = "build/stdlib/GPU/cuda_driver.o"
                self.run(
                    [
                        cc,
                        *thread_flags,
                        *NATIVE_CFLAGS,
                        "-Isrc/runtime/gpu",
                        "-O2",
                        "-c",
                        "src/stdlib/GPU/Vulkan/VulkanDriver.c",
                        "-o",
                        vk_obj,
                    ]
                )
                self.run(
                    [
                        cc,
                        *thread_flags,
                        *NATIVE_CFLAGS,
                        "-Isrc/runtime/gpu",
                        "-O2",
                        "-c",
                        "src/stdlib/GPU/Cuda/CudaDriver.c",
                        "-o",
                        cu_obj,
                    ]
                )
                objects.extend((vk_obj, cu_obj))
            self.run([host_ar(), "rcs", "build/stdlib/GPU/libbtrc_gpu.a", *objects])
        except BaseException:
            if not self.dry_run:
                archive.unlink(missing_ok=True)
            raise
        if not self.dry_run:
            print("Built: build/stdlib/GPU/libbtrc_gpu.a")

    # ── Test suites and gates ────────────────────────────────────────────

    def cmd_test(self) -> None:
        gate_reps = os.environ.get("E40_GATE_BURST_REPETITIONS") or "25"
        if self.dry_run:
            self.cmd_test_suite()
            self.cmd_test_boundaries()
            self.cmd_bootstrap()
            self.cmd_test_e40(repetitions=gate_reps)
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(self.cmd_test_suite),
                pool.submit(self.cmd_test_boundaries),
                pool.submit(self.cmd_bootstrap),
            ]
            exit_code = 0
            for future in futures:
                try:
                    future.result()
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
                    exit_code = exit_code or code
            if exit_code:
                raise SystemExit(exit_code)
        self.cmd_test_e40(repetitions=gate_reps)

    def cmd_test_suite(self) -> None:
        dist = shlex.split(os.environ.get("SUITE_DISTRIBUTION", "--dist worksteal"))
        self.run(
            _pytest_cmd(
                "tests/",
                "--ignore=tests/unit/btrc/test_bootstrap.py",
                "--ignore=tests/targets",
                "--skip-report=build/skip-report.json",
                *_pytest_args(),
                *dist,
                "-m",
                "not e40_qualification",
            )
        )
        self.run(_skip_gate_cmd("build/skip-report.json"))

    def cmd_test_fast(self) -> None:
        workers = os.environ.get("FAST_WORKERS") or "auto"
        ignores = [f"--ignore={path}" for path in native_gui_tests(self.repo)]
        self.run(
            _pytest_cmd(
                "tests/unit/python/",
                "tests/unit/lsp/",
                "tests/unit/formatter/",
                "tests/harness/runner.py",
                "--fast",
                "--compilers=python",
                *ignores,
                "--skip-report=build/skip-report-fast.json",
                "-q",
                "-rs",
                *PYTEST_DURATIONS,
                "-n",
                workers,
                "--dist",
                "worksteal",
            ),
            env_unset=("DISPLAY", "WAYLAND_DISPLAY"),
        )

    def cmd_test_e40(self, *, repetitions: str | None = None) -> None:
        reps = repetitions or os.environ.get("E40_BURST_REPETITIONS") or "100"
        self.run(
            [
                ".github/ci/virtual-display.sh",
                *_pytest_cmd(
                    "tests/unit/",
                    "-m",
                    "e40_qualification and not nightly",
                    "--skip-report=build/skip-report-e40.json",
                    *_pytest_serial_args(),
                    "-n",
                    "0",
                ),
            ],
            env_set={"BTRC_E40_BURST_REPETITIONS": reps},
        )
        self.run(_skip_gate_cmd("build/skip-report-e40.json"))

    def cmd_test_nightly(self) -> None:
        self.run(
            [
                ".github/ci/virtual-display.sh",
                *_pytest_cmd(
                    "tests/unit/",
                    "-m",
                    "e40_qualification and nightly",
                    "--skip-report=build/skip-report-nightly-e40.json",
                    *_pytest_serial_args(),
                    "-n",
                    "0",
                ),
            ]
        )
        self.run(_skip_gate_cmd("build/skip-report-nightly-e40.json"))
        self.cmd_test_e40(repetitions="100")
        self.cmd_test_c11(c11_set="nightly")

    def cmd_test_boundaries(self) -> None:
        cmd = ["python3", "-m", "src.compiler.codegen.main", "boundary-check", "--report", "build/boundary-report.json"]
        if not is_darwin():
            self.run(["python3", "-m", "tests.harness.cache", "ensure"])
            cmd.extend(["--selfhost-compiler", test_btrcc_relpath()])
        self.run(cmd)

    def cmd_bootstrap(self) -> None:
        self.run(
            _pytest_cmd(
                "tests/unit/btrc/test_bootstrap.py",
                "-v",
                "--skip-report=build/skip-report-bootstrap.json",
                *_pytest_serial_args(),
            )
        )
        self.run(_skip_gate_cmd("build/skip-report-bootstrap.json"))

    def cmd_test_unit(self) -> None:
        self.run(
            _pytest_cmd(
                "tests/unit/",
                "--ignore=tests/unit/btrc",
                *_pytest_args(),
                "-m",
                "not e40_qualification",
            )
        )

    def cmd_test_btrc_selfhost(self) -> None:
        self.run(
            _pytest_cmd(
                "tests/harness/runner.py",
                "--compilers=btrc",
                "tests/unit/btrc/",
                "--ignore=tests/unit/btrc/test_bootstrap.py",
                *_pytest_args(),
            )
        )

    def cmd_coverage(self) -> None:
        cov_dir = "build/coverage"
        abs_cov = str((self.repo / cov_dir).resolve())
        ignores = [f"--ignore={path}" for path in native_gui_tests(self.repo)]
        workers = _pytest_workers()
        self.run(
            ["python3", "-m", "tests.harness.runner", "coverage", "census", "--output", cov_dir, "--workers", workers]
        )
        self.run(
            _pytest_cmd(
                "tests/unit/python/",
                "tests/unit/lsp/",
                "tests/unit/formatter/",
                "tests/harness/runner.py",
                "--fast",
                "--compilers=python",
                *ignores,
                "--cov=src/compiler/python",
                f"--cov-report=json:{cov_dir}/reference.json",
                "--cov-report=",
                "-q",
                "-n",
                workers,
                "--dist",
                "worksteal",
            ),
            env_set={"BTRC_TEST_LINE_COVERAGE": f"{abs_cov}/lines"},
            env_unset=("DISPLAY", "WAYLAND_DISPLAY"),
        )
        self.run(["python3", "-m", "tests.harness.runner", "coverage", "selfhost-build", "--output", cov_dir])
        self.run(
            _pytest_cmd(
                "tests/harness/runner.py",
                "--compilers=btrc",
                "-q",
                "-n",
                workers,
                "--dist",
                "worksteal",
            ),
            env_set={"BTRC_TEST_BTRCC": f"{abs_cov}/btrcc/btrcc"},
        )
        self.run(["python3", "-m", "tests.harness.runner", "coverage", "report", "--output", cov_dir])

    # ── E40 and CI shards ────────────────────────────────────────────────

    def cmd_test_e40_linux(self) -> None:
        frontend = os.environ.get("E40_FRONTEND") or "python"
        variant = os.environ.get("E40_VARIANT") or "plain"
        session = os.environ.get("E40_SESSION") or "wayland"
        cell = f"{session}-{frontend}-{variant}"
        env_set = {"BTRC_VIRTUAL_DISPLAY": session}
        if frontend == "selfhost":
            self.cmd_test_btrcc()
            env_set["BTRC_TEST_BTRCC"] = test_btrcc_path(self.repo)
        self.run(
            [
                ".github/ci/virtual-display.sh",
                "python3",
                "-m",
                "tests.harness.gui",
                "e40",
                "--frontend",
                frontend,
                "--variant",
                variant,
                "--session",
                session,
            ],
            env_set=env_set,
        )
        self.run(_skip_gate_cmd(f"build/skip-report-e40-{cell}.json"))

    def cmd_test_e40_macos(self) -> None:
        frontend = os.environ.get("E40_FRONTEND") or "python"
        variant = os.environ.get("E40_VARIANT") or "plain"
        env_set: dict[str, str] = {}
        if frontend == "selfhost":
            self.cmd_test_btrcc()
            env_set["BTRC_TEST_BTRCC"] = test_btrcc_path(self.repo)
        self.run(
            [
                "python3",
                "-m",
                "tests.harness.gui",
                "e40",
                "--provider",
                "macos",
                "--frontend",
                frontend,
                "--variant",
                variant,
            ],
            env_set=env_set,
        )
        self.run(_skip_gate_cmd(f"build/skip-report-e40-macos-{frontend}-{variant}.json"))

    def cmd_test_shard_unit(self) -> None:
        delegated = os.environ.get("UNIT_GUI_DELEGATED") == "1"
        partition = os.environ.get("UNIT_PARTITION", "").strip()
        extra: list[str] = []
        if delegated:
            extra.extend(f"--ignore={path}" for path in native_gui_tests(self.repo))
        if partition:
            extra.append(f"--unit-partition={partition}")
        self.run(
            _pytest_cmd(
                "tests/",
                "--ignore=tests/unit/btrc",
                "--ignore=tests/harness/runner.py",
                "--ignore=tests/targets",
                "--skip-report=build/skip-report-unit.json",
                *extra,
                *_pytest_args(),
                "-m",
                "not e40_qualification",
            ),
            env_set={"BTRC_TEST_BTRCC": test_btrcc_path(self.repo)},
        )
        self.run(_skip_gate_cmd("build/skip-report-unit.json"))

    def cmd_test_native_gui(self) -> None:
        self.run(
            [
                ".github/ci/virtual-display.sh",
                *_pytest_cmd(
                    *native_gui_tests(self.repo),
                    "--skip-report=build/skip-report-native-gui.json",
                    *_pytest_args(),
                    "-m",
                    "not e40_qualification",
                ),
            ],
            env_set={"BTRC_TEST_BTRCC": test_btrcc_path(self.repo)},
        )
        self.run(_skip_gate_cmd("build/skip-report-native-gui.json"))

    def cmd_test_shard_gui_macos(self) -> None:
        partition = os.environ.get("GUI_PARTITION") or "0"
        partitions = os.environ.get("GUI_PARTITIONS") or "1"
        out_dir = f"build/macos-gui/macos-{partition}"
        report = f"build/skip-report-native-gui-macos-{partition}.json"
        self.run(
            [
                "python3",
                "-m",
                "tests.harness.gui",
                "run",
                "--session",
                "macos",
                "--index",
                partition,
                "--count",
                partitions,
                "--output",
                out_dir,
                "--skip-report",
                report,
                "--selectors",
                *native_gui_tests(self.repo),
                "--",
                *_pytest_args(),
                "-n",
                _pytest_workers(),
                "-m",
                "not e40_qualification",
            ],
            env_set={"BTRC_TEST_BTRCC": test_btrcc_path(self.repo)},
        )
        self.run(_skip_gate_cmd(report))

    def cmd_test_shard_gui(self) -> None:
        session = os.environ.get("GUI_SESSION") or "wayland"
        partition = os.environ.get("GUI_PARTITION") or "0"
        partitions = os.environ.get("GUI_PARTITIONS") or "1"
        gui_workers = os.environ.get("GUI_PYTEST_WORKERS") or "1"
        cell = f"{session}-{partition}"
        out_dir = f"build/linux-gui/{cell}"
        report = f"build/skip-report-gui-{cell}.json"
        self.run(
            [
                ".github/ci/headless-session.sh",
                f"--{session}",
                "--",
                "python3",
                "-m",
                "tests.harness.gui",
                "status-notifier-watcher",
                "--",
                "python3",
                "-m",
                "tests.harness.gui",
                "session-evidence",
                "--output",
                out_dir,
                "--",
                "python3",
                "-m",
                "tests.harness.gui",
                "run",
                "--session",
                session,
                "--index",
                partition,
                "--count",
                partitions,
                "--output",
                out_dir,
                "--skip-report",
                report,
                "--selectors",
                *native_gui_tests(self.repo),
                "--",
                *_pytest_args(),
                "-n",
                gui_workers,
                "-m",
                "not e40_qualification",
            ],
            env_set={
                "BTRC_TEST_BTRCC": test_btrcc_path(self.repo),
                "BTRC_TEST_RUNNER": "linux-devcontainer",
            },
        )
        self.run(_skip_gate_cmd(report))

    def cmd_test_shard_btrc(self) -> None:
        partition = os.environ.get("BTRC_PARTITION", "").strip()
        extra: list[str] = [f"--unit-partition={partition}"] if partition else []
        self.run(
            _pytest_cmd(
                "tests/unit/btrc/",
                "--ignore=tests/unit/btrc/test_bootstrap.py",
                "--skip-report=build/skip-report-btrc.json",
                *extra,
                *_pytest_args(),
            ),
            env_set={"BTRC_TEST_BTRCC": test_btrcc_path(self.repo)},
        )
        self.run(_skip_gate_cmd("build/skip-report-btrc.json"))

    def cmd_test_shard_corpus_python(self) -> None:
        self.run(
            _pytest_cmd(
                "tests/harness/runner.py",
                "--compilers=python",
                "--skip-report=build/skip-report-corpus-python.json",
                *_pytest_args(),
            )
        )
        self.run(_skip_gate_cmd("build/skip-report-corpus-python.json"))

    def cmd_test_shard_corpus_btrc(self) -> None:
        self.run(
            _pytest_cmd(
                "tests/harness/runner.py",
                "--compilers=btrc",
                "--skip-report=build/skip-report-corpus-btrc.json",
                *_pytest_args(),
            ),
            env_set={"BTRC_TEST_BTRCC": test_btrcc_path(self.repo)},
        )
        self.run(_skip_gate_cmd("build/skip-report-corpus-btrc.json"))

    # ── Strict C11 cells ─────────────────────────────────────────────────

    def _run_c11_cell(self, cc: str, opt: str, *, corpus_c: str | None = None) -> None:
        env_set: dict[str, str] = {
            "BTRC_TEST_BTRCC": test_btrcc_path(self.repo),
            "BTRC_CC": cc,
            "BTRC_CFLAGS": f"-std=c11 -pedantic-errors -Wall -Wextra -Werror -{opt}",
        }
        # The gcc-16 row links test executables. Its Nix wrapper selects PIC,
        # and GCC 16.2 can crash during final RTL emission when a local-dynamic
        # TLS reference is optimized out. Executable TLS is present at startup.
        if cc == "gcc-16":
            env_set["BTRC_CFLAGS"] += " -ftls-model=initial-exec"
        if corpus_c:
            env_set["BTRC_TEST_CORPUS_C"] = corpus_c
        report = f"build/skip-report-c11-{cc}-{opt}.json"
        if not self.dry_run:
            print(f"=== {cc} -std=c11 -{opt} ===", flush=True)
        self.run(
            _pytest_cmd(
                "tests/harness/runner.py",
                "--compilers=python,btrc",
                f"--skip-report={report}",
                f"--failure-report=build/failure-report-c11-{cc}-{opt}.jsonl",
                *_pytest_args(),
            ),
            env_set=env_set,
        )
        self.run(_skip_gate_cmd(report))

    def cmd_test_c11_one(self) -> None:
        cc = os.environ.get("C11_CC") or "gcc"
        opt = os.environ.get("C11_OPT") or "O2"
        corpus_c = os.environ.get("C11_CORPUS_C") or None
        self._run_c11_cell(cc, opt, corpus_c=corpus_c)

    def cmd_test_c11_compiler(self) -> None:
        cc = os.environ.get("C11_CC") or "gcc"
        c11_set = os.environ.get("C11_SET") or "gate"
        levels = C11_NIGHTLY_LEVELS if c11_set == "nightly" else C11_GATE_LEVELS
        corpus_c = str((self.repo / "build/corpus-c").resolve())
        for opt in levels:
            self._run_c11_cell(cc, opt, corpus_c=corpus_c)

    def cmd_test_c11(self, *, c11_set: str | None = None) -> None:
        chosen_set = c11_set or os.environ.get("C11_SET") or "gate"
        levels = C11_NIGHTLY_LEVELS if chosen_set == "nightly" else C11_GATE_LEVELS
        compilers = ("gcc", "clang", "gcc-16") if is_linux() else ("gcc", "clang")
        corpus_c = str((self.repo / "build/corpus-c").resolve())
        for cc in compilers:
            for opt in levels:
                self._run_c11_cell(cc, opt, corpus_c=corpus_c)
        if not self.dry_run:
            print(f"All C11 compliance tests passed ({' + '.join(compilers)}, {' '.join(levels)}).")

    def cmd_skip_gate(self) -> None:
        reports = shlex.split(os.environ.get("SKIP_REPORTS") or "build/skip-report.json")
        self.run(_skip_gate_cmd("--list", *reports))

    # ── Formatter (btrc-format) ──────────────────────────────────────────

    def _ensure_native_plan_wrapper(self) -> str:
        wrapper = self.repo / "build/docs/bin/btrc-native-plan"
        if self.dry_run:
            return "build/docs/bin/btrc-native-plan"
        if self.force or _is_stale(wrapper, [self.repo / "btrc.toml"]):
            wrapper.parent.mkdir(parents=True, exist_ok=True)
            wrapper.write_text(
                "#!/bin/sh\n"
                f'PYTHONPATH="{self.repo}" exec python3 -P -m src.runtime.link_plan.native_plan '
                f'--cc "{host_cc()}" --cxx "{host_cxx()}" "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
        return "build/docs/bin/btrc-native-plan"

    def _ensure_btrc_format(self) -> str:
        binary = self.repo / "build/format/bin/btrc-format"
        native_plan = self._ensure_native_plan_wrapper()
        roots = (
            "src/tools/format",
            "src/compiler/btrc/frontend",
            "src/compiler/btrc/generated",
            "src/compiler/btrc/lexer",
            "src/compiler/btrc/parser",
            "src/compiler/btrc/syntax",
            "src/stdlib",
            "src/runtime/core",
            "src/runtime/windows-win32",
        )
        inputs: list[Path] = []
        for root_rel in roots:
            root = self.repo / root_rel
            if root.is_dir():
                for path in root.rglob("*"):
                    if path.is_file() and path.suffix in {".btrc", ".toml", ".c", ".h"}:
                        inputs.append(path)
        if not self.dry_run and not self.force and not _is_stale(binary, inputs):
            return "build/format/bin/btrc-format"
        if not self.dry_run:
            binary.parent.mkdir(parents=True, exist_ok=True)
        btrcc_native = self.repo / "bin/btrcc"
        compiled = False
        if not self.dry_run and btrcc_native.is_file() and os.access(btrcc_native, os.X_OK):
            rc = self.run(
                [
                    "bin/btrcc",
                    "--batch-runtime",
                    "--emit-link-plan",
                    "build/format/bin/btrc-format.plan.json",
                    "src/tools/format/Main.btrc",
                    "-o",
                    "build/format/bin/btrc-format.c",
                ],
                check=False,
            )
            compiled = rc == 0
        if not compiled:
            self.run(
                [
                    "python3",
                    "-m",
                    "src.compiler.python.main",
                    "--strict-imports",
                    "--batch-runtime",
                    "--emit-link-plan",
                    "build/format/bin/btrc-format.plan.json",
                    "src/tools/format/Main.btrc",
                    "-o",
                    "build/format/bin/btrc-format.c",
                ]
            )
        self.run(
            [
                native_plan,
                "--compile-flag=-O2",
                "--plan",
                "build/format/bin/btrc-format.plan.json",
                "--generated-c",
                "build/format/bin/btrc-format.c",
                "--output",
                "build/format/bin/btrc-format",
            ]
        )
        return "build/format/bin/btrc-format"

    def cmd_format_btrc(self, *, mode: str) -> None:
        formatter = self._ensure_btrc_format()
        self.run([formatter, mode, *BTRC_FORMAT_EXCLUDES, *BTRC_FORMAT_PATHS])

    # ── Documentation (btrcdoc) ──────────────────────────────────────────

    def _ensure_btrcdoc(self) -> tuple[str, str]:
        native_plan = self._ensure_native_plan_wrapper()
        binary = self.repo / "build/docs/bin/btrcdoc"
        inputs = [*_btrcc_inputs(self.repo)]
        docgen_root = self.repo / "src/tools/docgen"
        if docgen_root.is_dir():
            inputs.extend(p for p in docgen_root.rglob("*.btrc") if p.is_file())
        if self.dry_run or self.force or _is_stale(binary, inputs):
            if not self.dry_run:
                binary.parent.mkdir(parents=True, exist_ok=True)
            self.run(
                [
                    "python3",
                    "-m",
                    "src.compiler.python.main",
                    "--emit-link-plan",
                    "build/docs/bin/btrcdoc.plan.json",
                    "src/tools/docgen/BtrcdocMain.btrc",
                    "-o",
                    "build/docs/bin/btrcdoc.c",
                ]
            )
            self.run(
                [
                    native_plan,
                    "--plan",
                    "build/docs/bin/btrcdoc.plan.json",
                    "--generated-c",
                    "build/docs/bin/btrcdoc.c",
                    "--output",
                    "build/docs/bin/btrcdoc",
                ]
            )
        return "build/docs/bin/btrcdoc", native_plan

    def cmd_docs(self) -> None:
        compiler = os.environ.get("BTRCDOC_COMPILER") or "bin/btrcc"
        if compiler == "bin/btrcc":
            self.cmd_btrcc()
        elif compiler == "bin/btrcpy":
            self.cmd_build()
        btrcdoc, native_plan = self._ensure_btrcdoc()
        self.run(
            [
                btrcdoc,
                "check",
                *BTRCDOC_STDLIB,
                "--compiler",
                compiler,
                "--native-plan",
                native_plan,
                "--catalog",
                BTRCDOC_CATALOG,
                "src/stdlib",
            ]
        )
        if not self.dry_run:
            shutil.rmtree(self.repo / "build/docs/user", ignore_errors=True)
            shutil.rmtree(self.repo / "build/docs/compiler", ignore_errors=True)
        self.run([btrcdoc, "build", "--out", "build/docs/user", *BTRCDOC_STDLIB, "src/stdlib"])
        self.run([btrcdoc, "build", "--out", "build/docs/compiler", "--kind", "compiler", *BTRCDOC_COMPILER_ROOTS])

    def cmd_lsp_catalog(self) -> None:
        btrcdoc, _ = self._ensure_btrcdoc()
        self.run([btrcdoc, "catalog", "--out", BTRCDOC_CATALOG, *BTRCDOC_STDLIB, "src/stdlib"])
        self.run(["python3", "-m", "src.compiler.codegen.main", "generate"])

    # ── Benchmarks, profiles, proofs ─────────────────────────────────────

    def _bench_options(self) -> list[str]:
        extra = shlex.split(os.environ.get("BENCH_ARGS", ""))
        return [
            "--btrcc",
            str((self.repo / "bin/btrcc").resolve()),
            "--cc",
            host_cc(),
            "--json",
            "build/bench/results.json",
            *extra,
        ]

    def cmd_bench(self, subcommand: str) -> None:
        self.run(["python3", "-m", "tests.benchmarks", subcommand, *self._bench_options()])
        if subcommand == "check":
            self.run(["python3", "-m", "tests.benchmarks.regression", "--self-test"])

    def cmd_bench_regression(self) -> None:
        baseline = os.environ.get("BENCH_BASELINE", "")
        current = os.environ.get("BENCH_CURRENT", "")
        if baseline and current:
            self.run(["python3", "-m", "tests.benchmarks.regression", "--baseline", baseline, "--current", current])
        else:
            self.run(["python3", "-m", "tests.benchmarks.regression", "--self-test"])

    def cmd_perf_budget(self) -> None:
        workspace = os.environ.get("BTRSMITH") or "../btrsmith"
        out_dir = os.environ.get("BUDGET_BENCH_OUT") or "build/perf/budget"
        extra = shlex.split(os.environ.get("BUDGET_BENCH_ARGS", ""))
        self.run(
            [
                "python3",
                "-m",
                "tests.benchmarks.budget_bench",
                "--btrcc",
                str((self.repo / "bin/btrcc").resolve()),
                "--workspace",
                workspace,
                "--out",
                out_dir,
                *extra,
            ]
        )

    def cmd_perf_self(self) -> None:
        extra = shlex.split(os.environ.get("PERF_ARGS", ""))
        self.run(
            [
                "python3",
                "-m",
                "tests.benchmarks.perf",
                "src/compiler/btrc/BtrccMain.btrc",
                "--json",
                "build/perf/self.json",
                "--btrcc",
                str((self.repo / "bin/btrcc").resolve()),
                "--cc",
                host_cc(),
                "--cxx",
                host_cxx(),
                *extra,
            ]
        )

    def cmd_proofs_cbmc(self) -> None:
        self.run(["python3", "tests/proofs/cbmc/run_cbmc.py", "--c11-smoke", "--cc", host_cc()])

    def cmd_proofs_concurrency(self) -> None:
        self.run(["python3", "tests/proofs/genmc/run_genmc.py", "--cc", host_cc()])

    def cmd_proofs_z3(self) -> None:
        self.run(["python3", "tests/proofs/z3/contract_verifier.py"])
        self.run(["python3", "tests/proofs/z3/opt_validator.py", "--self-test"])

    def cmd_proofs_fuzz(self) -> None:
        seeds = os.environ.get("FUZZ_SEEDS") or "25"
        self.run(
            [
                "python3",
                "tests/proofs/fuzz/diff_fuzz.py",
                "--seeds",
                seeds,
                "--btrcc",
                test_btrcc_path(self.repo),
                "--cc",
                host_cc(),
            ]
        )

    # ── Extension, infrastructure, clean ─────────────────────────────────

    def cmd_extension(self) -> None:
        python_bin = shutil.which("python3") or sys.executable
        env_set = {"BTRC_PACKAGING_PYTHON": python_bin}
        self.run(["node", "src/tools/vscode/packaging/prepare.js"], env_set=env_set)
        ext_dir = self.repo / "build/tools/vscode"
        self.run(["npm", "ci"], cwd=ext_dir, env_set=env_set)
        self.run(["npm", "test"], cwd=ext_dir, env_set=env_set)
        self.run(["npm", "run", "package"], cwd=ext_dir, env_set=env_set)

    def cmd_linux_ci(self) -> None:
        targets = shlex.split(os.environ.get("LINUX_CI_TARGETS") or "gpu test")
        self.run([".github/ci/linux-ci.sh", *targets])

    def cmd_devcontainer(self) -> None:
        default_output = "devcontainer-ci" if os.environ.get("CI") else "devcontainer"
        output = os.environ.get("DEVCONTAINER_OUTPUT") or default_output
        self.run(["nix", "build", f".#{output}", "--out-link", ".devcontainer/.result"])
        if not self.dry_run:
            result = self.repo / ".devcontainer/.result"
            dest = self.repo / ".devcontainer"
            dest.mkdir(parents=True, exist_ok=True)
            for name, mode in (
                ("devcontainer.json", 0o644),
                ("Containerfile", 0o644),
                ("bashrc", 0o644),
                ("host.sh", 0o755),
            ):
                target = dest / name
                shutil.copyfile(result / name, target)
                target.chmod(mode)
            result.unlink(missing_ok=True)
        self.run(["podman", "build", "-f", ".devcontainer/Containerfile", "-t", "btrc-devcontainer:latest", "."])
        if not self.dry_run:
            print("Done. Image: btrc-devcontainer:latest")

    def cmd_cache_serve(self) -> None:
        xdg = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
        cache_dir = os.environ.get("CACHE_DIR") or os.path.join(xdg, "nix-cache")
        port = os.environ.get("PORT") or "8080"
        if not self.dry_run:
            print(f"serving {cache_dir} on port {port}; substituter: http://{platform.node()}.local:{port}")
        self.run(["python3", "-m", "http.server", port, "--directory", cache_dir])

    def cmd_clean(self) -> None:
        roots = (
            "bin",
            "dist",
            ".btrc-cache",
            ".devcontainer",
            ".pytest_cache",
            ".ruff_cache",
            "htmlcov",
            ".coverage",
            "coverage.json",
            "coverage.xml",
            "build/generated",
            "build/tools/vscode",
            "build/devex/vscode",
            "build/stdlib",
            "build/out",
            "build/lib",
            "build/btrcc",
            "build/test-btrcc",
            "build/btrcc-test",
            "build/corpus-c",
            "build/docs",
            "build/format",
            "build/python-package",
            "btrc.egg-info",
            "src/btrc.egg-info",
        )
        if self.dry_run:
            print(f"rm -rf {' '.join(roots)}")
            return
        for rel in roots:
            path = self.repo / rel
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists() or path.is_symlink():
                path.unlink(missing_ok=True)
        for pattern in (".coverage.*", "build/bdist.*", "build/temp.*"):
            for match in self.repo.glob(pattern):
                if match.is_dir():
                    shutil.rmtree(match, ignore_errors=True)
                else:
                    match.unlink(missing_ok=True)
        for base in ("src", "tests"):
            base_path = self.repo / base
            if not base_path.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(base_path):
                for d in list(dirnames):
                    if d in {"__pycache__", ".pytest_cache"} or d.endswith(".dSYM"):
                        shutil.rmtree(Path(dirpath) / d, ignore_errors=True)
                        dirnames.remove(d)
                for f in filenames:
                    if f.endswith((".pyc", ".o")):
                        (Path(dirpath) / f).unlink(missing_ok=True)


def resolve_manifest_tasks(names: Sequence[str], repo: Path = REPO) -> list[tuple[str, list[str]]]:
    """Resolve one or more `[task.*]` names from root `btrc.toml` in topological order."""
    data = tomllib.loads((repo / "btrc.toml").read_text(encoding="utf-8"))
    tasks = data.get("task", {})
    ordered: list[tuple[str, list[str]]] = []
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        if name not in tasks:
            raise SystemExit(f"unknown task '{name}' in btrc.toml")
        visited.add(name)
        entry = tasks[name]
        for dep in entry.get("depends_on", ()):
            visit(dep)
        cmd = entry.get("cmd", [])
        if cmd:
            ordered.append((name, list(cmd)))

    for requested in names:
        visit(requested)
    return ordered


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 .github/ci/tasks.py")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without executing them")
    parser.add_argument("--force", action="store_true", help="Rebuild even when outputs appear up to date")
    parser.add_argument(
        "--with-deps",
        action="store_true",
        help="Expand root btrc.toml [task.*].depends_on prerequisites in execution order",
    )
    parser.add_argument("task", help="Task action name (or btrc.toml task name with --with-deps)")
    parser.add_argument("args", nargs="*", help="Optional task arguments")
    parsed = parser.parse_args(argv)
    runner = Runner(dry_run=parsed.dry_run, force=parsed.force)
    dispatch = {
        "build": lambda: runner.cmd_build(),
        "package": lambda: runner.cmd_package(),
        "wheel": lambda: runner.cmd_wheel(),
        "btrcc": lambda: runner.cmd_btrcc(),
        "test-btrcc": lambda: runner.cmd_test_btrcc(),
        "btrcc-release-c-linux": lambda: runner.cmd_btrcc_release_c_linux(),
        "btrcc-release-c-macos": lambda: runner.cmd_btrcc_release_c_macos(),
        "btrcc-bundle": lambda: runner.cmd_btrcc_bundle(parsed.args[0]),
        "btrcc-dist-list": lambda: runner.cmd_btrcc_dist_list(),
        "test-windows": lambda: runner.cmd_test_windows(),
        "gpu": lambda: runner.cmd_gpu(),
        "test": lambda: runner.cmd_test(),
        "test-suite": lambda: runner.cmd_test_suite(),
        "test-fast": lambda: runner.cmd_test_fast(),
        "test-e40": lambda: runner.cmd_test_e40(),
        "test-nightly": lambda: runner.cmd_test_nightly(),
        "test-boundaries": lambda: runner.cmd_test_boundaries(),
        "bootstrap": lambda: runner.cmd_bootstrap(),
        "test-unit": lambda: runner.cmd_test_unit(),
        "test-btrc-selfhost": lambda: runner.cmd_test_btrc_selfhost(),
        "coverage": lambda: runner.cmd_coverage(),
        "test-e40-linux": lambda: runner.cmd_test_e40_linux(),
        "test-e40-macos": lambda: runner.cmd_test_e40_macos(),
        "test-shard-unit": lambda: runner.cmd_test_shard_unit(),
        "test-native-gui": lambda: runner.cmd_test_native_gui(),
        "test-shard-gui-macos": lambda: runner.cmd_test_shard_gui_macos(),
        "test-shard-gui": lambda: runner.cmd_test_shard_gui(),
        "test-shard-btrc": lambda: runner.cmd_test_shard_btrc(),
        "test-shard-corpus-python": lambda: runner.cmd_test_shard_corpus_python(),
        "test-shard-corpus-btrc": lambda: runner.cmd_test_shard_corpus_btrc(),
        "test-c11-one": lambda: runner.cmd_test_c11_one(),
        "test-c11-compiler": lambda: runner.cmd_test_c11_compiler(),
        "test-c11": lambda: runner.cmd_test_c11(),
        "skip-gate": lambda: runner.cmd_skip_gate(),
        "format-btrc": lambda: runner.cmd_format_btrc(mode="write"),
        "format-btrc-check": lambda: runner.cmd_format_btrc(mode="check"),
        "docs": lambda: runner.cmd_docs(),
        "lsp-catalog": lambda: runner.cmd_lsp_catalog(),
        "bench": lambda: runner.cmd_bench("run"),
        "bench-check": lambda: runner.cmd_bench("check"),
        "bench-baseline": lambda: runner.cmd_bench("baseline"),
        "bench-regression": lambda: runner.cmd_bench_regression(),
        "perf-budget": lambda: runner.cmd_perf_budget(),
        "perf-self": lambda: runner.cmd_perf_self(),
        "proofs-cbmc": lambda: runner.cmd_proofs_cbmc(),
        "proofs-concurrency": lambda: runner.cmd_proofs_concurrency(),
        "proofs-z3": lambda: runner.cmd_proofs_z3(),
        "proofs-fuzz": lambda: runner.cmd_proofs_fuzz(),
        "extension": lambda: runner.cmd_extension(),
        "linux-ci": lambda: runner.cmd_linux_ci(),
        "devcontainer": lambda: runner.cmd_devcontainer(),
        "cache-serve": lambda: runner.cmd_cache_serve(),
        "clean": lambda: runner.cmd_clean(),
    }
    if parsed.with_deps:
        for _task_name, cmd in resolve_manifest_tasks([parsed.task, *parsed.args]):
            if len(cmd) >= 3 and cmd[0] == "python3" and cmd[1] == ".github/ci/tasks.py":
                action = cmd[2]
                extra = cmd[3:]
                if action == "btrcc-bundle":
                    runner.cmd_btrcc_bundle(extra[0])
                elif action in dispatch:
                    dispatch[action]()
                else:
                    print(f"unknown task action: {action}", file=sys.stderr)
                    return 2
            else:
                runner.run(cmd)
        return 0
    if parsed.task not in dispatch:
        print(f"unknown task action: {parsed.task}", file=sys.stderr)
        return 2
    dispatch[parsed.task]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
