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
    def test_live_macos_posix_and_apple_interop(self):
        """Live build and execute on macOS exercising `Library.Interop.Posix` and `Library.Interop.Apple`."""
        with tempfile.TemporaryDirectory(prefix="btrc-interop-mac-") as td:
            tmp = Path(td)
            work = tmp / "work"
            work.mkdir()
            main_src = (
                "import Library.Core.Concurrency.Mutex;\n"
                "import Library.Core.Time.Clock;\n"
                "import Library.Interop.Posix.FileDescriptor;\n"
                "import Library.Interop.Posix.FileSystem;\n"
                "import Library.Interop.Posix.{Raw, RawStat};\n"
                "import Library.Interop.Apple.CoreFoundation;\n"
                "import Library.Interop.Apple.Foundation;\n"
                "import Library.Interop.Apple.{PowerAssertion, RawCore};\n"
                "void main() {\n"
                f'\tstring root = "{work}";\n'
                '\tstring sub = f"{root}/sub";\n'
                '\tstring fpath = f"{sub}/data.txt";\n'
                '\tstring lpath = f"{sub}/link.txt";\n'
                "\tmkdir(sub, 0o755);\n"
                "\tMemoryRange<u8> payload = \"hello-posix\".toNullTerminatedBytes();\n"
                "\tFileDescriptor fd = FileDescriptor(open(fpath, i32(O_CREAT() | O_RDWR() | O_TRUNC()), 0o644));\n"
                "\ttry {\n"
                "\t\tfd.writeAll(payload.subrange(0, 11));\n"
                "\t\tfd.sync();\n"
                "\t\tfd.seek(0, 0);\n"
                "\t\tMemoryRange<u8> rb = MemoryRange.allocate<u8>(16);\n"
                "\t\ti64 got = fd.readBytes(rb.subrange(0, 11));\n"
                "\t\tstring back = string.fromBytes(rb, got);\n"
                "\t\tstat fi = fstat(fd.raw());\n"
                "\t\tConsole.print(f\"file={back}:{fi.st_size}:{(u32(fi.st_mode) & u32(S_IFMT())) == u32(S_IFREG())}\");\n"
                "\t} finally {\n"
                "\t\tfd.close();\n"
                "\t}\n"
                "\tsymlink(fpath, lpath);\n"
                "\tstat li = lstat(lpath);\n"
                "\tstring target = readLink(lpath);\n"
                "\tVector<FolderItem> names = readFolder(fdopendir(open(sub, i32(O_RDONLY()), 0)));\n"
                "\tunlink(lpath);\n"
                "\tunlink(fpath);\n"
                "\trmdir(sub);\n"
                "\tstring pback = \"\";\n"
                "\tPipePair pp = PipePair.create();\n"
                "\ttry {\n"
                "\t\tpp.writer.writeAll(payload.subrange(0, 5));\n"
                "\t\tMemoryRange<u8> pb = MemoryRange.allocate<u8>(8);\n"
                "\t\ti64 pn = pp.reader.readBytes(pb.subrange(0, 5));\n"
                "\t\tpback = string.fromBytes(pb, pn);\n"
                "\t} finally {\n"
                "\t\tpp.close();\n"
                "\t}\n"
                "\tsetenv(\"BTRC_INTEROP_TEST\", \"ok42\", 1);\n"
                "\tstring? ev = getenv(\"BTRC_INTEROP_TEST\");\n"
                "\tstring evStr = ev != null ? ev : \"missing\";\n"
                "\tunsetenv(\"BTRC_INTEROP_TEST\");\n"
                "\tstring? ev2 = getenv(\"BTRC_INTEROP_TEST\");\n"
                "\ti64 t0 = Clock.monotonicNanos();\n"
                "\tClock.sleepNanos(1000000);\n"
                "\ti64 t1 = Clock.monotonicNanos();\n"
                "\ti64 wall = Clock.realtimeNanos();\n"
                "\tMutex<i32> mu = Mutex<i32>(0);\n"
                "\tCondVar cv = CondVar();\n"
                "\ti32 locked = 0;\n"
                "\tMutexGuard<i32> held = mu.lock(); held.value = 1; locked = held.value; cv.wakeOne();\n"
                "\tbool errOk = false;\n"
                "\ttry { statPath(\"/nonexistent/btrc_missing_path\"); } catch (PlatformError e) { errOk = e.code > 0; }\n"
                "\tbool waitErrOk = false;\n"
                "\ttry { waitpid(-99999, 0); } catch (PlatformError e) { waitErrOk = e.code > 0; }\n"
                "\tvar cfs = createCFString(\"apple-interop\");\n"
                "\tvar nss = createNSString(\"foundation-ok\");\n"
                "\tstring nsu = nsStringToUTF8(nss);\n"
                "\tbool paOk = false;\n"
                "\ttry {\n"
                "\t\tPowerAssertion pa = PowerAssertion.preventDisplaySleep(\"btrc-interop-test\");\n"
                "\t\ttry { paOk = !pa.isClosed; } finally { pa.close(); }\n"
                "\t} catch (PlatformError e) {\n"
                "\t\tpaOk = e.code != 0;\n"
                "\t}\n"
                "\tConsole.print(f\"posix={(u32(li.st_mode) & u32(S_IFMT())) == u32(S_IFLNK())}:{target == fpath}:{names.length}:{pback}:{evStr}:{ev2 == null}:{t1 >= t0}:{wall > 0}:{locked}:{errOk && waitErrOk}:{getpid() > 0}:{currentDirectory().length > 0}\");\n"
                "\tConsole.print(f\"apple={CFStringGetLength(cfs)}:{NSString_length(nss)}:{nsu}:{paOk}\");\n"
                "}\n"
            )
            pkg = _make_consumer(tmp, "MacInteropApp", [
                ("Library.Interop.Posix", STDLIB / "Interop" / "Posix"),
                ("Library.Interop.Apple", STDLIB / "Interop" / "Apple"),
            ], {"Main.btrc": main_src})
            res = build.build(pkg, tmp / "store", jobs=2, language=SPEC, target="macos")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True, timeout=60).strip().splitlines()
            self.assertEqual(out[0], "file=hello-posix:11:true")
            self.assertEqual(out[1], "posix=true:true:2:hello:ok42:true:true:true:1:true:true:true")
            self.assertEqual(out[2], "apple=13:13:foundation-ok:true")
            # Raw release functions for unique handles must NOT be exported publicly (prevents double-free).
            raw_posix = next((pkg / "build").rglob("*Library.Interop.Posix.Raw.btrc")).read_text()
            self.assertNotRegex(raw_posix, r"\bpublic\b[^\n]*\bclosedir\(")
            raw_mac = next((pkg / "build").rglob("*Library.Interop.Apple.RawMac.btrc")).read_text()
            self.assertNotRegex(raw_mac, r"\bpublic\b[^\n]*\bIOPMAssertionRelease\(")

            # Verify iOS target excludes macOS-only PowerAssertion.btrc cleanly.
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

    def test_pure_btrc_windows_android_web_helpers_live(self):
        """Live host execution of pure-btrc modules across Windows, Android, and Web interop packages."""
        with tempfile.TemporaryDirectory(prefix="btrc-interop-pure-") as td:
            tmp = Path(td)
            main_src = (
                "import Library.Core.Text.Locale;\n"
                "import Library.Interop.Windows.WideString;\n"
                "import Library.Interop.Web.WebPlatform;\n"
                "void main() {\n"
                "\tMemoryRange<u8> bmp = MemoryRange.allocate<u8>(6);\n"
                "\tbmp[0] = 65; bmp[1] = 195; bmp[2] = 169; bmp[3] = 228; bmp[4] = 184; bmp[5] = 173;\n"
                "\tstring s1 = string.fromBytes(bmp, 6);\n"
                "\tMemoryRange<u16> w1 = utf8ToWideNullTerminated(s1);\n"
                "\tstring r1 = wideToUTF8(w1);\n"
                "\tMemoryRange<u8> em = MemoryRange.allocate<u8>(4);\n"
                "\tem[0] = 240; em[1] = 159; em[2] = 154; em[3] = 128;\n"
                "\tstring rocket = string.fromBytes(em, 4);\n"
                "\tMemoryRange<u16> wr = utf8ToWideNullTerminated(rocket);\n"
                "\tstring r2 = wideToUTF8(wr);\n"
                "\tMemoryRange<u16> bad = MemoryRange.allocate<u16>(2);\n"
                "\tbad[0] = 55296; bad[1] = 0;\n"
                "\tstring r3 = wideToUTF8(bad);\n"
                "\tMemoryRange<u16> badAgain = utf8ToWideNullTerminated(r3);\n"
                "\tbool halfOk = badAgain.length == 2 && badAgain[0] == 55296 && badAgain[1] == 0;\n"
                '\tMemoryRange<u16> wempty = utf8ToWideNullTerminated("");\n'
                '\tstring half = "é".slice(0, 1);\n'
                "\tMemoryRange<u16> wovl = utf8ToWideNullTerminated(half + half);\n"
                "\tbool ovlOk = wovl.length == 3 && wovl[0] == 65533 && wovl[1] == 65533 && wovl[2] == 0;\n"
                '\tstring loc = Locale.normalizeTag("EN_us");\n'
                '\tstring loc2 = Locale.normalizeTag("zh_Hans_cn");\n'
                '\tstring loc3 = Locale.normalizeTag("de_DE_x_FOO");\n'
                '\tstring loc4 = Locale.normalizeTag("x_ab_cd");\n'
                '\tWebPowerState wps = WebPowerState(true, 90);\n'
                '\tConsole.print(f"{w1.length}:{w1[0]}:{w1[1]}:{w1[2]}:{w1[3]}:{r1 == s1}:{wr.length}:{wr[0]}:{wr[1]}:{r2 == rocket}:{halfOk && ovlOk}:{wempty.length == 1 && wempty[0] == 0}:{loc}:{loc2}:{loc3}:{loc4}:{wps.charging}");\n'
                "}\n"
            )
            pkg = _make_consumer(tmp, "PureInteropApp", [
                ("Library.Interop.Windows", STDLIB / "Interop" / "Windows"),
                ("Library.Interop.Android", STDLIB / "Interop" / "Android"),
                ("Library.Interop.Web", STDLIB / "Interop" / "Web"),
            ], {"Main.btrc": main_src})
            res = build.build(pkg, tmp / "store", jobs=2, language=SPEC)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertEqual(out, "4:65:233:20013:0:true:3:55357:56960:true:true:true:en-US:zh-Hans-CN:de-DE-x-foo:x-ab-cd:true")

    def _check_c11(self, package: Path, target: str, sdk: native_sdks.Sdk, module: str) -> None:
        """Use the same headers to bind the library and compile its C."""
        folder = package.parent
        cc = native_sdks._script(folder / f"cc-{target}", sdk.compiler)
        processor = "" if target == "android" else "x86_64"
        with mock.patch.dict(os.environ, SDKROOT=str(sdk.root), BTRC_CC=cc):
            result = build.build(package, folder / f"store_{target}", jobs=2, language=SPEC, target=target, processor=processor)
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
