"""Live macOS SDK, MemoryRange pinning, and incremental binding-cache end-to-end tests."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from header_text import objc_compiler
from native_sdks import _script
from native_macos import live_macos  # noqa: E402
from test_preprocessor import read_c_headers  # noqa: E402
from tests.test_bindings import make_package  # noqa: E402
from manifests import here, tables  # noqa: E402


class BindingSdkAndCacheTests(unittest.TestCase):
    def test_memory_range_safety_and_vector_pinning(self):
        with tempfile.TemporaryDirectory(prefix="btrc-memrange-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg_bad = make_package(tmp, "BadRange", {
                "Main.btrc": "void main() {\n\tMemoryRange<string> r = MemoryRange.allocate<string>(2);\n}\n",
            })
            self.assertTrue(build.build(pkg_bad, store, jobs=1).diagnostics)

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
                    "\tnums.subrange(1, 3).copyFrom(nums.subrange(0, 3));\n"
                    "\tConsole.print(f\"{caught} len={v.length} vals={nums[0]},{nums[1]},{nums[2]},{nums[3]},{nums[4]}\");\n"
                    "}\n"
                ),
            })
            res_ok = build.build(pkg_ok, store, jobs=1)
            self.assertEqual(res_ok.diagnostics, [], res_ok.diagnostics)
            self.assertEqual(subprocess.check_output([res_ok.executable], text=True).strip(),
                             "pinned len=3 vals=1,1,2,3,5")

    def test_incremental_caching_missing_recovery_and_sdk_include_dirs(self):
        with tempfile.TemporaryDirectory(prefix="btrc-bind-inc-") as td:
            tmp = Path(td)
            store = tmp / "store"

            # 1. Missing input cache recovery: build fails E0144 -> no-op stays cached -> creating header recovers!
            pkg_miss = make_package(tmp, "MissApp", {
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "MissApp.Api"\nconventions = "c"\n'
                    'header = ["later.h"]\nsymbols = ["inc"]\n'
                ),
                "Main.btrc": "import MissApp.Api;\nvoid main() {\n\tConsole.print(f\"{inc(41)}\");\n}\n",
            })
            rm1 = build.build(pkg_miss, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rm1.diagnostics), rm1.diagnostics)
            rm2 = build.build(pkg_miss, store, jobs=1)
            self.assertEqual(rm2.files_read, 0)
            (pkg_miss / "later.h").write_text("static inline int inc(int x) { return x + 1; }\n")
            rm3 = build.build(pkg_miss, store, jobs=1)
            self.assertEqual(rm3.diagnostics, [], rm3.diagnostics)
            self.assertEqual(subprocess.check_output([rm3.executable], text=True).strip(), "42")

            # 1a. Missing TRANSITIVE local `#include "helper.h"` recovery without touching parent header or btrc.toml!
            pkg_tmiss = make_package(tmp, "TransMissApp", {
                "parent.h": '#include "helper.h"\n',
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "TransMissApp.Api"\nconventions = "c"\n'
                    'header = ["parent.h"]\nsymbols = ["tinc"]\n'
                ),
                "Main.btrc": "import TransMissApp.Api;\nvoid main() {\n\tConsole.print(f\"{tinc(40)}\");\n}\n",
            })
            rt1 = build.build(pkg_tmiss, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rt1.diagnostics), rt1.diagnostics)
            rt2 = build.build(pkg_tmiss, store, jobs=1)
            self.assertEqual(rt2.files_read, 0)
            (pkg_tmiss / "helper.h").write_text("static inline int tinc(int x) { return x + 2; }\n")
            rt3 = build.build(pkg_tmiss, store, jobs=1)
            self.assertEqual(rt3.diagnostics, [], rt3.diagnostics)
            self.assertEqual(subprocess.check_output([rt3.executable], text=True).strip(), "42")

            # 1b. Editing ONLY `conventions-file` recovers a previously failing `sdk-header` full build end-to-end!
            if sys.platform == "darwin" and os.environ.get("SDKROOT"):
                pkg_cfix = make_package(tmp, "ConvFixApp", {
                    "my_conv.btrd": "@extends(nonexistent_conv)\nconvention my_alt;\n",
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "ConvFixApp.Alt"\nconventions = "my_alt"\n'
                        'conventions-file = "my_conv.btrd"\nsdk-header = ["unistd.h"]\nsymbols = ["getpid"]\n'
                    ),
                    "Main.btrc": "import ConvFixApp.Alt;\nvoid main() {\n\tConsole.print(f\"{getpid() > 0}\");\n}\n",
                })
                rcf1 = build.build(pkg_cfix, store, jobs=1)
                self.assertTrue(any("E0144" in d for d in rcf1.diagnostics), rcf1.diagnostics)
                (pkg_cfix / "my_conv.btrd").write_text("@extends(posix)\nconvention my_alt;\n")
                rcf2 = build.build(pkg_cfix, store, jobs=1)
                self.assertEqual(rcf2.diagnostics, [], rcf2.diagnostics)
                self.assertEqual(subprocess.check_output([rcf2.executable], text=True).strip(), "true")

            # 2. `sdk-header` resolved via `include-dirs`: passes `-I` and invalidates on header body edit!
            pkg_inc = make_package(tmp, "SdkIncApp", {
                "inc/ext_api.h": "static inline int ext_val(void) { return 7; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "SdkIncApp.Ext"\nconventions = "c"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["ext_api.h"]\nsymbols = ["ext_val"]\n'
                ),
                "Main.btrc": "import SdkIncApp.Ext;\nvoid main() {\n\tConsole.print(f\"{ext_val()}\");\n}\n",
            })
            rs1 = build.build(pkg_inc, store, jobs=1)
            self.assertEqual(rs1.diagnostics, [], rs1.diagnostics)
            self.assertEqual(subprocess.check_output([rs1.executable], text=True).strip(), "7")
            (pkg_inc / "inc" / "ext_api.h").write_text("static inline int ext_val(void) { return 9; }\n")
            rs2 = build.build(pkg_inc, store, jobs=1)
            self.assertEqual(rs2.diagnostics, [], rs2.diagnostics)
            self.assertEqual(subprocess.check_output([rs2.executable], text=True).strip(), "9")

            # 2b. Depth-revisit incremental cache invalidation: a->x->y (depth 0) then b->y->z (depth 1 -> z!).
            pkg_dep = make_package(tmp, "DepthCacheApp", {
                "inc/a.h": "#include <x.h>\n",
                "inc/x.h": "#include <y.h>\n",
                "inc/b.h": "#include <y.h>\n",
                "inc/y.h": "#include <z.h>\n",
                "inc/z.h": "#pragma once\nstatic inline int deep_v(void) { return 11; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "DepthCacheApp.Api"\nconventions = "c"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["a.h", "b.h"]\nsymbols = ["deep_v"]\n'
                ),
                "Main.btrc": "import DepthCacheApp.Api;\nvoid main() {\n\tConsole.print(f\"{deep_v()}\");\n}\n",
            })
            rd1 = build.build(pkg_dep, store, jobs=1)
            self.assertEqual(rd1.diagnostics, [], rd1.diagnostics)
            self.assertEqual(subprocess.check_output([rd1.executable], text=True).strip(), "11")
            (pkg_dep / "inc" / "z.h").write_text("#pragma once\nstatic inline int deep_v(void) { return 22; }\n")
            rd2 = build.build(pkg_dep, store, jobs=1)
            self.assertEqual(rd2.diagnostics, [], rd2.diagnostics)
            self.assertEqual(subprocess.check_output([rd2.executable], text=True).strip(), "22")

            # 2c. Shadowing `absent` invalidation (`include-dirs = ["inc1", "inc2"]`) + missing sdk-header `#include`.
            pkg_sh = make_package(tmp, "ShadowApp", {
                "inc2/foo.h": "static inline int sh_v(void) { return 1; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "ShadowApp.Api"\nconventions = "c"\n'
                    'include-dirs = ["inc1", "inc2"]\nheader = ["foo.h"]\nsymbols = ["sh_v"]\n'
                ),
                "Main.btrc": "import ShadowApp.Api;\nvoid main() {\n\tConsole.print(f\"{sh_v()}\");\n}\n",
            })
            rsh1 = build.build(pkg_sh, store, jobs=1)
            self.assertEqual(rsh1.diagnostics, [], rsh1.diagnostics)
            self.assertEqual(subprocess.check_output([rsh1.executable], text=True).strip(), "1")
            (pkg_sh / "inc1").mkdir(exist_ok=True)
            (pkg_sh / "inc1" / "foo.h").write_text("static inline int sh_v(void) { return 2; }\n")
            rsh2 = build.build(pkg_sh, store, jobs=1)
            self.assertEqual(rsh2.diagnostics, [], rsh2.diagnostics)
            self.assertEqual(subprocess.check_output([rsh2.executable], text=True).strip(), "2")

            pkg_sm = make_package(tmp, "SdkMissApp", {
                "inc/a.h": '#include "sub.h"\n',
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "SdkMissApp.Api"\nconventions = "c"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["a.h"]\nsymbols = ["sm_v"]\n'
                ),
                "Main.btrc": "import SdkMissApp.Api;\nvoid main() {\n\tConsole.print(f\"{sm_v()}\");\n}\n",
            })
            rsm1 = build.build(pkg_sm, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rsm1.diagnostics), rsm1.diagnostics)
            (pkg_sm / "inc" / "sub.h").write_text("static inline int sm_v(void) { return 33; }\n")
            rsm2 = build.build(pkg_sm, store, jobs=1)
            self.assertEqual(rsm2.diagnostics, [], rsm2.diagnostics)
            self.assertEqual(subprocess.check_output([rsm2.executable], text=True).strip(), "33")

            # 2d. `bkey` include-graph topology: moving identical `sub.h` from C11 dir to ObjC dir MUST fail E0144!
            pkg_mv = make_package(tmp, "MoveEdgeApp", {
                "d1/a.h": '#if __has_include("sub.h")\n#include "sub.h"\n#endif\n',
                "d1/sub.h": "static inline int mv_fn(void) { return 1; }\n",
                "d2/b.h": '#if __has_include("sub.h")\n#include "sub.h"\n#endif\n@interface MvX : NSObject\n@end\n',
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "MoveEdgeApp.Api"\nconventions = "apple"\n'
                    'header = ["d1/a.h", "d2/b.h"]\nsymbols = ["mv_fn"]\n'
                ),
                "Main.btrc": "import MoveEdgeApp.Api;\nvoid main() {\n\tConsole.print(f\"{mv_fn()}\");\n}\n",
            })
            compiler = objc_compiler()
            cc = compiler[0] if len(compiler) == 1 else _script(tmp / "objc-cc", list(compiler))
            with patch.dict(os.environ, BTRC_CC=cc):
                rmv1 = build.build(pkg_mv, store, jobs=1)
                self.assertEqual(rmv1.diagnostics, [], rmv1.diagnostics)
                (pkg_mv / "d2" / "sub.h").write_text((pkg_mv / "d1" / "sub.h").read_text())
                (pkg_mv / "d1" / "sub.h").unlink()
                rmv2 = build.build(pkg_mv, store, jobs=1)
                self.assertTrue(any("E0144" in d for d in rmv2.diagnostics), rmv2.diagnostics)
                self.assertFalse(any("E0900" in d for d in rmv2.diagnostics), rmv2.diagnostics)

            # 2e. `compile` cache key includes `edges` (moving identical transitive header breaks cc -> MUST NOT hit cache!).
            pkg_cmv = make_package(tmp, "CompileMoveApp", {
                "d1/a.h": '#include "sub.h"\n',
                "d1/sub.h": "static inline int cmv_fn(void) { return 1; }\n",
                "d2/b.h": '#ifdef NEVER_DEF\n#include "sub.h"\n#endif\n',
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "CompileMoveApp.Api"\nconventions = "c"\n'
                    'header = ["d1/a.h", "d2/b.h"]\nsymbols = ["cmv_fn"]\n'
                ),
                "Main.btrc": "import CompileMoveApp.Api;\nvoid main() {\n\tConsole.print(f\"{cmv_fn()}\");\n}\n",
            })
            rcm1 = build.build(pkg_cmv, store, jobs=1)
            self.assertEqual(rcm1.diagnostics, [], rcm1.diagnostics)
            (pkg_cmv / "d2" / "sub.h").write_text((pkg_cmv / "d1" / "sub.h").read_text())
            (pkg_cmv / "d1" / "sub.h").unlink()
            rcm2 = build.build(pkg_cmv, store, jobs=1)
            self.assertTrue(rcm2.diagnostics, "moving sub.h out of d1/ MUST NOT stale-hit compile cache!")

            # 2f. `sdk-header`-only entry MUST NOT resolve files in package root (since `-I<root>` is omitted).
            pkg_sdkr = make_package(tmp, "SdkNoRootApp", {
                "my_root_only.h": "static inline int r_fn(void) { return 1; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "SdkNoRootApp.Api"\nconventions = "c"\n'
                    'sdk-header = ["my_root_only.h"]\nsymbols = ["r_fn"]\n'
                ),
                "Main.btrc": "import SdkNoRootApp.Api;\nvoid main() {}\n",
            })
            rsr = build.build(pkg_sdkr, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rsr.diagnostics), rsr.diagnostics)
            self.assertFalse(any("E0900" in d for d in rsr.diagnostics), rsr.diagnostics)

            # 3. Multi-build extra_inputs persistence + 2-hop transitive header + parallel binding entries.
            pkg = make_package(tmp, "IncApp", {
                "custom.btrd": (
                    "@extends(c) @reader(c)\nconvention custom_math;\n"
                    '@map(foreign = "my_scalar", to = "i32")\ntypeMap tm_my_scalar;\n'
                ),
                "leaf.h": "#define SCALE_FACTOR 3\n",
                "sub.h": '#include "leaf.h"\ntypedef int my_scalar;\n',
                "mathlib.h": '#include "sub.h"\nstatic inline my_scalar triple(my_scalar x) { return x * SCALE_FACTOR; }\n',
                "aux.h": "static inline int bump(int x) { return x + 10; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "IncApp.Math"\nconventions = "custom_math"\n'
                    'conventions-file = "custom.btrd"\nheader = ["mathlib.h"]\nsymbols = ["triple"]\n\n'
                    '[[native.bindings]]\nmodule = "IncApp.Aux"\nconventions = "c"\n'
                    'header = ["aux.h"]\nsymbols = ["bump"]\n'
                ),
                "Math.btrc": "public i32 compute(i32 v) {\n\treturn triple(v) + 1;\n}\n",
                "Main.btrc": "import IncApp.Math;\nimport IncApp.Aux;\nvoid main() {\n\tConsole.print(f\"{compute(7) + bump(0)}\");\n}\n",
            })
            r1 = build.build(pkg, store, jobs=2)
            self.assertEqual(r1.diagnostics, [], r1.diagnostics)
            self.assertIn("bind IncApp.Math", r1.ran())
            self.assertIn("bind IncApp.Aux", r1.ran())
            self.assertEqual(subprocess.check_output([r1.executable], text=True).strip(), "32")
            r2 = build.build(pkg, store, jobs=2)
            self.assertEqual(r2.ran(), [])
            self.assertEqual(r2.files_read, 0)
            (pkg / "Math.btrc").write_text("public i32 compute(i32 v) {\n\treturn triple(v) + 2;\n}\n")
            r3 = build.build(pkg, store, jobs=2)
            self.assertNotIn("bind IncApp.Math", r3.ran())
            (pkg / "Math.btrc").write_text("public i32 compute(i32 v) {\n\treturn triple(v) + 3;\n}\n")
            r4 = build.build(pkg, store, jobs=2)
            self.assertNotIn("bind IncApp.Math", r4.ran())
            self.assertNotIn("compile IncApp.Math.Bindings", r4.ran())
            self.assertEqual(subprocess.check_output([r4.executable], text=True).strip(), "34")
            (pkg / "leaf.h").write_text("#define SCALE_FACTOR 5\n")
            r5 = build.build(pkg, store, jobs=2)
            self.assertEqual(r5.diagnostics, [], r5.diagnostics)
            self.assertIn("bind IncApp.Math", r5.ran())
            self.assertNotIn("compile IncApp.Aux", r5.ran())
            self.assertEqual(subprocess.check_output([r5.executable], text=True).strip(), "48")

    @live_macos
    def test_live_macos_sdk_posix_unistd_and_stdio_restrict_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-posix-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "PosixDemo", {
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "PosixDemo.Unistd"\nconventions = "posix"\n'
                    'sdk-header = ["unistd.h", "stdio.h"]\nos = ["macos", "linux"]\n'
                    'symbols = ["getpid", "dup", "pipe", "read", "write", "close", "fopen"]\n'
                ),
                "Main.btrc": (
                    "import PosixDemo.Unistd;\n"
                    "void main() {\n"
                    "\ti32 pid = getpid();\n"
                    "\tvar (rfd, wfd) = pipe();\n"
                    "\ti32 rfd2 = dup(rfd);\n"
                    "\tMemoryRange<u8> msg = \"btrc-ok\".toNullTerminatedBytes();\n"
                    "\ti64 wrote = write(wfd, msg.subrange(0, 7));\n"
                    "\tMemoryRange<u8> buf = MemoryRange.allocate<u8>(16);\n"
                    "\ti64 got = read(rfd2, buf.subrange(0, 7));\n"
                    "\tstring back = string.fromBytes(buf, got);\n"
                    "\tclose(rfd2);\n"
                    "\tclose(rfd);\n"
                    "\tclose(wfd);\n"
                    "\tstring caught = \"none\";\n"
                    "\ttry { close(-1); } catch (PlatformError err) { caught = f\"{err.operation}:{err.code > 0}\"; }\n"
                    "\tCFile? f = fopen(\"/dev/null\", \"r\");\n"
                    "\tbool opened = false;\n"
                    "\tif (f != null) { opened = true; f.close(); }\n"
                    "\tConsole.print(f\"pid={pid > 0} wrote={wrote} got={got} back={back} err={caught} devnull={opened}\");\n"
                    "}\n"
                ),
            })
            res = build.build(pkg, store, jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertEqual(out, "pid=true wrote=7 got=7 back=btrc-ok err=close:true devnull=true")

    @live_macos
    def test_live_macos_sdk_cfstring_alone_iokit_and_real_foundation_nsstring_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-apple-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "ApplePower", {
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "MacOS.CFOnly"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["CoreFoundation/CFString.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["CFStringCreateWithCString", "CFStringGetLength", "kCFStringEncodingUTF8"]\n'
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "MacOS.PowerProvider"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["stdint.h", "IOKit/pwr_mgt/IOPMLib.h", "IOKit/ps/IOPowerSources.h", "IOKit/IOKitLib.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["IOPMAssertionCreateWithName", "IOPSCopyPowerSourcesInfo", '
                    '"IOServiceGetMatchingService", "kIOPMAssertPreventUserIdleDisplaySleep", "kIOPMAssertionLevelOn"]\n'
                    '[native.bindings.overrides.IOServiceGetMatchingService]\n'
                    'parameters = { matching = "consumed" }\n'
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "MacOS.ObjCBridge"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["Foundation/NSString.h", "Foundation/NSFileManager.h", '
                    '"Foundation/NSError.h", "Foundation/NSURL.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["NSString.stringWithUTF8String:", "NSString.stringWithCharacters:length:", '
                    '"NSString.length", "NSString.isEqualToString:", "NSString.stringByAppendingString:", '
                    '"NSString.characterAtIndex:", "NSString.UTF8String", "NSString.defaultCStringEncoding", '
                    '"NSFileManager.defaultManager", "NSFileManager.currentDirectoryPath", '
                    '"NSError.domain", "NSError.code", "NSURL.URLWithString:", "NSURL.absoluteString", '
                    '"NSOrderedAscending", "NSDirectoryEnumerationOptions"]\n'
                    '\n'
                    '[[native.bindings]]\n'
                    'module = "MacOS.DispatchAndSec"\n'
                    'conventions = "apple"\n'
                    'sdk-header = ["dispatch/dispatch.h", "Security/SecCertificate.h"]\n'
                    'os = ["macos"]\n'
                    'symbols = ["dispatch_queue_create", "dispatch_time", "dispatch_suspend", "dispatch_resume", '
                    '"DISPATCH_TIME_FOREVER", "SecCertificateCopySerialNumberData"]\n'
                ),
                "Main.btrc": (
                    "import MacOS.CFOnly;\n"
                    "import MacOS.PowerProvider;\n"
                    "import MacOS.ObjCBridge;\n"
                    "import MacOS.DispatchAndSec;\n"
                    "void main() {\n"
                    "\tvar s = CFStringCreateWithCString(null, \"antigravity\", kCFStringEncodingUTF8());\n"
                    "\ti64 len = 0;\n"
                    "\tif (s != null) { len = CFStringGetLength(s); }\n"
                    "\tCFType? info = IOPSCopyPowerSourcesInfo();\n"
                    "\tbool hasInfo = info != null;\n"
                    "\tNSString? a = NSString_stringWithUTF8String(\"hello\");\n"
                    "\tNSString? b = NSString_stringWithUTF8String(\"-objc\");\n"
                    "\tMemoryRange<u16> u16buf = MemoryRange.allocate<u16>(2);\n"
                    "\tu16buf[0] = 65;\n"
                    "\tu16buf[1] = 66;\n"
                    "\tNSString? ab = NSString_stringWithCharacters_length(u16buf);\n"
                    "\tstring ab_str = \"\";\n"
                    "\tif (ab != null) {\n"
                    "\t\tstring? s_ab = NSString_UTF8String(ab);\n"
                    "\t\tif (s_ab != null) { ab_str = s_ab; }\n"
                    "\t}\n"
                    "\tNSFileManager? fm = NSFileManager_defaultManager();\n"
                    "\tbool hasCwd = false;\n"
                    "\tif (fm != null) {\n"
                    "\t\tNSString? cwd = NSFileManager_currentDirectoryPath(fm);\n"
                    "\t\tif (cwd != null) { hasCwd = NSString_length(cwd) > 0; }\n"
                    "\t}\n"
                    "\tDispatchQueue? dq = dispatch_queue_create(\"btrc.test\", null);\n"
                    "\tbool hasDq = dq != null;\n"
                    "\tu64 dt = dispatch_time(0, 1000);\n"
                    "\tbool foreverOk = DISPATCH_TIME_FOREVER() > dt;\n"
                    "\ti64 ordAsc = NSOrderedAscending();\n"
                    "\tbool hasUrl = false;\n"
                    "\tNSString? us = NSString_stringWithUTF8String(\"https://example.com\");\n"
                    "\tif (us != null) {\n"
                    "\t\tNSURL? u = NSURL_URLWithString(us);\n"
                    "\t\tif (u != null) { hasUrl = NSURL_absoluteString(u) != null; }\n"
                    "\t}\n"
                    "\tu64 defEnc = NSString_defaultCStringEncoding();\n"
                    "\tu64 nlen = 0;\n"
                    "\tbool eq = true;\n"
                    "\tu16 ch0 = 0;\n"
                    "\tstring utf8 = \"\";\n"
                    "\tif (a != null && b != null) {\n"
                    "\t\teq = NSString_isEqualToString(a, b);\n"
                    "\t\tNSString? joined = NSString_stringByAppendingString(a, b);\n"
                    "\t\tif (joined != null) {\n"
                    "\t\t\tnlen = NSString_length(joined);\n"
                    "\t\t\tch0 = NSString_characterAtIndex(joined, 0);\n"
                    "\t\t\tstring? raw = NSString_UTF8String(joined);\n"
                    "\t\t\tif (raw != null) { utf8 = raw; }\n"
                    "\t\t}\n"
                    "\t}\n"
                    "\tConsole.print(f\"len={len} nlen={nlen} eq={eq} ch0={ch0} utf8={utf8} ab={ab_str} enc={defEnc > 0} cwd={hasCwd} dq={hasDq} dt={dt > 0} fe={foreverOk} asc={ordAsc} url={hasUrl} info={hasInfo}\");\n"
                    "}\n"
                ),
            })
            res = build.build(pkg, store, jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            cf_btrc = (pkg / "build" / "bindings" / here() / "MacOS.CFOnly.btrc").read_text()
            self.assertIn('@externHeader("CoreFoundation/CFString.h");', cf_btrc)
            ds_btrc = (pkg / "build" / "bindings" / here() / "MacOS.DispatchAndSec.btrc").read_text()
            self.assertIn("public (CFData?, CFError?) SecCertificateCopySerialNumberData(", ds_btrc)
            self.assertIn("public u64 dispatch_time(u64 when, i64 delta)", ds_btrc)
            self.assertIn("public u64 DISPATCH_TIME_FOREVER()", ds_btrc)
            self.assertIn('@abi("void *") Address<u8> object', ds_btrc)
            self.assertIn('@abi("void *") Address<u8> h_raw', ds_btrc)
            rep = json.loads((pkg / "build" / "bindings" / here() / "MacOS.PowerProvider.report.json").read_text())
            self.assertIn("IOKit", rep["link_flags"])
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertTrue(out.startswith(
                "len=11 nlen=10 eq=false ch0=104 utf8=hello-objc ab=AB enc=true cwd=true dq=true dt=true fe=true asc=-1 url=true info="
            ), out)
            # Transitive C fn, missing helper header, duplicate enum, raw UInt8*, & huge int_lit MUST fail E0144!
            for bname, bfiles in (
                ("BadObjcC", {"btrc.toml": '[[native.bindings]]\nmodule = "BadObjcC.Mod"\nconventions = "apple"\n'
                              'sdk-header = ["Foundation/NSURL.h"]\nos = ["macos"]\nsymbols = ["CFCharacterSetGetTypeID"]\n'}),
                ("BadHelper", {"btrc.toml": '[[native.bindings]]\nmodule = "BadHelper.Mod"\nconventions = "apple"\n'
                               'sdk-header = ["Foundation/NSOperation.h"]\nos = ["macos"]\n'
                               'symbols = ["NSOperationQueue.underlyingQueue"]\n'}),
                ("BadDupEnum", {"btrc.toml": '[[native.bindings]]\nmodule = "BadDupEnum.Mod"\nconventions = "apple"\n'
                                'sdk-header = ["CoreFoundation/CFString.h"]\nos = ["macos"]\n'
                                'symbols = ["CFStringBuiltInEncodings"]\n'}),
                ("BadMutBytes", {"btrc.toml": '[[native.bindings]]\nmodule = "BadMutBytes.Mod"\nconventions = "apple"\n'
                                 'sdk-header = ["CoreFoundation/CFData.h"]\nos = ["macos"]\n'
                                 'symbols = ["CFDataGetMutableBytePtr"]\n'}),
                ("BadHugeC11", {"huge.h": "#define TOO_BIG 99999999999999999999\n",
                                "btrc.toml": '[[native.bindings]]\nmodule = "BadHugeC11.Mod"\nconventions = "apple"\n'
                                'header = ["huge.h"]\nsymbols = ["TOO_BIG"]\n'}),
                ("BadHugeObjc", {"huge_o.h": "@interface DummyH : NSObject\n@end\n#define TOO_BIG 99999999999999999999\n",
                                 "btrc.toml": '[[native.bindings]]\nmodule = "BadHugeObjc.Mod"\nconventions = "apple"\n'
                                 'header = ["huge_o.h"]\nsymbols = ["TOO_BIG"]\n'}),
                ("BadUpObjc", {"inc/ga.h": "#include <gb.h>\nstatic inline int from_ga(void) { return 1; }\n",
                               "inc/gb.h": "#include <gc.h>\n",
                               "inc/gc.h": "#include <gleaf.h>\n",
                               "inc/gleaf.h": "@interface GLeaf : NSObject\n@end\n",
                               "btrc.toml": '[[native.bindings]]\nmodule = "BadUpObjc.Mod"\nconventions = "apple"\n'
                               'include-dirs = ["inc"]\nsdk-header = ["ga.h", "gb.h"]\nsymbols = ["from_ga"]\n'}),
                ("BadColSub", {"a/top_c.h": '#include "sub.h"\n', "a/sub.h": "static inline int a_fn(void) { return 1; }\n",
                               "b/top_objc.h": '#include "sub.h"\n@interface ColX : NSObject\n@end\n',
                               "b/sub.h": "static inline int b_fn(void) { return 2; }\n",
                               "btrc.toml": '[[native.bindings]]\nmodule = "BadColSub.Mod"\nconventions = "apple"\n'
                               'header = ["a/top_c.h", "b/top_objc.h"]\nsymbols = ["b_fn"]\n'}),
                ("BadSdkKey", {"local_a.h": '#include "m.h"\n',
                               "local_b.h": '#include <m.h>\nstatic inline int from_b(void) { return 1; }\n',
                               "inc/m.h": '#include "Foundation/NSObject.h"\n',
                               "btrc.toml": '[[native.bindings]]\nmodule = "BadSdkKey.Mod"\nconventions = "apple"\n'
                               'include-dirs = ["inc"]\nheader = ["local_a.h", "local_b.h"]\nsymbols = ["from_b"]\n'}),
                ("BadQuoteSdk", {"local_q.h": '#include "Foundation/NSObject.h"\nstatic inline int from_q(void) { return 1; }\n',
                                 "btrc.toml": '[[native.bindings]]\nmodule = "BadQuoteSdk.Mod"\nconventions = "apple"\n'
                                 'header = ["local_q.h"]\nsymbols = ["from_q"]\n'}),
            ):
                pkg_b = make_package(tmp, bname, {
                    **bfiles, "Main.btrc": f"import {bname}.Mod;\nvoid main() {{}}\n",
                })
                rb = build.build(pkg_b, store, jobs=1)
                self.assertTrue(any("E0144" in d for d in rb.diagnostics), (bname, rb.diagnostics))
                self.assertFalse(any("E0900" in d for d in rb.diagnostics), (bname, rb.diagnostics))
            # Reversed ObjC+CF order, C11->ObjC alt-spelling revisit, & ObjC inline u64 macro MUST succeed!
            pkg_ord = make_package(tmp, "OrderApp", {
                "sub.h": "static inline int sub_ok(void) { return 9; }\n",
                "inc/sdk_a.h": '#include "sub.h"\n',
                "inc/sub.h": "static inline int from_sub(void) { return 7; }\n",
                "objc_a.h": '#include "sub.h"\n@interface DummyA : NSObject\n@end\nstatic const BOOL kObjcFlag = 1;\n#define kU64Max (~0ull)\n',
                "objc_rev.h": '#include "inc/./sub.h"\n@interface DummyR : NSObject\n@end\n',
                "c_b.h": '#include "./sub.h"\n',
                "pa/top_objc.h": '#include "sub.h"\n',
                "pa/sub.h": "@interface PaX : NSObject\n@end\n",
                "pb/top_c.h": '#include "sub.h"\n',
                "pb/sub.h": "static inline int pb_ok(void) { return 5; }\n",
                "inc/shared_nm.h": "@interface ShObj : NSObject\n@end\n",
                "shared_nm.h": "static inline int sh_ok(void) { return 4; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "OrderApp.Rev"\nconventions = "apple"\n'
                    'sdk-header = ["Foundation/NSURL.h", "CoreFoundation/CFCharacterSet.h"]\nos = ["macos"]\n'
                    'symbols = ["NSURL.URLWithString:", "CFCharacterSetGetTypeID"]\n\n'
                    '[[native.bindings]]\nmodule = "OrderApp.Alias"\nconventions = "apple"\n'
                    'header = ["objc_a.h", "c_b.h"]\nsymbols = ["sub_ok", "kObjcFlag", "kU64Max"]\n\n'
                    '[[native.bindings]]\nmodule = "OrderApp.CFirst"\nconventions = "apple"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["sdk_a.h"]\nheader = ["objc_rev.h"]\n'
                    'symbols = ["from_sub"]\n\n'
                    '[[native.bindings]]\nmodule = "OrderApp.ColSafe"\nconventions = "apple"\n'
                    'header = ["pa/top_objc.h", "pb/top_c.h"]\nsymbols = ["pb_ok"]\n\n'
                    '[[native.bindings]]\nmodule = "OrderApp.SameName"\nconventions = "apple"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["shared_nm.h"]\nheader = ["shared_nm.h"]\n'
                    'symbols = ["sh_ok"]\n'
                ),
                "Main.btrc": (
                    "import OrderApp.Rev;\nimport OrderApp.Alias;\nimport OrderApp.CFirst;\n"
                    "import OrderApp.ColSafe;\nimport OrderApp.SameName;\n"
                    "void main() {\n\tu64 tid = CFCharacterSetGetTypeID();\n"
                    "\tConsole.print(f\"tid={tid > 0} sub={sub_ok()} fl={kObjcFlag()} u64={kU64Max() > 0} fs={from_sub()} pb={pb_ok()} sh={sh_ok()}\");\n}\n"
                ),
            })
            ro = build.build(pkg_ord, store, jobs=2)
            self.assertEqual(ro.diagnostics, [], ro.diagnostics)
            self.assertEqual(subprocess.check_output([ro.executable], text=True).strip(),
                             "tid=true sub=9 fl=true u64=true fs=7 pb=5 sh=4")

    def test_hermetic_includes_pragma_once_and_narrow_len_guard(self):
        with tempfile.TemporaryDirectory(prefix="btrc-r13-") as td:
            tmp = Path(td)
            store = tmp / "store"
            # 1. Quoted `#include "sib.h"` inside `sdk-header = ["sub/a.h"]`: edit invalidates cache cleanly.
            pkg_sib = make_package(tmp, "SibApp", {
                "inc/sub/a.h": '#include "sib.h"\n',
                "inc/sub/sib.h": "static inline int sib_val(void) { return 11; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "SibApp.Mod"\nconventions = "c"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["sub/a.h"]\nsymbols = ["sib_val"]\n'
                ),
                "Main.btrc": "import SibApp.Mod;\nvoid main() {\n\tConsole.print(f\"{sib_val()}\");\n}\n",
            })
            r1 = build.build(pkg_sib, store, jobs=1)
            self.assertEqual(r1.diagnostics, [], r1.diagnostics)
            self.assertEqual(subprocess.check_output([r1.executable], text=True).strip(), "11")
            (pkg_sib / "inc" / "sub" / "sib.h").write_text("static inline int sib_val(void) { return 22; }\n")
            r2 = build.build(pkg_sib, store, jobs=1)
            self.assertEqual(r2.diagnostics, [], r2.diagnostics)
            self.assertEqual(subprocess.check_output([r2.executable], text=True).strip(), "22")
            # ObjC inside quoted sibling of sdk-header MUST fail E0144 (never E0900).
            (pkg_sib / "inc" / "sub" / "sib.h").write_text("@interface SibObj : NSObject\n@end\nstatic inline int sib_val(void) { return 33; }\n")
            r3 = build.build(pkg_sib, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in r3.diagnostics), r3.diagnostics)
            self.assertFalse(any("E0900" in d for d in r3.diagnostics), r3.diagnostics)
            # `-iquote <root>` ObjC `root/q.h` shadowing `inc/q.h` via quoted include in sdk-header -> E0144.
            pkg_q = make_package(tmp, "QuoteObjc", {
                "loc.h": "static inline int loc_fn(void) { return 1; }\n",
                "q.h": "@interface QObj : NSObject\n@end\nstatic inline int q_fn(void) { return 1; }\n",
                "inc/sub/a.h": '#include "q.h"\n',
                "inc/q.h": "static inline int q_fn(void) { return 2; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "QuoteObjc.Mod"\nconventions = "apple"\n'
                    'include-dirs = ["inc"]\nsdk-header = ["sub/a.h"]\nheader = ["loc.h"]\n'
                    'symbols = ["q_fn"]\n'
                ),
                "Main.btrc": "import QuoteObjc.Mod;\nvoid main() {}\n",
            })
            rq = build.build(pkg_q, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rq.diagnostics), rq.diagnostics)
            self.assertFalse(any("E0900" in d for d in rq.diagnostics), rq.diagnostics)
            # 2. Hermetic `compile_c` cwd: caller cwd's `api.h` MUST NOT shadow TargetPkg's `api.h`.
            caller_dir = tmp / "CallerCwd"
            caller_dir.mkdir()
            (caller_dir / "api.h").write_text("static inline int api_num(void) { return 999; }\n")
            pkg_cwd = make_package(tmp, "TargetPkg", {
                "api.h": "static inline int api_num(void) { return 42; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "TargetPkg.Api"\nconventions = "c"\n'
                    'header = ["api.h"]\nsymbols = ["api_num"]\n'
                ),
                "Main.btrc": "import TargetPkg.Api;\nvoid main() {\n\tConsole.print(f\"{api_num()}\");\n}\n",
            })
            prev_cwd = os.getcwd()
            try:
                os.chdir(caller_dir)
                rc = build.build(pkg_cwd, store, jobs=1)
            finally:
                os.chdir(prev_cwd)
            self.assertEqual(rc.diagnostics, [], rc.diagnostics)
            self.assertEqual(subprocess.check_output([rc.executable], text=True).strip(), "42")
            # 3. `#pragma once` cache identity (`root_ids`): same file vs two distinct identical files.
            dup_body = "#pragma once\nstatic inline int dup_once(void) { return 1; }\n"
            pkg_po = make_package(tmp, "PragmaApp", {
                "dup.h": dup_body,
                "inc/dup.h": dup_body,
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "PragmaApp.Mod"\nconventions = "c"\n'
                    'include-dirs = ["."]\nsdk-header = ["dup.h"]\nheader = ["dup.h"]\nsymbols = ["dup_once"]\n'
                ),
                "Main.btrc": "import PragmaApp.Mod;\nvoid main() {\n\tConsole.print(f\"{dup_once()}\");\n}\n",
            })
            # GCC takes two files for one if their contents and their times are the same.
            os.utime(pkg_po / "inc" / "dup.h", (1, 1))
            rp1 = build.build(pkg_po, store, jobs=1)
            self.assertEqual(rp1.diagnostics, [], rp1.diagnostics)
            tables(pkg_po,
                '[[native.bindings]]\nmodule = "PragmaApp.Mod"\nconventions = "c"\n'
                'include-dirs = ["inc"]\nsdk-header = ["dup.h"]\nheader = ["dup.h"]\nsymbols = ["dup_once"]\n'
            )
            rp2 = build.build(pkg_po, store, jobs=1)
            self.assertTrue(rp2.diagnostics, "distinct identical #pragma once files must not stale-hit cache")
            # 4. Narrow buffer length `lenMaxCheck` runtime guard (prevents 300 -> 44 u8 truncation!).
            pkg_len = make_package(tmp, "LenGuardApp", {
                "sum.h": (
                    "#include <stdint.h>\n"
                    "static inline int sum_u8(const uint8_t *buf, uint8_t len) {\n"
                    "  int s = 0; for (int i = 0; i < (int)len; i++) s += buf[i]; return s;\n}\n"
                ),
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "LenGuardApp.Sum"\nconventions = "c"\n'
                    'header = ["sum.h"]\nsymbols = ["sum_u8"]\n'
                ),
                "Main.btrc": (
                    "import LenGuardApp.Sum;\n"
                    "void main() {\n"
                    "\tMemoryRange<u8> small = MemoryRange.allocate<u8>(4);\n"
                    "\tfor (i64 i = 0; i < 4; i += 1) { small[i] = 10; }\n"
                    "\ti32 s = sum_u8(small);\n"
                    "\tMemoryRange<u8> big = MemoryRange.allocate<u8>(300);\n"
                    "\tstring trapped = \"no\";\n"
                    "\ttry {\n"
                    "\t\tsum_u8(big);\n"
                    "\t} catch (PlatformError e) {\n"
                    "\t\ttrapped = e.operation;\n"
                    "\t}\n"
                    "\tConsole.print(f\"sum={s} trap={trapped}\");\n"
                    "}\n"
                ),
            })
            rl = build.build(pkg_len, store, jobs=1)
            self.assertEqual(rl.diagnostics, [], rl.diagnostics)
            self.assertEqual(subprocess.check_output([rl.executable], text=True).strip(), "sum=40 trap=sum_u8")
            # 5. Reader/input-key mismatch (e.g. `idl = ["api.h"]` under `conventions = "c"`) -> E0144 (never E0900).
            pkg_mis = make_package(tmp, "MisKeyApp", {
                "api.h": "static inline int api_ok(void) { return 1; }\n",
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "MisKeyApp.Mod"\nconventions = "c"\n'
                    'idl = ["api.h"]\nsymbols = ["api_ok"]\n'
                ),
                "Main.btrc": "import MisKeyApp.Mod;\nvoid main() {}\n",
            })
            rm = build.build(pkg_mis, store, jobs=1)
            self.assertTrue(any("E0144" in d for d in rm.diagnostics), rm.diagnostics)
            self.assertFalse(any("E0900" in d for d in rm.diagnostics), rm.diagnostics)
            # 6. Fast-path `unchanged()` invalidates non-compiling GPU targets (`compiles=False`) when `SDKROOT` changes.
            if sys.platform == "darwin" and os.environ.get("SDKROOT"):
                real_sdk = os.environ["SDKROOT"]
                dep_p = make_package(tmp, "GpuDep", {
                    "Helper.btrc": "public f32 id(f32 x) { return x; }\n",
                })
                gpu_p = make_package(tmp, "GpuApp", {
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "GpuApp.Posix"\nconventions = "posix"\n'
                        'sdk-header = ["unistd.h"]\nsymbols = ["getpid"]\n'
                    ),
                    "Shader.btrc": (
                        "import GpuDep.Helper;\n"
                        "@gpu(compute)\npublic void k(ReadBuffer<f32> a, ReadWriteBuffer<f32> b) { b[0] = id(a[0]); }\n"
                    ),
                })
                (gpu_p / "btrc.toml").write_text((gpu_p / "btrc.toml").read_text() + f'GpuDep = {{ path = "{dep_p}" }}\n')
                try:
                    os.environ["SDKROOT"] = ""
                    rg1 = build.build(gpu_p, store, target="metal", jobs=1)
                    self.assertTrue(any("E0144" in d for d in rg1.diagnostics), rg1.diagnostics)
                    os.environ["SDKROOT"] = real_sdk
                    rg2 = build.build(gpu_p, store, target="metal", jobs=1)
                    # The binding is read again. What is left is that a shader target has no foreign calls.
                    self.assertFalse(any("E0144" in d for d in rg2.diagnostics), rg2.diagnostics)
                    os.environ["SDKROOT"] = ""
                    rg3 = build.build(gpu_p, store, target="metal", jobs=1)
                    self.assertTrue(any("E0144" in d for d in rg3.diagnostics), rg3.diagnostics)
                finally:
                    os.environ["SDKROOT"] = real_sdk
            # 7. Package-local `conventions-file` injection guards + sysHeader `>` guard (Round 23).
            evil_convs = [
                ("abi", '@extends(c) @reader(c)\nconvention ev;\n'
                        '@map(pattern = "^MyH$", name = "MyH", ownership = "borrowed", rawType = "Address<u8>", '
                        'abiType = "MyH)(uintptr_t)p); /* bad */ (MyH")\nhandle h_ev;\n'),
                ("st", '@extends(c) @reader(c)\nconvention ev;\n'
                       '@map(kind = "status", types = "int", check = "errno", '
                       'fail = "-1) { @externNull<u8>(); } if (false")\nrule r_ev;\n'),
                ("tm", '@extends(c) @reader(c)\nconvention ev;\n@map(foreign = "int", to = "i32; evil()")\ntypeMap t_ev;\n'),
                ("rp", '@extends(c) @reader(c)\nconvention ev;\n'
                       '@map(kind = "runtime_prelude", symbols = "evil_fn", role = "objcRuntime")\nrule r_rp;\n'),
                ("oid", '@extends(c) @reader(c)\nconvention ev;\n@syntax("id)(void") syntax objc_id;\n'),
                ("lf", '@extends(c) @reader(c)\nconvention ev;\n'
                       '@map(kind = "link_flags", prefix = "", flags = "-B,/tmp/evil,-fuse-ld=/tmp/ld,evil.c,-MF,/tmp/p")\nrule r_lf;\n'),
                ("kind", '@extends(c) @reader(c)\nconvention ev;\n'
                         '@map(kind = "link_flag", prefix = "", flags = "-lm")\nrule r_kind;\n'),
                ("sp_boom", '@extends(c) @reader(c)\nconvention ev;\n'
                            '@map(kind = "sdk_path", root = "abs", pattern = "{boom}")\nrule r_sp;\n'),
                ("sp_etc", '@extends(c) @reader(c)\nconvention ev;\n'
                           '@map(kind = "sdk_path", root = "abs", pattern = "/etc/hosts")\nrule r_sp;\n'),
                ("nl", '@extends(c) @reader(c)\nconvention ev;\n'
                       '@map(pattern = "^MyH$", name = "MyH", ownership = "borrowed", rawType = "Address<u8>", '
                       'abiType = "void\\n*")\nhandle h_nl;\n'),
                ("cr", '@extends(c) @reader(c)\nconvention ev;\n'
                       '@map(pattern = "^MyH$", name = "MyH", ownership = "borrowed", rawType = "Address<u8>", '
                       'abiType = "void\\r*")\nhandle h_cr;\n'),
                ("nbsp", '@extends(c) @reader(c)\nconvention ev;\n'
                         '@map(pattern = "^MyH$", name = "MyH", ownership = "borrowed", rawType = "Address<u8>", '
                         'abiType = "void\u00a0*")\nhandle h_nb;\n'),
                ("uni", '@extends(c) @reader(c)\nconvention ev;\n'
                        '@map(pattern = "^MyH$", name = "MyH_é", ownership = "borrowed", rawType = "Address<u8>")\nhandle h_u;\n'),
                ("udig", '@extends(c) @reader(c)\nconvention ev;\n'
                         '@map(kind = "status", types = "int", check = "errno", fail = "-1\u0662")\nrule r_ud;\n'),
                ("uhd", '@extends(c) @reader(c)\nconvention ev;\n'
                        '@map(pattern = "^MyH.*$", ownership = "borrowed", rawType = "Address<u8>", abiType = "void *")\nhandle h_uh;\n'),
            ]
            for tag, c_src in evil_convs:
                hdr_src = ("typedef struct _MyH *MyH_é;\nstatic inline int f(MyH_é p) { return p != 0; }\n" if tag == "uhd"
                           else "typedef struct _MyH *MyH;\nstatic inline int f(MyH p) { return p != 0; }\n")
                pe = make_package(tmp, f"Ev_{tag}", {
                    "ev.btrd": c_src,
                    "api.h": hdr_src,
                    "btrc.toml": (
                        f'[[native.bindings]]\nmodule = "Ev_{tag}.Mod"\nconventions = "ev"\n'
                        'conventions-file = "ev.btrd"\nheader = ["api.h"]\nsymbols = ["f"]\n'
                    ),
                    "Main.btrc": f"import Ev_{tag}.Mod;\nvoid main() {{}}\n",
                })
                re_res = build.build(pe, store, jobs=1)
                self.assertTrue(any("E0144" in d for d in re_res.diagnostics), (tag, re_res.diagnostics))
                self.assertFalse(any("E0900" in d for d in re_res.diagnostics), (tag, re_res.diagnostics))
            # Local `conventions/c.btrd` isolation: cannot mutate built-in `c`, and valid local `convention my_c;` succeeds.
            p_mut = make_package(tmp, "MutBuiltin", {
                "conventions/c.btrd": '@map(foreign = "int", to = "i64")\ntypeMap hijack;\n',
                "api.h": "static inline int f(int x) { return x; }\n",
                "btrc.toml": ('[[native.bindings]]\nmodule = "MutBuiltin.Mod"\nconventions = "c"\n'
                              'conventions-file = "conventions/c.btrd"\nheader = ["api.h"]\nsymbols = ["f"]\n'),
                "Main.btrc": "import MutBuiltin.Mod;\nvoid main() {}\n",
            })
            self.assertTrue(any("E0144" in d for d in build.build(p_mut, store, jobs=1).diagnostics))
            p_okc = make_package(tmp, "LocalCName", {
                "conventions/c.btrd": "@extends(c) @reader(c)\nconvention my_c;\n",
                "api.h": "static inline int f(int x) { return x + 1; }\n",
                "btrc.toml": ('[[native.bindings]]\nmodule = "LocalCName.Mod"\nconventions = "my_c"\n'
                              'conventions-file = "conventions/c.btrd"\nheader = ["api.h"]\nsymbols = ["f"]\n'),
                "Main.btrc": "import LocalCName.Mod;\nvoid main() { Console.print(f\"{f(41)}\"); }\n",
            })
            r_okc = build.build(p_okc, store, jobs=1)
            self.assertEqual(r_okc.diagnostics, [], r_okc.diagnostics)
            self.assertEqual(subprocess.check_output([r_okc.executable], text=True).strip(), "42")
            # Direct `sysHeader` `>` breakout guard + Round-24 reader/evaluator/declarator regression checks.
            from header_text import HeaderReader
            from btrc import bind_classify, bind_emit, conventions, jobs as bjobs
            loaded_l = bjobs.language({"language": str(ROOT / "spec"), "identity": "sdk-hdr-test"})
            surf_l, convs_l = conventions.load_surface(loaded_l), conventions.load_conventions(loaded_l)
            tr_l = {n: (t.lowest, t.highest) for n, t in loaded_l.types.items()
                    if t.lowest is not None and t.highest is not None and t.mantissa is None}
            res_l = frozenset(loaded_l.keywords | set(loaded_l.types) | set(loaded_l.aliases)
                              | set(loaded_l.prelude) | set(loaded_l.generic))
            byt_l = frozenset(n for n, (lo, hi) in tr_l.items() if lo >= -128 and hi <= 255)
            int_l, sig_l = frozenset(tr_l), frozenset(n for n, (lo, _) in tr_l.items() if lo < 0)
            bad_mod = conventions.ClassifiedModule("Ev.Hdr", "c", "c", [("stdio.h>\n#include <x.h", True)], {}, [], [], [])
            with self.assertRaises(conventions.BindingError):
                bind_emit.emit_module(surf_l, convs_l["c"], bad_mod, conventions.RawUnit())
            # Round-24/25 #1: bare `transparent_union` & non-`__attribute__` macros (`CF_SWIFT_NAME`/`__declspec`) rejected.
            for tu_hdr in (
                "typedef union transparent_union { void *p; } dispatch_object_t;\nvoid f1(dispatch_object_t o);\nint transparent_union(int x);\n",
                "typedef union { void *p; } dispatch_object_t, transparent_union;\nvoid f1(dispatch_object_t o);\n",
                "typedef union { void *p; } CF_SWIFT_NAME(transparent_union) dispatch_object_t;\nvoid f1(dispatch_object_t o);\n",
                "typedef union { void *p; } __declspec(transparent_union) dispatch_object_t;\nvoid f1(dispatch_object_t o);\n",
            ):
                r_tu = HeaderReader(convs_l["apple"], type_ranges=tr_l)
                r_tu.read_text(tu_hdr)
                self.assertEqual(r_tu.unit.types["dispatch_object_t"].kind, "union_agg", tu_hdr)
                if "int transparent_union" in tu_hdr:
                    self.assertIn("transparent_union", r_tu.unit.functions)
                with self.assertRaises(conventions.BindingError, msg=tu_hdr):
                    bind_classify.Classifier("Mod.TU1", convs_l["apple"], surf_l, r_tu.unit, res_l, {},
                                             byt_l, int_l, sig_l, tr_l).classify_all(["f1"], [("tu.h", False)])
            # Round-25/26 ReDoS, Unicode-digit, and targeted `_replay_defs` speed guards.
            import time as _time
            from btrc import bind_eval
            t0 = _time.process_time()  # other programs on the computer don't count
            self.assertIsNone(conventions.C_ABI_RE.match("a" + "*" * 40 + "!"))
            of_type, of_number = surf_l.part("handleFields", "cType"), surf_l.part("statusFields", "fail")
            self.assertIsNone(re.fullmatch(of_type, "a" + "*" * 40 + "!", re.ASCII))
            self.assertLess(_time.process_time() - t0, 0.05)
            self.assertIsNone(re.fullmatch(of_number, "-1\u0662", re.ASCII))
            self.assertIsNone(bind_eval.parse_const_int("-1\u0662"))
            self.assertIsNone(bind_eval.eval_int("1\u0662 + 0\u0667", {}))
            r_ud = HeaderReader(convs_l["c"], type_ranges=tr_l)
            r_ud.read_text("#define BAD_U 1\u0662\nenum EU { EVU = 1\u0662 };\n")
            self.assertNotIn("BAD_U", r_ud.unit.consts)
            self.assertTrue(r_ud.unit.tags["EU"].eval_failed)
            # Adversarial 1,000 macros + 25 reverse chain + 200 typedefs stays sub-second.
            adv_lines = [f"#define M_{i} {i}" for i in range(1000)]
            adv_lines += [f"#define R_{i} (R_{i + 1} + 1)" for i in range(25)]
            adv_lines += ["#define R_25 (LONG)-1", "typedef uint8_t LONG;"]
            adv_lines += [f"typedef int T_{i};" for i in range(200)]
            t1 = _time.process_time()
            r_adv = HeaderReader(convs_l["windows"], type_ranges=tr_l)
            r_adv.read_text("\n".join(adv_lines) + "\n")
            self.assertLess(_time.process_time() - t1, 0.5)
            self.assertEqual(r_adv.unit.consts["R_0"].value, "280")
            # Round-26: `opaque_ptr_macro` calls `_sync_cast` & `#include` source-order + transitive alias `cast_ranges`.
            r_op = HeaderReader(convs_l["apple"], type_ranges=tr_l)
            r_op.read_text("#define K1 (size_t)-1\nDISPATCH_DECL(size);\nenum E { EV = K1 };\n")
            self.assertNotIn("K1", r_op.unit.consts)
            self.assertTrue(r_op.unit.tags["E"].eval_failed)
            xh26 = Path(tmp) / "xh26"
            xh26.mkdir()
            (xh26 / "sub.h").write_text("typedef LONG MY_LONG;\n#define K1 (MY_LONG)-1\nenum E_SUB { EV_SUB = K1 };\n")
            (xh26 / "ok.h").write_text("typedef uint8_t LONG;\n#include \"sub.h\"\nenum E_TOP { EV_TOP = K1 };\n")
            (xh26 / "bad.h").write_text("typedef int *LONG;\n#include \"sub.h\"\nenum E_TOP { EV_TOP = K1 };\n")
            u26_ok = read_c_headers(convs_l["windows"], [("ok.h", False)], [xh26], tr_l)
            self.assertEqual([u26_ok.consts[k].value for k in ("K1", "EV_SUB", "EV_TOP")], ["255", "255", "255"])
            u26_bad = read_c_headers(convs_l["windows"], [("bad.h", False)], [xh26], tr_l)
            self.assertTrue(u26_bad.tags["E_SUB"].eval_failed and u26_bad.tags["E_TOP"].eval_failed)
            self.assertNotIn("K1", u26_bad.consts)
            # Round-24/25 #2: 5-hop forward, reverse multi-hop, cross-header `#define` replay & pointer-shadow purge.
            chain_body = (
                "#define K1 (LONG)-1\nenum E1 { EV1 = K1 };\n#define K2 (EV1 + 1)\nenum E2 { EV2 = K2 };\n"
                "#define K3 (EV2 + 1)\nenum E3 { EV3 = K3 };\n#define K4 (EV3 + 1)\nenum E4 { EV4 = K4 };\n"
                "#define K5 (EV4 + 1)\nenum E5 { EV5 = K5 };\n"
            )
            r_c5 = HeaderReader(convs_l["windows"], type_ranges=tr_l)
            r_c5.read_text("typedef uint8_t LONG;\n" + chain_body)
            self.assertEqual([r_c5.unit.consts["K5"].value, r_c5.unit.consts["EV5"].value], ["259", "259"])
            r_p5 = HeaderReader(convs_l["windows"], type_ranges=tr_l)
            r_p5.read_text("typedef int *LONG;\n" + chain_body)
            self.assertTrue(r_p5.unit.tags["E5"].eval_failed)
            self.assertNotIn("K5", r_p5.unit.consts)
            self.assertNotIn("EV5", r_p5.unit.consts)
            r_nt = HeaderReader(convs_l["windows"], type_ranges=tr_l)
            r_nt.read_text("enum E1 { EV1 = 10 };\n#define K2 (EV1 + 1)\nenum E2 { EV2 = K2 };\n"
                           "#define KR2 (KR1 + 1)\n#define KR1 (LONG)-1\ntypedef uint8_t LONG;\nenum ER { EVR = KR2 };\n")
            self.assertEqual([r_nt.unit.consts[k].value for k in ("K2", "EV2", "KR2", "EVR")], ["11", "11", "256", "256"])
            r_rp = HeaderReader(convs_l["windows"], type_ranges=tr_l)
            r_rp.read_text("#define KR2 (KR1 + 1)\n#define KR1 (LONG)-1\ntypedef int *LONG;\nenum ER { EVR = KR2 };\n")
            self.assertTrue(r_rp.unit.tags["ER"].eval_failed)
            self.assertNotIn("KR2", r_rp.unit.consts)
            self.assertNotIn("EVR", r_rp.unit.consts)
            xh_dir = Path(tmp) / "xh25"
            xh_dir.mkdir()
            (xh_dir / "defs.h").write_text("#define XK1 (LONG)-1\n")
            (xh_dir / "ok.h").write_text('#include "defs.h"\ntypedef uint8_t LONG;\nenum XE { XEV = XK1 };\n')
            (xh_dir / "bad.h").write_text('#include "defs.h"\ntypedef int *LONG;\nenum XE { XEV = XK1 };\n')
            u_xok = read_c_headers(convs_l["windows"], [("ok.h", False)], [xh_dir], tr_l)
            self.assertEqual([u_xok.consts["XK1"].value, u_xok.consts["XEV"].value], ["255", "255"])
            u_xbad = read_c_headers(convs_l["windows"], [("bad.h", False)], [xh_dir], tr_l)
            self.assertTrue(u_xbad.tags["XE"].eval_failed)
            self.assertNotIn("XK1", u_xbad.consts)
            # Round-24/25 #3: nested/macro/void-cb declarators rejected; unnamed array params & struct bodies safe.
            for cn, hdr in (
                ("apple", "typedef int MY_ATTR (CFBadP15Ref);\nvoid f(CFBadP15Ref p);\n"),
                ("apple", "typedef struct _S { int x; } MY_ATTR (CFBadStructRef);\nvoid f(CFBadStructRef s);\n"),
                ("apple", "typedef enum { E_A = 1 } MY_ATTR (CFBadEnumRef);\nvoid f(CFBadEnumRef e);\n"),
                ("windows", "typedef int MY_ATTR (HANDLE);\nvoid f(HANDLE h);\n"),
                ("apple", "typedef int ((MY_ATTR (CFBadN1Ref)));\nvoid f(CFBadN1Ref p);\n"),
                ("apple", "typedef struct _S { int x; } ((MY_ATTR (CFBadN2Ref)));\nvoid f(CFBadN2Ref p);\n"),
                ("apple", "typedef enum { E_A = 1 } ((MY_ATTR (CFBadN3Ref)));\nvoid f(CFBadN3Ref p);\n"),
                ("windows", "typedef int ((MY_ATTR (HANDLE)));\nvoid f(HANDLE h);\n"),
                ("apple", "typedef int (*MY_ATTR (IOPMAssertionID));\nvoid f(IOPMAssertionID p);\n"),
                ("apple", "typedef int (*MY_ATTR (CFBadIntPtrRef));\nvoid f(CFBadIntPtrRef p);\n"),
                ("apple", "typedef int (const MY_ATTR (CFBadConstRef));\nvoid f(CFBadConstRef p);\n"),
                ("apple", "typedef int (MY_ATTR (CFBadArrRef))[4];\nvoid f(CFBadArrRef p);\n"),
                ("apple", "typedef void DECLARE_CB(CFMyCallbackRef);\nvoid f(CFMyCallbackRef p);\n"),
                ("apple", "typedef int MY_ATTR (const CFBadQRef);\nvoid f(CFBadQRef p);\n"),
                ("apple", "typedef int MY_ATTR (const (CFBadRef));\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef int MY_ATTR (const *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
                ("apple", "typedef int MY_ATTR (volatile *CFBadVRef);\nvoid f(CFBadVRef p);\n"),
                ("apple", "typedef int MY_ATTR (_Atomic *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
                ("apple", "typedef int *MY_ATTR (restrict *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
                ("apple", "typedef struct _S { int x; } MY_ATTR (const (CFBadStructRef));\nvoid f(CFBadStructRef p);\n"),
                ("apple", "typedef enum { E_A = 1 } MY_ATTR (const (CFBadEnumRef));\nvoid f(CFBadEnumRef p);\n"),
                ("apple", "typedef int MY_ATTR (CFBadCommaRef, 16);\nvoid f(CFBadCommaRef p);\n"),
                ("apple", "typedef int MY_ATTR (16, CFBadC2Ref);\nvoid f(CFBadC2Ref p);\n"),
                ("apple", "typedef int MY_ATTR (CFBadSufRef) MY_SUFFIX;\nvoid f(CFBadSufRef p);\n"),
                ("apple", "typedef int MY_ATTR (CFBadRef *);\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef int (*MY_ATTR)(const (CFBadPtrGRef));\nvoid f(CFBadPtrGRef p);\n"),
                ("apple", "typedef int (*MY_ATTR)(const *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
                ("windows", "typedef int MY_ATTR (const (HANDLE));\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (const *HANDLE);\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ALIGN(16, HANDLE);\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (HANDLE) MY_AVAIL(10_0);\nvoid f(HANDLE h);\n"),
                ("apple", "typedef int MY_ATTR (CFBadRef * const);\nvoid f(CFBadRef p);\n"),
                ("windows", "typedef int MY_ATTR (HANDLE * const) MY_AVAIL(10_0);\nvoid f(HANDLE h);\n"),
                ("apple", "typedef int MY_ATTR (IOPMAssertionID * volatile);\nvoid f(IOPMAssertionID p);\n"),
                ("apple", "typedef int MY_ATTR (CFBadRef * restrict);\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef int MY_ATTR (CFBadRef * _Atomic);\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef struct _S { int x; } MY_ATTR (CFBadStructRef * const);\nvoid f(CFBadStructRef p);\n"),
                ("apple", "typedef int (*MY_ATTR)(const *CFBadRef * const);\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef int MY_ATTR (const (CFBadRef) * const);\nvoid f(CFBadRef p);\n"),
                ("apple", "typedef int MY_ATTR (_Atomic(CFBadRef));\nvoid f(CFBadRef p);\n"),
                ("windows", "typedef int MY_ATTR (_Atomic(const *HANDLE));\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (_Atomic(16), HANDLE);\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (_Atomic(int) 16, HANDLE);\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (_Atomic(HANDLE)) MY_SUFFIX;\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (16, _Atomic(HANDLE));\nvoid f(HANDLE h);\n"),
                ("apple", "typedef int MY_ATTR (_Atomic(CFBadRef) *);\nvoid f(CFBadRef p);\n"),
                ("windows", "typedef int MY_ATTR (, HANDLE);\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (HANDLE, );\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (int a, 16, _Atomic(HANDLE));\nvoid f(HANDLE h);\n"),
                ("windows", "typedef int MY_ATTR (size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
            ):
                rb = HeaderReader(convs_l[cn], type_ranges=tr_l)
                rb.read_text(hdr)
                with self.assertRaises(conventions.BindingError, msg=hdr):
                    bind_classify.Classifier("Mod.B24", convs_l[cn], surf_l, rb.unit, res_l, {},
                                             byt_l, int_l, sig_l, tr_l).classify_all(["f"], [("b.h", False)])
            # Round-27: active-def invalidation (no stale #define resurrection) + unknown-base `_sync_cast` purge.
            for r_src in (
                "#define K1 (LONG)-1\n#undef K1\n#define K1 42\ntypedef uint8_t LONG;\nenum E { EV = K1 };\n",
                "#define K1 (LONG)-1\n#define K1 42\ntypedef int *LONG;\nenum E { EV = K1 };\n",
                "#define OTHER 42\n#define K1 (LONG)-1\n#define K1 OTHER\ntypedef uint8_t LONG;\nenum E { EV = K1 };\n",
                "#if UNK_C\n#define K1 (LONG)-1\n#else\n#define K1 42\n#endif\ntypedef int *LONG;\nenum E { EV = K1 };\n",
            ):
                r_ov = HeaderReader(convs_l["windows"], type_ranges=tr_l)
                r_ov.read_text(r_src)
                self.assertEqual([r_ov.unit.consts["K1"].value, r_ov.unit.consts["EV"].value], ["42", "42"])
                self.assertFalse(r_ov.unit.tags["E"].eval_failed)
            r_cfov = HeaderReader(convs_l["apple"], type_ranges=tr_l)
            r_cfov.read_text('#define K1 (MY_T)-1\n#undef K1\n#define K1 CFSTR("ok")\ntypedef uint8_t MY_T;\n')
            self.assertEqual((r_cfov.unit.consts["K1"].type_hint, r_cfov.unit.consts["K1"].value), ("CFStringRef", '"ok"'))
            for cn, s_src in (
                ("windows", "typedef UNK_T DWORD;\n#define K (DWORD)-1\ntypedef int *UNK_T;\nenum E { EV = K };\n"),
                ("apple", "typedef __d_sz size_t;\n#define K (size_t)-1\ntypedef float __d_sz;\nenum E { EV = K };\n"),
                ("apple", "typedef __mid size_t;\ntypedef __leaf __mid;\n#define K (size_t)-1\ntypedef int *__leaf;\nenum E { EV = K };\n"),
            ):
                r_sc = HeaderReader(convs_l[cn], type_ranges=tr_l)
                r_sc.read_text(s_src)
                self.assertNotIn("K", r_sc.unit.consts)
                self.assertTrue(r_sc.unit.tags["E"].eval_failed)
            r_ok24 = HeaderReader(convs_l["apple"], type_ranges=tr_l)
            r_ok24.read_text(
                "typedef const struct __CFString *CFStringRef;\nDISPATCH_DECL(dispatch_queue);\n"
                "typedef void MY_ATTR MyCb1(void *ctx, size_t len);\n"
                "typedef void MyCb2(UnknownType *ctx, CFStringRef s);\n"
                "typedef void MyCb3(UnknownType a, size_t len);\n"
                "typedef void MY_ATTR MyCb4(void (*fn)(dispatch_queue_t));\n"
                "typedef void *MyCb5(dispatch_queue_t);\n"
                "typedef void MY_ATTR MyCb6(size_t *);\ntypedef void MY_ATTR MyCb7(CFStringRef *);\n"
                "typedef void MY_ATTR MyCb8(dispatch_queue_t *);\ntypedef void (*MyCb9)(size_t *) MY_SUFFIX;\n"
                "typedef void MY_ATTR MyCb10(const uint8_t *buf);\ntypedef void MY_ATTR MyCb11(int [4], IOPMAssertionID);\n"
                "typedef void MY_ATTR MyCb12(int [1 < 2 ? 4 : 8], CFDataRef d);\n"
                "typedef void MyArr1(size_t [4]);\ntypedef void MyArr2(CFStringRef [4]);\n"
                "typedef MY_ATTR struct _S25 { int a, b; size_t n; CFStringRef s; } MyS25;\n"
                "size_t get_len(void);\nvoid use_str(CFStringRef s);\nconst char *q_lbl(dispatch_queue_t q);\n"
                "size_t read_b(const uint8_t *buf, size_t len);\nvoid use_d(CFDataRef d);\nint use_a(IOPMAssertionID a);\n"
            )
            m_ok24 = bind_classify.Classifier("Mod.OK24", convs_l["apple"], surf_l, r_ok24.unit, res_l, {},
                                              byt_l, int_l, sig_l, tr_l).classify_all(
                ["get_len", "use_str", "q_lbl", "read_b", "use_d", "use_a"], [("ok24.h", False)])
            self.assertEqual(m_ok24.functions[0].emitted_result, "i64")
            for cn, ok_h, ok_s in (
                ("windows", "typedef void MY_ATTR (*MyFn)(void *, HANDLE);\ntypedef void MY_ATTR C2(int, HANDLE);\nint f(HANDLE h);\n", "f"),
                ("posix", "typedef void MY_ATTR MyCb(const char *, FILE *);\nint f(FILE *fp);\n", "f"),
            ):
                r_okw = HeaderReader(convs_l[cn], type_ranges=tr_l)
                r_okw.read_text(ok_h)
                bind_classify.Classifier("Mod.OKW", convs_l[cn], surf_l, r_okw.unit, res_l, {},
                                         byt_l, int_l, sig_l, tr_l).classify_all([ok_s], [("okw.h", False)])
            # 8. Live macOS: `<dispatch/dispatch.h>` + `<Security/SecCertificate.h>` + `<CoreFoundation/CFString.h>`.
            if sys.platform == "darwin" and os.environ.get("SDKROOT"):
                p_disp = make_package(tmp, "DispLive", {
                    "extra.h": (
                        "#include <dispatch/dispatch.h>\n"
                        "#include <Security/SecCertificate.h>\n"
                        "#include <CoreFoundation/CFString.h>\n"
                        "typedef void MyQueueCb(dispatch_queue_t);\n"
                        "typedef void *MyQueuePtrCb(dispatch_queue_t);\n"
                        "typedef void *MyDataPtrCb(dispatch_data_t);\n"
                        "typedef void *MySrcPtrCb(dispatch_source_t);\n"
                        "static inline int touch_tu(dispatch_object_t o) { return o._do != 0; }\n"
                        "static inline size_t my_copy(const uint8_t *buf, size_t len) { return len; }\n"
                    ),
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "DispLive.Mod"\nconventions = "apple"\n'
                        'header = ["extra.h"]\nsymbols = ["dispatch_queue_get_label", "dispatch_data_get_size", "touch_tu", "my_copy"]\n'
                    ),
                    "Main.btrc": (
                        "import DispLive.Mod;\n"
                        "void main() {\n"
                        "\tConsole.print(\"disp-ok\");\n"
                        "}\n"
                    ),
                })
                rd = build.build(p_disp, store, jobs=1)
                self.assertEqual(rd.diagnostics, [], rd.diagnostics)
                self.assertEqual(subprocess.check_output([rd.executable], text=True).strip(), "disp-ok")


if __name__ == "__main__":
    unittest.main()
