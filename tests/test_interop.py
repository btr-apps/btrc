"""Run the interop packages and check their C against the systems they bind."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from native_macos import live_macos  # noqa: E402
from tests import native_sdks, real_headers  # noqa: E402
from tests.test_bindings import build_synthetic_classfile  # noqa: E402
from manifests import manifest  # noqa: E402

SPEC = ROOT / "spec"
CORE = ROOT / "stdlib" / "Core"
STDLIB = ROOT / "stdlib"


def _unwrapped_clang() -> str | None:
    """Finds the unwrapped clang binary (Nix's cc-wrapper injects host-only flags on cross targets)."""
    for cand in ("clang", "cc"):
        exe = build.executable_on_path(cand)
        if not exe:
            continue
        out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            if line.startswith("InstalledDir:"):
                raw = Path(line.split(":", 1)[1].strip()) / "clang"
                if raw.is_file():
                    return str(raw)
    return None


def _make_consumer(tmp: Path, name: str, deps: list[tuple[str, Path]], files: dict[str, str]) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    folders = {other: os.path.relpath(path.resolve(), pkg) for other, path in (("Library.Core", CORE), *deps)}
    files = {**files, "btrc.toml": f"{files.get('btrc.toml', '')}\n" + manifest(name, folders=folders)}
    for rel, text in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return pkg


class InteropPackagesTests(unittest.TestCase):
    @live_macos
    def test_a_program_for_ios_has_no_power_assertion(self):
        with tempfile.TemporaryDirectory(prefix="btrc-interop-ios-") as td:
            tmp = Path(td)
            ios_pkg = _make_consumer(tmp, "IosInteropApp", [
                ("Library.Interop.Apple", STDLIB / "Interop" / "Apple"),
            ], {
                "Main.btrc": (
                    "import Library.Interop.Apple.CoreFoundation;\n"
                    "import Library.Interop.Apple.{Foundation, RawCore};\n"
                    "void main() {\n"
                    "\tvar s = createCFString(\"ios-ok\");\n"
                    "\tConsole.print(CFStringGetLength(s));\n"
                    "}\n"
                ),
            })
            rios = build.build(ios_pkg, tmp / "store_ios", jobs=2, language=SPEC, target="ios")
            self.assertEqual(rios.diagnostics, [], rios.diagnostics)
            self.assertFalse(any("MacPower" in p for p in rios.outputs), rios.outputs)

    def _check_c11(self, package: Path, target: str, sdk: native_sdks.Sdk, module: str) -> None:
        """Use the same headers to bind the library and compile its C."""
        folder = package.parent
        cc = native_sdks._script(folder / f"cc-{target}", sdk.compiler)
        processor = "" if target == "android" else "x86_64"
        with mock.patch.dict(os.environ, SDKROOT=str(sdk.root), BTRC_CC=cc):
            result = build.build(package, folder / "store", jobs=2, language=SPEC, target=target, processor=processor)
        self.assertEqual(result.diagnostics, [], result.diagnostics)
        output = package / "build" / (target if not processor else f"{target}-{processor}")
        units = sorted(output.rglob("*.c"))
        self.assertTrue(any(module in p.name for p in units), units)
        self.assertTrue(any(package.name in p.name for p in units), units)
        self.assertEqual([], native_sdks.refused(sdk, units, output, folder))

    def test_cross_emit_and_c11_oracle_for_linux_windows_android_web(self):
        with tempfile.TemporaryDirectory(prefix="btrc-interop-cross-") as td:
            tmp = Path(td)
            with self.subTest(target="linux"):
                lin_pkg = _make_consumer(tmp, "LinuxApp", [("Library.Interop.Posix", STDLIB / "Interop" / "Posix")], {
                    "Main.btrc": (
                        "import Library.Interop.Posix.FileDescriptor;\n"
                        "import Library.Interop.Posix.FileSystem;\n"
                        "import Library.Interop.Posix.{Raw, RawLinux, RawStat};\n"
                        "void main() {\n"
                        "\tFileDescriptor events = FileDescriptor(epoll_create1(i32(EPOLL_CLOEXEC())));\n"
                        "\ttry { Console.print(getpid()); } finally { events.close(); }\n"
                        "}\n"
                    ),
                })
                self._check_c11(lin_pkg, "linux", native_sdks.linux(self, "glibc", tmp / "sdk"), "Interop.Posix.FileSystem")

            with self.subTest(target="windows"):
                win_pkg = _make_consumer(tmp, "WinApp", [("Library.Interop.Windows", STDLIB / "Interop" / "Windows")], {
                    "Main.btrc": (
                        "import Library.Core.Concurrency.{Mutex, Task};\n"
                        "import Library.Interop.Windows.{Raw, WidePath};\n"
                        "import Library.Interop.Windows.WideString;\n"
                        "void main() {\n"
                        '\tRemoveDirectoryW(widePath("C:/test"));\n'
                        "\tMemoryRange<u8> buf = MemoryRange.allocate<u8>(16);\n"
                        "\tBCryptGenRandom(null, buf, u32(BCRYPT_USE_SYSTEM_PREFERRED_RNG()));\n"
                        "\tMutex<i32> mu = Mutex<i32>(0);\n"
                        "\tCondVar cv = CondVar();\n"
                        "\tvar wt = spawn(() => { MutexGuard<i32> held = mu.lock(); held.value += 1; cv.wakeOne(); cv.wakeAll(); });\n"
                        "\twt.join();\n"
                        "\tConsole.print(GetCurrentProcessId());\n"
                        "}\n"
                    ),
                })
                self._check_c11(win_pkg, "windows", native_sdks.windows(self), "WidePath")

            with self.subTest(target="android"):
                and_pkg = _make_consumer(tmp, "AndroidApp", [("Library.Interop.Android", STDLIB / "Interop" / "Android")], {
                    "btrc.toml": (
                        '[[native.bindings]]\n'
                        'module = "AndroidApp.Power"\n'
                        'conventions = "android"\n'
                        'jar = ["android.jar"]\n'
                        'symbols = ["PowerManager.newWakeLock", "PowerManager.PARTIAL_WAKE_LOCK"]\n'
                    ),
                    "Main.btrc": (
                        "import Library.Core.Text.Locale;\n"
                        "import Library.Interop.Android.AndroidLog;\n"
                        "import Library.Interop.Android.RawAndroidApp;\n"
                        "import AndroidApp.Power;\n"
                        "@blocking(threadWait) void hear(Activity activity) {\n"
                        "\tAndroidActivityEvents events = AndroidActivityEvents((any, saved) => {}, (any) => {}, (any) => {},\n"
                        "\t\t(any) => {}, (any) => {}, (any, state) => {}, (any) => { Console.print(any == null); });\n"
                        "\ttry {\n"
                        "\t\tContext? app = Activity_getApplication(activity);\n"
                        "\t\tConsole.print(Activity_shouldShowRequestPermissionRationale(activity, \"android.permission.CAMERA\"));\n"
                        "\t\tif (app != null) { Application_registerActivityLifecycleCallbacks(app, events); }\n"
                        "\t} finally { events.close(); }\n"
                        "}\n"
                        "void main() {\n"
                        '\tlogWrite(LogPriority.Info, "btrc", Locale.normalizeTag("fr_fr"));\n'
                        "\tConsole.print(PARTIAL_WAKE_LOCK());\n"
                        "}\n"
                    ),
                })
                with zipfile.ZipFile(and_pkg / "android.jar", "w") as zf:
                    zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())
                self._check_c11(and_pkg, "android", native_sdks.android_app(self, tmp / "android"), "RawAndroidApp")

            web_pkg = _make_consumer(tmp, "WebApp", [("Library.Interop.Web", STDLIB / "Interop" / "Web")], {
                "host.webidl": (
                    "namespace WebHost {\n"
                    "  undefined logCode(long code);\n"
                    "  double nowMillis();\n"
                    "};\n"
                ),
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "WebApp.Host"\n'
                    'conventions = "web"\n'
                    'idl = ["host.webidl"]\n'
                    'symbols = ["WebHost.logCode", "WebHost.nowMillis"]\n'
                ),
                "Main.btrc": (
                    "import Library.Interop.Web.WebPlatform;\n"
                    "import WebApp.Host;\n"
                    "void main() {\n"
                    "\tWebHost_logCode(42);\n"
                    "\tf64 t = WebHost_nowMillis();\n"
                    '\tConsole.print(f"{StorageArea.Session}:{t >= 0.0}");\n'
                    "}\n"
                ),
            })
            with real_headers.system("web", self) as web:
                r_web = build.build(web_pkg, tmp / "store_web", jobs=2, language=SPEC, target="web")
                self.assertEqual(r_web.diagnostics, [], r_web.diagnostics)
                self.assertTrue(r_web.outputs)
                # The browser provides WebHost. A WASI runtime has only its own imports.
                browser = next(Path(path).read_text() for path in r_web.outputs if path.endswith("WebApp.Host.c"))
                for symbol in ("logCode", "nowMillis"):
                    self.assertIn(f'"static WebHost.{symbol}(', browser)
                web.compile(r_web.outputs, tmp)
                pkg = _make_consumer(tmp, "WasiApp", [("Library.Interop.Web", STDLIB / "Interop" / "Web")], {
                    "Main.btrc": (
                        "import Library.Core.Time.Clock;\n"
                        "import Library.Interop.Web.WebPlatform;\n"
                        "void main() {\n"
                        '\tConsole.print(f"{StorageArea.Session}:{Clock.monotonicMillis() >= 0}");\n'
                        "}\n"
                    ),
                })
                made = build.build(pkg, tmp / "store_web", jobs=2, language=SPEC, target="web")
                self.assertEqual(made.diagnostics, [], made.diagnostics)
                program = web.link(made.outputs, tmp, "interop.wasm")
                with self.subTest(run="WASI"):
                    ran = real_headers.run_wasi(program)
                    self.assertEqual(ran.returncode, 0, ran.stderr)
                    self.assertEqual(ran.stdout.strip(), "StorageArea.Session:true")


if __name__ == "__main__":
    unittest.main()
