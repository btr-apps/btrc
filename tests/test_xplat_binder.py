"""End-to-end tests for Cross-Platform Binder Primitives:
1. Pillar 3.1 lazy transitive `[[native.bindings]]` (+ incremental header rebuilds + eager module-name check)
2. `sdk-jar` under `$SDKROOT` (+ traversal/symlink escape rejection + SDKROOT cache invalidation)
3. Android `JNI_OnLoad`/`JNI_OnUnload` + atomic `JavaVM *` + `pthread_key_t` thread-exit detach (live C11+pthread)
4. Zero-alloc `@realtime` value `struct` views (`ForeignReadView`, `ForeignWriteView`, `{Rec}View`) & handle `memory`
5. Expanded `[[native.bindings.records]]`: indexed paths, `byteSize()`, `view`, `array`, 6 new pointer/handle fields
6. Expanded `[[native.bindings.com-calls]]`: all param roles, `result-handle`/`result-view`, `realtime` null guard
7. C-FFI upgrades: named C `enum`, callback `view`/`handle`, `realtime`/`view:` overrides, `callback_ctx:`,
   `in_array`, non-adjacent `buffer:`/`[nullable_]inout_buffer:`, `emit_cb_call` nullable handle, `btrc.lock` E0145.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from tests.test_binding_readers import build_synthetic_classfile  # noqa: E402

LANGUAGE, CORE = ROOT / "spec", ROOT / "stdlib" / "Core"


def _make_pkg(tmp: Path, name: str, files: dict[str, str], deps: list[tuple[str, Path]] = ()) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    dep_lines = [f'@path("{os.path.relpath(CORE.resolve(), pkg)}") dependency Library.Core;']
    for dname, dpath in deps:
        dep_lines.append(f'@path("{os.path.relpath(dpath.resolve(), pkg)}") dependency {dname};')
    (pkg / "package.btrd").write_text(f"package {name};\n" + "\n".join(dep_lines) + "\n")
    for rel, text in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return pkg


def _run_pkg(pkg: Path, store: Path, target: str = "") -> tuple[build.Result, str]:
    kw = {"target": target} if target else {}
    res = build.build(pkg, store, language=LANGUAGE, **kw)
    out = ""
    if not res.diagnostics and res.executable is not None:
        proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"executable failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
        out = proc.stdout
    return res, out


def _has_diag(res: build.Result, code: str, substr: str = "") -> bool:
    return any(code in str(d) and substr in str(d) for d in res.diagnostics)


class XplatBinderTests(unittest.TestCase):
    def test_lazy_transitive_bindings(self):
        """Pillar 3.1: unused broken dep skipped, used dep compiled+rebuilt, invalid dep module caught eagerly."""
        with tempfile.TemporaryDirectory(prefix="btrc-lazy-") as td:
            tmp, store = Path(td), Path(td) / "store"
            dep_hdr = (
                "#include <stdint.h>\n"
                "static inline int32_t dep_add(int32_t a, int32_t b) { return a + b; }\n"
            )
            dep_toml = (
                '[[native.bindings]]\n'
                'module = "DepLib.UnusedBroken"\n'
                'conventions = "c"\n'
                'header = ["does_not_exist_anywhere.h"]\n'
                'symbols = ["missing_fn"]\n\n'
                '[[native.bindings]]\n'
                'module = "DepLib.UsedOk"\n'
                'conventions = "c"\n'
                'header = ["dep_ok.h"]\n'
                'symbols = ["dep_add"]\n'
            )
            dep = _make_pkg(tmp, "DepLib", {"dep_ok.h": dep_hdr, "btrc.toml": dep_toml})
            app = _make_pkg(tmp, "App", {
                "Main.btrc": (
                    "import DepLib.UsedOk;\n"
                    "void main() {\n"
                    '\tConsole.print(f"{dep_add(19, 23)}");\n'
                    "}\n"
                ),
            }, deps=[("DepLib", dep)])

            # 1. Unused broken dependency binding is never evaluated; used binding builds & runs.
            res, out = _run_pkg(app, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "42")
            gen_files = list((app / "build").rglob("*.btrc"))
            self.assertTrue(any("DepLib.UsedOk" in str(p) for p in gen_files))
            self.assertFalse(any("DepLib.UnusedBroken" in str(p) for p in gen_files))

            # 2. Incremental header edit in lazy dependency triggers rebuild via live `"bind entry"` tracking.
            (dep / "dep_ok.h").write_text(
                "#include <stdint.h>\n"
                "static inline int32_t dep_add(int32_t a, int32_t b) { return a + b + 100; }\n"
            )
            res2, out2 = _run_pkg(app, store)
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            self.assertEqual(out2.strip(), "142")

            # 3. Importing the broken lazy dependency surfaces E0144 via missing_diagnostics.
            (app / "Main.btrc").write_text(
                "import DepLib.UnusedBroken;\n"
                "void main() {\n"
                '\tConsole.print("x");\n'
                "}\n"
            )
            res3, _ = _run_pkg(app, store)
            self.assertTrue(_has_diag(res3, "E0144", "does_not_exist_anywhere.h"), res3.diagnostics)

            # 4. Invalid module name on an UNUSED dependency binding is rejected eagerly.
            (app / "Main.btrc").write_text("import DepLib.UsedOk;\nvoid main() {\n\tConsole.print(f\"{dep_add(1, 2)}\");\n}\n")
            (dep / "btrc.toml").write_text(
                dep_toml + '\n[[native.bindings]]\nmodule = "DepLib..Bad"\nconventions = "c"\n'
                'header = ["dep_ok.h"]\nsymbols = ["dep_add"]\n'
            )
            res4, _ = _run_pkg(app, store)
            self.assertTrue(_has_diag(res4, "E0144", "invalid binding module name"), res4.diagnostics)

    def test_sdk_jar_android_and_traversal_rejections(self):
        """Addendum #1: `sdk-jar` resolves under `$SDKROOT`, tracks `$SDKROOT`, rejects escapes/unset/C."""
        old_sdk = os.environ.get("SDKROOT")
        try:
            with tempfile.TemporaryDirectory(prefix="btrc-sdkjar-") as td:
                tmp, store = Path(td), Path(td) / "store"
                sdk1 = tmp / "sdk1"
                jar_p = sdk1 / "platforms" / "android-34" / "android.jar"
                jar_p.parent.mkdir(parents=True)
                with zipfile.ZipFile(jar_p, "w") as zf:
                    zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())

                os.environ["SDKROOT"] = str(sdk1)
                pkg = _make_pkg(tmp, "JarApp", {
                    "btrc.toml": (
                        '[[native.bindings]]\n'
                        'module = "JarApp.Power"\n'
                        'conventions = "android"\n'
                        'sdk-jar = ["platforms/android-34/android.jar"]\n'
                        'symbols = ["PowerManager.PARTIAL_WAKE_LOCK", "PowerManager.newWakeLock"]\n'
                    ),
                    "Main.btrc": (
                        "import JarApp.Power;\n"
                        "void main() {\n"
                        '\tConsole.print(f"{PARTIAL_WAKE_LOCK()}");\n'
                        "}\n"
                    ),
                })
                res = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertEqual(res.diagnostics, [], res.diagnostics)

                # Changing SDKROOT to an empty directory invalidates cache and fails with E0144.
                sdk2 = tmp / "sdk2"
                sdk2.mkdir()
                os.environ["SDKROOT"] = str(sdk2)
                res_miss = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertTrue(_has_diag(res_miss, "E0144", "cannot locate sdk-jar"), res_miss.diagnostics)

                # Symlink inside SDKROOT pointing outside SDKROOT is rejected.
                outside = tmp / "outside.jar"
                shutil.copyfile(jar_p, outside)
                sym_jar = sdk2 / "evil.jar"
                sym_jar.symlink_to(outside)
                for bad_rel, expect in (
                    ("../outside.jar", "escapes SDKROOT"),
                    (str(outside), "escapes SDKROOT"),
                    ("evil.jar", "escapes SDKROOT"),
                ):
                    (pkg / "btrc.toml").write_text(
                        f'[[native.bindings]]\nmodule = "JarApp.Power"\nconventions = "android"\n'
                        f'sdk-jar = ["{bad_rel}"]\nsymbols = ["PowerManager.PARTIAL_WAKE_LOCK"]\n'
                    )
                    r_bad = build.build(pkg, store, language=LANGUAGE, target="android")
                    self.assertTrue(_has_diag(r_bad, "E0144", expect), f"{bad_rel}: {r_bad.diagnostics}")

                # Unset SDKROOT fails cleanly.
                os.environ.pop("SDKROOT", None)
                (pkg / "btrc.toml").write_text(
                    '[[native.bindings]]\nmodule = "JarApp.Power"\nconventions = "android"\n'
                    'sdk-jar = ["platforms/android-34/android.jar"]\nsymbols = ["PowerManager.PARTIAL_WAKE_LOCK"]\n'
                )
                r_unset = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertTrue(_has_diag(r_unset, "E0144", "SDKROOT unset"), r_unset.diagnostics)

                # `sdk-jar` rejected on C convention.
                os.environ["SDKROOT"] = str(sdk1)
                (pkg / "btrc.toml").write_text(
                    '[[native.bindings]]\nmodule = "JarApp.Power"\nconventions = "c"\n'
                    'sdk-jar = ["platforms/android-34/android.jar"]\nsymbols = []\n'
                )
                r_c = build.build(pkg, store, language=LANGUAGE)
                self.assertTrue(_has_diag(r_c, "E0144", "not valid for 'c'"), r_c.diagnostics)
        finally:
            if old_sdk is None:
                os.environ.pop("SDKROOT", None)
            else:
                os.environ["SDKROOT"] = old_sdk

    def test_android_jni_onload_onunload_and_thread_detach(self):
        """Pillar 2: Android runtime emits atomic JNI_OnLoad/JNI_OnUnload + pthread_key detach; live C11 run."""
        cc = shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(cc, "C11 compiler required")
        with tempfile.TemporaryDirectory(prefix="btrc-jni-") as td:
            tmp = Path(td)
            pkg = _make_pkg(tmp, "AndRt", {
                "Main.btrc": "void main() {\n\tConsole.print(\"ok\");\n}\n",
            })
            res = build.build(pkg, tmp / "store", language=LANGUAGE, target="android")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            entry_c = next((Path(p) for p in res.outputs if "JNI_OnLoad" in Path(p).read_text()), None)
            self.assertIsNotNone(entry_c, f"JNI_OnLoad not found in {res.outputs}")
            ctext = entry_c.read_text()
            for needle in ("_Atomic(JavaVM *) btrc__jni_vm__", "pthread_key_create", "pthread_once",
                           "btrc__jni_detach__", "btrc__jni_env_impl__", "JNI_OnLoad", "JNI_OnUnload"):
                self.assertIn(needle, ctext)

            # Live ISO C11 -pedantic-errors compile & run exercising attach, auto-detach, and unload guard.
            inc = tmp / "mock_inc"
            inc.mkdir()
            (inc / "jni.h").write_text(
                "#ifndef MOCK_JNI_H\n#define MOCK_JNI_H\n#include <stdint.h>\n"
                "#define JNIEXPORT\n#define JNICALL\n"
                "#define JNI_OK 0\n#define JNI_EDETACHED (-2)\n#define JNI_VERSION_1_6 0x00010006\n"
                "typedef int32_t jint;\n"
                "typedef const struct JNINativeInterface_ *JNIEnv;\n"
                "typedef const struct JNIInvokeInterface_ *JavaVM;\n"
                "struct JNINativeInterface_ { int dummy; };\n"
                "struct JNIInvokeInterface_ {\n"
                "    jint (*AttachCurrentThread)(JavaVM *, JNIEnv **, void *);\n"
                "    jint (*DetachCurrentThread)(JavaVM *);\n"
                "    jint (*GetEnv)(JavaVM *, void **, jint);\n"
                "};\n#endif\n"
            )
            driver = tmp / "driver.c"
            driver.write_text(
                "#include <jni.h>\n#include <pthread.h>\n#include <stdatomic.h>\n#include <stdio.h>\n"
                "extern JNIEnv *btrc__jni_env_impl__(void);\n"
                "extern JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM *vm, void *reserved);\n"
                "extern JNIEXPORT void JNICALL JNI_OnUnload(JavaVM *vm, void *reserved);\n"
                "static _Atomic int g_attaches = 0, g_detaches = 0;\n"
                "static _Atomic int g_t2_attached = 0, g_unloaded = 0;\n"
                "static const struct JNINativeInterface_ g_env_tbl = { 1 };\n"
                "static JNIEnv g_env = &g_env_tbl;\n"
                "static jint m_get_env(JavaVM *v, void **out, jint ver) {\n"
                "    (void)v; (void)ver; *out = NULL; return JNI_EDETACHED;\n"
                "}\n"
                "static jint m_attach(JavaVM *v, JNIEnv **out, void *a) {\n"
                "    (void)v; (void)a; atomic_fetch_add(&g_attaches, 1); *out = &g_env; return JNI_OK;\n"
                "}\n"
                "static jint m_detach(JavaVM *v) {\n"
                "    (void)v; atomic_fetch_add(&g_detaches, 1); return JNI_OK;\n"
                "}\n"
                "static const struct JNIInvokeInterface_ g_vm_tbl = { m_attach, m_detach, m_get_env };\n"
                "static JavaVM g_vm = &g_vm_tbl;\n"
                "static void *worker1(void *arg) {\n"
                "    (void)arg;\n"
                "    JNIEnv *e = btrc__jni_env_impl__();\n"
                "    return (e == &g_env) ? (void *)1 : NULL;\n"
                "}\n"
                "static void *worker2(void *arg) {\n"
                "    (void)arg;\n"
                "    JNIEnv *e = btrc__jni_env_impl__();\n"
                "    atomic_store(&g_t2_attached, e == &g_env ? 1 : -1);\n"
                "    while (!atomic_load(&g_unloaded)) {}\n"
                "    return (void *)1;\n"
                "}\n"
                "int main(void) {\n"
                "    if (btrc__jni_env_impl__() != NULL) return 10;\n"
                "    if (JNI_OnLoad(&g_vm, NULL) != JNI_VERSION_1_6) return 11;\n"
                "    pthread_t t1, t2; void *r1 = NULL, *r2 = NULL;\n"
                "    if (pthread_create(&t1, NULL, worker1, NULL) != 0) return 12;\n"
                "    pthread_join(t1, &r1);\n"
                "    if (r1 == NULL || atomic_load(&g_attaches) != 1 || atomic_load(&g_detaches) != 1) return 13;\n"
                "    if (pthread_create(&t2, NULL, worker2, NULL) != 0) return 14;\n"
                "    while (atomic_load(&g_t2_attached) == 0) {}\n"
                "    if (atomic_load(&g_t2_attached) != 1) return 15;\n"
                "    JNI_OnUnload(&g_vm, NULL);\n"
                "    atomic_store(&g_unloaded, 1);\n"
                "    pthread_join(t2, &r2);\n"
                "    if (atomic_load(&g_attaches) != 2 || atomic_load(&g_detaches) != 1) return 16;\n"
                "    if (btrc__jni_env_impl__() != NULL) return 17;\n"
                "    puts(\"jni-ok\");\n"
                "    return 0;\n"
                "}\n"
            )
            # Extract the Android JNI block from generated entry C into a standalone TU so it links cleanly on host.
            idx = ctext.index("static _Atomic(JavaVM *) btrc__jni_vm__")
            end = ctext.index("#endif", idx)
            jni_tu = tmp / "jni_rt.c"
            jni_tu.write_text(
                "#include <jni.h>\n#include <pthread.h>\n#include <stdatomic.h>\n#include <stddef.h>\n"
                + ctext[idx:end] + "\n"
            )
            exe = tmp / "jni_test"
            cp = subprocess.run(
                [cc, "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-D__ANDROID__",
                 "-I", str(inc), str(jni_tu), str(driver), "-pthread", "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, f"rc={run.returncode} out={run.stdout} err={run.stderr}")
            self.assertEqual(run.stdout.strip(), "jni-ok")

    def test_realtime_views_and_handle_memory(self):
        """Pillar 3: unforgeable 8-byte `@realtime` views, handle `memory = readOnly/readWrite`, rejections."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n#include <string.h>\n"
            "typedef struct rw_buf rw_buf_t;\n"
            "typedef struct ro_buf ro_buf_t;\n"
            "struct rw_buf { uint8_t data[64]; };\n"
            "struct ro_buf { uint8_t data[32]; };\n"
            "static inline rw_buf_t *rw_create(void) { return (rw_buf_t *)calloc(1, sizeof(rw_buf_t)); }\n"
            "static inline void rw_destroy(rw_buf_t *b) { free(b); }\n"
            "static inline ro_buf_t *ro_create(void) {\n"
            "    ro_buf_t *b = (ro_buf_t *)calloc(1, sizeof(ro_buf_t));\n"
            "    b->data[0] = 0x2A; b->data[4] = 0x78; b->data[5] = 0x56;\n"
            "    return b;\n"
            "}\n"
            "static inline void ro_destroy(ro_buf_t *b) { free(b); }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention memconv;\n"
            '@map(pattern = "^rw_buf_t\\\\s*\\\\*$", name = "RwBuf", ownership = "unique", '
            'release = "rw_destroy", closes = "true", memory = "readWrite")\n'
            "handle rw_h;\n"
            '@map(pattern = "^ro_buf_t\\\\s*\\\\*$", name = "RoBuf", ownership = "unique", '
            'release = "ro_destroy", closes = "true", memory = "readOnly")\n'
            "handle ro_h;\n"
        )
        toml = (
            '[[native.bindings]]\nmodule = "MemApp.Raw"\nconventions = "memconv"\n'
            'conventions-file = "mem.btrd"\nheader = ["mem.h"]\n'
            'symbols = ["rw_create", "ro_create"]\n'
        )
        main_src = (
            "import MemApp.Raw;\n"
            "@realtime @noThrow i64 rtExercise(ForeignWriteView wv, ForeignReadView rv) {\n"
            "\twv.writeByteAt(0, u8(9));\n"
            "\twv.writeU16At(2, u16(513));\n"
            "\twv.writeI32At(4, i32(-77));\n"
            "\twv.writeU32At(8, u32(1000));\n"
            "\twv.writeI64At(16, i64(-9999));\n"
            "\twv.writeU64At(24, u64(424242));\n"
            "\twv.writeF32At(32, f32(2.5));\n"
            "\twv.writeF64At(40, f64(3.25));\n"
            "\twv.writeByteAt(-4, u8(99));\n"
            "\tForeignReadView ro = wv.asReadOnly();\n"
            "\ti64 ok = 0;\n"
            "\tif (ro.readByteAt(0) == u8(9) && ro.readU16At(2) == u16(513) && ro.readI32At(4) == i32(-77)) {\n"
            "\t\tok += 1;\n"
            "\t}\n"
            "\tif (ro.readU32At(8) == u32(1000) && ro.readI64At(16) == i64(-9999) && ro.readU64At(24) == u64(424242)) {\n"
            "\t\tok += 1;\n"
            "\t}\n"
            "\tif (ro.readF32At(32) == f32(2.5) && ro.readF64At(40) == f64(3.25) && ro.readI32At(-4) == 0) {\n"
            "\t\tok += 1;\n"
            "\t}\n"
            "\tif (rv.readByteAt(0) == u8(42) && !rv.isNull() && rv.rawAddress() != u64(0)) {\n"
            "\t\tok += 1;\n"
            "\t}\n"
            "\treturn ok;\n"
            "}\n"
            "class RwHolder {\n"
            "\tpublic RwBuf buf;\n"
            "\tpublic RwHolder(RwBuf buf) { self.buf = buf; }\n"
            "}\n"
            "void main() {\n"
            "\tRwHolder? hold = null;\n"
            "\ti64 score = 0;\n"
            "\tu8 dst0 = u8(0);\n"
            "\ti64 wsLen = 0; u16 ws0 = u16(0); u16 ws1 = u16(0);\n"
            "\tRwBuf? rw = rw_create();\n"
            "\tRoBuf? ro = null;\n"
            "\ttry {\n"
            "\t\tro = ro_create();\n"
            "\t\tif (rw == null || ro == null) { return; }\n"
            "\t\thold = RwHolder(rw);\n"
            "\t\tForeignWriteView wv = rw.asWriteView();\n"
            "\t\tscore = rtExercise(wv, ro.asReadView());\n"
            "\t\tMemoryRange<u8> src = MemoryRange.allocate<u8>(4);\n"
            "\t\tsrc[0] = u8(65); src[1] = u8(0); src[2] = u8(66); src[3] = u8(0);\n"
            "\t\twv.writeBytesAt(48, src);\n"
            "\t\tMemoryRange<u8> dst = MemoryRange.allocate<u8>(4);\n"
            "\t\twv.copyBytesAt(48, dst);\n"
            "\t\tdst0 = dst[0];\n"
            "\t\tMemoryRange<u16> ws = wv.readWideStringAt(24, 4);\n"
            "\t\twsLen = ws.length; ws0 = ws[0]; ws1 = ws[1];\n"
            "\t} finally {\n"
            "\t\tif (rw != null) { rw.close(); }\n"
            "\t\tif (ro != null) { ro.close(); }\n"
            "\t}\n"
            "\tbool closedSafe = false;\n"
            "\tif (hold != null) {\n"
            "\t\tForeignWriteView closedWv = hold.buf.asWriteView();\n"
            "\t\tclosedWv.writeI32At(0, 123);\n"
            "\t\tclosedSafe = closedWv.isNull() && closedWv.rawAddress() == u64(0) && closedWv.readI32At(0) == 0;\n"
            "\t}\n"
            '\tConsole.print(f"{score}:{dst0}:{wsLen}:{ws0}:{ws1}:{closedSafe}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-views-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "MemApp", {"mem.h": hdr, "mem.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "4:65:2:65:66:true")

            # Verify no @externFromAddr anywhere in generated binding source.
            gen_btrc = next(p for p in (pkg / "build").rglob("MemApp.Raw.btrc"))
            self.assertNotIn("externFromAddr", gen_btrc.read_text())

            # External module cannot forge ForeignReadView.
            (pkg / "Main.btrc").write_text("import MemApp.Raw;\nvoid main() {\n\tForeignReadView v = ForeignReadView();\n}\n")
            r_forge, _ = _run_pkg(pkg, store)
            self.assertTrue(bool(r_forge.diagnostics), "ForeignReadView must be unforgeable")

            # memory on non-pointer scalar handle rejected with E0144.
            (pkg / "Main.btrc").write_text("import MemApp.Raw;\nvoid main() {}\n")
            (pkg / "mem.h").write_text("typedef int32_t fd_h;\nstatic inline fd_h mk_fd(void) { return 3; }\n")
            (pkg / "mem.btrd").write_text(
                '@extends(c) @reader(c)\nconvention memconv;\n'
                '@map(pattern = "^fd_h$", name = "FdH", ownership = "borrowed", rawType = "i32", memory = "readOnly")\n'
                "handle bad_h;\n"
            )
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "MemApp.Raw"\nconventions = "memconv"\n'
                'conventions-file = "mem.btrd"\nheader = ["mem.h"]\nsymbols = ["mk_fd"]\n'
            )
            r_bad_mem, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(r_bad_mem, "E0144", "requires pointer rawType"), r_bad_mem.diagnostics)

            # Invalid memory value `"read"` rejected.
            (pkg / "mem.btrd").write_text(
                '@extends(c) @reader(c)\nconvention memconv;\n'
                '@map(pattern = "^void\\\\s*\\\\*$", name = "PtrH", ownership = "borrowed", memory = "read")\n'
                "handle bad_m;\n"
            )
            r_bad_val, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(r_bad_val, "E0144"), r_bad_val.diagnostics)

    def test_expanded_records_views_arrays_and_pointer_fields(self):
        """Pillar 4: indexed paths, byteSize, view, array (no UAF/RC cycle), all 6 new field kinds + rejections."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n#include <string.h>\n"
            "typedef struct { int32_t id; } borrowed_obj_t;\n"
            "typedef struct { int32_t refs; int32_t val; } rc_obj_t;\n"
            "typedef struct { int32_t tag; } uniq_obj_t;\n"
            "typedef struct { int32_t code; } sub_rec_t;\n"
            "typedef struct { void *mData; uint32_t mByteSize; } audio_buf_t;\n"
            "typedef struct {\n"
            "    audio_buf_t mBuffers[2];\n"
            "    borrowed_obj_t *bobj;\n"
            "    rc_obj_t *rcobj;\n"
            "    uniq_obj_t *u_write;\n"
            "    uniq_obj_t *u_take;\n"
            "    sub_rec_t *sub;\n"
            "    const char *title;\n"
            "    const uint16_t *wtitle;\n"
            "    const void *blob;\n"
            "    uint32_t blob_len;\n"
            "    const void *pin_only;\n"
            "    const char * const *argv;\n"
            "    uint32_t argc;\n"
            "} rich_rec_t;\n"
            "typedef struct { int32_t x; int32_t y; } arr_item_t;\n"
            "typedef struct { const char * const *names; uint32_t count; } borrowed_rec_t;\n"
            "static borrowed_obj_t g_bobj = { 77 };\n"
            "static int32_t g_u_freed = 0;\n"
            "static borrowed_rec_t g_brec = { NULL, 0 };\n"
            "static inline borrowed_obj_t *get_bobj(void) { return &g_bobj; }\n"
            "static inline rc_obj_t *rc_new(int32_t v) {\n"
            "    rc_obj_t *o = (rc_obj_t *)calloc(1, sizeof(rc_obj_t)); o->refs = 1; o->val = v; return o;\n"
            "}\n"
            "static inline void rc_retain(rc_obj_t *o) { if (o) o->refs += 1; }\n"
            "static inline void rc_release(rc_obj_t *o) { if (o && --o->refs == 0) free(o); }\n"
            "static inline int32_t rc_refs(rc_obj_t *o) { return o ? o->refs : -1; }\n"
            "static inline uniq_obj_t *uniq_new(int32_t t) {\n"
            "    uniq_obj_t *o = (uniq_obj_t *)calloc(1, sizeof(uniq_obj_t)); o->tag = t; return o;\n"
            "}\n"
            "static inline void uniq_free(uniq_obj_t *o) { if (o) { g_u_freed += 1; free(o); } }\n"
            "static inline int32_t uniq_tag(uniq_obj_t *o) { return o ? o->tag : -1; }\n"
            "static inline int32_t uniq_freed_count(void) { return g_u_freed; }\n"
            "static inline void seed_rich(rich_rec_t *r, uint8_t *buf, size_t len) {\n"
            "    (void)len;\n"
            "    r->mBuffers[0].mData = buf; r->mBuffers[0].mByteSize = 16; r->mBuffers[1].mByteSize = 32;\n"
            "    r->u_take = uniq_new(91);\n"
            "}\n"
            "static inline int32_t verify_rich(rich_rec_t *r) {\n"
            "    int32_t s = 0;\n"
            "    if (r->title && strcmp(r->title, \"hello\") == 0) s += 1;\n"
            "    if (r->blob && r->blob_len == 3 && ((const uint8_t *)r->blob)[2] == 9) s += 1;\n"
            "    if (r->argc == 2 && r->argv && strcmp(r->argv[0], \"aa\") == 0 && strcmp(r->argv[1], \"bb\") == 0 && r->argv[2] == NULL) s += 1;\n"
            "    if (r->u_write && r->u_write->tag == 55) s += 1;\n"
            "    if (r->sub && r->sub->code == 88) s += 1;\n"
            "    return s;\n"
            "}\n"
            "static inline int64_t expected_item_size(void) { return (int64_t)sizeof(arr_item_t); }\n"
            "static inline int32_t sum_items(const arr_item_t *items, int32_t n) {\n"
            "    int32_t tot = 0; for (int32_t i = 0; i < n; i++) tot += items[i].x * 10 + items[i].y; return tot;\n"
            "}\n"
            "static inline borrowed_rec_t *get_borrowed_rec(void) { return &g_brec; }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention rconv;\n"
            '@map(pattern = "^borrowed_obj_t\\\\s*\\\\*$", name = "Bobj", ownership = "borrowed")\n'
            "handle b_h;\n"
            '@map(pattern = "^rc_obj_t\\\\s*\\\\*$", name = "RcObj", ownership = "rc", '
            'retain = "rc_retain", release = "rc_release")\n'
            "handle rc_h;\n"
            '@map(pattern = "^uniq_obj_t\\\\s*\\\\*$", name = "UniqObj", ownership = "unique", '
            'release = "uniq_free", closes = "true")\n'
            "handle u_h;\n"
        )
        toml = (
            '[[native.bindings]]\nmodule = "RecApp.Raw"\nconventions = "rconv"\n'
            'conventions-file = "rconv.btrd"\nheader = ["rec.h"]\n'
            'symbols = ["get_bobj", "rc_new", "rc_refs", "uniq_new", "uniq_tag", "uniq_freed_count", '
            '"seed_rich", "verify_rich", "expected_item_size", "sum_items", "get_borrowed_rec"]\n\n'
            '[native.bindings.overrides.rc_new]\nresult = "owned"\n\n'
            '[[native.bindings.records]]\nname = "SubRec"\nc-type = "sub_rec_t"\n'
            'fields = [{ name = "code", type = "i32" }]\n\n'
            '[[native.bindings.records]]\nname = "RichRec"\nc-type = "rich_rec_t"\nview = true\ncloses = true\n'
            'fields = [\n'
            '    { name = "mBuffers[0].mData", btrc = "buf0Data", kind = "view", view = "ForeignWriteView" },\n'
            '    { name = "mBuffers[0].mByteSize", btrc = "buf0Size", type = "u32" },\n'
            '    { name = "mBuffers[1].mByteSize", btrc = "buf1Size", type = "u32" },\n'
            '    { name = "bobj", kind = "handle", handle = "Bobj" },\n'
            '    { name = "rcobj", kind = "handle", handle = "RcObj" },\n'
            '    { name = "u_write", btrc = "uWrite", kind = "handle", handle = "UniqObj", write-only = true },\n'
            '    { name = "u_take", btrc = "uTake", kind = "handle", handle = "UniqObj", take = true },\n'
            '    { name = "sub", kind = "handle", handle = "SubRec" },\n'
            '    { name = "title", kind = "cstr_ptr" },\n'
            '    { name = "wtitle", kind = "wstr_ptr", c-type = "const uint16_t *", max-len = 32 },\n'
            '    { name = "blob", kind = "bytes_ptr", len-field = "blob_len", len-c-type = "uint32_t" },\n'
            '    { name = "pin_only", btrc = "pinOnly", kind = "bytes_ptr" },\n'
            '    { name = "argv", kind = "str_array", count-field = "argc", count-c-type = "uint32_t" },\n'
            ']\n\n'
            '[[native.bindings.records]]\nname = "ArrItem"\nc-type = "arr_item_t"\nview = true\narray = true\n'
            'array-handle-pattern = "^const\\\\s+arr_item_t\\\\s*\\\\*$"\n'
            'array-handle-c-type = "const arr_item_t *"\n'
            'fields = [{ name = "x", type = "i32" }, { name = "y", type = "i32" }]\n\n'
            '[[native.bindings.records]]\nname = "BorrowedRec"\nc-type = "borrowed_rec_t"\nalloc = false\n'
            'fields = [{ name = "names", kind = "str_array", count-field = "count", count-c-type = "uint32_t" }]\n'
        )
        main_src = (
            "import RecApp.Raw;\n"
            "@realtime @noThrow i32 rtTouch(RichRecView rv, ArrItemView av) {\n"
            "\tForeignWriteView bv = rv.buf0Data();\n"
            "\tbv.writeByteAt(0, u8(77));\n"
            "\tArrItemView a1 = av.atOffset(1);\n"
            "\tbool negNull = av.atOffset(-1).isNull();\n"
            "\treturn i32(rv.buf0Size()) + i32(rv.buf1Size()) + a1.x() + (negNull ? 1 : 0);\n"
            "}\n"
            "ArrItem makeSurvivingElem() {\n"
            "\tArrItemArray arr = ArrItemArray(3);\n"
            "\tarr.at(0).setX(1); arr.at(0).setY(2);\n"
            "\tarr.at(1).setX(3); arr.at(1).setY(4);\n"
            "\tarr.at(2).setX(5); arr.at(2).setY(6);\n"
            "\treturn arr.at(1);\n"
            "}\n"
            "void main() {\n"
            "\tRichRec r = RichRec();\n"
            "\tUniqObj? uw = null;\n"
            "\tUniqObj? taken1 = null;\n"
            "\ttry {\n"
            "\t\tMemoryRange<u8> rawBuf = MemoryRange.allocate<u8>(16);\n"
            "\t\tseed_rich(r, rawBuf);\n"
            "\t\tBobj? b = get_bobj();\n"
            "\t\tr.setBobj(b);\n"
            "\t\tRcObj? rc = rc_new(5);\n"
            "\t\tr.setRcobj(rc);\n"
            "\t\tRcObj? rc2 = r.rcobj();\n"
            "\t\ti32 refsAfterGet = rc != null ? rc_refs(rc) : -1;\n"
            "\t\tuw = uniq_new(55);\n"
            "\t\tr.setUWrite(uw);\n"
            "\t\ttaken1 = r.takeUTake();\n"
            "\t\tUniqObj? taken2 = r.takeUTake();\n"
            "\t\tbool taken2IsNull = taken2 == null;\n"
            "\t\tif (taken2 != null) { taken2.close(); }\n"
            "\t\ti32 t1Tag = taken1 != null ? uniq_tag(taken1) : -1;\n"
            "\t\tSubRec sub = SubRec(); sub.setCode(88); r.setSub(sub);\n"
            "\t\tSubRec? subGot = r.sub();\n"
            '\t\tr.setTitle("hello");\n'
            "\t\tMemoryRange<u16> wt = MemoryRange.allocate<u16>(3);\n"
            "\t\twt[0] = u16(72); wt[1] = u16(73); wt[2] = u16(0);\n"
            "\t\tr.setWtitle(wt);\n"
            "\t\tMemoryRange<u8> bl = MemoryRange.allocate<u8>(3);\n"
            "\t\tbl[0] = u8(7); bl[1] = u8(8); bl[2] = u8(9);\n"
            "\t\tr.setBlob(bl);\n"
            "\t\tr.setPinOnly(bl);\n"
            '\t\tVector<string> av = Vector<string>(); av.push("aa"); av.push("bb");\n'
            "\t\tr.setArgv(av);\n"
            "\t\ti32 cOk = verify_rich(r);\n"
            "\t\tstring? gotT = r.title();\n"
            '\t\tstring gotTStr = gotT != null ? gotT : "none";\n'
            "\t\tMemoryRange<u16>? gotW = r.wtitle();\n"
            "\t\tMemoryRange<u8>? gotB = r.blob();\n"
            "\t\tMemoryRange<u8>? gotP = r.pinOnly();\n"
            "\t\tArrItem solo = ArrItem(); solo.setX(11);\n"
            "\t\tArrItemArray arr = ArrItemArray(2);\n"
            "\t\tarr.at(0).setX(2); arr.at(0).setY(3);\n"
            "\t\tarr.at(1).setX(4); arr.at(1).setY(5);\n"
            "\t\ti32 rtSum = rtTouch(r.asView(), arr.at(0).asView());\n"
            "\t\ti32 cSum = sum_items(arr, 2);\n"
            "\t\tbool oobThrew = false;\n"
            "\t\ttry { ArrItem bad = arr.at(2); } catch (PlatformError e) { oobThrew = true; }\n"
            "\t\tArrItem surv = makeSurvivingElem();\n"
            "\t\tBorrowedRec? brec = get_borrowed_rec();\n"
            "\t\tif (brec != null) { brec.setNames(av); }\n"
            '\t\tConsole.print(f"{cOk}:{refsAfterGet}:{t1Tag}:{taken2IsNull}:{subGot != null}:{gotTStr}:{gotW != null}:{gotB != null}:{gotP != null}:{rtSum}:{rawBuf[0]}:{cSum}:{oobThrew}:{surv.x()}:{solo.x()}:{ArrItem.byteSize() == expected_item_size()}");\n'
            "\t} finally {\n"
            "\t\tif (taken1 != null) { taken1.close(); }\n"
            "\t\tr.close();\n"
            "\t\tif (uw != null) { uw.close(); }\n"
            "\t}\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-rec-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "RecApp", {"rec.h": hdr, "rconv.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "5:2:91:true:true:hello:true:true:true:53:77:68:true:3:11:true")

            # Negative E0144 checks on records.
            (pkg / "Main.btrc").write_text("import RecApp.Raw;\nvoid main() {}\n")
            bad_recs = [
                ('[[native.bindings.records]]\nname = "BadU"\nc-type = "rich_rec_t"\n'
                 'fields = [{ name = "u_write", kind = "handle", handle = "UniqObj" }]\n', "sound ownership"),
                ('[[native.bindings.records]]\nname = "BadA"\nc-type = "arr_item_t"\n'
                 'array = true\ndestroy = "uniq_free"\nfields = [{ name = "x", type = "i32" }]\n', "invalid alloc"),
                ('[[native.bindings.records]]\nname = "BadB"\nc-type = "rich_rec_t"\n'
                 'fields = [{ name = "blob", kind = "bytes_ptr", read-only = true }]\n', "requires len-field"),
                ('[[native.bindings.records]]\nname = "BadS"\nc-type = "rich_rec_t"\n'
                 'fields = [{ name = "argv", kind = "str_array", read-only = true }]\n', "cannot be read-only"),
            ]
            for extra_toml, expect in bad_recs:
                (pkg / "btrc.toml").write_text(
                    '[[native.bindings]]\nmodule = "RecApp.Raw"\nconventions = "rconv"\n'
                    'conventions-file = "rconv.btrd"\nheader = ["rec.h"]\n'
                    'symbols = ["uniq_new"]\n\n' + extra_toml
                )
                r_bad, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(r_bad, "E0144", expect), f"{expect}: {r_bad.diagnostics}")

    def test_expanded_com_calls(self):
        """Pillar 5: expanded com-calls (all param roles, out_handle leak guard, result-view/handle, realtime guard)."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n#include <string.h>\n"
            "typedef struct com_obj com_obj_t;\n"
            "typedef struct child_obj child_obj_t;\n"
            "struct child_obj { int32_t tag; };\n"
            "static int32_t g_child_freed = 0;\n"
            "static uint8_t g_view_mem[16] = { 11, 22, 33, 44 };\n"
            "static inline void child_release(child_obj_t *c) { if (c) { g_child_freed += 1; free(c); } }\n"
            "static inline int32_t child_tag(child_obj_t *c) { return c ? c->tag : -1; }\n"
            "static inline int32_t child_freed(void) { return g_child_freed; }\n"
            "static inline int32_t vt_mixed(void *self, int32_t a, child_obj_t *h, const void *v, uint8_t *buf,\n"
            "                               const char *cs, const uint16_t *ws, int32_t *out_s, void **out_v) {\n"
            "    (void)self;\n"
            "    int32_t tot = a + (h ? h->tag : 0) + (v ? ((const uint8_t *)v)[0] : 0) + (buf ? buf[0] : 0);\n"
            "    if (cs && strcmp(cs, \"hi\") == 0) tot += 100;\n"
            "    if (ws && ws[0] == 65) tot += 1000;\n"
            "    *out_s = tot; *out_v = g_view_mem;\n"
            "    return 0;\n"
            "}\n"
            "static inline int32_t vt_make_child(void *self, int32_t fail, child_obj_t **out_c) {\n"
            "    (void)self;\n"
            "    child_obj_t *c = (child_obj_t *)calloc(1, sizeof(child_obj_t)); c->tag = 77;\n"
            "    *out_c = c;\n"
            "    return fail ? -1 : 0;\n"
            "}\n"
            "static inline child_obj_t *vt_ret_child(void *self, int32_t make_null) {\n"
            "    (void)self;\n"
            "    if (make_null) return NULL;\n"
            "    child_obj_t *c = (child_obj_t *)calloc(1, sizeof(child_obj_t)); c->tag = 88; return c;\n"
            "}\n"
            "static inline void *vt_rt_view(void *self, int32_t off) {\n"
            "    (void)self; return g_view_mem + off;\n"
            "}\n"
            "typedef struct { void (*slots[8])(void); } com_vtbl_t;\n"
            "struct com_obj { const com_vtbl_t *vtbl; };\n"
            "static const com_vtbl_t g_vtbl = {{ NULL, NULL, NULL,\n"
            "    (void (*)(void))vt_mixed, (void (*)(void))vt_make_child,\n"
            "    (void (*)(void))vt_ret_child, (void (*)(void))vt_rt_view, NULL }};\n"
            "static inline com_obj_t *com_new(void) {\n"
            "    com_obj_t *o = (com_obj_t *)calloc(1, sizeof(com_obj_t)); o->vtbl = &g_vtbl; return o;\n"
            "}\n"
            "static inline void com_free(com_obj_t *o) { free(o); }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention comconv;\n"
            '@map(pattern = "^com_obj_t\\\\s*\\\\*$", name = "ComObj", ownership = "unique", '
            'release = "com_free", closes = "true")\n'
            "handle com_h;\n"
            '@map(pattern = "^child_obj_t\\\\s*\\\\*$", name = "ChildObj", ownership = "unique", '
            'release = "child_release", closes = "true")\n'
            "handle child_h;\n"
        )
        toml = (
            '[[native.bindings]]\nmodule = "ComApp.Raw"\nconventions = "comconv"\n'
            'conventions-file = "com.btrd"\nheader = ["com.h"]\n'
            'symbols = ["com_new", "child_tag", "child_freed"]\n\n'
            '[[native.bindings.com-calls]]\nname = "comMixed"\nhandle = "ComObj"\nslot = 3\n'
            'c-result = "int32_t"\nresult = "i32"\nstatus = "negative"\n'
            'params = [\n'
            '    { name = "a", c-type = "int32_t", type = "i32" },\n'
            '    { name = "h", role = "handle", handle = "ChildObj", c-type = "child_obj_t *", nullable = true },\n'
            '    { name = "v", role = "view", view = "ForeignReadView", c-type = "const void *" },\n'
            '    { name = "buf", role = "buffer", elem = "u8", c-type = "uint8_t *", nullable = true },\n'
            '    { name = "cs", role = "cstr", c-type = "const char *", nullable = true },\n'
            '    { name = "ws", role = "wstr", c-type = "const uint16_t *", nullable = true },\n'
            '    { name = "outS", role = "out_scalar", type = "i32", c-type = "int32_t *" },\n'
            '    { name = "outV", role = "out_view", view = "ForeignReadView", c-type = "void **" },\n'
            ']\n\n'
            '[[native.bindings.com-calls]]\nname = "comMakeChild"\nhandle = "ComObj"\nslot = 4\n'
            'c-result = "int32_t"\nresult = "i32"\nstatus = "negative"\n'
            'params = [\n'
            '    { name = "fail", c-type = "int32_t", type = "i32" },\n'
            '    { name = "outC", role = "out_handle", handle = "ChildObj", c-type = "child_obj_t **" },\n'
            ']\n\n'
            '[[native.bindings.com-calls]]\nname = "comRetChild"\nhandle = "ComObj"\nslot = 5\n'
            'result-handle = "ChildObj"\nnullable = true\n'
            'params = [{ name = "makeNull", c-type = "int32_t", type = "i32" }]\n\n'
            '[[native.bindings.com-calls]]\nname = "comRtView"\nhandle = "ComObj"\nslot = 6\n'
            'result-view = "ForeignReadView"\nrealtime = true\n'
            'params = [{ name = "off", c-type = "int32_t", type = "i32" }]\n'
        )
        main_src = (
            "import ComApp.Raw;\n"
            "class ComHolder {\n"
            "\tpublic ComObj obj;\n"
            "\tpublic ComHolder(ComObj obj) { self.obj = obj; }\n"
            "}\n"
            "@realtime @noThrow u8 rtPeek(ComObj obj, i32 off) {\n"
            "\tForeignReadView v = comRtView(obj, off);\n"
            "\treturn v.isNull() ? u8(0) : v.readByteAt(0);\n"
            "}\n"
            "void main() {\n"
            "\tComHolder? hold = null;\n"
            "\tbool failThrew = false; i32 freedAfterThrow = 0; i32 mxVal = 0; u8 mxB2 = u8(0);\n"
            "\tbool rc1Ok = false; bool rcNullOk = false; u8 peek1 = u8(0);\n"
            "\tComObj? obj = com_new();\n"
            "\tChildObj? c = null;\n"
            "\tChildObj? rc1 = null;\n"
            "\ttry {\n"
            "\t\tif (obj == null) { return; }\n"
            "\t\thold = ComHolder(obj);\n"
            "\t\tc = comMakeChild(obj, 0);\n"
            "\t\ttry { ChildObj leaked = comMakeChild(obj, 1); leaked.close(); } catch (PlatformError e) { failThrew = true; }\n"
            "\t\tfreedAfterThrow = child_freed();\n"
            "\t\tForeignReadView rv0 = comRtView(obj, 0);\n"
            "\t\tMemoryRange<u8> b = MemoryRange.allocate<u8>(1); b[0] = u8(5);\n"
            "\t\tMemoryRange<u16> ws = MemoryRange.allocate<u16>(2); ws[0] = u16(65); ws[1] = u16(0);\n"
            '\t\tvar (mv, mview) = comMixed(obj, 1, c, rv0, b, "hi", ws);\n'
            "\t\tmxVal = mv; mxB2 = mview.readByteAt(2);\n"
            "\t\trc1 = comRetChild(obj, 0);\n"
            "\t\trc1Ok = rc1 != null;\n"
            "\t\tChildObj? rcNull = comRetChild(obj, 1);\n"
            "\t\trcNullOk = rcNull == null;\n"
            "\t\tif (rcNull != null) { rcNull.close(); }\n"
            "\t\tpeek1 = rtPeek(obj, 1);\n"
            "\t} finally {\n"
            "\t\tif (c != null) { c.close(); }\n"
            "\t\tif (rc1 != null) { rc1.close(); }\n"
            "\t\tif (obj != null) { obj.close(); }\n"
            "\t}\n"
            "\tu8 peekClosed = hold != null ? rtPeek(hold.obj, 1) : u8(99);\n"
            '\tConsole.print(f"{failThrew}:{freedAfterThrow}:{mxVal}:{mxB2}:{rc1Ok}:{rcNullOk}:{peek1}:{peekClosed}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-com-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "ComApp", {"com.h": hdr, "com.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            # 1 + 77 + 11 + 5 + 100 + 1000 = 1194
            self.assertEqual(out.strip(), "true:1:1194:33:true:true:22:0")

            # Negative E0144 checks on com-calls.
            (pkg / "Main.btrc").write_text("import ComApp.Raw;\nvoid main() {}\n")
            for bad_com, expect in (
                ('[[native.bindings.records]]\nname = "AllocR"\nc-type = "struct child_obj"\nfields = []\n'
                 '[[native.bindings.com-calls]]\nname = "badOut"\nhandle = "ComObj"\nslot = 3\n'
                 'params = [{ name = "o", role = "out_handle", handle = "AllocR", c-type = "void **" }]\n',
                 "invalid out_handle"),
                ('[[native.bindings.com-calls]]\nname = "badRt"\nhandle = "ComObj"\nslot = 3\n'
                 'realtime = true\nparams = [{ name = "s", role = "cstr", c-type = "const char *" }]\n',
                 "forbids role"),
                ('[[native.bindings.com-calls]]\nname = "badMulti"\nhandle = "ComObj"\nslot = 3\n'
                 'c-result = "int32_t"\nresult = "i32"\n'
                 'params = [{ name = "o", role = "out_handle", handle = "ChildObj", c-type = "child_obj_t **" }]\n',
                 "@closes"),
            ):
                (pkg / "btrc.toml").write_text(
                    '[[native.bindings]]\nmodule = "ComApp.Raw"\nconventions = "comconv"\n'
                    'conventions-file = "com.btrd"\nheader = ["com.h"]\nsymbols = ["com_new", "child_tag"]\n\n' + bad_com
                )
                r_bad, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(r_bad, "E0144", expect), f"{expect}: {r_bad.diagnostics}")

    def test_c_ffi_upgrades_and_lock_sensitivity(self):
        """Pillar 6 + Addendum #2 + E0145: named enum, cb view/handle, realtime/view:/cb_ctx/in_array/buf pairs."""
        hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n#include <stdlib.h>\n"
            "enum Color { COL_RED = 1, COL_BLUE = 2 };\n"
            "typedef struct { int32_t id; } my_dev_t;\n"
            "typedef void (*rt_view_cb_t)(void *ctx, void *buf);\n"
            "typedef int32_t (*dev_cb_t)(void *ctx, my_dev_t *dev);\n"
            "static my_dev_t g_dev = { 42 };\n"
            "static uint8_t g_mem[16] = { 5, 6, 7, 8 };\n"
            "static inline enum Color next_color(enum Color c) { return c == COL_RED ? COL_BLUE : COL_RED; }\n"
            "static inline my_dev_t *get_dev(void) { return &g_dev; }\n"
            "static inline int32_t dev_id(my_dev_t *d) { return d ? d->id : -1; }\n"
            "static inline void *rt_get_mem(my_dev_t *d, void *ctx) { (void)d; return ctx ? g_mem : g_mem + 1; }\n"
            "static inline void rt_fill_view(void *dst, int32_t v) { if (dst) ((uint8_t *)dst)[0] = (uint8_t)v; }\n"
            "static inline float sum_mat4(const float m[4]) { return m[0] + m[1] + m[2] + m[3]; }\n"
            "static inline int32_t sum_nonadj(int64_t len, int32_t scale, const uint8_t *buf) {\n"
            "    int32_t s = 0; for (int64_t i = 0; i < len; i++) s += buf[i]; return s * scale;\n"
            "}\n"
            "static inline int32_t read_inout(uint8_t *dst, uint32_t *io_len) {\n"
            "    if (!dst) { *io_len = 3; return 0; }\n"
            "    uint32_t n = *io_len < 3 ? *io_len : 3;\n"
            "    for (uint32_t i = 0; i < n; i++) dst[i] = (uint8_t)(10 + i);\n"
            "    *io_len = n; return 0;\n"
            "}\n"
            "static inline void run_rt_cb(rt_view_cb_t fn, void *ctx) { fn(ctx, g_mem); }\n"
            "static inline int32_t run_dev_cb(dev_cb_t fn, void *ctx, my_dev_t *d) { return fn(ctx, d); }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention fficonv;\n"
            '@map(kind = "enum_scalar", foreign = "enum Color", to = "i32")\n'
            "rule color_enum;\n"
            '@map(pattern = "^my_dev_t\\\\s*\\\\*$", name = "DevH", ownership = "borrowed")\n'
            "handle dev_h;\n"
        )
        toml = (
            '[[native.bindings]]\nmodule = "FfiApp.Raw"\nconventions = "fficonv"\n'
            'conventions-file = "ffi.btrd"\nheader = ["ffi.h"]\n'
            'symbols = ["next_color", "get_dev", "dev_id", "rt_get_mem", "rt_fill_view", '
            '"sum_mat4", "sum_nonadj", "read_inout"]\n\n'
            '[native.bindings.overrides.rt_get_mem]\nrealtime = true\nresult = "view:ForeignReadView"\n'
            'parameters = { ctx = "nullable_callback_ctx:RtViewCb" }\n\n'
            '[native.bindings.overrides.rt_fill_view]\nrealtime = true\n'
            'parameters = { dst = "view:ForeignWriteView" }\n\n'
            '[native.bindings.overrides.sum_mat4]\nparameters = { m = "in_array" }\n\n'
            '[native.bindings.overrides.sum_nonadj]\nparameters = { buf = "buffer:len" }\n\n'
            '[native.bindings.overrides.read_inout]\nstatus = "negative"\n'
            'parameters = { dst = "nullable_inout_buffer:io_len" }\n\n'
            '[[native.bindings.callbacks]]\nname = "RtViewCb"\nrealtime = true\n'
            'params = [\n'
            '    { name = "ctx", role = "context", c-type = "void *" },\n'
            '    { name = "buf", role = "view", view = "ForeignWriteView", c-type = "void *" },\n'
            ']\n'
            'calls = [{ symbol = "run_rt_cb", fn = "fn", ctx = "ctx", fn-c-type = "rt_view_cb_t" }]\n\n'
            '[[native.bindings.callbacks]]\nname = "DevCb"\nc-result = "int32_t"\nresult = "i32"\n'
            'params = [\n'
            '    { name = "ctx", role = "context", c-type = "void *" },\n'
            '    { name = "dev", role = "handle", handle = "DevH", c-type = "my_dev_t *" },\n'
            ']\n'
            'calls = [{ symbol = "run_dev_cb", fn = "fn", ctx = "ctx", fn-c-type = "dev_cb_t", nullable = ["d"] }]\n'
        )
        main_src = (
            "import FfiApp.Raw;\n"
            "@realtime @noThrow u8 rtFetch(DevH d, RtViewCb? cb) {\n"
            "\tForeignReadView v = rt_get_mem(d, cb);\n"
            "\treturn v.readByteAt(0);\n"
            "}\n"
            "void main() {\n"
            "\ti32 c2 = next_color(1);\n"
            "\tDevH? d = get_dev();\n"
            "\tif (d == null) { return; }\n"
            "\tRtViewCb rcb = RtViewCb((ForeignWriteView w) => {\n"
            "\t\trt_fill_view(w, 99);\n"
            "\t});\n"
            "\tDevCb? dcb = null;\n"
            "\ttry {\n"
            "\t\tdcb = DevCb((DevH? dh) => { if (dh == null) { return -1; } try { return dev_id(dh); } catch (IError e) { return -2; } });\n"
            "\t\trun_rt_cb(rcb);\n"
            "\t\tu8 bWithCtx = rtFetch(d, rcb);\n"
            "\t\tu8 bNoCtx = rtFetch(d, null);\n"
            "\t\ti32 cbReal = run_dev_cb(dcb, d);\n"
            "\t\ti32 cbNull = run_dev_cb(dcb, null);\n"
            "\t\tMemoryRange<f32> m4 = MemoryRange.allocate<f32>(4);\n"
            "\t\tm4[0] = f32(1.0); m4[1] = f32(2.0); m4[2] = f32(3.0); m4[3] = f32(4.0);\n"
            "\t\tf32 msum = sum_mat4(m4);\n"
            "\t\tbool badArr = false;\n"
            "\t\ttry { f32 z = sum_mat4(MemoryRange.allocate<f32>(2)); } catch (PlatformError e) { badArr = true; }\n"
            "\t\tMemoryRange<u8> nb = MemoryRange.allocate<u8>(3); nb[0] = u8(2); nb[1] = u8(3); nb[2] = u8(4);\n"
            "\t\ti32 nsum = sum_nonadj(2, nb);\n"
            "\t\tu32 need = read_inout(null);\n"
            "\t\tMemoryRange<u8> ioBuf = MemoryRange.allocate<u8>(i64(need));\n"
            "\t\tu32 wrote = read_inout(ioBuf);\n"
            '\t\tConsole.print(f"{c2}:{bWithCtx}:{bNoCtx}:{cbReal}:{cbNull}:{i32(msum)}:{badArr}:{nsum}:{need}:{wrote}:{ioBuf[2]}");\n'
            "\t} finally {\n"
            "\t\trcb.close();\n"
            "\t\tif (dcb != null) { dcb.close(); }\n"
            "\t}\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-ffi-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "FfiApp", {"ffi.h": hdr, "ffi.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "2:99:6:42:-1:10:true:18:3:3:12")

            # Verify `in_array` emitted `const float *` in generated binding.
            gen_btrc = next(p for p in (pkg / "build").rglob("FfiApp.Raw.btrc"))
            self.assertIn('@abi("const float *")', gen_btrc.read_text())

            # Verify btrc.lock E0145 fires when `realtime = true` changes.
            rep_path = next(p for p in (pkg / "build").rglob("FfiApp.Raw.report.json"))
            import hashlib
            dig = hashlib.sha256(rep_path.read_bytes()).hexdigest()
            (pkg / "btrc.lock").write_text(f'[bindings]\n"FfiApp.Raw" = "{dig}"\n')
            res_ok, _ = _run_pkg(pkg, store)
            self.assertEqual(res_ok.diagnostics, [], res_ok.diagnostics)
            (pkg / "btrc.toml").write_text(toml.replace("realtime = true\nparameters = { dst", "parameters = { dst"))
            res_lock, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(res_lock, "E0145", "digest mismatch"), res_lock.diagnostics)
            (pkg / "btrc.lock").unlink()

            # Negative E0144 checks on callbacks & realtime overrides.
            (pkg / "Main.btrc").write_text("import FfiApp.Raw;\nvoid main() {}\n")
            neg_cases = [
                ('[[native.bindings]]\nmodule = "FfiApp.Raw"\nconventions = "fficonv"\nconventions-file = "ffi.btrd"\n'
                 'header = ["ffi.h"]\nsymbols = ["get_dev"]\n[[native.bindings.callbacks]]\nname = "BadRtH"\n'
                 'realtime = true\nparams = [{ name = "c", role = "context", c-type = "void *" }, '
                 '{ name = "d", role = "handle", handle = "DevH", c-type = "my_dev_t *" }]\n', "non-realtime borrowed"),
                ('[[native.bindings]]\nmodule = "FfiApp.Raw"\nconventions = "fficonv"\nconventions-file = "ffi.btrd"\n'
                 'header = ["ffi.h"]\nsymbols = ["rt_get_mem"]\n'
                 '[native.bindings.overrides.rt_get_mem]\nrealtime = true\nparameters = { ctx = "callback_ctx:Blk" }\n'
                 '[[native.bindings.callbacks]]\nname = "Blk"\nmode = "objcBlock"\nparams = []\n', "callback_ctx"),
                ('[[native.bindings]]\nmodule = "FfiApp.Raw"\nconventions = "fficonv"\nconventions-file = "ffi.btrd"\n'
                 'header = ["ffi.h"]\nsymbols = ["read_inout"]\n'
                 '[native.bindings.overrides.read_inout]\nrealtime = true\n'
                 'parameters = { dst = "inout_buffer:io_len" }\n', "throwing length check"),
            ]
            for bad_toml, expect in neg_cases:
                (pkg / "btrc.toml").write_text(bad_toml)
                r_bad, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(r_bad, "E0144", expect), f"{expect}: {r_bad.diagnostics}")


if __name__ == "__main__":
    unittest.main()
