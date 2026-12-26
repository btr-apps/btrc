"""Round-2 tests for Cross-Platform Binder Primitives (4 downstream unblockers + 7 Soundness P0s):
1. Vulkan/CUDA typed `[[native.bindings.handle-arrays]]` (dispatchable ptr, non-dispatchable u64, rc, unique,
   two-call enum, pointer field of a struct, C11 width check).
2. D3D12 struct & callback handle materialization + real Windows `comRuntime` AddRef/Release vtable helpers
   (no fake `IUnknown_AddRef` header prototypes) + non-handle materialization rejection.
3. Real JAR resilience (`META-INF/`, `module-info.class`, `package-info.class`, control-byte `ConstantValue`,
   `setdefault` simple-name stability) + Android JNI UTF-8<->UTF-16 emoji/NUL roundtrip, 0-arg static/ctor
   zero-UB compile & live C11 run, copy exception clearing, `finally` GlobalRef release, non-null handle guard.
4. Soundness P0s: `emit_cb_call` erased `void *` rejection & collision check, `emit_com_call` ptr/const/struct
   strictness, `@abiInout` on C-FFI & COM `out_scalar`, `void const*` tokenization, untagged `enum` vs `struct` namespace
   isolation, and `_Static_assert` enum buffer element width guard.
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
from manifests import manifest, nothing_newer, tables  # noqa: E402
from tests import real_headers  # noqa: E402

LANGUAGE, CORE = ROOT / "spec", ROOT / "stdlib" / "Core"


def _make_pkg(tmp: Path, name: str, files: dict[str, str]) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath(CORE.resolve(), pkg)
    files = {**files, "btrc.toml": f"{files.get('btrc.toml', '')}\n" + manifest(name, folders={"Library.Core": rel_core})}
    for rel, text in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return pkg


def _run_pkg(pkg: Path, store: Path, target: str = "", check_only: bool = False) -> tuple[build.Result, str]:
    kw = {"target": target} if target else {}
    res = build.build(pkg, store, language=LANGUAGE, check_only=check_only, **kw)
    out = ""
    if not check_only and not res.diagnostics and res.executable is not None:
        proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"executable failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
        out = proc.stdout
    return res, out


def _windows_binding(module: str, header: str) -> str:
    """MinGW defines the types and calling conventions of these declarations."""
    return (f'[[native.bindings]]\nmodule = "{module}"\nconventions = "windows"\n'
            f'sdk-header = ["windef.h", "basetyps.h"]\nheader = ["{header}"]\n')


def _has_diag(res: build.Result, code: str, substr: str = "") -> bool:
    return any(code in str(d) and substr in str(d) for d in res.diagnostics)


def _u2(v: int) -> bytes:
    return v.to_bytes(2, "big")


def _u4(v: int) -> bytes:
    return v.to_bytes(4, "big")


def _build_class(cls_name: str, methods: list[tuple[int, str, str, list[str]]],
                 str_consts: list[tuple[str, str]] = ()) -> bytes:
    """Minimal JVMS §4 classfile builder supporting methods, annotations, and string ConstantValues."""
    pool: list[bytes] = [b""]
    utf_cache: dict[str, int] = {}

    def add_utf8(s: str) -> int:
        if s not in utf_cache:
            b = s.encode("utf-8")
            pool.append(b"\x01" + _u2(len(b)) + b)
            utf_cache[s] = len(pool) - 1
        return utf_cache[s]

    def add_cls(name: str) -> int:
        idx = add_utf8(name)
        pool.append(b"\x07" + _u2(idx))
        return len(pool) - 1

    def add_str(s: str) -> int:
        idx = add_utf8(s)
        pool.append(b"\x08" + _u2(idx))
        return len(pool) - 1

    this_c = add_cls(cls_name)
    sup_c = add_cls("java/lang/Object")
    cv_attr = add_utf8("ConstantValue") if str_consts else 0
    rva_attr = add_utf8("RuntimeVisibleAnnotations") if any(a for _, _, _, a in methods) else 0
    s_desc = add_utf8("Ljava/lang/String;") if str_consts else 0
    f_rows = [(add_utf8(fn), s_desc, add_str(sv)) for fn, sv in str_consts]
    m_rows = [(acc, add_utf8(mn), add_utf8(md), [add_utf8(a) for a in anns]) for acc, mn, md, anns in methods]
    out = bytearray(b"\xca\xfe\xba\xbe\x00\x00\x00\x34")
    out += _u2(len(pool))
    for item in pool[1:]:
        out += item
    out += _u2(0x0021) + _u2(this_c) + _u2(sup_c) + _u2(0)
    out += _u2(len(f_rows))
    for ni, di, vi in f_rows:
        out += _u2(0x0019) + _u2(ni) + _u2(di) + _u2(1) + _u2(cv_attr) + _u4(2) + _u2(vi)
    out += _u2(len(m_rows))
    for acc, ni, di, ann_ids in m_rows:
        out += _u2(acc) + _u2(ni) + _u2(di)
        if ann_ids:
            blob = _u2(len(ann_ids)) + b"".join(_u2(ai) + _u2(0) for ai in ann_ids)
            out += _u2(1) + _u2(rva_attr) + _u4(len(blob)) + blob
        else:
            out += _u2(0)
    out += _u2(0)
    return bytes(out)


class XplatBinderRound2Tests(unittest.TestCase):
    def test_handle_arrays_vulkan_two_call_and_record_fields(self):
        """A1: handle-arrays for dispatchable ptr, non-dispatchable u64, rc, unique, 2-call, record field, lock."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "typedef struct VkPhysicalDevice_T *VkPhysicalDevice;\n"
            "typedef uint64_t VkImage;\n"
            "typedef struct rc_dev_s { int32_t refs; int32_t id; } rc_dev_t;\n"
            "typedef struct uniq_buf_s { int32_t tag; } uniq_buf_t;\n"
            "typedef struct { uint32_t imageCount; const VkImage *pImages; uniq_buf_t * const *pBufs; } vk_submit_t;\n"
            "struct VkPhysicalDevice_T { int32_t gpu_id; };\n"
            "static struct VkPhysicalDevice_T g_gpus[2] = { { 101 }, { 202 } };\n"
            "static rc_dev_t g_rc = { 1, 77 };\n"
            "static int32_t g_uniq_freed = 0;\n"
            "static inline void rc_ret(rc_dev_t *d) { if (d) d->refs += 1; }\n"
            "static inline void rc_rel(rc_dev_t *d) { if (d) d->refs -= 1; }\n"
            "static inline int32_t rc_refs(rc_dev_t *d) { return d ? d->refs : -1; }\n"
            "static inline rc_dev_t *get_rc(void) { g_rc.refs += 1; return &g_rc; }\n"
            "static inline uniq_buf_t *uniq_mk(int32_t t) {\n"
            "    uniq_buf_t *b = (uniq_buf_t *)calloc(1, sizeof(uniq_buf_t)); b->tag = t; return b;\n"
            "}\n"
            "static inline void uniq_free(uniq_buf_t *b) { if (b) { g_uniq_freed += 1; free(b); } }\n"
            "static inline int32_t uniq_tag(uniq_buf_t *b) { return b ? b->tag : -1; }\n"
            "static inline int32_t uniq_freed(void) { return g_uniq_freed; }\n"
            "static inline int32_t gpu_id(VkPhysicalDevice d) { return d ? d->gpu_id : -1; }\n"
            "static inline int32_t vkEnumeratePhysicalDevices(uint32_t *pCount, VkPhysicalDevice *pDevs) {\n"
            "    if (!pDevs) { *pCount = 2; return 0; }\n"
            "    uint32_t n = *pCount < 2 ? *pCount : 2;\n"
            "    for (uint32_t i = 0; i < n; i++) pDevs[i] = &g_gpus[i];\n"
            "    *pCount = n; return 0;\n"
            "}\n"
            "static inline int32_t vkGetSwapchainImagesKHR(uint32_t *pCount, VkImage *pImages) {\n"
            "    if (!pImages) { *pCount = 3; return 0; }\n"
            "    uint32_t n = *pCount < 3 ? *pCount : 3;\n"
            "    for (uint32_t i = 0; i < n; i++) pImages[i] = UINT64_C(1000) + (uint64_t)i;\n"
            "    *pCount = n; return 0;\n"
            "}\n"
            "static inline int32_t fill_rc_arr(rc_dev_t **out_arr) { out_arr[0] = &g_rc; return 0; }\n"
            "static inline int64_t check_submit(const vk_submit_t *s) {\n"
            "    int64_t sum = 0;\n"
            "    for (uint32_t i = 0; i < s->imageCount; i++) sum += (int64_t)s->pImages[i];\n"
            "    if (s->pBufs && s->pBufs[0]) sum += s->pBufs[0]->tag;\n"
            "    return sum;\n"
            "}\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention vkconv;\n"
            '@map(pattern = "^VkPhysicalDevice$", name = "VkPhysicalDevice", ownership = "borrowed", '
            'rawType = "Address<u8>", cType = "VkPhysicalDevice")\nhandle h_gpu;\n'
            '@map(pattern = "^VkImage$", name = "VkImage", ownership = "borrowed", '
            'rawType = "u64", cType = "VkImage")\nhandle h_img;\n'
            '@map(pattern = "^rc_dev_t\\\\s*\\\\*$", name = "RcDev", ownership = "rc", '
            'retain = "rc_ret", release = "rc_rel", cType = "rc_dev_t *")\nhandle h_rc;\n'
            '@map(pattern = "^uniq_buf_t\\\\s*\\\\*$", name = "UniqBuf", ownership = "unique", '
            'release = "uniq_free", cType = "uniq_buf_t *")\nhandle h_uniq;\n'
        )
        toml = (
            '[[native.bindings]]\nmodule = "VkApp.Raw"\nconventions = "vkconv"\nconventions-file = "vk.btrd"\n'
            'header = ["vk.h"]\n'
            'symbols = ["vkEnumeratePhysicalDevices", "vkGetSwapchainImagesKHR", "gpu_id", '
            '"get_rc", "rc_refs", "fill_rc_arr", "uniq_mk", "uniq_tag", "uniq_freed", "check_submit"]\n\n'
            '[native.bindings.overrides.vkEnumeratePhysicalDevices]\nstatus = "negative"\n'
            'parameters = { pCount = "inout", pDevs = "nullable" }\n\n'
            '[native.bindings.overrides.vkGetSwapchainImagesKHR]\nstatus = "negative"\n'
            'parameters = { pCount = "inout", pImages = "nullable" }\n\n'
            '[native.bindings.overrides.get_rc]\nresult = "owned"\n\n'
            '[[native.bindings.handle-arrays]]\nname = "VkPhysicalDeviceArray"\nhandle = "VkPhysicalDevice"\n\n'
            '[[native.bindings.handle-arrays]]\nname = "VkImageArray"\nhandle = "VkImage"\nc-type = "VkImage"\n\n'
            '[[native.bindings.handle-arrays]]\nname = "RcDevArray"\nhandle = "RcDev"\n\n'
            '[[native.bindings.handle-arrays]]\nname = "UniqBufArray"\nhandle = "UniqBuf"\n\n'
            '[native.bindings.fields]\n"vk_submit_t.pImages" = "count:imageCount"\n'
        )
        main_src = (
            "import VkApp.Raw;\n"
            "void main() {\n"
            "\tu32 gn = vkEnumeratePhysicalDevices(u32(0), null);\n"
            "\tVkPhysicalDeviceArray gpus = VkPhysicalDeviceArray(i64(gn));\n"
            "\tu32 gn2 = vkEnumeratePhysicalDevices(gn, gpus);\n"
            "\tVkPhysicalDevice? g0 = gpus.at(0); VkPhysicalDevice? g1 = gpus.at(1);\n"
            "\ti32 gsum = (g0 != null ? gpu_id(g0) : 0) + (g1 != null ? gpu_id(g1) : 0);\n"
            "\tu32 in_n = vkGetSwapchainImagesKHR(u32(0), null);\n"
            "\tVkImageArray imgs = VkImageArray(i64(in_n));\n"
            "\tu32 in_w = vkGetSwapchainImagesKHR(in_n, imgs);\n"
            "\tVkImage? im0 = imgs.at(0); VkImage? im2 = imgs.at(2);\n"
            "\tRcDevArray rca = RcDevArray(1);\n"
            "\ti32 fr = fill_rc_arr(rca);\n"
            "\tRcDev? r1 = rca.at(0);\n"
            "\ti32 rrefs = r1 != null ? rc_refs(r1) : -1;\n"
            "\tUniqBuf? ub = uniq_mk(44);\n"
            "\ti32 subSum = 0; i32 ut = -1; i32 outside = 0; UniqBuf? kept = null;\n"
            "\t{\n"
            "\t\tUniqBufArray uba = UniqBufArray(1);\n"
            "\t\tuba.set(0, ub);\n"
            "\t\tUniqBuf? pinU = uba.at(0);\n"
            "\t\tut = pinU != null ? uniq_tag(pinU) : -1;\n"
            "\t\tvk_submit_t sub = vk_submit_t();\n"
            "\t\tsub.pImages = imgs; sub.pBufs = uba;\n"
            "\t\tsubSum = sub.imageCount == in_w ? i32(check_submit(sub)) : -1;\n"
            "\t\tfor index in [-1, imgs.length] {\n"
            "\t\t\ttry { VkImage? bad = imgs.at(index); } catch (PlatformError e) { outside += 1; }\n\t\t}\n"
            "\t\tfor index in [-1, uba.length] {\n"
            "\t\t\ttry { UniqBuf? bad = uba.at(index); } catch (PlatformError e) { outside += 1; }\n"
            "\t\t\ttry { uba.set(index, ub); } catch (PlatformError e) { outside += 1; }\n\t\t}\n"
            "\t\tkept = uba.at(0);\n"
            "\t}\n"
            "\tub = null;\n"
            "\ti32 early = uniq_freed(); i32 alive = kept != null ? uniq_tag(kept) : -1;\n"
            "\tkept = null;\n"
            '\tConsole.print(f"{gn2}:{gsum}:{in_w}:{im0 != null}:{im2 != null}:{fr}:{rrefs}:{ut}:{subSum}:{outside}:{early}:{alive}:{uniq_freed()}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-harr-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "VkApp", {"vk.h": hdr, "vk.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            # gsum=303, subSum=1000+1001+1002+44=3047, rrefs=2 (g_rc started 1 + retain on at()). Six indexes are outside of
            # an array. An element outlives its array, and C frees it once, when nothing has it any more.
            self.assertEqual(out.strip(), "2:303:3:true:true:0:2:44:3047:6:0:44:1")

            # The module has a class for each of the handle-arrays.
            module = next(p for p in (pkg / "build").rglob("VkApp.Raw.btrc"))
            self.assertIn("class VkImageArray", module.read_text())
            tables(pkg, toml.replace("VkImageArray", "VkImgArr2"))
            (pkg / "Main.btrc").write_text("import VkApp.Raw;\nvoid main() {}\n")
            _run_pkg(pkg, store)
            self.assertIn("class VkImgArr2", module.read_text())

            # Width mismatch (uint32_t for u64 VkImage) caught by C11 compile-time sizeof check!
            tables(pkg,
                '[[native.bindings]]\nmodule = "VkApp.Raw"\nconventions = "vkconv"\nconventions-file = "vk.btrd"\n'
                'header = ["vk.h"]\nsymbols = []\n'
                '[[native.bindings.handle-arrays]]\nname = "BadWidthArr"\nhandle = "VkImage"\nc-type = "uint32_t"\n'
            )
            r_badw, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(r_badw, "E0900"), r_badw.diagnostics)

    def test_a_place_for_a_pointer_takes_a_number(self):
        """Options of C libraries have numbers and pointers in one list of `void *`. A place gives up what it had."""
        header = (
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "static int32_t g_freed = 0;\n"
            "static inline void *box_make(int32_t tag) { int32_t *box = malloc(sizeof(int32_t)); *box = tag; return box; }\n"
            "static inline void box_free(void *box) { g_freed += 1; free(box); }\n"
            "static inline int32_t boxes_freed(void) { return g_freed; }\n"
            "static inline int64_t number_in(void **values, int32_t at) { return (int64_t)(intptr_t)values[at]; }\n"
            "static inline int32_t tag_in(void **values, int32_t at) { return *(int32_t *)values[at]; }\n"
        )
        main = """import NumApp.Raw;

void main() {
	Values values = Values(2);
	Box? first = box_make(7);
	values.set(0, first);
	first = null;
	i32 held = boxes_freed();
	values.setNumber(0, 4096);
	Console.print(f"{held} {boxes_freed()} {number_in(values, 0)} {values.at(0) == null}");
	values.setNumber(1, 5);
	values.setNumber(1, 6);
	i64 number = number_in(values, 1);
	Box? second = box_make(9);
	values.set(1, second);
	second = null;
	Console.print(f"{number} {tag_in(values, 1)} {values.at(1) != null} {boxes_freed()} {values.at(0) == null}");
	values.set(1, null);
	i32 outside = 0;
	for index in [-1, values.length] {
		try { values.setNumber(index, 1); } catch (PlatformError e) { outside += 1; }
	}
	Console.print(f"{boxes_freed()} {number_in(values, 1)} {outside}");
}
"""
        for ownership in ('ownership = "unique", release = "box_free"', 'ownership = "borrowed"'):
            toml = ('[[native.bindings]]\nmodule = "NumApp.Raw"\nheader = ["num.h"]\n'
                    'symbols = ["box_make", "box_free", "boxes_freed", "number_in", "tag_in"]\n'
                    'handle-arrays = [{ name = "Values", handle = "Box", c-type = "void *" }]\n\n'
                    f'[native.bindings.resources]\nBox = {{ types = ["void *"], {ownership} }}\n')
            with self.subTest(ownership), tempfile.TemporaryDirectory(prefix="btrc-numbers-") as folder:
                package = _make_pkg(Path(folder), "NumApp", {"num.h": header, "btrc.toml": toml, "Main.btrc": main})
                result, printed = _run_pkg(package, Path(folder) / "store")
                self.assertEqual(result.diagnostics, [])
                freed = 1 if "unique" in ownership else 0
                self.assertEqual(printed.splitlines(), [f"0 {freed} 4096 true", f"6 9 true {freed} true", f"{2 * freed} 0 2"])

    def test_d3d12_record_callback_materialization_and_com_runtime(self):
        """A2 + A3 + B5: D3D12 record/cb handle materialization, real comRuntime prelude, non-handle rejection."""
        hdr = (
            "#include <stdint.h>\n"
            "typedef struct ID3D12Device ID3D12Device;\n"
            "typedef struct ID3D12Resource ID3D12Resource;\n"
            "typedef enum { IE_A = 1 } IBadEnum;\n"
            "typedef struct { ID3D12Resource *pResource; uint32_t subresource; } d3d_barrier_t;\n"
            "HRESULT WINAPI CreateD3DDev(_COM_Outptr_ ID3D12Device **ppDev);\n"
        )
        toml = (
            _windows_binding("DxApp.Raw", "dx.h")
            + 'symbols = ["CreateD3DDev", "d3d_barrier_t"]\n\n'
            '[[native.bindings.callbacks]]\nname = "WinMsgCb"\nthread = "caller"\n'
            'params = [\n'
            '    { name = "ctx", role = "context", c-type = "void *" },\n'
            '    { name = "hwnd", role = "handle", handle = "HWND", c-type = "HWND" },\n'
            ']\n'
        )
        with (self.subTest(target="windows"), real_headers.system("windows", self),
              tempfile.TemporaryDirectory(prefix="btrc-dx-") as td):
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "DxApp", {
                "dx.h": hdr, "btrc.toml": toml,
                "Main.btrc": "import DxApp.Raw;\nvoid touch(d3d_barrier_t b) { ID3D12Resource? r = b.pResource; }\nvoid main() {}\n",
            })
            res, _ = _run_pkg(pkg, store, target="windows", check_only=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            gen_btrc = next(p for p in (pkg / "build").rglob("DxApp.Raw.btrc")).read_text()
            for needle in ("@externComRuntime;", "btrc__com_addref_call__", "btrc__com_release_call__",
                           "public class ID3D12Resource", "public struct HWND"):
                self.assertIn(needle, gen_btrc)
            self.assertNotIn("IUnknown_AddRef", gen_btrc)

            # B5: enum matching `^I[A-Z]...$` cannot be materialized as a COM handle!
            tables(pkg,
                _windows_binding("DxApp.Raw", "dx.h")
                + 'symbols = ["d3d_barrier_t"]\n[native.bindings.fields]\n"d3d_barrier_t.pResource" = "handle:IBadEnum"\n'
            )
            (pkg / "Main.btrc").write_text("import DxApp.Raw;\nvoid main() {}\n")
            r_bad, _ = _run_pkg(pkg, store, target="windows", check_only=True)
            self.assertTrue(_has_diag(r_bad, "E0144", "'handle:IBadEnum' is incompatible"), r_bad.diagnostics)

        # Live C11 execution of `comRuntime` AddRef (slot 1) & Release (slot 2) on a mock COM vtable!
        live_hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "typedef struct IMockObj IMockObj;\n"
            "typedef struct { void (*slots[3])(void); } mock_vtbl_t;\n"
            "struct IMockObj { const mock_vtbl_t *lpVtbl; int32_t refs; };\n"
            "static int32_t g_adds = 0, g_rels = 0;\n"
            "static uint32_t m_add(void *p) { g_adds += 1; return (uint32_t)(++((IMockObj *)p)->refs); }\n"
            "static uint32_t m_rel(void *p) { g_rels += 1; int32_t r = --((IMockObj *)p)->refs; if (r == 0) free(p); return (uint32_t)r; }\n"
            "static const mock_vtbl_t g_mvtbl = {{ NULL, (void (*)(void))m_add, (void (*)(void))m_rel }};\n"
            "static inline IMockObj *mk_mock(void) {\n"
            "    IMockObj *o = (IMockObj *)calloc(1, sizeof(IMockObj)); o->lpVtbl = &g_mvtbl; o->refs = 1; return o;\n"
            "}\n"
            "static inline int32_t get_adds(void) { return g_adds; }\n"
            "static inline int32_t get_rels(void) { return g_rels; }\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-comrt-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "ComRtApp", {
                "c.h": live_hdr,
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "ComRtApp.Raw"\nconventions = "windows"\n'
                    'header = ["c.h"]\nsymbols = ["mk_mock", "get_adds", "get_rels"]\n'
                    '[native.bindings.overrides.mk_mock]\nresult = "owned"\n'
                ),
                "Main.btrc": (
                    "import ComRtApp.Raw;\n"
                    "void useOnce() { IMockObj? o = mk_mock(); }\n"
                    "void main() {\n\tuseOnce();\n\tConsole.print(f\"{get_adds()}:{get_rels()}\");\n}\n"
                ),
            })
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "0:1")

    def test_real_jar_resilience_and_android_jni_utf16_zero_arg(self):
        """A4 + B6 + B7 + B8: JAR skip rules, UTF-8<->UTF-16 emoji/NUL JNI roundtrip, 0-arg UB fix, finally release."""
        cc = shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(cc, "C11 compiler required")
        old_sdk = os.environ.get("SDKROOT")
        try:
            with tempfile.TemporaryDirectory(prefix="btrc-jar2-") as td:
                tmp, store = Path(td), Path(td) / "store"
                sdk = tmp / "sdk"
                jar_p = sdk / "android.jar"
                jar_p.parent.mkdir(parents=True)
                nothing_newer(jar_p)
                with zipfile.ZipFile(jar_p, "w") as zf:
                    zf.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n")
                    zf.writestr("META-INF/versions/9/module-info.class", b"NOT_A_VALID_CLASS_MUST_SKIP")
                    zf.writestr("android/app/package-info.class", b"ALSO_MUST_SKIP")
                    zf.writestr("a/DupCls.class", _build_class("a/DupCls", [(0x0009, "who", "()I", [])]))
                    zf.writestr("z/DupCls.class", _build_class("z/DupCls", [(0x0009, "who", "()I", [])]))
                    zf.writestr("android/text/Helper.class", _build_class(
                        "android/text/Helper",
                        [
                            (0x0001, "<init>", "()V", []),
                            (0x0009, "zeroStatic", "()I", []),
                            (0x0009, "echoStr", "(Ljava/lang/String;)Ljava/lang/String;", ["LNonNull;"]),
                            (0x0009, "echoBytes", "([B)[B", ["LNonNull;"]),
                        ],
                        str_consts=[("CTRL_BAD", "bad\x07ctrl"), ("GOOD_STR", "ok")],
                    ))
                os.environ["SDKROOT"] = str(sdk)
                pkg = _make_pkg(tmp, "Jar2App", {
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "Jar2App.Raw"\nconventions = "android"\n'
                        'sdk-jar = ["android.jar"]\n'
                        'symbols = ["DupCls.who", "z/DupCls.who", "Helper.new", "Helper.zeroStatic", '
                        '"Helper.echoStr", "Helper.echoBytes", "Helper.GOOD_STR"]\n'
                    ),
                    "Main.btrc": (
                        "import Jar2App.Raw;\n"
                        "void main() {\n"
                        "\tHelper h = Helper_new();\n"
                        "\ti32 z = Helper_zeroStatic();\n"
                        '\tstring s = Helper_echoStr("hi");\n'
                        "\tMemoryRange<u8> b = MemoryRange.allocate<u8>(2);\n"
                        "\tMemoryRange<u8> b2 = Helper_echoBytes(b);\n"
                        '\tConsole.print(f"{DupCls_who()}:{DupCls_who_1()}:{z}:{s}:{b2.length}:{GOOD_STR()}");\n'
                        "}\n"
                    ),
                })
                res = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                gen_btrc = next(p for p in (pkg / "build").rglob("Jar2App.Raw.btrc")).read_text()
                # A4: DupCls.who resolves to a/DupCls (first in sorted order, not overwritten by z/DupCls!).
                self.assertIn('@externJni("a/DupCls", "who", "()I", "static")', gen_btrc)
                self.assertIn('@externJni("z/DupCls", "who", "()I", "static")', gen_btrc)
                # B8: finally GlobalRef release + non-null handle guard + INT32_MAX check!
                self.assertIn("} finally {\n\t\t\t@externJniReleaseRef(raw_res);", gen_btrc)
                self.assertIn("2147483647", gen_btrc)
                self.assertIn("if (@externIsNull(raw_res)) {\n\t\tthrow PlatformError(\"<init>\", -1);", gen_btrc)

                # Live ISO C11 -pedantic-errors test of UTF-8<->UTF-16 emoji + NUL + 0-arg JNI + OOM clear!
                raw_c = next(Path(p) for p in res.outputs if "Jar2App.Raw" in p).read_text()
                self.assertIn(", { .j = 0 } };", raw_c)
                self.assertIn(") - 2U;", raw_c)
                # Extract the JNI helper functions from raw_c and run them against a mock UTF-16 JNIEnv!
                inc = tmp / "mock_inc"
                inc.mkdir()
                (inc / "jni.h").write_text(
                    "#ifndef MOCK_JNI2_H\n#define MOCK_JNI2_H\n#include <stdint.h>\n"
                    "typedef uint8_t jboolean; typedef int8_t jbyte; typedef uint16_t jchar; typedef int16_t jshort;\n"
                    "typedef int32_t jint; typedef int64_t jlong; typedef float jfloat; typedef double jdouble;\n"
                    "typedef jint jsize; typedef void *jobject; typedef jobject jclass; typedef jobject jstring;\n"
                    "typedef jobject jarray; typedef jarray jbyteArray; typedef void *jmethodID;\n"
                    "typedef union jvalue { jboolean z; jbyte b; jchar c; jshort s; jint i; jlong j; jfloat f; jdouble d; jobject l; } jvalue;\n"
                    "struct JNINativeInterface_; typedef const struct JNINativeInterface_ *JNIEnv;\n"
                    "struct JNINativeInterface_ {\n"
                    "  jboolean (*ExceptionCheck)(JNIEnv *);\n"
                    "  void (*ExceptionClear)(JNIEnv *);\n"
                    "  jobject (*NewGlobalRef)(JNIEnv *, jobject);\n"
                    "  void (*DeleteGlobalRef)(JNIEnv *, jobject);\n"
                    "  void (*DeleteLocalRef)(JNIEnv *, jobject);\n"
                    "  jstring (*NewString)(JNIEnv *, const jchar *, jsize);\n"
                    "  jsize (*GetStringLength)(JNIEnv *, jstring);\n"
                    "  const jchar *(*GetStringChars)(JNIEnv *, jstring, jboolean *);\n"
                    "  void (*ReleaseStringChars)(JNIEnv *, jstring, const jchar *);\n"
                    "};\n#endif\n"
                )
                # Pull btrc__jni_str_new__, btrc__jni_str_len__, btrc__jni_copy_str__ directly from emitted C.
                def _extract_fn(src: str, name: str) -> str:
                    start = src.index(f"static inline ")
                    idx = src.index(name, start)
                    line_start = src.rindex("\n", 0, idx) + 1
                    end = src.index("\n}\n", idx) + len("\n}\n")
                    return src[line_start:end].replace("btrc__jni_env_impl__", "mock_jni_env")

                fns = "\n".join(_extract_fn(raw_c, fn) for fn in (
                    "btrc__utf16_units__(", "btrc__jni_str_new__(", "btrc__jni_str_len__(", "btrc__jni_copy_str__("))
                drv = tmp / "jni_utf16_drv.c"
                drv.write_text(
                    "#include <jni.h>\n#include <stdbool.h>\n#include <stddef.h>\n#include <stdint.h>\n"
                    "#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n"
                    "typedef struct { jchar *data; jsize len; } mock_str_t;\n"
                    "static int g_exc = 0, g_oom_chars = 0, g_freed = 0;\n"
                    "static _Thread_local int64_t btrc__allocations__ = 0;\n"
                    "static jboolean m_ec(JNIEnv *e) { (void)e; return (jboolean)g_exc; }\n"
                    "static void m_clr(JNIEnv *e) { (void)e; g_exc = 0; }\n"
                    "static jobject m_ngr(JNIEnv *e, jobject o) { (void)e; return o; }\n"
                    "static void m_dgr(JNIEnv *e, jobject o) { (void)e; mock_str_t *s = o; if (s) { free(s->data); free(s); g_freed++; } }\n"
                    "static void m_dlr(JNIEnv *e, jobject o) { (void)e; (void)o; }\n"
                    "static jstring m_ns(JNIEnv *e, const jchar *u, jsize n) {\n"
                    "    (void)e; mock_str_t *s = calloc(1, sizeof(mock_str_t));\n"
                    "    s->data = calloc(n > 0 ? (size_t)n : 1U, sizeof(jchar));\n"
                    "    if (n > 0) memcpy(s->data, u, (size_t)n * sizeof(jchar));\n"
                    "    s->len = n; return (jstring)s;\n"
                    "}\n"
                    "static jsize m_gsl(JNIEnv *e, jstring o) { (void)e; return ((mock_str_t *)o)->len; }\n"
                    "static const jchar *m_gsc(JNIEnv *e, jstring o, jboolean *cp) {\n"
                    "    (void)e; (void)cp; if (g_oom_chars) { g_exc = 1; return NULL; } return ((mock_str_t *)o)->data;\n"
                    "}\n"
                    "static void m_rsc(JNIEnv *e, jstring o, const jchar *c) { (void)e; (void)o; (void)c; }\n"
                    "static const struct JNINativeInterface_ g_tbl = { m_ec, m_clr, m_ngr, m_dgr, m_dlr, m_ns, m_gsl, m_gsc, m_rsc };\n"
                    "static JNIEnv g_env = &g_tbl;\n"
                    "static JNIEnv *mock_jni_env(void) { return &g_env; }\n"
                    + fns + "\n"
                    "int main(void) {\n"
                    "    /* ASCII + NUL + 2-byte (U+00E9) + 3-byte (U+4E2D) + 4-byte emoji (U+1F680) */\n"
                    "    const uint8_t in[] = { 'A', 0x00, 0xC3, 0xA9, 0xE4, 0xB8, 0xAD, 0xF0, 0x9F, 0x9A, 0x80, '!' };\n"
                    "    uint8_t *js = btrc__jni_str_new__(in, (int64_t)sizeof(in));\n"
                    "    if (!js) return 1;\n"
                    "    /* UTF-16 length: 'A'(1)+NUL(1)+e'(1)+zhong(1)+rocket(2)+'!'(1) = 7 jchars */\n"
                    "    if (((mock_str_t *)js)->len != 7) return 2;\n"
                    "    if (btrc__allocations__ != 0) return 7; /* a short string is converted on the stack */\n"
                    "    int64_t out_len = btrc__jni_str_len__(js);\n"
                    "    if (out_len != (int64_t)sizeof(in)) return 3;\n"
                    "    uint8_t out[32] = { 0 };\n"
                    "    btrc__jni_copy_str__(out, js, out_len);\n"
                    "    if (memcmp(in, out, sizeof(in)) != 0) return 4;\n"
                    "    /* OOM inside GetStringChars must clear pending exception without poisoning JNIEnv */\n"
                    "    g_oom_chars = 1;\n"
                    "    if (btrc__jni_str_len__(js) != 0 || g_exc != 0) return 5;\n"
                    "    btrc__jni_copy_str__(out, js, out_len);\n"
                    "    if (g_exc != 0) return 6;\n"
                    "    m_dgr(&g_env, js);\n"
                    "    puts(\"utf16-ok\");\n"
                    "    return 0;\n"
                    "}\n"
                )
                exe = tmp / "jni_utf16_test"
                cp = subprocess.run([cc, "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror",
                                     "-D__ANDROID__", "-I", str(inc), str(drv), "-o", str(exe)],
                                    capture_output=True, text=True)
                self.assertEqual(cp.returncode, 0, cp.stderr)
                rn = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
                self.assertEqual(rn.returncode, 0, f"rc={rn.returncode} out={rn.stdout} err={rn.stderr}")
                self.assertEqual(rn.stdout.strip(), "utf16-ok")
        finally:
            if old_sdk is None:
                os.environ.pop("SDKROOT", None)
            else:
                os.environ["SDKROOT"] = old_sdk

    def test_round2_soundness_rejections_and_abi_inout_out_scalar(self):
        """B5, B9, B10, B11: erased void*, COM ptr/const/struct, @abiInout out_scalar, void const*, enum ns/width."""
        hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n#include <stdlib.h>\n"
            "typedef struct { int32_t x; } pair_a_t;\n"
            "typedef struct _GtkWin GtkWin;\n"
            "typedef struct com_o com_o_t;\n"
            "typedef struct child_o child_o_t;\n"
            "typedef void (*void_cb_t)(void *p, void *ctx);\n"
            "enum Foo { FOO_A = 1 };\n"
            "typedef struct { int32_t v; } Foo;\n"
            "typedef enum { SE_A = 1 } small_t;\n"
            "typedef unsigned long my_ulong_t;\n"
            "static inline void take_erased(void *opaque, void_cb_t fn, void *ctx) { (void)opaque; (void)fn; (void)ctx; }\n"
            "static inline int32_t take_foo_struct(Foo f) { return f.v; }\n"
            "static inline void fill_small(small_t *arr, uint32_t n) { (void)arr; (void)n; }\n"
            "static inline int32_t out_ulong(my_ulong_t *out) { *out = 42UL; return 0; }\n"
            "static inline int32_t vt_out_ulong(com_o_t *self, my_ulong_t *out) { (void)self; *out = 99UL; return 0; }\n"
            "typedef struct {\n"
            "    int32_t (*out_ulong)(com_o_t *self, my_ulong_t *out);\n"
            "    void const *(*ro_mem)(com_o_t *self);\n"
            "    void (*pair_list)(com_o_t *self, const pair_a_t **p);\n"
            "    void (*rw_mem)(com_o_t *self, void *v);\n"
            "    void (*fixed_mem)(com_o_t *self, void * const *v);\n"
            "    void (*out_ro_mem)(com_o_t *self, void const **v);\n"
            "    void (*child)(com_o_t *self, child_o_t *o);\n"
            "    void (*text)(com_o_t *self, int32_t *s);\n"
            "} vt2_t;\n"
            "struct com_o { const vt2_t *vtbl; };\n"
            "static const vt2_t g_vt2 = { .out_ulong = vt_out_ulong };\n"
            "static inline com_o_t *mk_com2(void) { com_o_t *o = calloc(1, sizeof(com_o_t)); o->vtbl = &g_vt2; return o; }\n"
            "static inline void free_com2(com_o_t *o) { free(o); }\n"
            "static inline void free_child(child_o_t *c) { free(c); }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention r2conv;\n"
            '@map(foreign = "my_ulong_t", to = "u64")\ntypeMap tm_ul;\n'
            '@map(foreign = "small_t", to = "i64")\ntypeMap tm_small;\n'
            '@map(pattern = "^Gtk[A-Za-z0-9_]*\\\\s*\\\\*$", name = "GtkObj", ownership = "borrowed", '
            'cType = "void *", unify = "true")\nhandle h_gtk;\n'
            '@map(pattern = "^com_o_t\\\\s*\\\\*$", name = "ComO", ownership = "unique", '
            'release = "free_com2", closes = "true")\nhandle h_com;\n'
            '@map(pattern = "^child_o_t\\\\s*\\\\*$", name = "ChildO", ownership = "unique", '
            'release = "free_child", closes = "true")\nhandle h_child;\n'
        )
        with tempfile.TemporaryDirectory(prefix="btrc-r2sec-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "R2App", {
                "r2.h": hdr, "r2.btrd": conv, "Main.btrc": "import R2App.Raw;\nvoid main() {}\n",
            })
            base_hdr = (
                '[[native.bindings]]\nmodule = "R2App.Raw"\nconventions = "r2conv"\n'
                'conventions-file = "r2.btrd"\nheader = ["r2.h"]\n'
            )
            reject_cases = [
                # B5: erased void * param in emit_cb_call MUST NOT match unified GtkObj (cType = "void *")!
                (base_hdr + 'symbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "ErasedCb"\nthread = "caller"\n'
                 'params = [{ name = "p", role = "view", view = "ForeignReadView", c-type = "void *" }, '
                 '{ name = "c", role = "context", c-type = "void *" }]\n'
                 'calls = [{ symbol = "take_erased", fn = "fn", ctx = "ctx", fn-c-type = "void_cb_t" }]\n',
                 "E0144", "not bindable"),
                # B9: what an override says of a method has to be what the header says
                *((base_hdr + f'symbols = ["com_o_t_{method}"]\n[native.bindings.overrides.com_o_t_{method}]\n{said}\n',
                   "E0144", why) for method, said, why in (
                    ("ro_mem", 'result = "view:ForeignWriteView"', "incompatible"),
                    ("rw_mem", 'parameters = { v = "view:ForeignReadView" }', "incompatible"),
                    ("fixed_mem", 'parameters = { v = "out_view:ForeignReadView" }', "out_view override"),
                    ("out_ro_mem", 'parameters = { v = "out_view:ForeignWriteView" }', "out_view override"),
                    ("child", 'parameters = { o = "out_handle:ChildO" }', "out_handle override"),
                    ("text", 'parameters = { s = "text" }', "text override"))),
                # B9: a pointer to pointers to structs
                (base_hdr + 'symbols = ["com_o_t_pair_list"]\n', "E0144", "cannot classify"),
                # B10: `void const*` on a callback's ForeignWriteView rejected
                (base_hdr + 'symbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "BadConstCb"\nthread = "caller"\n'
                 'params = [{ name = "c", role = "context", c-type = "void *" }, '
                 '{ name = "v", role = "view", view = "ForeignWriteView", c-type = "void const*" }]\n',
                 "E0144", "invalid view"),
                # B11: a type map that gives a 32-bit C enum 64 bits is refused
                (base_hdr + 'symbols = ["fill_small"]\n', "E0144", "cannot classify"),
            ]
            for toml_s, code, substr in reject_cases:
                tables(pkg, toml_s)
                rb, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(rb, code, substr), f"expected {code}/{substr}: {rb.diagnostics}")

            # B11: the untagged struct `Foo` isn't `enum Foo`.
            # B9 positive: live C11 run verifying `@abiInout` bridges the `out` of a function and of a method (unsigned long * -> u32)!
            tables(pkg,
                base_hdr + 'symbols = ["out_ulong", "mk_com2", "com_o_t_out_ulong", "take_foo_struct"]\n'
                '[native.bindings.overrides]\nout_ulong = { status = "negative", parameters = { out = "out" } }\n'
                'com_o_t_out_ulong = { status = "negative", parameters = { out = "out" } }\n'
            )
            (pkg / "Main.btrc").write_text(
                "import R2App.Raw;\n"
                "void main() {\n"
                "\tu64 a = out_ulong();\n"
                "\tu64 b = u64(0);\n"
                "\tComO? o = mk_com2();\n"
                "\ttry { if (o != null) { b = com_o_t_out_ulong(o); } } finally { if (o != null) { o.close(); } }\n"
                '\tConsole.print(f"{a}:{b}:{take_foo_struct(Foo(5))}");\n'
                "}\n"
            )
            r_ok, out = _run_pkg(pkg, store)
            self.assertEqual(r_ok.diagnostics, [], r_ok.diagnostics)
            self.assertEqual(out.strip(), "42:99:5")
            gen_btrc = next(p for p in (pkg / "build").rglob("R2App.Raw.btrc")).read_text()
            self.assertEqual(gen_btrc.count('@abiInout("my_ulong_t")'), 2, gen_btrc)

    def test_round3_windows_com_interface_out_handle_sal_and_soundness(self):
        """Round-3: COM `interface`/WINOLEAPI, `out_handle:<H>`, ptr-array COM stars, SAL precedence, shadow/typo guards."""
        win_hdr = (
            "#include <stdint.h>\n"
            "typedef interface IUnknown IUnknown;\n"
            "typedef interface ID3D12Device ID3D12Device;\n"
            "typedef interface ID3D12Resource ID3D12Resource;\n"
            "typedef interface ID3D12CommandList ID3D12CommandList;\n"
            "typedef interface ID3D12CommandQueue ID3D12CommandQueue;\n"
            "typedef struct ID3D12CommandQueueVtbl {\n"
            "    void (STDMETHODCALLTYPE *ExecuteCommandLists)(ID3D12CommandQueue *This, UINT NumCommandLists, "
            "ID3D12CommandList * const *ppCommandLists);\n"
            "} ID3D12CommandQueueVtbl;\n"
            "interface ID3D12CommandQueue { const struct ID3D12CommandQueueVtbl *lpVtbl; };\n"
            "interface IUnknown { const void *lpVtbl; };\n"
            "__forceinline static int win_inline_hlp(int x) { return x + 1; }\n"
            "enum IBadTag { IB_A = 1 };\n"
            "typedef struct { int32_t v; } plain_rec_t;\n"
            "typedef void (*plain_cb_t)(void *ctx);\n"
            "#define WINOLEAPI extern HRESULT WINAPI\n"
            "WINOLEAPI CoInitializeEx(void *pvReserved, DWORD dwCoInit);\n"
            "WINOLEAPI CoCreateInstance(const void *rclsid, IUnknown *pUnkOuter, DWORD ctx, "
            "const void *riid, LPVOID *ppv);\n"
            "HRESULT WINAPI D3D12CreateDevice(IUnknown *pAdapter, uint32_t lvl, const void *riid, void **ppDevice);\n"
            "HRESULT WINAPI CreateCmdList(_COM_Outptr_ ID3D12CommandList **ppList);\n"
            "BOOL WINAPI ShowWindow(HWND hWnd, int nCmdShow);\n"
            "int32_t run_plain(plain_rec_t *r, plain_cb_t cb, void *ctx);\n"
        )
        toml = (
            _windows_binding("Dx3App.Raw", "dx3.h")
            + 'symbols = ["CoInitializeEx", "CoCreateInstance", "D3D12CreateDevice", "CreateCmdList", "ShowWindow", '
            '"ID3D12CommandQueue_ExecuteCommandLists"]\n\n'
            '[native.bindings.overrides.CoInitializeEx]\nparameters = { pvReserved = "nullable_raw_buffer" }\n\n'
            '[native.bindings.overrides.CoCreateInstance]\n'
            'parameters = { rclsid = "view:ForeignReadView", pUnkOuter = "nullable", '
            'riid = "view:ForeignReadView", ppv = "nullable_out_handle:ID3D12Resource" }\n\n'
            '[native.bindings.overrides.D3D12CreateDevice]\n'
            'parameters = { pAdapter = "nullable", riid = "view:ForeignReadView", ppDevice = "out_handle:ID3D12Device" }\n\n'
            '[[native.bindings.handle-arrays]]\nname = "ID3D12CommandListArray"\nhandle = "ID3D12CommandList"\n'
            'c-type = "ID3D12CommandList *"\n\n'
            '[native.bindings.overrides.run_plain]\nparameters = { r = "handle:plain_rec_t" }\n\n'
            '[[native.bindings.callbacks]]\nname = "PlainCb"\nthread = "caller"\n'
            'params = [{ name = "ctx", role = "context", c-type = "void *" }]\n'
            'calls = [{ symbol = "run_plain", fn = "cb", ctx = "ctx", fn-c-type = "plain_cb_t" }]\n'
        )
        with (self.subTest(target="windows"), real_headers.system("windows", self),
              tempfile.TemporaryDirectory(prefix="btrc-r3win-") as td):
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "Dx3App", {
                "dx3.h": win_hdr, "btrc.toml": toml,
                "Main.btrc": (
                    "import Dx3App.Raw;\n"
                    "void checkSigs(ID3D12CommandQueue q, ForeignReadView riid) {\n"
                    "\tCoInitializeEx(null, u32(0));\n"
                    "\tID3D12Device dev = D3D12CreateDevice(null, u32(0), riid);\n"
                    "\tID3D12Resource? res = CoCreateInstance(riid, null, u32(0), riid);\n"
                    "\tID3D12CommandList cl = CreateCmdList();\n"
                    "\tID3D12CommandListArray arr = ID3D12CommandListArray(1);\n"
                    "\tarr.set(0, cl);\n"
                    "\tID3D12CommandQueue_ExecuteCommandLists(q, u32(1), arr);\n"
                    "}\nvoid main() {}\n"
                ),
            })
            res, _ = _run_pkg(pkg, store, target="windows", check_only=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            gen = next(p for p in (pkg / "build").rglob("Dx3App.Raw.btrc")).read_text()
            self.assertIn("public void CoInitializeEx(", gen)
            self.assertIn("public ID3D12Device D3D12CreateDevice(", gen)
            self.assertIn("public ID3D12Resource? CoCreateInstance(", gen)
            self.assertIn("public ID3D12CommandList CreateCmdList()", gen)
            self.assertIn('@abi("ID3D12CommandList * const *")', gen)
            self.assertNotIn("interface ", gen)

            # Negative rejections: shadow HWND, ha.name == ha.handle, enum IBadTag, typo, struct out_handle, top const
            (pkg / "Main.btrc").write_text("import Dx3App.Raw;\nvoid main() {}\n")
            base = _windows_binding("Dx3App.Raw", "dx3.h")
            neg = [
                (base + 'symbols = ["ShowWindow"]\n'
                 '[[native.bindings.handle-arrays]]\nname = "HWND"\nhandle = "ID3D12Resource"\nc-type = "void *"\n',
                 "collides"),
                (base + 'symbols = []\n'
                 '[[native.bindings.handle-arrays]]\nname = "ID3D12Resource"\nhandle = "ID3D12Resource"\n'
                 'c-type = "ID3D12Resource *"\n', "collides"),
                (base + 'symbols = ["D3D12CreateDevice"]\n'
                 '[native.bindings.overrides.D3D12CreateDevice]\n'
                 'parameters = { pAdapter = "nullable", riid = "view:ForeignReadView", ppDevice = "out_handle:IBadTag" }\n',
                 "out_handle override"),
                (base + 'symbols = ["D3D12CreateDevice"]\n'
                 '[native.bindings.overrides.D3D12CreateDevice]\n'
                 'parameters = { pAdapter = "nullable", riid = "view:ForeignReadView", ppDevice = "out_handle:ID3D12Resoruce" }\n',
                 "out_handle override"),
                (base + 'symbols = ["D3D12CreateDevice"]\n'
                 '[native.bindings.overrides.D3D12CreateDevice]\n'
                 'parameters = { pAdapter = "nullable", riid = "view:ForeignReadView", ppDevice = "out_handle:plain_rec_t" }\n',
                 "out_handle override"),
                (base + 'symbols = []\n'
                 '[[native.bindings.handle-arrays]]\nname = "BadConstHA"\nhandle = "ID3D12CommandList"\n'
                 'c-type = "ID3D12CommandList * const"\n', "top-level const"),
            ]
            for t_s, exp in neg:
                tables(pkg, t_s)
                rb, _ = _run_pkg(pkg, store, target="windows", check_only=True)
                self.assertTrue(_has_diag(rb, "E0144", exp), f"{exp}: {rb.diagnostics}")

        # Live ISO C11 execution: out_handle:<H> factory + failure cleanup + COM ptr-array + struct in callbacks.calls!
        live_hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "typedef struct IMockList IMockList;\n"
            "typedef struct IMockQueue IMockQueue;\n"
            "typedef struct {\n"
            "    int32_t (*QueryInterface)(IMockList *self, const void *riid, void **out);\n"
            "    uint32_t (*AddRef)(IMockList *self);\n"
            "    uint32_t (*Release)(IMockList *self);\n"
            "} list_methods_t;\n"
            "typedef struct {\n"
            "    int32_t (*QueryInterface)(IMockQueue *self, const void *riid, void **out);\n"
            "    uint32_t (*AddRef)(IMockQueue *self);\n"
            "    uint32_t (*Release)(IMockQueue *self);\n"
            "    void (*Execute)(IMockQueue *self, uint32_t n, IMockList * const *lists);\n"
            "} queue_methods_t;\n"
            "struct IMockList { const list_methods_t *lpVtbl; int32_t refs; int32_t tag; };\n"
            "struct IMockQueue { const queue_methods_t *lpVtbl; int32_t refs; };\n"
            "typedef struct { int32_t val; } box_r_t;\n"
            "typedef void (*box_cb_t)(void *ctx);\n"
            "static int32_t g_l_rels = 0, g_exec_sum = 0, g_cb_hits = 0;\n"
            "static uint32_t ml_add(IMockList *p) { return (uint32_t)(++p->refs); }\n"
            "static uint32_t ml_rel(IMockList *p) { g_l_rels++; if (--p->refs == 0) free(p); return 0; }\n"
            "static const list_methods_t g_lvt = { NULL, ml_add, ml_rel };\n"
            "static void mq_exec(IMockQueue *self, uint32_t n, IMockList * const *lists) {\n"
            "    (void)self; for (uint32_t i = 0; i < n; i++) if (lists[i]) g_exec_sum += lists[i]->tag;\n"
            "}\n"
            "static uint32_t mq_add(IMockQueue *p) { return (uint32_t)(++p->refs); }\n"
            "static uint32_t mq_rel(IMockQueue *p) { if (--p->refs == 0) free(p); return 0; }\n"
            "static const queue_methods_t g_qvt = { NULL, mq_add, mq_rel, mq_exec };\n"
            "static inline int32_t mk_list_vpp(int32_t fail, int32_t tag, void **ppv) {\n"
            "    IMockList *o = calloc(1, sizeof(IMockList)); o->lpVtbl = &g_lvt; o->refs = 1; o->tag = tag;\n"
            "    *ppv = o; return fail ? -1 : 0;\n"
            "}\n"
            "static inline int32_t mk_queue_vpp(void **ppv) {\n"
            "    IMockQueue *q = calloc(1, sizeof(IMockQueue)); q->lpVtbl = &g_qvt; q->refs = 1; *ppv = q; return 0;\n"
            "}\n"
            "static inline int32_t run_box_cb(box_r_t *r, box_cb_t cb, void *ctx) { cb(ctx); return r->val + g_cb_hits; }\n"
            "static inline void bump_cb(void) { g_cb_hits += 10; }\n"
            "static inline int32_t stat_out(void) { return g_exec_sum * 10 + g_l_rels; }\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-r3live-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "R3Live", {
                "l.h": live_hdr,
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "R3Live.Raw"\nconventions = "windows"\nheader = ["l.h"]\n'
                    'symbols = ["mk_list_vpp", "mk_queue_vpp", "bump_cb", "stat_out", "IMockQueue_Execute"]\n\n'
                    '[native.bindings.overrides.mk_list_vpp]\nstatus = "negative"\n'
                    'parameters = { ppv = "out_handle:IMockList" }\n\n'
                    '[native.bindings.overrides.mk_queue_vpp]\nstatus = "negative"\n'
                    'parameters = { ppv = "out_handle:IMockQueue" }\n\n'
                    '[[native.bindings.handle-arrays]]\nname = "IMockListArray"\nhandle = "IMockList"\n'
                    'c-type = "IMockList *"\n\n'
                    '[native.bindings.overrides.run_box_cb]\nparameters = { r = "handle:box_r_t" }\n\n'
                    '[[native.bindings.callbacks]]\nname = "BoxCb"\nthread = "caller"\n'
                    'params = [{ name = "ctx", role = "context", c-type = "void *" }]\n'
                    'calls = [{ symbol = "run_box_cb", fn = "cb", ctx = "ctx", fn-c-type = "box_cb_t" }]\n'
                ),
                "Main.btrc": (
                    "import R3Live.Raw;\n"
                    "void main() {\n"
                    "\tbool failThrew = false;\n"
                    "\t{\n"
                    "\t\tIMockQueue q = mk_queue_vpp();\n"
                    "\t\tIMockList l1 = mk_list_vpp(0, 7);\n"
                    "\t\tIMockList l2 = mk_list_vpp(0, 8);\n"
                    "\t\ttry { IMockList bad = mk_list_vpp(1, 99); } catch (PlatformError e) { failThrew = true; }\n"
                    "\t\tIMockListArray arr = IMockListArray(2);\n"
                    "\t\tarr.set(0, l1); arr.set(1, l2);\n"
                    "\t\tIMockQueue_Execute(q, u32(2), arr);\n"
                    "\t}\n"
                    "\tbox_r_t br = box_r_t(); br.val = 5;\n"
                    "\tBoxCb cb = BoxCb(() => { bump_cb(); });\n"
                    "\ti32 cbOut = 0;\n"
                    "\ttry { cbOut = run_box_cb(cb, br); } finally { cb.close(); }\n"
                    '\tConsole.print(f"{failThrew}:{cbOut}:{stat_out()}");\n'
                    "}\n"
                ),
            })
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            # failThrew=true, cbOut=15, exec_sum=7+8=15, l_rels=3 (l1 + l2 + failed bad released!) -> 153
            self.assertEqual(out.strip(), "true:15:153")

    def test_round3_borrowed_out_handle_null_guard_and_mingw_long32(self):
        """Final micro-fix: borrowed pointer out_handle NULL throws PlatformError; MinGW CONST/__LONG32/DWMAPI/SHSTDAPI."""
        # 1. MinGW combined header: CONST, __LONG32, unsigned __LONG32, DWMAPI, SHSTDAPI without poisoning!
        mingw_hdr = (
            "typedef int (*CB)(CONST void *, DWORD);\n"
            "#define DWMAPI extern HRESULT WINAPI\n#define SHSTDAPI extern HRESULT WINAPI\n"
            "DWMAPI DwmSetWindowAttribute(HWND hwnd, DWORD attr, CONST void *pv, DWORD cb);\n"
            "SHSTDAPI ShellHelper(DWORD x, error_status_t *out);\n"
            "HRESULT WinPing(DWORD x);\n"
        )
        with (self.subTest(target="windows"), real_headers.system("windows", self),
              tempfile.TemporaryDirectory(prefix="btrc-mingw-") as td):
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "MwApp", {
                "mw.h": mingw_hdr,
                "btrc.toml": (
                    _windows_binding("MwApp.Raw", "mw.h")
                    + 'symbols = ["DwmSetWindowAttribute", "ShellHelper", "WinPing"]\n'
                ),
                "Main.btrc": (
                    "import MwApp.Raw;\n"
                    "void check(HWND h, MemoryRange<u8> b) {\n"
                    "\tDwmSetWindowAttribute(h, u32(1), b);\n"
                    "\tu32 s = ShellHelper(u32(2));\n"
                    "\tWinPing(s);\n"
                    "}\nvoid main() {}\n"
                ),
            })
            res, _ = _run_pkg(pkg, store, target="windows", check_only=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)

        # 2. Live C11 run: borrowed non-nullable pointer out_handle writing `*ppv = NULL` throws PlatformError!
        null_hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n"
            "typedef void *HWND;\n"
            "static int g_win_dummy = 1;\n"
            "static inline int32_t get_hwnd_vpp(int32_t ret_null, void **ppv) {\n"
            "    *ppv = ret_null ? NULL : (void *)&g_win_dummy;\n"
            "    return 0;\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-bhnull-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "BhApp", {
                "bh.h": null_hdr,
                "btrc.toml": (
                    '[[native.bindings]]\nmodule = "BhApp.Raw"\nconventions = "windows"\nheader = ["bh.h"]\n'
                    'symbols = ["get_hwnd_vpp"]\n'
                    '[native.bindings.overrides.get_hwnd_vpp]\nstatus = "negative"\n'
                    'parameters = { ppv = "out_handle:HWND" }\n'
                ),
                "Main.btrc": (
                    "import BhApp.Raw;\n"
                    "void main() {\n"
                    "\tHWND ok = get_hwnd_vpp(0);\n"
                    "\tbool nullThrew = false;\n"
                    "\ttry { HWND bad = get_hwnd_vpp(1); } catch (PlatformError e) { nullThrew = true; }\n"
                    '\tConsole.print(f"{ok.rawAddress() != u64(0)}:{nullThrew}");\n'
                    "}\n"
                ),
            })
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "true:true")


if __name__ == "__main__":
    unittest.main()
