"""End-to-end tests for Step 14 declarative SDK binding generator across all 6 convention families
and live macOS SDK headers (`unistd.h`, `CoreFoundation`, `IOKit` matching `spec.md` §6.4)."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bind_c, bind_classify, bind_foreign, bind_gen, build, conventions, jobs  # noqa: E402
from tests.test_binding_readers import build_synthetic_classfile  # noqa: E402

CORE = ROOT / "tests" / "corpus" / "Core"


def make_package(tmp: Path, pkg_name: str, files: dict[str, str], use_core: bool = True) -> Path:
    pkg = tmp / pkg_name
    pkg.mkdir(parents=True, exist_ok=True)
    deps = f'\n@path("{CORE}")\ndependency Library.Core;\n' if use_core else ""
    (pkg / "package.btrd").write_text(f"package {pkg_name};{deps}")
    for rel, content in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return pkg


class BindingGeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loaded = jobs.language({"language": str(ROOT / "spec"), "identity": "bindings-unit"})
        cls.surf = conventions.load_surface(cls.loaded)
        cls.convs = conventions.load_conventions(cls.loaded)
        cls.reserved = frozenset(cls.loaded.keywords | set(cls.loaded.types) | set(cls.loaded.aliases)
                                 | set(cls.loaded.prelude))

    def _classify_emit(self, conv_name: str, unit, symbols: list[str], headers: list[tuple[str, bool]],
                       overrides: dict | None = None):
        conv = self.convs[conv_name]
        clf = bind_classify.Classifier(f"Mod.{conv_name}", conv, self.surf, unit, self.reserved, overrides or {})
        mod = clf.classify_all(symbols, headers)
        src = bind_gen.emit_module(self.surf, mod, unit)
        return mod, src

    def test_all_six_convention_families_classify_and_emit(self):
        # 1. C base family: text, named buffer pair, out-scalar.
        rc = bind_c.CReader(self.convs["c"])
        rc.read_text(
            "int measure(const char *label, unsigned char *buf, size_t len, int *outValue);\n"
        )
        m_c, s_c = self._classify_emit("c", rc.unit, ["measure"], [("m.h", False)])
        self.assertIn("public i32 measure(string label, MemoryRange<u8> buf)", s_c)
        self.assertEqual([p.role for p in m_c.functions[0].params], ["text", "buffer", "out_scalar"])

        # 2. POSIX family: unnamed buffer pair, out-array pipe, -1+errno, infallible getpid.
        rp = bind_c.CReader(self.convs["posix"])
        rp.read_text(
            "pid_t getpid(void);\n"
            "int pipe(int [2]);\n"
            "ssize_t read(int, void *, size_t);\n"
        )
        _, s_p = self._classify_emit("posix", rp.unit, ["getpid", "pipe", "read"], [("unistd.h", True)])
        self.assertIn("public i32 getpid()", s_p)
        self.assertIn("public (i32, i32) pipe()", s_p)
        self.assertIn("public i64 read(i32 arg0, MemoryRange<u8> arg1)", s_p)
        self.assertIn("@externErrno", s_p)

        # 3. Apple family: CF RC handles, Create vs Get, IOReturn out-handle, ObjC, override consumed.
        ra = bind_c.CReader(self.convs["apple"])
        ra.read_text(
            "CFStringRef CFStringCreateWithCString(CFAllocatorRef alloc, const char *cStr, CFStringEncoding enc);\n"
            "IOReturn IOPMAssertionCreateWithName(CFStringRef AssertionType, IOPMAssertionLevel AssertionLevel, "
            "CFStringRef AssertionName, IOPMAssertionID *AssertionID);\n"
            "io_service_t IOServiceGetMatchingService(mach_port_t mainPort, CFDictionaryRef matching);\n"
            "@interface NSString : NSObject\n"
            "- (NSUInteger)length;\n"
            "@end\n"
        )
        m_a, s_a = self._classify_emit(
            "apple", ra.unit,
            ["CFStringCreateWithCString", "IOPMAssertionCreateWithName",
             "IOServiceGetMatchingService", "NSString.length"],
            [("CoreFoundation/CFString.h", True), ("IOKit/pwr_mgt/IOPMLib.h", True)],
            {"IOServiceGetMatchingService": {"parameters": {"matching": "consumed"}}},
        )
        self.assertIn("public CFString? CFStringCreateWithCString(CFAllocator? alloc, string cStr, u32 enc)", s_a)
        self.assertIn("public IOPMAssertion IOPMAssertionCreateWithName(", s_a)
        self.assertIn("hlp_CFRetain(matching.rawHandle())", s_a)
        self.assertIn("@externObjcMsg(\"length\"", s_a)
        self.assertIn("-framework", m_a.link_flags)
        self.assertIn("IOKit", m_a.link_flags)

        # 4. Windows family: SAL _In_opt_, _Out_writes_bytes_, NTSTATUS, @closes HANDLE.
        rw = bind_c.CReader(self.convs["windows"])
        rw.read_text(
            "NTSTATUS WINAPI BCryptGenRandom(_In_opt_ BCRYPT_ALG_HANDLE hAlgorithm, "
            "_Out_writes_bytes_(cbBuffer) BYTE *pbBuffer, _In_ ULONG cbBuffer, _In_ ULONG dwFlags);\n"
            "HANDLE WINAPI CreateFileW(_In_ LPCWSTR lpFileName, _In_ DWORD dwDesiredAccess);\n"
        )
        _, s_w = self._classify_emit("windows", rw.unit, ["BCryptGenRandom", "CreateFileW"], [("bcrypt.h", True)])
        self.assertIn("public void BCryptGenRandom(BCryptAlgHandle? hAlgorithm, MemoryRange<u8> pbBuffer, u32 dwFlags)", s_w)
        self.assertIn("@closes public void close()", s_w)
        self.assertIn("if (raw_res < 0)", s_w)

        # 5. Android family: JVM .jar classfile with @UiThread, @Nullable, @NonNull.
        with tempfile.TemporaryDirectory(prefix="btrc-and-") as td:
            jar = Path(td) / "android.jar"
            with zipfile.ZipFile(jar, "w") as zf:
                zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())
            ua = bind_foreign.read_java_files(self.convs["android"], [jar])
        _, s_and = self._classify_emit("android", ua, ["PowerManager.newWakeLock"], [("android.jar", False)])
        self.assertIn("@ui public PowerManagerWakeLock? newWakeLock(i32 levelAndFlags, string tag)", s_and)
        self.assertIn("@externJni(", s_and)

        # 6. Web family: Web IDL Exposed=Window -> @ui, Promise -> @blocking(io), optional nullable DOMString?.
        idl = (
            "[Exposed=Window]\n"
            "interface BatteryManager {\n"
            "  readonly attribute boolean charging;\n"
            "  Promise<undefined> disconnect(optional DOMString? reason);\n"
            "};\n"
            'enum WakeLockType { "screen", "system" };\n'
        )
        uw = bind_foreign.WebIdlReader(self.convs["web"]).read_text(idl, "battery.idl")
        _, s_web = self._classify_emit("web", uw, ["BatteryManager.charging", "BatteryManager.disconnect",
                                                    "WakeLockType"], [("battery.idl", False)])
        self.assertIn("@ui public bool charging()", s_web)
        self.assertIn("@ui @blocking(io) public void disconnect(string? reason)", s_web)
        self.assertIn("public enum WakeLockType", s_web)
        self.assertIn("@externWasm(", s_web)

    def test_unclassifiable_pointer_fails_E0144_and_lock_drift_fails_E0145(self):
        with tempfile.TemporaryDirectory(prefix="btrc-bind-err-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "ErrApp", {
                "bad.h": "int mystery(void *opaque_ptr);\nstatic inline int ok_add(int a, int b) { return a + b; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "ErrApp.Bad"\n'
                    'conventions = "c"\n'
                    'header = ["bad.h"]\n'
                    'symbols = ["mystery"]\n'
                ),
                "Main.btrc": "import ErrApp.Bad;\nvoid main() {}\n",
            })
            res = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0144" in d and "mystery" in d and "opaque_ptr" in d for d in res.diagnostics),
                            res.diagnostics)

            # Now bind `ok_add`, verify canonical path-free report, pin in btrc.lock, then drift -> E0145.
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\n'
                'module = "ErrApp.Bad"\n'
                'conventions = "c"\n'
                'header = ["bad.h"]\n'
                'symbols = ["ok_add"]\n'
            )
            (pkg / "Main.btrc").write_text(
                "import ErrApp.Bad;\nvoid main() {\n\ti32 x = ok_add(2, 3);\n\tstring.printLine(f\"{x}\");\n}\n"
            )
            res2 = build.build(pkg, store, jobs=1)
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            rep_path = pkg / "build" / "bindings" / "ErrApp.Bad.report.json"
            rep_text = rep_path.read_text()
            self.assertNotIn(str(tmp), rep_text)
            rep = json.loads(rep_text)
            self.assertEqual(rep["headers"], ["bad.h"])
            dig = hashlib.sha256(rep_text.encode("utf-8")).hexdigest()
            (pkg / "btrc.lock").write_text(f'[bindings]\n"ErrApp.Bad" = "{dig}"\n')
            res3 = build.build(pkg, store, jobs=1)
            self.assertEqual(res3.diagnostics, [], res3.diagnostics)

            # Edit header signature -> report digest changes -> E0145 drift error!
            (pkg / "bad.h").write_text("static inline long ok_add(long a, long b) { return a + b; }\n")
            res4 = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0145" in d and "ErrApp.Bad" in d for d in res4.diagnostics), res4.diagnostics)

    def test_incremental_caching_and_companion_module_with_custom_convention(self):
        with tempfile.TemporaryDirectory(prefix="btrc-bind-inc-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "IncApp", {
                "custom.btrd": (
                    "@extends(c) @reader(c)\n"
                    "convention custom_math;\n"
                    '@map(foreign = "my_scalar", to = "i32")\n'
                    "typeMap tm_my_scalar;\n"
                ),
                "sub.h": "typedef int my_scalar;\n#define SCALE_FACTOR 3\n",
                "mathlib.h": (
                    '#include "sub.h"\n'
                    "static inline my_scalar triple(my_scalar x) { return x * SCALE_FACTOR; }\n"
                ),
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "IncApp.Math"\n'
                    'conventions = "custom_math"\n'
                    'conventions-file = "custom.btrd"\n'
                    'header = ["mathlib.h"]\n'
                    'symbols = ["triple"]\n'
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "IncApp.SkippedWin"\n'
                    'conventions = "windows"\n'
                    'os = ["nonexistent_os"]\n'
                    'sdk-header = ["missing_win_only.h"]\n'
                    'symbols = ["MissingSym"]\n'
                ),
                "Math.btrc": "public i32 compute(i32 v) {\n\treturn triple(v) + 1;\n}\n",
                "Main.btrc": (
                    "import IncApp.Math;\n"
                    "void main() {\n"
                    "\tstring.printLine(f\"{compute(7)}\");\n"
                    "}\n"
                ),
            })
            r1 = build.build(pkg, store, jobs=2)
            self.assertEqual(r1.diagnostics, [], r1.diagnostics)
            self.assertIn("bind IncApp.Math", r1.ran())
            self.assertEqual(subprocess.check_output([r1.executable], text=True).strip(), "22")

            # No-op rebuild: 0 steps, 0 files read.
            r2 = build.build(pkg, store, jobs=2)
            self.assertEqual(r2.ran(), [])
            self.assertEqual(r2.files_read, 0)

            # Edit hand-written `.btrc`: `bind` MUST NOT re-run!
            (pkg / "Math.btrc").write_text("public i32 compute(i32 v) {\n\treturn triple(v) + 2;\n}\n")
            r3 = build.build(pkg, store, jobs=2)
            self.assertEqual(r3.diagnostics, [], r3.diagnostics)
            self.assertNotIn("bind IncApp.Math", r3.ran())
            self.assertEqual(subprocess.check_output([r3.executable], text=True).strip(), "23")

            # Edit ONLY transitive included header `sub.h` -> `bind` & `compile` invalidate and update output!
            (pkg / "sub.h").write_text("typedef int my_scalar;\n#define SCALE_FACTOR 5\n")
            r4 = build.build(pkg, store, jobs=2)
            self.assertEqual(r4.diagnostics, [], r4.diagnostics)
            self.assertIn("bind IncApp.Math", r4.ran())
            self.assertEqual(subprocess.check_output([r4.executable], text=True).strip(), "37")

            # Duplicate binding module in btrc.toml -> E0144.
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "IncApp.Math"\nconventions = "custom_math"\n'
                'conventions-file = "custom.btrd"\nheader = ["mathlib.h"]\nsymbols = ["triple"]\n'
                '[[native.bindings]]\nmodule = "IncApp.Math"\nconventions = "custom_math"\n'
                'conventions-file = "custom.btrd"\nheader = ["mathlib.h"]\nsymbols = ["triple"]\n'
            )
            r5 = build.build(pkg, store, jobs=2)
            self.assertTrue(any("E0144" in d and "duplicate binding module" in d for d in r5.diagnostics), r5.diagnostics)

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_live_macos_sdk_posix_unistd_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-posix-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "PosixDemo", {
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "PosixDemo.Unistd"\n'
                    'conventions = "posix"\n'
                    'sdk-header = ["unistd.h"]\n'
                    'os = ["macos", "linux"]\n'
                    'symbols = ["getpid", "pipe", "read", "write", "close"]\n'
                ),
                "Main.btrc": (
                    "import PosixDemo.Unistd;\n"
                    "void main() {\n"
                    "\ti32 pid = getpid();\n"
                    "\tvar (rfd, wfd) = pipe();\n"
                    "\tMemoryRange<u8> msg = \"btrc-ok\".toNullTerminatedBytes();\n"
                    "\ti64 wrote = write(wfd, msg.slice(0, 7));\n"
                    "\tMemoryRange<u8> buf = MemoryRange.allocate<u8>(16);\n"
                    "\ti64 got = read(rfd, buf.slice(0, 7));\n"
                    "\tstring back = string.fromBytes(buf, got);\n"
                    "\tclose(rfd);\n"
                    "\tclose(wfd);\n"
                    "\tstring caught = \"none\";\n"
                    "\ttry {\n"
                    "\t\tclose(-1);\n"
                    "\t} catch (PlatformError err) {\n"
                    "\t\tcaught = f\"{err.operation}:{err.code > 0}\";\n"
                    "\t}\n"
                    "\tstring.printLine(f\"pid={pid > 0} wrote={wrote} got={got} back={back} err={caught}\");\n"
                    "}\n"
                ),
            })
            res = build.build(pkg, store, jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertEqual(out, "pid=true wrote=7 got=7 back=btrc-ok err=close:true")

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_live_macos_sdk_corefoundation_and_iokit_spec_6_4(self):
        with tempfile.TemporaryDirectory(prefix="btrc-apple-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "ApplePower", {
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "MacOS.PowerProvider"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["CoreFoundation/CFBase.h", "CoreFoundation/CFString.h", '
                    '"IOKit/pwr_mgt/IOPMLib.h", "IOKit/ps/IOPowerSources.h", "IOKit/IOKitLib.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["CFStringCreateWithCString", "CFStringGetLength", "kCFStringEncodingUTF8", '
                    '"IOPMAssertionCreateWithName", "IOPSCopyPowerSourcesInfo", "IOServiceGetMatchingService", '
                    '"kIOPMAssertPreventUserIdleDisplaySleep", "kIOPMAssertionLevelOn"]\n'
                    '\n'
                    '[native.bindings.overrides.IOServiceGetMatchingService]\n'
                    'parameters = { matching = "consumed" }\n'
                ),
                "Main.btrc": (
                    "import MacOS.PowerProvider;\n"
                    "void main() {\n"
                    "\tCFString? s = CFStringCreateWithCString(null, \"antigravity\", kCFStringEncodingUTF8());\n"
                    "\ti64 len = 0;\n"
                    "\tif (s != null) {\n"
                    "\t\tlen = CFStringGetLength(s);\n"
                    "\t}\n"
                    "\tCFType? info = IOPSCopyPowerSourcesInfo();\n"
                    "\tbool hasInfo = info != null;\n"
                    "\tstring iopm = \"ok\";\n"
                    "\ttry {\n"
                    "\t\tCFString? label = CFStringCreateWithCString(null, \"btrc-test\", kCFStringEncodingUTF8());\n"
                    "\t\tif (label != null) {\n"
                    "\t\t\tIOPMAssertion a = IOPMAssertionCreateWithName("
                    "kIOPMAssertPreventUserIdleDisplaySleep(), u32(kIOPMAssertionLevelOn()), label);\n"
                    "\t\t\tiopm = \"acquired\";\n"
                    "\t\t}\n"
                    "\t} catch (PlatformError err) {\n"
                    "\t\tiopm = f\"err:{err.operation}\";\n"
                    "\t}\n"
                    "\tstring.printLine(f\"len={len} info={hasInfo} iopm={iopm}\");\n"
                    "}\n"
                ),
            })
            res = build.build(pkg, store, jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            rep = json.loads((pkg / "build" / "bindings" / "MacOS.PowerProvider.report.json").read_text())
            self.assertIn("CoreFoundation", rep["link_flags"])
            self.assertIn("IOKit", rep["link_flags"])
            self.assertEqual(rep["overrides"]["IOServiceGetMatchingService"]["parameters"]["matching"], "consumed")
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertTrue(out.startswith("len=11 info="), out)
            self.assertTrue("iopm=acquired" in out or "iopm=err:IOPMAssertionCreateWithName" in out, out)


if __name__ == "__main__":
    unittest.main()
