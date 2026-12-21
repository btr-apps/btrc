"""End-to-end tests for Step 14 declarative SDK binding generator across all 6 convention families,
security/safety invariants, incremental caching, and live macOS SDK headers (`unistd.h`, `stdio.h`,
`CoreFoundation`, `IOKit` §6.4, and Objective-C `Foundation/NSString.h`)."""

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

from btrc import bind_c, bind_classify, bind_foreign, bind_gen, bind_scan, build, conventions, jobs  # noqa: E402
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
        cls.float_types = frozenset(name for name, t in cls.loaded.types.items() if t.mantissa is not None)

    def _classify_emit(self, conv_name: str, unit, symbols: list[str], headers: list[tuple[str, bool]],
                       overrides: dict | None = None):
        conv = self.convs[conv_name]
        clf = bind_classify.Classifier(f"Mod.{conv_name}", conv, self.surf, unit, self.reserved, overrides or {})
        mod = clf.classify_all(symbols, headers)
        conventions.finalize_report(mod, conv, overrides or {})
        src = bind_gen.emit_module(self.surf, conv, mod, unit, self.float_types)
        return mod, src

    def test_all_six_convention_families_and_edge_cases(self):
        # 1. C base family: text, named buffer pair, non-status return + out-scalar tuple, `restrict`, `[]`, `eval_int`.
        self.assertEqual(bind_scan.eval_int("(1 << 0) | (1 << 2)", {}), 5)
        self.assertEqual(bind_scan.eval_int("(uint32_t)0x10 + 4", {}), 20)
        self.assertIsNone(bind_scan.eval_int("1 << -1", {}))
        rc = bind_c.CReader(self.convs["c"])
        rc.read_text(
            "#define in(x) ((x) + 1)\n"
            "typedef struct S { int x; } *SRef;\n"
            "struct passwd *getpwuid(int uid);\n"
            "int measure(const char * __restrict label, unsigned char *buf, size_t len, int *outValue);\n"
            "void takes_unsized(unsigned char buf[], size_t len);\n"
            "int bad_const_ptr(char * const p);\n"
        )
        self.assertNotIn("in", rc.unit.consts)
        self.assertIn("getpwuid", rc.unit.functions)
        self.assertIn("SRef", rc.unit.types)
        m_c, s_c = self._classify_emit("c", rc.unit, ["measure", "takes_unsized"], [("m.h", False)])
        self.assertIn("public (i32, i32) measure(string label, MemoryRange<u8> buf)", s_c)
        self.assertIn("public void takes_unsized(MemoryRange<u8> buf)", s_c)
        self.assertEqual([p.role for p in m_c.functions[0].params], ["text", "buffer", "out_scalar"])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("c", rc.unit, ["bad_const_ptr"], [("m.h", False)])

        # 2. POSIX family: unnamed buffer pair, out-array pipe, errno captured BEFORE throw allocation, infallible getpid.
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
        self.assertIn("i32 err_code = @externErrno;\n\t\tthrow PlatformError(", s_p)

        # 3. Apple family: RC default borrowed + CamelCase word-boundary Create/Copy, ObjC instancetype/self/SEL, link_flags.
        ra = bind_c.CReader(self.convs["apple"])
        ra.read_text(
            "CFStringRef CFStringCreateWithCString(CFAllocatorRef alloc, const char *cStr, CFStringEncoding enc);\n"
            "CFStringRef getRenewedToken(void);\n"
            "IOReturn IOPMAssertionCreateWithName(CFStringRef AssertionType, IOPMAssertionLevel AssertionLevel, "
            "CFStringRef AssertionName, IOPMAssertionID *AssertionID);\n"
            "io_service_t IOServiceGetMatchingService(mach_port_t mainPort, CFDictionaryRef matching);\n"
            "@interface NSString : NSObject\n"
            "- (NSUInteger)length;\n"
            "+ (instancetype)stringWithUTF8String:(const char *)s;\n"
            "@end\n"
            "@interface NSArray : NSObject\n"
            "- (NSUInteger)length;\n"
            "@end\n"
        )
        m_a, s_a = self._classify_emit(
            "apple", ra.unit,
            ["CFStringCreateWithCString", "getRenewedToken", "IOPMAssertionCreateWithName",
             "IOServiceGetMatchingService", "NSString.length", "NSString.stringWithUTF8String:", "NSArray.length"],
            [("CoreFoundation/CFString.h", True), ("IOKit/pwr_mgt/IOPMLib.h", True)],
            {"IOServiceGetMatchingService": {"parameters": {"matching": "consumed"}}},
        )
        self.assertIn("public CFString? CFStringCreateWithCString(CFAllocator? alloc, string cStr, u32 enc)", s_a)
        # `getRenewedToken` MUST default to borrowed (`hlp_CFRetain` on return), NOT falsely match "new".
        self.assertEqual(m_a.functions[1].ret_ownership, "borrowed")
        self.assertIn("hlp_CFRetain(raw_res)", s_a)
        self.assertIn("public IOPMAssertion IOPMAssertionCreateWithName(", s_a)
        self.assertIn("hlp_CFRetain(matching.rawHandle())", s_a)
        self.assertIn("public u64 NSString_length(NSString target)", s_a)
        self.assertIn("public u64 NSArray_length(NSArray target)", s_a)
        self.assertIn("public NSString? NSString_stringWithUTF8String(string s)", s_a)
        self.assertIn("@externObjcClass(\"NSString\")", s_a)
        self.assertIn("@externObjcSel(\"stringWithUTF8String:\")", s_a)
        self.assertIn("-framework", m_a.link_flags)
        self.assertIn("IOKit", m_a.link_flags)

        # 4. Windows family: SAL length-before-buffer, _COM_Outptr_ **, LLP64 long->i32, @closes HANDLE, nullable takeRaw.
        rw = bind_c.CReader(self.convs["windows"])
        rw.read_text(
            "long WinLongTest(long x);\n"
            "NTSTATUS WINAPI BCryptGenRandom(_In_opt_ BCRYPT_ALG_HANDLE hAlgorithm, "
            "_Out_writes_bytes_(cbBuffer) BYTE *pbBuffer, _In_ ULONG cbBuffer, _In_ ULONG dwFlags);\n"
            "HRESULT WINAPI FillRev(_In_ ULONG cb, _Out_writes_bytes_(cb) BYTE *buf);\n"
            "HRESULT WINAPI MakeDev(_COM_Outptr_ ID3D12Device **ppDevice);\n"
            "HANDLE WINAPI CreateFileW(_In_ LPCWSTR lpFileName, _In_ DWORD dwDesiredAccess);\n"
            "BOOL WINAPI TakeHandle(_In_ HANDLE h);\n"
        )
        _, s_w = self._classify_emit(
            "windows", rw.unit,
            ["WinLongTest", "BCryptGenRandom", "FillRev", "MakeDev", "CreateFileW", "TakeHandle"],
            [("bcrypt.h", True)],
            {"TakeHandle": {"parameters": {"h": "consumed"}}},
        )
        self.assertIn("public i32 WinLongTest(i32 x)", s_w)
        self.assertIn("public void BCryptGenRandom(BCryptAlgHandle? hAlgorithm, MemoryRange<u8> pbBuffer, u32 dwFlags)", s_w)
        self.assertIn("public void FillRev(MemoryRange<u8> buf)", s_w)
        self.assertIn("public ID3D12Device MakeDev()", s_w)
        self.assertIn("@closes public void close()", s_w)
        self.assertIn("public void TakeHandle(@closes WinHandle h)", s_w)
        self.assertIn("i32 err_code = @externWinError;", s_w)

        # 5. Android family: JVM .jar with @UiThread, @Nullable, AutoCloseable -> @closes, qualified owner name.
        with tempfile.TemporaryDirectory(prefix="btrc-and-") as td:
            jar = Path(td) / "android.jar"
            with zipfile.ZipFile(jar, "w") as zf:
                zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())
            ua = bind_foreign.read_java_files(self.convs["android"], [jar])
        m_and, s_and = self._classify_emit("android", ua, ["PowerManager.newWakeLock"], [("android.jar", False)])
        self.assertIn("@ui public PowerManagerWakeLock? PowerManager_newWakeLock(i32 levelAndFlags, string tag)", s_and)
        self.assertIn("@externJni(", s_and)
        self.assertTrue(ua.types["PowerManager"].closeable)

        # 6. Web family: unsigned long -> u32 (NOT i32/static/optional!), sequence<octet>, Exposed=(Window,Worker), Empty.
        idl = (
            "[Exposed=(Window, Worker)]\n"
            "interface BatteryManager {\n"
            "  readonly attribute boolean charging;\n"
            "  readonly attribute unsigned long width;\n"
            "  unsigned long getCount(unsigned long limit, sequence<octet> data);\n"
            "  Promise<undefined> disconnect(optional DOMString? reason);\n"
            "};\n"
            "interface Empty {};\n"
            'enum WakeLockType { "screen", "system" };\n'
        )
        uw = bind_foreign.WebIdlReader(self.convs["web"]).read_text(idl, "battery.idl")
        self.assertEqual(uw.types["Empty"].kind, "contract")
        _, s_web = self._classify_emit("web", uw, [
            "BatteryManager.charging", "BatteryManager.width", "BatteryManager.getCount",
            "BatteryManager.disconnect", "WakeLockType",
        ], [("battery.idl", False)])
        self.assertIn("@ui public bool BatteryManager_charging()", s_web)
        self.assertIn("@ui public u32 BatteryManager_width()", s_web)
        self.assertIn("@ui public u32 BatteryManager_getCount(u32 limit, MemoryRange<u8> data)", s_web)
        self.assertIn("@ui @blocking(io) public void BatteryManager_disconnect(string? reason)", s_web)
        self.assertIn("public enum WakeLockType", s_web)

    def test_truthful_E0144_rejections_and_E0145_writes_report_for_review(self):
        with tempfile.TemporaryDirectory(prefix="btrc-bind-err-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "ErrApp", {
                "bad.h": (
                    "typedef void (*MyCb)(void *ctx, int code);\n"
                    "int mystery(void *opaque_ptr);\n"
                    "void reg_cb(MyCb cb, void *ctx);\n"
                    "int var_fn(const char *fmt, ...);\n"
                    "extern void * const kRawPtr;\n"
                    "static inline int ok_add(int a, int b) { return a + b; }\n"
                ),
                "bad_enum.h": "enum BadEnum { BadItem = UNKNOWN_MACRO + 1 };\n",
                "bad_conv.btrd": "@extends(missing_parent)\nconvention broken_c;\n",
                "Main.btrc": "import ErrApp.Bad;\nvoid main() {}\n",
            })
            # 1. Unclassifiable pointer, callback, variadic, raw pointer const, unevaluable enum -> E0144.
            for sym, hdr, snippet in (
                ("mystery", "bad.h", "opaque_ptr"),
                ("reg_cb", "bad.h", "callback"),
                ("var_fn", "bad.h", "variadic"),
                ("kRawPtr", "bad.h", "kRawPtr"),
                ("BadEnum", "bad_enum.h", "unevaluable"),
            ):
                (pkg / "btrc.toml").write_text(
                    f'[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\n'
                    f'header = ["{hdr}"]\nsymbols = ["{sym}"]\n'
                )
                res = build.build(pkg, store, jobs=1)
                self.assertTrue(any("E0144" in d and snippet in d for d in res.diagnostics), (sym, res.diagnostics))

            # 2. Path traversal in module name -> E0144.
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "../../Evil"\nconventions = "c"\n'
                'header = ["bad.h"]\nsymbols = ["ok_add"]\n'
            )
            res_trav = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0144" in d and "invalid binding module name" in d for d in res_trav.diagnostics),
                            res_trav.diagnostics)

            # 3. Invalid conventions-file -> E0144 (never E0900 crash!).
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "broken_c"\n'
                'conventions-file = "bad_conv.btrd"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n'
            )
            res_conv = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in res_conv.diagnostics), res_conv.diagnostics)
            self.assertFalse(any("E0900" in d for d in res_conv.diagnostics), res_conv.diagnostics)

            # 4. Valid build -> canonical path-free report -> pin lock -> edit header -> E0145 AND report written!
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\n'
                'header = ["bad.h"]\nsymbols = ["ok_add"]\n'
            )
            (pkg / "Main.btrc").write_text(
                "import ErrApp.Bad;\nvoid main() {\n\ti32 x = ok_add(2, 3);\n\tstring.printLine(f\"{x}\");\n}\n"
            )
            res2 = build.build(pkg, store, jobs=1)
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            rep_path = pkg / "build" / "bindings" / "ErrApp.Bad.report.json"
            rep_text = rep_path.read_text()
            self.assertNotIn(str(tmp), rep_text)
            dig = hashlib.sha256(rep_text.encode("utf-8")).hexdigest()
            (pkg / "btrc.lock").write_text(f'[bindings]\n"ErrApp.Bad" = "{dig}"\n')
            self.assertEqual(build.build(pkg, store, jobs=1).diagnostics, [])

            (pkg / "bad.h").write_text("static inline long ok_add(long a, long b) { return a + b; }\n")
            res4 = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0145" in d and "ErrApp.Bad" in d for d in res4.diagnostics), res4.diagnostics)
            # Updated report MUST exist on disk for review!
            self.assertTrue(rep_path.is_file())
            self.assertEqual(json.loads(rep_path.read_text())["functions"][0]["result"], "i64")

    def test_memory_range_safety_and_vector_pinning(self):
        with tempfile.TemporaryDirectory(prefix="btrc-memrange-") as td:
            tmp = Path(td)
            store = tmp / "store"
            # 1. `MemoryRange.allocate<string>` MUST be rejected at compile time (`@when(T : scalar)`).
            pkg_bad = make_package(tmp, "BadRange", {
                "Main.btrc": "void main() {\n\tMemoryRange<string> r = MemoryRange.allocate<string>(2);\n}\n",
            })
            res_bad = build.build(pkg_bad, store, jobs=1)
            self.assertTrue(res_bad.diagnostics, "MemoryRange.allocate<string> must be rejected")

            # 2. `Vector.memoryRange()` pins storage against `push()`, and overlapping `copyFrom` is safe.
            pkg_ok = make_package(tmp, "PinRange", {
                "Main.btrc": (
                    "void main() {\n"
                    "\tVector<string> v = Vector<string>();\n"
                    "\tv.push(\"a\");\n"
                    "\tv.push(\"b\");\n"
                    "\tstring caught = \"no\";\n"
                    "\t{\n"
                    "\t\tMemoryRange<string> r = v.memoryRange();\n"
                    "\t\ttry {\n"
                    "\t\t\tv.push(\"c\");\n"
                    "\t\t} catch (Error e) {\n"
                    "\t\t\tcaught = \"pinned\";\n"
                    "\t\t}\n"
                    "\t}\n"
                    "\tv.push(\"c\");\n"
                    "\tMemoryRange<i64> nums = MemoryRange.allocate<i64>(5);\n"
                    "\tfor (i64 i = 0; i < 5; i += 1) { nums[i] = i + 1; }\n"
                    "\tnums.slice(1, 3).copyFrom(nums.slice(0, 3));\n"
                    "\tstring.printLine(f\"{caught} len={v.length} vals={nums[0]},{nums[1]},{nums[2]},{nums[3]},{nums[4]}\");\n"
                    "}\n"
                ),
            })
            res_ok = build.build(pkg_ok, store, jobs=1)
            self.assertEqual(res_ok.diagnostics, [], res_ok.diagnostics)
            out = subprocess.check_output([res_ok.executable], text=True).strip()
            self.assertEqual(out, "pinned len=3 vals=1,1,2,3,5")

    def test_incremental_caching_multibuild_transitive_and_parallel_bindings(self):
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
                "leaf.h": "#define SCALE_FACTOR 3\n",
                "sub.h": '#include "leaf.h"\ntypedef int my_scalar;\n',
                "mathlib.h": (
                    '#include "sub.h"\n'
                    "static inline my_scalar triple(my_scalar x) { return x * SCALE_FACTOR; }\n"
                ),
                "aux.h": "static inline int bump(int x) { return x + 10; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "IncApp.Math"\n'
                    'conventions = "custom_math"\n'
                    'conventions-file = "custom.btrd"\n'
                    'header = ["mathlib.h"]\n'
                    'symbols = ["triple"]\n'
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "IncApp.Aux"\n'
                    'conventions = "c"\n'
                    'header = ["aux.h"]\n'
                    'symbols = ["bump"]\n'
                ),
                "Math.btrc": "public i32 compute(i32 v) {\n\treturn triple(v) + 1;\n}\n",
                "Main.btrc": (
                    "import IncApp.Math;\n"
                    "import IncApp.Aux;\n"
                    "void main() {\n"
                    "\tstring.printLine(f\"{compute(7) + bump(0)}\");\n"
                    "}\n"
                ),
            })
            # Build 1: cold build with 2 parallel binding entries.
            r1 = build.build(pkg, store, jobs=2)
            self.assertEqual(r1.diagnostics, [], r1.diagnostics)
            self.assertIn("bind IncApp.Math", r1.ran())
            self.assertIn("bind IncApp.Aux", r1.ran())
            self.assertEqual(subprocess.check_output([r1.executable], text=True).strip(), "32")

            # Build 2: no-op rebuild.
            r2 = build.build(pkg, store, jobs=2)
            self.assertEqual(r2.ran(), [])
            self.assertEqual(r2.files_read, 0)

            # Build 3: first `.btrc` edit (`bind` MUST NOT re-run!).
            (pkg / "Math.btrc").write_text("public i32 compute(i32 v) {\n\treturn triple(v) + 2;\n}\n")
            r3 = build.build(pkg, store, jobs=2)
            self.assertEqual(r3.diagnostics, [], r3.diagnostics)
            self.assertNotIn("bind IncApp.Math", r3.ran())
            self.assertEqual(subprocess.check_output([r3.executable], text=True).strip(), "33")

            # Build 4: SECOND `.btrc` edit (regression test for `extra_inputs` persistence across cached builds!).
            (pkg / "Math.btrc").write_text("public i32 compute(i32 v) {\n\treturn triple(v) + 3;\n}\n")
            r4 = build.build(pkg, store, jobs=2)
            self.assertEqual(r4.diagnostics, [], r4.diagnostics)
            self.assertNotIn("bind IncApp.Math", r4.ran())
            self.assertNotIn("compile IncApp.Math.Bindings", r4.ran())
            self.assertEqual(subprocess.check_output([r4.executable], text=True).strip(), "34")

            # Build 5: edit 2-hop transitive header `leaf.h` (`mathlib.h -> sub.h -> leaf.h`) -> invalidates & updates!
            (pkg / "leaf.h").write_text("#define SCALE_FACTOR 5\n")
            r5 = build.build(pkg, store, jobs=2)
            self.assertEqual(r5.diagnostics, [], r5.diagnostics)
            self.assertIn("bind IncApp.Math", r5.ran())
            self.assertEqual(subprocess.check_output([r5.executable], text=True).strip(), "48")

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_live_macos_sdk_posix_unistd_and_stdio_restrict_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-posix-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "PosixDemo", {
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "PosixDemo.Unistd"\n'
                    'conventions = "posix"\n'
                    'sdk-header = ["unistd.h", "stdio.h"]\n'
                    'os = ["macos", "linux"]\n'
                    'symbols = ["getpid", "pipe", "read", "write", "close", "fopen"]\n'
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
                    "\tCFile? f = fopen(\"/dev/null\", \"r\");\n"
                    "\tbool opened = false;\n"
                    "\tif (f != null) {\n"
                    "\t\topened = true;\n"
                    "\t\tf.close();\n"
                    "\t}\n"
                    "\tstring.printLine(f\"pid={pid > 0} wrote={wrote} got={got} back={back} err={caught} devnull={opened}\");\n"
                    "}\n"
                ),
            })
            res = build.build(pkg, store, jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertEqual(out, "pid=true wrote=7 got=7 back=btrc-ok err=close:true devnull=true")

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_live_macos_sdk_corefoundation_iokit_and_objc_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-apple-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "ApplePower", {
                "objc_mini.h": (
                    "typedef unsigned long NSUInteger;\n"
                    "@interface NSString\n"
                    "+ (instancetype)stringWithUTF8String:(const char *)cStr;\n"
                    "- (NSUInteger)length;\n"
                    "@end\n"
                ),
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
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "MacOS.ObjCBridge"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["Foundation/Foundation.h"]\n'
                    'header = ["objc_mini.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["NSString.stringWithUTF8String:", "NSString.length"]\n'
                ),
                "Main.btrc": (
                    "import MacOS.PowerProvider;\n"
                    "import MacOS.ObjCBridge;\n"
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
                    "\tNSString? ns = NSString_stringWithUTF8String(\"hello-objc\");\n"
                    "\tu64 nlen = 0;\n"
                    "\tif (ns != null) {\n"
                    "\t\tnlen = NSString_length(ns);\n"
                    "\t}\n"
                    "\tstring.printLine(f\"len={len} nlen={nlen} info={hasInfo} iopm={iopm}\");\n"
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
            self.assertTrue(out.startswith("len=11 nlen=10 info="), out)
            self.assertTrue("iopm=acquired" in out or "iopm=err:IOPMAssertionCreateWithName" in out, out)


if __name__ == "__main__":
    unittest.main()
