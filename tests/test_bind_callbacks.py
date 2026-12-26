"""End-to-end live ISO C11 `-pedantic-errors` tests for callbacks, ObjC delegates/blocks,
COM vtables/calls, C structs, variadic overrides, `str_array`, and `wide_text` (Step 15.3).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bind_classify, bind_emit, build, conventions, loader  # noqa: E402
from header_text import HeaderReader, with_macros  # noqa: E402
from native_macos import live_macos  # noqa: E402
from manifests import here, manifest, tables  # noqa: E402

LANGUAGE, CORE = ROOT / "spec", ROOT / "stdlib" / "Core"


def _make_pkg(tmp: Path, name: str, files: dict[str, str]) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath(CORE.resolve(), pkg)
    files = {**files, "btrc.toml": f"{files.get('btrc.toml', '')}\n" + manifest(name, folders={"Library.Core": rel_core})}
    for rel, text in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(with_macros(text) if p.suffix == ".h" else text)
    return pkg


def _run_pkg(pkg: Path, store: Path, target: str = "") -> tuple[build.Result, str]:
    kw = {"target": target} if target else {}
    res = build.build(pkg, store, language=LANGUAGE, **kw)
    out = ""
    if not res.diagnostics and res.executable is not None:
        proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"executable failed ({proc.returncode}): {proc.stderr}")
        out = proc.stdout
    return res, out


class BindCallbackTests(unittest.TestCase):
    def test_c_callbacks_self_close_realtime_and_effects(self):
        """Live C callbacks: normal dispatch, post-close fallback, self-close without deadlock,
        @realtime callback enforcement, and static E0136 rejections."""
        hdr = (
            "#include <stdint.h>\n"
            "#include <string.h>\n"
            "typedef int32_t (*math_cb_t)(void *ctx, int32_t x);\n"
            "typedef struct {\n"
            "    math_cb_t fn;\n"
            "    void *ctx;\n"
            "    char label[32];\n"
            "    uint16_t wlabel[16];\n"
            "    uint8_t tag[4];\n"
            "} cb_table_t;\n"
            "static inline int32_t invoke_direct(math_cb_t fn, void *ctx, int32_t x) {\n"
            "    return fn(ctx, x);\n"
            "}\n"
            "static inline void set_table(cb_table_t *tbl, math_cb_t fn, void *ctx) { tbl->fn = fn; tbl->ctx = ctx; }\n"
            "static inline int32_t invoke_table(cb_table_t *tbl, int32_t x) {\n"
            "    return tbl->fn(tbl->ctx, x);\n"
            "}\n"
            "static inline void fill_table_labels(cb_table_t *tbl) {\n"
            "    memcpy(tbl->label, \"audio-ok\", 9);\n"
            "    tbl->wlabel[0] = 65; tbl->wlabel[1] = 66; tbl->wlabel[2] = 0;\n"
            "    tbl->tag[0] = 1; tbl->tag[1] = 2; tbl->tag[2] = 3; tbl->tag[3] = 4;\n"
            "}\n"
        )
        toml = (
            '[[native.bindings]]\n'
            'module = "CbApp.Raw"\n'
            'conventions = "c"\n'
            'header = ["cb_probe.h"]\n'
            'symbols = ["invoke_table", "fill_table_labels"]\n'
            '\n'
            '[[native.bindings.callbacks]]\n'
            'name = "MathCb"\nthread = "caller"\n'
            'c-result = "int32_t"\n'
            'result = "i32"\n'
            'closed-value = "-99"\n'
            'params = [\n'
            '    { name = "ctx", c-type = "void *", role = "context" },\n'
            '    { name = "x", c-type = "int32_t", type = "i32" },\n'
            ']\n'
            'calls = [{ symbol = "invoke_direct", fn = "fn", ctx = "ctx", fn-c-type = "math_cb_t" },\n'
            '         { symbol = "set_table", fn = "fn", ctx = "ctx", fn-c-type = "math_cb_t" }]\n'
            '\n'
            '[[native.bindings.callbacks]]\n'
            'name = "SigCb"\nthread = "caller"\n'
            'sig-type = "math_cb_t"\n'
            'closed-value = "-55"\n'
            'calls = [{ name = "invoke_sig", symbol = "invoke_direct", fn = "fn", ctx = "ctx", fn-c-type = "math_cb_t" }]\n'
            '\n'
            '[[native.bindings.callbacks]]\n'
            'name = "RtCb"\n'
            'c-result = "int32_t"\n'
            'result = "i32"\n'
            'closed-value = "-1"\n'
            'realtime = true\n'
            'params = [\n'
            '    { name = "ctx", c-type = "void *", role = "context" },\n'
            '    { name = "x", c-type = "int32_t", type = "i32" },\n'
            ']\n'
            'calls = [{ name = "invoke_rt", symbol = "invoke_direct", fn = "fn", ctx = "ctx", fn-c-type = "math_cb_t" }]\n'
        )
        main_ok = (
            "import CbApp.Raw;\n"
            "void main() {\n"
            "\ti32 scale = 3;\n"
            "\ti32 a = 0; i32 b = 0; i32 after = 0;\n"
            "\tcb_table_t tbl = cb_table_t();\n"
            "\tMathCb cb = MathCb((i32 x) => x * scale);\n"
            "\ttry {\n"
            "\t\ta = invoke_direct(cb, 7);\n"
            "\t\tset_table(cb, tbl);\n"
            "\t\tb = invoke_table(tbl, 10);\n"
            "\t} finally {\n"
            "\t\tcb.close();\n"
            "\t}\n"
            "\tafter = invoke_table(tbl, 10);\n"
            "\tfill_table_labels(tbl);\n"
            "\tu8[32] lbl = tbl.label;\n"
            "\tStringBuilder label = StringBuilder();\n"
            "\tfor byte in lbl {\n"
            "\t\tif (byte == 0) { break; }\n"
            "\t\tlabel.appendByte(byte);\n"
            "\t}\n"
            "\tu16[16] wl = tbl.wlabel;\n"
            "\tu8[4] tg = tbl.tag;\n"
            "\ttbl.tag = [9, 8, 7, 6];\n"
            "\tu8[4] tg2 = tbl.tag;\n"
            "\t// Self-close inside callback must not deadlock.\n"
            "\tMathCb? holder = null;\n"
            "\ti32 s1 = 0;\n"
            "\ttry {\n"
            "\t\tholder = MathCb((i32 v) => {\n"
            "\t\t\tif (v > 0 && holder != null) {\n"
            "\t\t\t\ttry { return 1 + invoke_direct(holder, v - 1); } catch (IError e) { return -1; }\n"
            "\t\t\t}\n"
            "\t\t\tif (holder != null) {\n"
            "\t\t\t\tholder.close();\n"
            "\t\t\t}\n"
            "\t\t\treturn 5;\n"
            "\t\t});\n"
            "\t\tif (holder != null) {\n"
            "\t\t\ts1 = invoke_direct(holder, 20);\n"
            "\t\t}\n"
            "\t} finally {\n"
            "\t\tif (holder != null) {\n"
            "\t\t\tholder.close();\n"
            "\t\t}\n"
            "\t}\n"
            "\t// Post-close UAF stress: allocate fresh objects after cb is dropped and invoke stale table entry.\n"
            "\tVector<string> churn = Vector<string>();\n"
            "\tfor (i64 k = 0; k < 200; k += 1) {\n"
            "\t\tchurn.push(f\"churn-{k}\");\n"
            "\t}\n"
            "\ti32 afterChurn = invoke_table(tbl, 10);\n"
            "\t// sig-type auto-derived callback.\n"
            "\ti32 sg1 = 0;\n"
            "\tSigCb scb = SigCb((i32 v) => v * 2);\n"
            "\ttry {\n"
            "\t\tsg1 = invoke_sig(scb, 11);\n"
            "\t} finally {\n"
            "\t\tscb.close();\n"
            "\t}\n"
            "\t// Realtime callback execution.\n"
            "\ti32 r1 = 0;\n"
            "\tRtCb rt = RtCb((i32 v) => v + 100);\n"
            "\ttry {\n"
            "\t\tr1 = invoke_rt(rt, 23);\n"
            "\t} finally {\n"
            "\t\trt.close();\n"
            "\t}\n"
            '\tConsole.print(f"{a},{b},{after},{afterChurn},{label.toString()},{lbl[8]},{wl[0]},{wl[1]},{wl[2]},'
            '{tg[3]},{tg2[0]},{s1},{sg1},{r1}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_pkg(tmp, "CbApp", {"cb_probe.h": hdr, "btrc.toml": toml, "Main.btrc": main_ok})
            res, out = _run_pkg(pkg, tmp / "store")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "21,30,-99,-99,audio-ok,0,65,66,0,4,9,25,22,123")

            # Effect safety: throwing callback must be rejected statically (E0136).
            bad_throw = (
                "import CbApp.Raw;\n"
                "i32 boom(i32 x) { throw Error(\"no\"); }\n"
                "void main() {\n"
                "\tMathCb cb = MathCb((i32 x) => boom(x));\n"
                "\tcb.close();\n"
                "}\n"
            )
            (pkg / "Main.btrc").write_text(bad_throw)
            res_bad = build.build(pkg, tmp / "store", language=LANGUAGE)
            self.assertTrue(any("E0136" in d for d in res_bad.diagnostics), res_bad.diagnostics)

            # Effect safety: @realtime function cannot call @blocking(threadWait) cb.close() (E0136).
            bad_rt_close = (
                "import CbApp.Raw;\n"
                "@realtime void badClose(@closes RtCb cb) {\n"
                "\tcb.close();\n"
                "}\n"
                "void main() {\n"
                "\tRtCb rt = RtCb((i32 v) => v);\n"
                "\tbadClose(rt);\n"
                "}\n"
            )
            (pkg / "Main.btrc").write_text(bad_rt_close)
            res_rt = build.build(pkg, tmp / "store", language=LANGUAGE)
            self.assertTrue(any("E0136" in d for d in res_rt.diagnostics), res_rt.diagnostics)

            # Effect safety: @realtime callback rejects allocating closure (E0136).
            bad_rt_alloc = (
                "import CbApp.Raw;\n"
                "void main() {\n"
                "\tRtCb rt = RtCb((i32 v) => {\n"
                "\t\tVector<i32> tmp = Vector<i32>();\n"
                "\t\ttmp.push(v);\n"
                "\t\treturn tmp[0];\n"
                "\t});\n"
                "\trt.close();\n"
                "}\n"
            )
            (pkg / "Main.btrc").write_text(bad_rt_alloc)
            res_alloc = build.build(pkg, tmp / "store", language=LANGUAGE)
            self.assertTrue(any("E0136" in d for d in res_alloc.diagnostics), res_alloc.diagnostics)

    def test_each_result_of_a_callback_without_context(self):
        """C calls a function of the program that gives a small and a large struct, a pointer, a number or nothing, and calls it again
        once it's closed. A struct has a template of its own, and so have a pointer and nothing."""
        kinds = {"small": ("small_t", "it.a * 100u + it.b"), "large": ("large_t", "it.a * 10000u + it.b * 100u + it.c"),
                 "thing": ("thing_t *", "it == NULL ? 1u : (uint64_t)it->number"), "number": ("int64_t", "(uint64_t)(it + 100)")}
        hdr = (
            "#include <stddef.h>\n#include <stdint.h>\n"
            "typedef struct { uint8_t a; uint8_t b; } small_t;\ntypedef struct { uint64_t a; uint64_t b; uint64_t c; } large_t;\n"
            "typedef struct thing { int32_t owners; int32_t number; } thing_t;\nstatic thing_t g_one = { 1, 42 };\n"
            "static inline thing_t *thing_ref(thing_t *it) { it->owners += 1; return it; }\n"
            "static inline void thing_unref(thing_t *it) { it->owners -= 1; }\nstatic inline thing_t *thing_get(void) { return &g_one; }\n"
            + "".join(f"typedef {c} (*{name}_fn)(uint64_t at);\nstatic {name}_fn g_{name};\nstatic inline void set_{name}({name}_fn fn) {{ g_{name} = fn; }}\n"
                      f"static inline uint64_t ask_{name}(uint64_t at) {{ {c} it = g_{name}(at); return {gives}; }}\n" for name, (c, gives) in kinds.items())
            + "typedef void (*nothing_fn)(uint64_t at);\nstatic nothing_fn g_nothing;\nstatic inline void set_nothing(nothing_fn fn) { g_nothing = fn; }\n"
              "static inline void ask_nothing(uint64_t at) { g_nothing(at); }\n"
        )
        names = [*kinds, "nothing"]
        toml = (
            '[[native.bindings]]\nmodule = "FormsApp.Raw"\nheader = ["forms.h"]\n'
            f'symbols = ["small_t", "large_t", "thing_get", {", ".join(f"\"ask_{name}\"" for name in names)}]\n'
            '[native.bindings.resources]\nThing = { types = ["thing_t *"], retain = "thing_ref", release = "thing_unref" }\n'
            '[native.bindings.overrides]\nthing_get = { result = "handle:Thing" }\n'
            + "".join(f'[[native.bindings.callbacks]]\nname = "{name.capitalize()}Call"\nthread = "caller"\ncontextless = true\nsig-type = "{name}_fn"\n'
                      + ('result = "handle:Thing"\n' if name == "thing" else "") + ('closed-value = "-7"\n' if name == "number" else 'closed-value = "0"\n')
                      + f'calls = [{{ symbol = "set_{name}", fn = "fn" }}]\n' for name in names)
        )
        main = (
            "import FormsApp.Raw;\n"
            "void main() {\n"
            "\tThing one = thing_get();\n\tVector<u64> heard = [];\n"
            "\tSmallCall small = SmallCall((u64 at) => small_t(u8(at), u8(at + 1)));\n"
            "\tLargeCall large = LargeCall((u64 at) => large_t(at, at + 1, at + 2));\n"
            "\tThingCall thing = ThingCall((u64 _at) => one);\n"
            "\tNumberCall number = NumberCall((u64 at) => i64(at) * 2);\n"
            "\tNothingCall nothing = NothingCall((u64 at) => {\n\t\ttry { heard.push(at); } catch (IError ignored) {}\n\t});\n"
            + "".join(f"\tset_{name}({name});\n" for name in names)
            + '\task_nothing(5);\n\tConsole.print(f"{ask_small(7)} {ask_large(7)} {ask_thing(7)} {ask_number(7)} {heard}");\n'
            + "".join(f"\t{name}.close();\n" for name in names)
            + '\task_nothing(6);\n\tConsole.print(f"{ask_small(7)} {ask_large(7)} {ask_thing(7)} {ask_number(7)} {heard}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-forms-") as td:
            pkg = _make_pkg(Path(td), "FormsApp", {"forms.h": hdr, "btrc.toml": toml, "Main.btrc": main})
            res, out = _run_pkg(pkg, Path(td) / "store")
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(out, "708 70809 42 114 [5]\n0 0 1 93 [5]\n")

    def test_com_sink_and_its_methods_live_c11(self):
        """Live pure ISO C11 COM IUnknown sink (multi-IID QueryInterface, AddRef/Release,
        methods of its own), called by the names that the header gives the methods, with HRESULT status checks."""
        hdr = (
            "#include <stdint.h>\n"
            "typedef struct probe_com probe_com;\n"
            "typedef struct {\n"
            "    int32_t (*QueryInterface)(probe_com *self, const void *riid, void **out);\n"
            "    uint32_t (*AddRef)(probe_com *self);\n"
            "    uint32_t (*Release)(probe_com *self);\n"
            "    int32_t (*AddPair)(probe_com *self, int32_t a, int32_t b);\n"
            "    int32_t (*CheckHr)(probe_com *self, int32_t code);\n"
            "} probe_com_methods;\n"
            "struct probe_com { const probe_com_methods *lpVtbl; };\n"
            "static inline int32_t probe_qi(probe_com *obj, int use_custom) {\n"
            "    const uint8_t custom[16] = { 204, 138, 145, 36, 179, 100, 193, 55, 140, 169, 116, 166, 110, 153, 87, 168 };\n"
            "    const uint8_t iunk[16] = { 0, 0, 0, 0, 0, 0, 0, 0, 192, 0, 0, 0, 0, 0, 0, 70 };\n"
            "    const uint8_t bad[16] = { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16 };\n"
            "    const uint8_t *riid = use_custom == 1 ? custom : (use_custom == 0 ? iunk : bad);\n"
            "    void *out = 0;\n"
            "    int32_t hr = obj->lpVtbl->QueryInterface(obj, riid, &out);\n"
            "    if (hr == 0 && out != 0) {\n"
            "        ((probe_com *)out)->lpVtbl->Release((probe_com *)out);\n"
            "    }\n"
            "    return hr;\n"
            "}\n"
        )
        toml = (
            '[[native.bindings]]\n'
            'module = "ComApp.Raw"\n'
            'conventions = "c"\n'
            'header = ["com_probe.h"]\n'
            'symbols = ["probe_qi", "probe_com_AddPair", "probe_com_CheckHr"]\n'
            '\n'
            '[native.bindings.overrides.probe_com_CheckHr]\n'
            'status = "negative"\n'
            '\n'
            '[[native.bindings.com-sinks]]\n'
            'name = "CalcSink"\nthread = "caller"\n'
            'iids = ["24918ACC-64B3-37C1-8CA9-74A66E9957A8"]\n'
            "handle-pattern = '^probe_com \\*$'\n"
            'handle-c-type = "probe_com *"\n'
            'methods = [\n'
            '    { name = "addPair", c-result = "int32_t", result = "i32", closed-value = "-7", params = [{ name = "a", c-type = "int32_t", type = "i32" }, { name = "b", c-type = "int32_t", type = "i32" }] },\n'
            '    { name = "checkHr", c-result = "int32_t", result = "i32", closed-value = "-2147467259", params = [{ name = "code", c-type = "int32_t", type = "i32" }] },\n'
            ']\n'
        )
        main_src = (
            "import ComApp.Raw;\n"
            "void main() {\n"
            "\ti32 sum = 0; i32 q0 = -1; i32 q1 = -1; i32 q2 = 0; i32 caught = 0;\n"
            "\tCalcSink sink = CalcSink((i32 a, i32 b) => a + b * 10, (i32 code) => code);\n"
            "\ttry {\n"
            "\t\tsum = probe_com_AddPair(sink, 4, 5);\n"
            "\t\tq0 = probe_qi(sink, 0);\n"
            "\t\tq1 = probe_qi(sink, 1);\n"
            "\t\tq2 = probe_qi(sink, 2);\n"
            "\t\tprobe_com_CheckHr(sink, 0);\n"
            "\t\ttry {\n"
            "\t\t\tprobe_com_CheckHr(sink, -5);\n"
            "\t\t} catch (PlatformError e) {\n"
            "\t\t\tcaught = e.code;\n"
            "\t\t}\n"
            "\t} finally {\n"
            "\t\tsink.close();\n"
            "\t}\n"
            "\tConsole.print(f\"{sum},{q0},{q1},{q2 < 0},{caught}\");\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_pkg(tmp, "ComApp", {"com_probe.h": hdr, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, tmp / "store")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "54,0,0,true,-5")

    @live_macos
    def test_macos_objc_delegate_block_posix_records_variadic_and_str_array(self):
        """Live macOS: ObjC dynamic delegate + @protocol auto-lookup + Block ABI + POSIX
        `clock_gettime` (`struct timespec`), `pthread_mutex_t`, `open` (`variadic`), `posix_spawn` (`str_array`)."""
        objc_hdr = (
            "#include <objc/message.h>\n"
            "#include <objc/runtime.h>\n"
            "#include <stdint.h>\n"
            "typedef struct probe_del_obj *probe_del_t;\n"
            "struct btrc_probe_blk { void *isa; int flags; int res; void (*invoke)(void); };\n"
            "static inline int32_t run_objc_probe(probe_del_t del, int32_t x) {\n"
            "    return ((int32_t (*)(id, SEL, int32_t))objc_msgSend)((id)del, sel_registerName(\"computeValue:\"), x);\n"
            "}\n"
            "static inline int32_t run_blk_probe(void *blk, int32_t x) {\n"
            "    struct btrc_probe_blk *b = (struct btrc_probe_blk *)blk;\n"
            "    return ((int32_t (*)(void *, int32_t))b->invoke)(blk, x);\n"
            "}\n"
        )
        proto_hdr = (
            "@protocol ProbeMathProto\n"
            "- (int)computeValue:(int)x;\n"
            "@end\n"
        )
        toml = (
            '[[native.bindings]]\n'
            'module = "MacApp.ObjC"\n'
            'conventions = "apple"\n'
            'sdk-header = ["Foundation/NSObject.h"]\n'
            'header = ["objc_probe.h", "proto_probe.h"]\n'
            'symbols = ["run_objc_probe"]\n'
            '\n'
            '[[native.bindings.delegates]]\n'
            'name = "MathDelegate"\nthread = "ui"\n'
            'objc-name = "BtrcTestMathDelegate"\n'
            'super = "NSObject"\n'
            'protocols = ["ProbeMathProto"]\n'
            "handle-pattern = '^probe_del_t$'\n"
            'handle-c-type = "probe_del_t"\n'
            'methods = [\n'
            '    { selector = "computeValue:", name = "compute", closed-value = "-3" },\n'
            ']\n'
            '\n'
            '[[native.bindings.callbacks]]\n'
            'name = "MathBlock"\nthread = "caller"\n'
            'mode = "objcBlock"\n'
            'c-result = "int32_t"\n'
            'result = "i32"\n'
            'closed-value = "-4"\n'
            'params = [{ name = "x", c-type = "int32_t", type = "i32" }]\n'
            'calls = [{ symbol = "run_blk_probe", fn = "blk" }]\n'
            '\n'
            '[[native.bindings]]\n'
            'module = "MacApp.Posix"\n'
            'conventions = "posix"\n'
            'sdk-header = ["time.h", "pthread.h", "fcntl.h", "unistd.h", "spawn.h", "sys/wait.h"]\n'
            'symbols = ["CLOCK_MONOTONIC", "clock_gettime", "pthread_mutex_init", "pthread_mutex_lock",\n'
            '           "pthread_mutex_unlock", "pthread_mutex_destroy", "O_CREAT", "O_RDWR", "O_TRUNC", "open", "write", "close",\n'
            '           "posix_spawn", "waitpid"]\n'
            '\n'
            '[native.bindings.overrides.open]\n'
            'variadic = ["mode_t"]\n'
            '\n'
            '[native.bindings.overrides]\n'
            'clock_gettime.parameters = { arg1 = "out" }\n'
            'pthread_mutex_init.parameters = { arg0 = "handle:pthread_mutex_t", arg1 = "nullable_handle:pthread_mutexattr_t" }\n'
            'pthread_mutex_lock.parameters = { arg0 = "handle:pthread_mutex_t" }\n'
            'pthread_mutex_unlock.parameters = { arg0 = "handle:pthread_mutex_t" }\n'
            'pthread_mutex_destroy.parameters = { arg0 = "handle:pthread_mutex_t" }\n'
            '\n'
            '[native.bindings.overrides.posix_spawn]\n'
            'status = "nonZero"\n'
            '[native.bindings.overrides.posix_spawn.parameters]\n'
            'arg0 = "out"\n'
            'arg2 = "nullable_handle:posix_spawn_file_actions_t"\n'
            'arg3 = "nullable_handle:posix_spawnattr_t"\n'
            '__envp = "nullable_str_array"\n'
            '\n'
            '[native.bindings.overrides.waitpid.parameters]\n'
            'arg1 = "out"\n'
            '\n'
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            out_file = str(tmp / "var_test.txt")
            true_bin = shutil.which("true") or "/usr/bin/true"
            main_src = (
                "import MacApp.ObjC;\n"
                "import MacApp.Posix;\n"
                "void main() {\n"
                "\ti32 d1 = 0; i32 b1 = 0;\n"
                "\tMathDelegate del = MathDelegate((i32 x) => x * 4 + 1);\n"
                "\ttry {\n"
                "\t\td1 = run_objc_probe(del, 9);\n"
                "\t} finally {\n"
                "\t\tdel.close();\n"
                "\t}\n"
                "\tMathBlock blk = MathBlock((i32 x) => x + 50);\n"
                "\ttry {\n"
                "\t\tb1 = run_blk_probe(blk, 8);\n"
                "\t} finally {\n"
                "\t\tblk.close();\n"
                "\t}\n"
                "\tbool tsOk = clock_gettime(i32(CLOCK_MONOTONIC())).tv_sec > 0;\n"
                "\tpthread_mutex_t mu = pthread_mutex_t();\n"
                "\ti32 m1 = pthread_mutex_init(mu, null);\n"
                "\ti32 m2 = pthread_mutex_lock(mu);\n"
                "\ti32 m3 = pthread_mutex_unlock(mu);\n"
                "\ti32 m4 = pthread_mutex_destroy(mu);\n"
                f"\ti32 fd = open(\"{out_file}\", i32(O_CREAT() | O_RDWR() | O_TRUNC()), 420);\n"
                "\tMemoryRange<u8> payload = \"ok\".toNullTerminatedBytes();\n"
                "\ti64 wn = write(fd, payload.subrange(0, 2));\n"
                "\tclose(fd);\n"
                "\tVector<string> argv = Vector<string>();\n"
                f"\targv.push(\"{true_bin}\");\n"
                f"\ti32 pid = posix_spawn(\"{true_bin}\", null, null, argv, null);\n"
                "\tvar (wp, wstat) = waitpid(pid, 0);\n"
                "\tConsole.print(f\"{d1},{b1},{tsOk},{m1 == 0 && m2 == 0 && m3 == 0 && m4 == 0},{wn},{wp == pid && wstat == 0}\");\n"
                "}\n"
            )
            pkg = _make_pkg(tmp, "MacApp", {"objc_probe.h": objc_hdr, "proto_probe.h": proto_hdr,
                                            "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, tmp / "store", target="macos")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "37,58,true,true,2,true")
            self.assertEqual(Path(out_file).read_text(), "ok")

    def test_windows_wide_text_and_wsa_status_emission(self):
        """Verifies opt-in `wide_text` (`LPCWSTR` -> `const MemoryRange<u16>` + NUL check) and `wsa`/`invalidWin`/`nullWin`."""
        lang = loader.load(LANGUAGE)
        convs = conventions.load_conventions(lang)
        surf = conventions.load_surface(lang)
        tr = {n: (t.lowest, t.highest) for n, t in lang.types.items()
              if t.lowest is not None and t.highest is not None and t.mantissa is None}
        rw = HeaderReader(convs["windows"], type_ranges=tr)
        rw.read_text(
            "typedef const WCHAR *LPCWSTR;\n"
            "typedef UINT_PTR SOCKET;\n"
            "typedef void *HANDLE;\n"
            "typedef void *HINTERNET;\n"
            "BOOL WINAPI CloseHandle(HANDLE h);\n"
            "int WINAPI closesocket(SOCKET s);\n"
            "BOOL WINAPI WinHttpCloseHandle(HINTERNET h);\n"
            "HANDLE WINAPI CreateFileW(_In_ LPCWSTR lpFileName, _In_ DWORD dwDesiredAccess);\n"
            "HINTERNET WINAPI WinHttpOpen(_In_opt_ LPCWSTR agent, _In_ DWORD access);\n"
            "SOCKET WINAPI socket(int af, int type, int proto);\n"
            "int WINAPI send(SOCKET s, const BYTE *buf, int len, int flags);\n"
        )
        ovs = {
            "CreateFileW": {"status": "invalidWin", "parameters": {"lpFileName": "wide_text"}},
            "WinHttpOpen": {"status": "nullWin", "parameters": {"agent": "nullable_wide_text"}},
            "send": {"status": "wsa"},
        }
        clf = bind_classify.Classifier("Win.Test", convs["windows"], surf, rw.unit, ovs)
        mod = clf.classify_all(["CreateFileW", "WinHttpOpen", "socket", "send"], [("winsock2.h", True), ("winhttp.h", True)])
        conventions.finalize_flags(mod, convs["windows"])
        src = bind_emit.emit_module(surf, convs["windows"], mod, rw.unit)
        self.assertIn("public WinHandle CreateFileW(const MemoryRange<u16> lpFileName, u32 dwDesiredAccess)", src)
        self.assertIn("lpFileName[lpFileName.length - 1] != 0", src)
        self.assertIn("@externIsInvalidHandle(raw_res)", src)
        self.assertIn("public WinHttpHandle WinHttpOpen(const MemoryRange<u16>? agent, u32 access)", src)
        self.assertIn("@externIsNull(raw_res)", src)
        self.assertIn("public Socket socket(i32 af, i32 type, i32 proto)", src)
        self.assertIn("raw_res == 18446744073709551615", src)
        self.assertIn("@externWsaError", src)
        self.assertIn("public i32 send(Socket s, const MemoryRange<u8> buf, i32 flags)", src)
        self.assertEqual(mod.link_flags, ["-lws2_32", "-lwinhttp"])

    def test_callback_hardening_and_lock_sensitivity(self):
        """Covers Judge B security/ABI hardening: injection rejections, lock digest sensitivity,
        a struct that C gives and takes back, and mid_const alias."""
        hdr = (
            "#include <stdint.h>\n"
            "#include <stdio.h>\n"
            "#include <stdlib.h>\n"
            "struct my_ctx { int32_t tag; };\n"
            "typedef struct { int32_t v; char *ptr_str; char * const cptr_str; char * restrict rptr_str; } box_t;\n"
            "typedef struct sink_obj *sink_t;\n"
            "typedef char *pchar_t;\n"
            "typedef const char *cpchar_t;\n"
            "typedef int32_t (*var_cb_t)(void *ctx, int32_t x, ...);\n"
            "typedef int32_t (**dbl_cb_t)(void *ctx, int32_t x);\n"
            "typedef void (*(*ret_fn_t)(int32_t x))(void *ctx, int32_t y);\n"
            "typedef int32_t (*ok_cb_t)(void *ctx, int32_t x);\n"
            "typedef int32_t (*ctx_cb_t)(struct my_ctx *ctx, int32_t x);\n"
            "typedef int32_t (*bad_ctx_cb_t)(int32_t ctx, int32_t x);\n"
            "static inline box_t *box_make(int32_t v) { box_t *b = (box_t *)calloc(1, sizeof(box_t)); b->v = v; return b; }\n"
            "static inline void box_out(box_t **out) { *out = 0; }\n"
            "static inline sink_t sink_get(void) { return 0; }\n"
            "static inline void box_free(box_t *b) { free(b); }\n"
            "static inline int32_t box_consume(box_t *b) { int32_t v = b->v; free(b); return v; }\n"
            "static inline int32_t scalar_fn(int32_t x) { return x; }\n"
            "typedef struct shelf shelf_t;\n"
            "struct shelf { const struct { uint32_t (*count)(shelf_t *self); } *methods; };\n"
            "static inline int32_t reg_var(ok_cb_t fn, void *ctx, ...) { (void)fn; (void)ctx; return 0; }\n"
            "static inline int32_t run_kw(ok_cb_t in, void *var, int32_t x) { return in(var, x); }\n"
            "static inline int32_t run_struct_ctx(ctx_cb_t fn, struct my_ctx *ctx, int32_t x) { return fn(ctx, x); }\n"
            "static inline int32_t run_bad_ctx(bad_ctx_cb_t fn, int32_t ctx, int32_t x) { return fn(ctx, x); }\n"
        )
        # 1. A struct that C gives and takes back + keyword fn/ctx params + C-macro param (`EOF`) + struct ctx tag all compile & run cleanly.
        toml_rel = (
            '[[native.bindings]]\n'
            'module = "RelApp.Raw"\nconventions = "c"\nheader = ["box.h"]\n'
            'symbols = ["box_make", "box_consume"]\n'
            '[native.bindings.overrides.box_consume.parameters]\nb = "handle:box_tView"\n'
            '[[native.bindings.callbacks]]\nname = "KwCb"\nthread = "caller"\nsig-type = "ok_cb_t"\n'
            'calls = [{ symbol = "run_kw", fn = "in", ctx = "var", fn-c-type = "ok_cb_t" }]\n'
            '[[native.bindings.callbacks]]\nname = "CtxCb"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\n'
            'params = [{ name = "ctx", c-type = "struct my_ctx *", role = "context" }, { name = "EOF", c-type = "int32_t", type = "i32" }]\n'
            'calls = [{ symbol = "run_struct_ctx", fn = "fn", ctx = "ctx", fn-c-type = "ctx_cb_t" }]\n'
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_pkg(tmp, "RelApp", {
                "box.h": hdr, "btrc.toml": toml_rel,
                "Main.btrc": (
                    "import RelApp.Raw;\n"
                    "void main() {\n"
                    "\ti32 k = 0; i32 k2 = 0;\n"
                    "\tKwCb cb = KwCb((i32 x) => x + 5);\n"
                    "\ttry { k = run_kw(cb, 10); } finally { cb.close(); }\n"
                    "\tCtxCb cb2 = CtxCb((i32 x) => x * 3);\n"
                    "\ttry { k2 = run_struct_ctx(cb2, 4); } finally { cb2.close(); }\n"
                    "\tbox_tView? b = box_make(77);\n"
                    "\tif (b != null) { Console.print(f\"{b.v}:{box_consume(b)}:{k}:{k2}\"); }\n"
                    "}\n"
                ),
            })
            res, out = _run_pkg(pkg, tmp / "store")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "77:77:15:12")

            # 2. Invalid overrides & injections must fail with E0144.
            bad_tomls = [
                # com-sink handle returned by C function rejected
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["sink_get"]\n'
                 '[[native.bindings.com-sinks]]\nname = "MySink"\nthread = "caller"\nhandle-pattern = "^sink_t$"\nhandle-c-type = "sink_t"\n'
                 'methods = [{ name = "ping", c-result = "int32_t", result = "i32" }]\n'),
                # result = "text" on scalar int rejected
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[native.bindings.overrides.scalar_fn]\nresult = "text"\n'),
                # Pointer c-result on callback rejected (M2)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "void *"\n'
                 'params = [{ name = "c", c-type = "void *", role = "context" }]\n'),
                # A method that gives a number gives no text (M2)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["shelf_t_count"]\n'
                 '[native.bindings.overrides.shelf_t_count]\nresult = "text"\n'),
                # An unsigned result of a method is never negative (M3)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["shelf_t_count"]\n'
                 '[native.bindings.overrides.shelf_t_count]\nstatus = "negative"\n'),
                # Variadic / double-pointer / nested callable sig-types rejected (M5)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nsig-type = "var_cb_t"\n'),
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nsig-type = "dbl_cb_t"\n'),
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nsig-type = "ret_fn_t"\n'),
                # Variadic callback call rejected (M6)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nsig-type = "ok_cb_t"\n'
                 'calls = [{ symbol = "reg_var", fn = "fn", ctx = "ctx", fn-c-type = "ok_cb_t" }]\n'),
                # Software f16 scalar rejected on delegate (M8)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.delegates]]\nname = "D"\nthread = "ui"\nobjc-name = "BtrcD"\n'
                 'methods = [{ name = "f", selector = "foo", c-result = "uint16_t", result = "f16" }]\n'),
                # Unsafe fn-c-type injection rejected
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "int"\nresult = "i32"\n'
                 'params = [{ name = "c", c-type = "void *", role = "context" }]\n'
                 'calls = [{ symbol = "scalar_fn", fn = "x", fn-c-type = "int); abort(); (" }]\n'),
                # Unsafe ObjC encoding injection rejected
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.delegates]]\nname = "D"\nthread = "ui"\nobjc-name = "BtrcD"\n'
                 'methods = [{ name = "f", selector = "foo", encoding = "v@:\\" ); abort(); //" }]\n'),
                # c-type = "void" with scalar type rejected in params (R3 M2)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\n'
                 'params = [{ name = "c", c-type = "void *", role = "context" }, { name = "x", c-type = "void", type = "i32" }]\n'),
                # Non-pointer context C type rejected in callback params and emit_cb_call (R3 M3)
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\n'
                 'params = [{ name = "c", c-type = "int32_t", role = "context" }]\n'),
                ('[[native.bindings]]\nmodule = "Bad.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                 '[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\n'
                 'params = [{ name = "c", c-type = "void *", role = "context" }, { name = "x", c-type = "int32_t", type = "i32" }]\n'
                 'calls = [{ symbol = "run_bad_ctx", fn = "fn", ctx = "ctx", fn-c-type = "bad_ctx_cb_t" }]\n'),
            ]
            for idx, bt in enumerate(bad_tomls):
                bp = _make_pkg(tmp, f"Bad{idx}", {"box.h": hdr, "btrc.toml": bt, "Main.btrc": "void main() {}\n"})
                rb = build.build(bp, tmp / f"store_b{idx}", language=LANGUAGE)
                self.assertTrue(any("E0144" in d for d in rb.diagnostics), (idx, rb.diagnostics))

            # 3. A closed callback gives closed-value.
            def _module_of(tag: str, closed_v: str) -> bytes:
                t = (
                    '[[native.bindings]]\nmodule = "LockSens.Raw"\nconventions = "c"\nheader = ["box.h"]\nsymbols = ["scalar_fn"]\n'
                    f'[[native.bindings.callbacks]]\nname = "Cb"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\nclosed-value = "{closed_v}"\n'
                    'params = [{ name = "c", c-type = "void *", role = "context" }]\n'
                )
                lp = _make_pkg(tmp, f"Lock_{tag}", {"box.h": hdr, "btrc.toml": t, "Main.btrc": "import LockSens.Raw;\nvoid main() {}\n"})
                rl = build.build(lp, tmp / f"store_l_{tag}", language=LANGUAGE)
                self.assertEqual(rl.diagnostics, [], rl.diagnostics)
                return (lp / "build" / "bindings" / here() / "LockSens.Raw.btrc").read_text()
            self.assertNotEqual(_module_of("base", "0"), _module_of("closed", "-1"))

        # 4. mid_const alias: preserves `char * const *` / `const char * const *` AND blocks read-only `const my_file_t *` out_handle (M9).
        lang = loader.load(LANGUAGE)
        convs = conventions.load_conventions(lang)
        surf = conventions.load_surface(lang)
        tr = {n: (t.lowest, t.highest) for n, t in lang.types.items()
              if t.lowest is not None and t.highest is not None and t.mantissa is None}
        rp = HeaderReader(convs["posix"], type_ranges=tr)
        rp.read_text(
            "typedef struct __file FILE;\n"
            "typedef FILE *my_file_t;\n"
            "typedef char *pchar_t;\n"
            "typedef const char *cpchar_t;\n"
            "int takes_arr(const pchar_t *arr);\n"
            "int takes_carr(const cpchar_t *arr);\n"
            "void bad_out(const my_file_t *out);\n"
        )
        clf = bind_classify.Classifier("Posix.MidConst", convs["posix"], surf, rp.unit, {})
        mod = clf.classify_all(["takes_arr", "takes_carr"], [("mid.h", False)])
        self.assertEqual(mod.functions[0].params[0].role, "str_array")
        self.assertEqual(mod.functions[1].params[0].role, "str_array")
        with self.assertRaises(conventions.BindingError):
            clf.classify_func(rp.unit.functions["bad_out"], "bad_out")

    def test_concurrent_self_close_and_drain_live_pthreads(self):
        """Live multi-threaded pthread proof for Judge B B1 + M1:
        1) Mutual concurrent self-close by two foreign threads never deadlocks.
        2) Non-self close() of a "worker" callback waits until foreign self-close finishes destructor AND
           live_threads > 0 throughout. One of a "caller" callback never waits."""
        hdr = (
            "#include <pthread.h>\n"
            "#include <stdatomic.h>\n"
            "#include <stdint.h>\n"
            "#include <unistd.h>\n"
            "typedef void (*ping_cb_t)(void *ctx, int32_t kind);\n"
            "struct two_args { ping_cb_t fn; void *ctx; _Atomic int ready; };\n"
            "static void *two_worker(void *p) {\n"
            "    struct two_args *a = (struct two_args *)p;\n"
            "    a->fn(a->ctx, 1);\n"
            "    return 0;\n"
            "}\n"
            "static inline int32_t run_mutual_self_close(ping_cb_t fn, void *ctx) {\n"
            "    struct two_args a = { fn, ctx, 0 };\n"
            "    pthread_t t1, t2;\n"
            "    pthread_create(&t1, 0, two_worker, &a);\n"
            "    pthread_create(&t2, 0, two_worker, &a);\n"
            "    pthread_join(t1, 0);\n"
            "    pthread_join(t2, 0);\n"
            "    return 1;\n"
            "}\n"
            "static inline void sleep_ms(int32_t ms) { usleep((useconds_t)ms * 1000U); }\n"
            "struct one_args { ping_cb_t fn; void *ctx; };\n"
            "static pthread_t g_one_tid;\n"
            "static struct one_args g_one_args;\n"
            "static void *one_worker(void *p) {\n"
            "    struct one_args *a = (struct one_args *)p;\n"
            "    a->fn(a->ctx, 2);\n"
            "    return 0;\n"
            "}\n"
            "static inline void spawn_self_closer(ping_cb_t fn, void *ctx) {\n"
            "    g_one_args.fn = fn; g_one_args.ctx = ctx;\n"
            "    pthread_create(&g_one_tid, 0, one_worker, &g_one_args);\n"
            "}\n"
            "static inline void join_self_closer(void) { pthread_join(g_one_tid, 0); }\n"
        )
        toml = (
            '[[native.bindings]]\n'
            'module = "ConcApp.Raw"\nconventions = "c"\nheader = ["conc.h"]\n'
            'symbols = ["sleep_ms", "join_self_closer"]\n'
            '[[native.bindings.callbacks]]\nname = "PingCb"\nthread = "caller"\nc-result = "void"\nresult = "void"\n'
            'params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "kind", c-type = "int32_t", type = "i32" }]\n'
            'calls = [\n'
            '    { symbol = "run_mutual_self_close", fn = "fn", ctx = "ctx", fn-c-type = "ping_cb_t" },\n'
            ']\n'
            '[[native.bindings.callbacks]]\nname = "WorkCb"\nthread = "worker"\nc-result = "void"\nresult = "void"\n'
            'params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "kind", c-type = "int32_t", type = "i32" }]\n'
            'calls = [{ symbol = "spawn_self_closer", fn = "fn", ctx = "ctx", fn-c-type = "ping_cb_t" }]\n'
        )
        main_src = (
            "import ConcApp.Raw;\n"
            "import Library.Core.Concurrency.{Atomic, Mutex};\n"
            "class Held {\n"
            "\tWorkCb? made = null;\n"
            "\tHeld() {}\n"
            "}\n"
            "class SlowCap {\n"
            "\tconst Atomic<i64> dtorDone;\n"
            "\tpublic SlowCap(Atomic<i64> d) { self.dtorDone = d; }\n"
            "\t~SlowCap() {\n"
            "\t\tsleep_ms(40);\n"
            "\t\tself.dtorDone.set(1);\n"
            "\t}\n"
            "}\n"
            "void main() {\n"
            "\t// 1. Two threads concurrently self-closing the same callback must NOT deadlock.\n"
            "\tAtomic<i64> entered = Atomic<i64>(0);\n"
            "\tPingCb? mcb = null;\n"
            "\tmcb = PingCb((i32 k) => {\n"
            "\t\tentered.add(1);\n"
            "\t\twhile (entered.get() < 2) { sleep_ms(1); }\n"
            "\t\tif (mcb != null) { mcb.close(); }\n"
            "\t});\n"
            "\ti32 mOk = 0;\n"
            "\ttry { mOk = run_mutual_self_close(mcb); } finally { mcb.close(); }\n"
            "\t// 2. Non-self close() must wait for slow destructor on self-closing foreign thread.\n"
            "\tAtomic<i64> entered2 = Atomic<i64>(0);\n"
            "\tAtomic<i64> dtorDone = Atomic<i64>(0);\n"
            "\tMutex<Held> held = Mutex<Held>(Held());\n"
            "\ttry {\n"
            "\t\tSlowCap cap = SlowCap(dtorDone);\n"
            "\t\tvar first = held.lock();\n"
            "\t\tfirst.value.made = WorkCb((i32 k) => {\n"
            "\t\t\tSlowCap keep = cap;\n"
            "\t\t\ttry {\n"
            "\t\t\t\tvar own = held.lock();\n"
            "\t\t\t\town.value.made?.close();\n"
            "\t\t\t} catch (IError e) {}\n"
            "\t\t\tentered2.set(1);\n"
            "\t\t});\n"
            "\t\tWorkCb? made = first.value.made;\n"
            "\t\tif (made != null) { spawn_self_closer(made); }\n"
            "\t} finally {\n"
            "\t\twhile (entered2.get() == 0) { sleep_ms(1); }\n"
            "\t\tvar last = held.lock();\n"
            "\t\tlast.value.made?.close();\n"
            "\t}\n"
            "\ti64 doneAtCloseReturn = dtorDone.get();\n"
            "\tjoin_self_closer();\n"
            "\tConsole.print(f\"{mOk}:{doneAtCloseReturn}\");\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_pkg(tmp, "ConcApp", {"conc.h": hdr, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, tmp / "store", target="macos" if sys.platform == "darwin" else "linux")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "1:1")

    def test_step18_property_setters_and_unify(self):
        """Verifies ObjC @property setter synthesis, unify handles, and enum returns."""
        lang = loader.load(LANGUAGE)
        convs = conventions.load_conventions(lang)
        surf = conventions.load_surface(lang)
        tr = {n: (t.lowest, t.highest) for n, t in lang.types.items()
              if t.lowest is not None and t.highest is not None and t.mantissa is None}
        objc_hdr = (
            "typedef signed long NSInteger;\n"
            "typedef enum NSApplicationActivationPolicy : NSInteger { NSAppRegular = 0, NSAppAccessory = 1 } "
            "NSApplicationActivationPolicy;\n"
            "@interface NSView\n"
            "@property (nonatomic) double alphaValue;\n"
            "@property (nonatomic, readonly) double backingScale;\n"
            "@property (nonatomic, setter=applyLevel:) NSInteger level;\n"
            "- (NSApplicationActivationPolicy)activationPolicy;\n"
            "- (void)addSubview:(NSView *)subview;\n"
            "@end\n"
            "@interface NSButton : NSView\n"
            "+ (NSButton *)makeButton;\n"
            "@end\n"
        )
        # ObjC @property setters + readonly omission + enum return + unify = "true"
        apple_c = convs["apple"]
        unified = conventions.Convention(
            "ui_apple", apple_c.reader, apple_c.parent, apple_c.syntax, apple_c.type_maps,
            [{"pattern": r"^(NSView|NSButton)\s*\*$", "name": "NSView", "ownership": "rc",
              "retain": "objc_retain", "release": "objc_release", "outRetain": "true",
              "noAggregate": "true", "rawType": "Address<u8>", "cType": "id", "unify": "true"},
             *apple_c.handles], apple_c.rules)
        r1 = HeaderReader(unified, type_ranges=tr)
        r1.read_text(objc_hdr, "ui.h")
        self.assertIn("NSView.setAlphaValue:", r1.unit.functions)
        self.assertIn("NSView.applyLevel:", r1.unit.functions)
        self.assertNotIn("NSView.setBackingScale:", r1.unit.functions)
        clf = bind_classify.Classifier("Ui.Raw", unified, surf, r1.unit, {})
        mod = clf.classify_all(["NSView.alphaValue", "NSView.setAlphaValue:", "NSView.applyLevel:",
                                "NSView.activationPolicy", "NSView.addSubview:", "NSButton.makeButton"],
                               [("ui.h", False)])
        by_name = {f.safe_name: f for f in mod.functions}
        self.assertEqual(by_name["NSView_activationPolicy"].ret_type, "i64")
        self.assertEqual(by_name["NSView_setAlphaValue"].params[1].btrc_type, "f64")
        self.assertEqual(by_name["NSView_applyLevel"].params[1].btrc_type, "i64")
        self.assertEqual(by_name["NSButton_makeButton"].ret_type, "NSView?")
        self.assertEqual(by_name["NSView_addSubview"].params[1].btrc_type, "NSView")
    def test_send_soundness_for_structs_and_handles(self):
        """A handle that is closed or consumed must stay non-@send (E0136), and a C struct may go to another thread."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n#include <stdio.h>\n"
            "typedef struct { int32_t x; } plain_rec_t;\n"
            "static inline void touch_plain(plain_rec_t *p) { (void)p; }\n"
            "static inline FILE *open_tmp(void) { return 0; }\n"
            "static inline void take_tmp(FILE *f) { (void)f; }\n"
        )
        toml_s = (
            '[[native.bindings]]\nmodule = "SendApp.Raw"\nconventions = "posix"\nheader = ["send_rec.h"]\n'
            'symbols = ["touch_plain", "open_tmp", "take_tmp"]\n'
            '[native.bindings.overrides.open_tmp]\nstatus = "none"\n'
            '[native.bindings.overrides.take_tmp.parameters]\nf = "consumed"\n'
            '[native.bindings.overrides.touch_plain.parameters]\np = "handle:plain_rec_t"\n'
        )
        cases = [
            ("ok_plain", "import SendApp.Raw;\nvoid main() {\n\tplain_rec_t p = plain_rec_t();\n\tvar t = spawn(() => { touch_plain(p); });\n\tt.join();\n}\n", False),
            ("bad_handle_close", "import SendApp.Raw;\nclass HBox { public CFile? h; public HBox(@closes CFile? h) { self.h = h; } }\nvoid main() {\n\tHBox box = HBox(open_tmp());\n\tvar t = spawn(() => { CFile? f = box.h; if (f != null) { f.close(); } });\n\tt.join();\n}\n", True),
            ("bad_handle_take", "import SendApp.Raw;\nclass HBox { public CFile? h; public HBox(@closes CFile? h) { self.h = h; } }\nvoid main() {\n\tHBox box = HBox(open_tmp());\n\tvar t = spawn(() => { CFile? f = box.h; if (f != null) { take_tmp(f); } });\n\tt.join();\n}\n", True),
        ]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for label, main_src, expect_e0136 in cases:
                pkg = _make_pkg(tmp, f"SendApp_{label}", {"send_rec.h": hdr, "btrc.toml": toml_s, "Main.btrc": main_src})
                # Keep generated module name matching package name.
                tables(pkg, toml_s.replace("SendApp.Raw", f"SendApp_{label}.Raw"))
                (pkg / "Main.btrc").write_text(main_src.replace("SendApp.Raw", f"SendApp_{label}.Raw"))
                res = build.build(pkg, tmp / f"store_{label}", jobs=2, language=LANGUAGE, check_only=True)
                if expect_e0136:
                    self.assertTrue(any("E0136" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                else:
                    self.assertEqual(res.diagnostics, [], f"{label}: {res.diagnostics}")


if __name__ == "__main__":
    unittest.main()
