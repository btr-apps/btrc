"""Round-1 security, soundness, and cross-backend unblocker tests for Cross-Platform Binder Primitives.

Covers:
1. Security & soundness rejections (A1-A10): `enum_scalar` injection & strict `unit.tags`, `array`+`closes`,
   duplicate record fields, `const` writable view rejection, SAL/buffer overlap, `_len_parts` non-int,
   `take` non-ptr/non-handle, `write-only` lock digest, `ForeignReadView` collision with `readWrite`.
2. Realtime COM handle guards, by-value struct COM params/results, `rt_zero_return` valrec, and
   on-demand convention handle materialization (A4, A5, A10, B1, B7).
3. C-FFI `inout` scalar, `out_view`, `[nullable_]raw_buffer`, unnamed `getsockopt`-style `inout_buffer` +
   `@abiInout`, macro-aliased `enum_scalar` (`pw_direction -> spa_direction`) & enum buffer elements (A7, A10, B3, B5, B6).
4. Contextless C callbacks (`WNDPROC`), `emit_cb_call` unified GTK handle + nullable, callback `H?` null safety,
   and `ForeignReadView`/`ForeignWriteView` `copyBytesRangeAt`/`writeBytesRangeAt`/`readCStringAt` (A9, A10, B2, B8, B10).
5. Android JNI `<init>` constructors, package-qualified + descriptor-disambiguated overloads, `jstring` / `jbyteArray`
   marshaling, `jniRelease` (no `jniRetain` leak), explicit `callKind`, and `jniException` status checks (B9 + Audit #33).
"""

from __future__ import annotations

import hashlib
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

LANGUAGE, CORE = ROOT / "spec", ROOT / "stdlib" / "Core"


def _make_pkg(tmp: Path, name: str, files: dict[str, str]) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath(CORE.resolve(), pkg)
    (pkg / "package.btrd").write_text(f'package {name};\n@path("{rel_core}") dependency Library.Core;\n')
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


def _u2(v: int) -> bytes:
    return v.to_bytes(2, "big")


def _u4(v: int) -> bytes:
    return v.to_bytes(4, "big")


def _build_intent_class() -> bytes:
    """Builds a minimal JVMS §4 `.class` for `android/content/Intent` with `<init>`, overloaded `putExtra`,
    `getAction() -> String`, and `echoBytes([B) -> [B`."""
    pool: list[bytes] = [b""]

    def add_utf8(s: str) -> int:
        b = s.encode("utf-8")
        pool.append(b"\x01" + _u2(len(b)) + b)
        return len(pool) - 1

    def add_cls(name: str) -> int:
        idx = add_utf8(name)
        pool.append(b"\x07" + _u2(idx))
        return len(pool) - 1

    this_c = add_cls("android/content/Intent")
    sup_c = add_cls("java/lang/Object")
    methods = [
        (0x0001, add_utf8("<init>"), add_utf8("(Ljava/lang/String;)V")),
        (0x0001, add_utf8("putExtra"), add_utf8("(Ljava/lang/String;I)Landroid/content/Intent;")),
        (0x0001, add_utf8("putExtra"), add_utf8("(Ljava/lang/String;Ljava/lang/String;)Landroid/content/Intent;")),
        (0x0001, add_utf8("getAction"), add_utf8("()Ljava/lang/String;")),
        (0x0009, add_utf8("echoBytes"), add_utf8("([B)[B")),
        (0x0009, add_utf8("badInts"), add_utf8("([I)V")),
    ]
    out = bytearray(b"\xca\xfe\xba\xbe\x00\x00\x00\x34")
    out += _u2(len(pool))
    for item in pool[1:]:
        out += item
    out += _u2(0x0021) + _u2(this_c) + _u2(sup_c) + _u2(0) + _u2(0)  # flags, this, super, 0 ifaces, 0 fields
    out += _u2(len(methods))
    for acc, ni, di in methods:
        out += _u2(acc) + _u2(ni) + _u2(di) + _u2(0)
    out += _u2(0)
    return bytes(out)


class XplatBinderRound1Tests(unittest.TestCase):
    def test_security_soundness_rejections(self):
        """A1-A3, A6-A8, A10: injection, array+closes, dup fields, const view, SAL overlap, bad len/take."""
        hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n"
            "enum RealE { RE_A = 1 };\n"
            "typedef enum { TE_A = 1 } TypedefOnly;\n"
            "typedef int32_t fd_t;\n"
            "typedef void (*sec_cb_t)(void *ctx);\n"
            "typedef struct { int32_t a; void *p; uint32_t n; float fn_len; const char *s; sec_cb_t cb; void *ctx; } rec_t;\n"
            "static inline enum RealE id_re(enum RealE e) { return e; }\n"
            "static inline const rec_t *get_const_rec(void) { return 0; }\n"
            "static inline const void *get_const_void(void) { return 0; }\n"
            "static inline void take_two(uint8_t *a, uint8_t *b) { (void)a; (void)b; }\n"
            "static inline void mut_void(void *p) { (void)p; }\n"
            "static inline void out_const_inner(const void **pp) { (void)pp; }\n"
            "static inline void out_const_slot(void * const *pp) { (void)pp; }\n"
            "static inline void raw_pp(void **pp) { (void)pp; }\n"
            "static inline void io_size(size_t *n) { (void)n; }\n"
            "static inline void reg_cb(sec_cb_t fn, void *ctx) { (void)fn; (void)ctx; }\n"
            "typedef struct rw_s rw_t;\n"
            "static inline fd_t open_fd(void) { return 3; }\n"
            "static inline void close_fd(fd_t f) { (void)f; }\n"
            "static inline rw_t *ForeignReadView(void) { return 0; }\n"
        )
        bad_tag_hdr = (
            "typedef enum { TE_A = 1 } TypedefOnly;\n"
            "static inline enum TypedefOnly id_bad_tag(enum TypedefOnly e) { return e; }\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-sec-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "SecApp", {
                "sec.h": hdr, "bad_tag.h": bad_tag_hdr, "Main.btrc": "import SecApp.Raw;\nvoid main() {}\n",
            })

            # 1. A1: code injection in `enum_scalar` `to` rejected by convention loader.
            (pkg / "bad.btrd").write_text(
                '@extends(c) @reader(c)\nconvention sconv;\n'
                '@map(kind = "enum_scalar", foreign = "enum RealE", to = "i32; abort()")\nrule inj;\n'
            )
            (pkg / "btrc.toml").write_text(
                '[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "sconv"\n'
                'conventions-file = "bad.btrd"\nheader = ["sec.h"]\nsymbols = ["id_re"]\n'
            )
            r1, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(r1, "E0144", "invalid `enum_scalar`"), r1.diagnostics)

            # 2. A1: non-integer `enum_scalar` `to = "f32"` rejected; tagged enum does not fall back to unit.types.
            (pkg / "bad.btrd").write_text(
                '@extends(c) @reader(c)\nconvention sconv;\n'
                '@map(kind = "enum_scalar", foreign = "enum RealE", to = "f32")\nrule bad_f;\n'
                '@map(kind = "enum_scalar", foreign = "enum TypedefOnly", to = "i32")\nrule bad_tag;\n'
            )
            for hname, sym in (("sec.h", "id_re"), ("bad_tag.h", "id_bad_tag")):
                (pkg / "btrc.toml").write_text(
                    f'[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "sconv"\n'
                    f'conventions-file = "bad.btrd"\nheader = ["{hname}"]\nsymbols = ["{sym}"]\n'
                )
                r_e, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(r_e, "E0144", "cannot classify"), f"{sym}: {r_e.diagnostics}")

            # 3. A2, A3, A6, A7, A8, A10 rejections on a clean convention.
            (pkg / "good.btrd").write_text(
                '@extends(c) @reader(c)\nconvention gconv;\n'
                '@map(pattern = "^fd_t$", name = "FdH", ownership = "unique", release = "close_fd", '
                'rawType = "i32", cType = "fd_t")\nhandle fd_h;\n'
                '@map(pattern = "^rw_t\\\\s*\\\\*$", name = "RwPtr", ownership = "borrowed", memory = "readWrite")\n'
                'handle rw_h;\n'
            )
            cases = [
                # A2: array + closes
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "BadArr"\nc-type = "rec_t"\narray = true\ncloses = true\n'
                 'fields = [{ name = "a", type = "i32" }]\n', "invalid alloc"),
                # A3: duplicate field path
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "DupRec"\nc-type = "rec_t"\n'
                 'fields = [{ name = "a", btrc = "a1", type = "i32" }, { name = "a", btrc = "a2", type = "i32" }]\n',
                 "duplicate C field"),
                # A6: const pointer wrapped in writable {Rec}View
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["get_const_rec"]\n'
                 '[native.bindings.overrides.get_const_rec]\nresult = "view:MutRecView"\n'
                 '[[native.bindings.records]]\nname = "MutRec"\nc-type = "rec_t"\nview = true\n'
                 'fields = [{ name = "a", type = "i32" }]\n', "incompatible"),
                # A6: const void * wrapped in ForeignWriteView
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["get_const_void"]\n'
                 '[native.bindings.overrides.get_const_void]\nresult = "view:ForeignWriteView"\n', "incompatible"),
                # A6: callback view non-pointer and const on writable view
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "BadViewCb"\n'
                 'params = [{ name = "c", role = "context", c-type = "void *" }, '
                 '{ name = "v", role = "view", view = "ForeignWriteView", c-type = "const void *" }]\n',
                 "invalid view"),
                # A7: mutual buffer pair skipping both
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["take_two"]\n'
                 '[native.bindings.overrides.take_two]\nparameters = { a = "buffer:b", b = "buffer:a" }\n',
                 "must be integer"),
                # A8: non-int len-c-type in bytes_ptr
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "BadLen"\nc-type = "rec_t"\n'
                 'fields = [{ name = "p", kind = "bytes_ptr", len-field = "fn_len", len-c-type = "float" }]\n',
                 "must map to an integer"),
                # A10: take = true on non-handle field
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "BadTake1"\nc-type = "rec_t"\n'
                 'fields = [{ name = "a", type = "i32", take = true }]\n', "conflicting"),
                # A10: take = true on non-pointer scalar unique handle (fd = 0 hazard)
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["open_fd"]\n'
                 '[[native.bindings.records]]\nname = "BadTake2"\nc-type = "rec_t"\n'
                 'fields = [{ name = "a", kind = "handle", handle = "FdH", take = true }]\n',
                 "unique pointer handle"),
                # A10: ForeignReadView symbol collision when handle has memory = "readWrite"
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["ForeignReadView"]\n', "built-in view"),
                # Audit #33: contextless + realtime rejected; contextless + calls.ctx rejected
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "BadRtCtxless"\ncontextless = true\nrealtime = true\n'
                 'params = []\n', "contextless"),
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "BadCtxCall"\ncontextless = true\nparams = []\n'
                 'calls = [{ symbol = "reg_cb", fn = "fn", ctx = "ctx", fn-c-type = "sec_cb_t" }]\n',
                 "cannot specify 'ctx'"),
                # Audit #33: out_view const slot (`void * const *`) and const inner on writable view rejected
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["out_const_slot"]\n'
                 '[native.bindings.overrides.out_const_slot]\nparameters = { pp = "out_view:ForeignReadView" }\n',
                 "incompatible"),
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["out_const_inner"]\n'
                 '[native.bindings.overrides.out_const_inner]\nparameters = { pp = "out_view:ForeignWriteView" }\n',
                 "incompatible"),
                # Audit #33: ForeignReadView rejected on non-const void * input param
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["mut_void"]\n'
                 '[native.bindings.overrides.mut_void]\nparameters = { p = "view:ForeignReadView" }\n',
                 "incompatible"),
                # Audit #33: raw_buffer on void ** rejected (32-bit stride hazard)
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["raw_pp"]\n'
                 '[native.bindings.overrides.raw_pp]\nparameters = { pp = "raw_buffer" }\n', "incompatible"),
                # Audit #33: inout size_t carries nonNegative check -> forbidden in realtime
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = ["io_size"]\n'
                 '[native.bindings.overrides.io_size]\nrealtime = true\nparameters = { n = "inout" }\n',
                 "forbids parameter"),
                # Audit #33: record writable len-field & exposed ctx-field & duplicate by-value C field rejected
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "BadWrLen"\nc-type = "rec_t"\n'
                 'fields = [{ name = "n", type = "u32" }, '
                 '{ name = "p", kind = "bytes_ptr", len-field = "n", len-c-type = "uint32_t" }]\n',
                 "writable length/count"),
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.callbacks]]\nname = "SecCb"\n'
                 'params = [{ name = "c", role = "context", c-type = "void *" }]\n'
                 '[[native.bindings.records]]\nname = "BadCtxExp"\nc-type = "rec_t"\n'
                 'fields = [{ name = "cb", kind = "callback", callback = "SecCb", fn-c-type = "sec_cb_t", '
                 'ctx-field = "ctx" }, { name = "ctx", kind = "view", view = "ForeignReadView", read-only = true }]\n',
                 "expose callback ctx-field"),
                ('[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                 'header = ["sec.h"]\nsymbols = []\n'
                 '[[native.bindings.records]]\nname = "DupVal"\nc-type = "rec_t"\nby-value = true\n'
                 'fields = [{ name = "a", btrc = "a1", type = "i32" }, { name = "a", btrc = "a2", type = "i32" }]\n',
                 "duplicate C field"),
            ]
            for toml_s, expect in cases:
                (pkg / "btrc.toml").write_text(toml_s)
                rb, _ = _run_pkg(pkg, store)
                self.assertTrue(_has_diag(rb, "E0144", expect), f"{expect}: {rb.diagnostics}")

            # A6 positive: read-only {Rec}View CAN wrap `const rec_t *`; read-only `len-field` IS allowed!
            # A10 positive: `write-only` on `cstr_ptr` hashed into `btrc.lock` (E0145).
            ro_toml = (
                '[[native.bindings]]\nmodule = "SecApp.Raw"\nconventions = "gconv"\nconventions-file = "good.btrd"\n'
                'header = ["sec.h"]\nsymbols = ["get_const_rec"]\n'
                '[native.bindings.overrides.get_const_rec]\nresult = "view:RoRecView"\n'
                '[[native.bindings.records]]\nname = "RoRec"\nc-type = "rec_t"\nview = true\n'
                'fields = [{ name = "a", type = "i32", read-only = true }, '
                '{ name = "n", type = "u32", read-only = true }, '
                '{ name = "p", kind = "bytes_ptr", c-type = "void *", len-field = "n", len-c-type = "uint32_t" }, '
                '{ name = "s", kind = "cstr_ptr", write-only = false }]\n'
            )
            (pkg / "btrc.toml").write_text(ro_toml)
            r_ok, _ = _run_pkg(pkg, store)
            self.assertEqual(r_ok.diagnostics, [], r_ok.diagnostics)
            rep_p = next(p for p in (pkg / "build").rglob("SecApp.Raw.report.json"))
            dig = hashlib.sha256(rep_p.read_bytes()).hexdigest()
            (pkg / "btrc.lock").write_text(f'[bindings]\n"SecApp.Raw" = "{dig}"\n')
            (pkg / "btrc.toml").write_text(ro_toml.replace("write-only = false", "write-only = true"))
            r_lk, _ = _run_pkg(pkg, store)
            self.assertTrue(_has_diag(r_lk, "E0145", "digest mismatch"), r_lk.diagnostics)

    def test_realtime_guards_valrec_com_and_materialization(self):
        """A4, A5, A10, B1, B7: COM handle materialization, RT handle null guard, valrec in COM & RT zero return."""
        hdr = (
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "typedef struct { int32_t x; int32_t y; } val_pair_t;\n"
            "typedef struct com_root com_root_t;\n"
            "typedef struct com_arg com_arg_t;\n"
            "typedef struct IMatChild IMatChild;\n"
            "struct com_arg { int32_t bias; };\n"
            "struct IMatChild { int32_t tag; };\n"
            "static int32_t g_child_rel = 0;\n"
            "static inline void arg_free(com_arg_t *a) { free(a); }\n"
            "static inline com_arg_t *arg_new(int32_t b) {\n"
            "    com_arg_t *a = (com_arg_t *)calloc(1, sizeof(com_arg_t)); a->bias = b; return a;\n"
            "}\n"
            "static inline void child_rel(IMatChild *c) { if (c) { g_child_rel += 1; free(c); } }\n"
            "static inline void child_addref(IMatChild *c) { (void)c; }\n"
            "static inline int32_t child_rel_count(void) { return g_child_rel; }\n"
            "static inline val_pair_t vt_add_pair(void *self, val_pair_t p, const val_pair_t *q, com_arg_t *a,\n"
            "                                     val_pair_t *out_p) {\n"
            "    (void)self;\n"
            "    val_pair_t r = { p.x + q->x + a->bias, p.y + q->y };\n"
            "    *out_p = r;\n"
            "    return r;\n"
            "}\n"
            "static inline int32_t vt_create_mat(void *self, IMatChild **out_c) {\n"
            "    (void)self;\n"
            "    IMatChild *c = (IMatChild *)calloc(1, sizeof(IMatChild)); c->tag = 99; *out_c = c; return 0;\n"
            "}\n"
            "static inline val_pair_t rt_fn_pair(com_arg_t *a, val_pair_t *out_p) {\n"
            "    val_pair_t r = { a->bias, a->bias * 2 }; *out_p = r; return r;\n"
            "}\n"
            "typedef struct { void (*slots[6])(void); } root_vtbl_t;\n"
            "struct com_root { const root_vtbl_t *vtbl; };\n"
            "static const root_vtbl_t g_rvtbl = {{ NULL, NULL, NULL,\n"
            "    (void (*)(void))vt_add_pair, (void (*)(void))vt_create_mat, NULL }};\n"
            "static inline com_root_t *root_new(void) {\n"
            "    com_root_t *o = (com_root_t *)calloc(1, sizeof(com_root_t)); o->vtbl = &g_rvtbl; return o;\n"
            "}\n"
            "static inline void root_free(com_root_t *o) { free(o); }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention mconv;\n"
            '@map(pattern = "^com_root_t\\\\s*\\\\*$", name = "ComRoot", ownership = "unique", '
            'release = "root_free", closes = "true")\nhandle h_root;\n'
            '@map(pattern = "^com_arg_t\\\\s*\\\\*$", name = "ComArg", ownership = "unique", '
            'release = "arg_free", closes = "true")\nhandle h_arg;\n'
            '@map(pattern = "^I[A-Z][A-Za-z0-9_]*\\\\s*\\\\*$", ownership = "rc", '
            'retain = "child_addref", release = "child_rel")\nhandle h_com_iface;\n'
        )
        toml = (
            '[[native.bindings]]\nmodule = "MatApp.Raw"\nconventions = "mconv"\nconventions-file = "m.btrd"\n'
            'header = ["m.h"]\nsymbols = ["root_new", "arg_new", "child_rel_count", "rt_fn_pair"]\n\n'
            '[native.bindings.overrides.rt_fn_pair]\nrealtime = true\nparameters = { out_p = "out" }\n\n'
            '[[native.bindings.records]]\nname = "ValPair"\nc-type = "val_pair_t"\nby-value = true\n'
            'fields = [{ name = "x", type = "i32" }, { name = "y", type = "i32" }]\n\n'
            '[[native.bindings.com-calls]]\nname = "comAddPair"\nhandle = "ComRoot"\nslot = 3\n'
            'result = "ValPair"\nrealtime = true\n'
            'params = [\n'
            '    { name = "p", role = "value", type = "ValPair" },\n'
            '    { name = "q", role = "value", type = "ValPair", c-type = "const val_pair_t *" },\n'
            '    { name = "a", role = "handle", handle = "ComArg", c-type = "com_arg_t *" },\n'
            '    { name = "outP", role = "out_scalar", type = "ValPair", c-type = "val_pair_t *" },\n'
            ']\n\n'
            '[[native.bindings.com-calls]]\nname = "comCreateMat"\nhandle = "ComRoot"\nslot = 4\n'
            'c-result = "int32_t"\nresult = "i32"\nstatus = "negative"\n'
            'params = [{ name = "outC", role = "out_handle", handle = "IMatChild", c-type = "IMatChild **" }]\n'
        )
        main_src = (
            "import MatApp.Raw;\n"
            "class ArgBox {\n\tpublic ComArg a;\n\tpublic ArgBox(ComArg a) { self.a = a; }\n}\n"
            "@realtime @noThrow (ValPair, ValPair) rtCallCom(ComRoot r, ComArg a) {\n"
            "\treturn comAddPair(r, ValPair(1, 2), ValPair(3, 4), a);\n"
            "}\n"
            "@realtime @noThrow (ValPair, ValPair) rtCallC(ComArg a) {\n"
            "\treturn rt_fn_pair(a);\n"
            "}\n"
            "void main() {\n"
            "\tArgBox? box = null;\n"
            "\ti32 sum1 = 0; i32 c1 = 0; i32 closedCom = -1; i32 closedC = -1;\n"
            "\tComRoot? root = root_new();\n"
            "\tComArg? arg = null;\n"
            "\ttry {\n"
            "\t\targ = arg_new(10);\n"
            "\t\tif (root == null || arg == null) { return; }\n"
            "\t\tbox = ArgBox(arg);\n"
            "\t\tvar (p1, p2) = rtCallCom(root, arg);\n"
            "\t\tsum1 = p1.x + p1.y + p2.x + p2.y;\n"
            "\t\tvar (cp1, cp2) = rtCallC(arg);\n"
            "\t\tc1 = cp1.x + cp2.y;\n"
            "\t\t// B1: IMatChild was never in symbols=[], materialized directly by comCreateMat!\n"
            "\t\tIMatChild mc = comCreateMat(root);\n"
            "\t\tbool mcOk = mc.rawAddress() != u64(0);\n"
            "\t\tif (!mcOk) { return; }\n"
            "\t} finally {\n"
            "\t\tif (arg != null) { arg.close(); }\n"
            "\t\tif (root != null) { root.close(); }\n"
            "\t}\n"
            "\t// Reopen root while arg is closed -> A4+A5 rtNullGuard on non-nullable COM handle & C fn returns ValPair(0,0)!\n"
            "\tComRoot? root2 = root_new();\n"
            "\ttry {\n"
            "\t\tif (root2 != null && box != null) {\n"
            "\t\t\tvar (z1, z2) = rtCallCom(root2, box.a);\n"
            "\t\t\tclosedCom = z1.x + z1.y + z2.x + z2.y;\n"
            "\t\t\tvar (cz1, cz2) = rtCallC(box.a);\n"
            "\t\t\tclosedC = cz1.x + cz2.y;\n"
            "\t\t}\n"
            "\t} finally {\n"
            "\t\tif (root2 != null) { root2.close(); }\n"
            "\t}\n"
            '\tConsole.print(f"{sum1}:{c1}:{closedCom}:{closedC}:{child_rel_count()}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-mat-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "MatApp", {"m.h": hdr, "m.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            # p1=(14,6), p2=(14,6) => 40; cp1=(10,20) => 30; closed => 0, 0; IMatChild released >= 1
            parts = out.strip().split(":")
            self.assertEqual(parts[:4], ["40", "30", "0", "0"], out)
            self.assertGreaterEqual(int(parts[4]), 1, out)

    def test_c_ffi_inout_outview_rawbuf_unnamed_and_macro_enum(self):
        """A7, A10, B3, B5, B6: unnamed getsockopt inout_buffer, @abiInout, inout scalar, out_view, raw_buffer, macro enum."""
        hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n#include <string.h>\n"
            "enum spa_direction { SPA_DIR_IN = 1, SPA_DIR_OUT = 2 };\n"
            "#define pw_direction spa_direction\n"
            "static uint8_t g_map_mem[16] = { 10, 20, 30, 40 };\n"
            "static inline int probe_sock(int, int, int, void *, unsigned int *);\n"
            "static inline int probe_sock(int fd, int lvl, int opt, void *dst, unsigned int *len) {\n"
            "    (void)fd; (void)lvl; (void)opt;\n"
            "    if (!dst) { *len = 4; return 0; }\n"
            "    unsigned int n = *len < 4 ? *len : 4;\n"
            "    for (unsigned int i = 0; i < n; i++) ((uint8_t *)dst)[i] = (uint8_t)(50 + i);\n"
            "    *len = n; return 0;\n"
            "}\n"
            "static inline int size_inout(uint8_t *dst, size_t *io_n) {\n"
            "    if (!dst) { *io_n = 2; return 0; }\n"
            "    dst[0] = 7; dst[1] = 8; *io_n = 2; return 0;\n"
            "}\n"
            "static inline int bump_count(uint32_t *pCount) {\n"
            "    uint32_t old = *pCount; *pCount = old + 7U; return 0;\n"
            "}\n"
            "static inline int bump_size(size_t *pSize) { *pSize += 5U; return 0; }\n"
            "static inline int map_mem(void **ppData) { *ppData = g_map_mem; return 0; }\n"
            "static inline int map_ro_mem(const void **ppData) { *ppData = g_map_mem; return 0; }\n"
            "static inline int peek_ro_view(const void *p) { return p ? ((const uint8_t *)p)[0] : -1; }\n"
            "static inline int pw_connect(enum pw_direction dir) { return (int)dir * 10; }\n"
            "static inline int fill_dirs(enum spa_direction *dirs, uint32_t *n) {\n"
            "    if (!dirs) { *n = 2; return 0; }\n"
            "    dirs[0] = SPA_DIR_IN; dirs[1] = SPA_DIR_OUT; *n = 2; return 0;\n"
            "}\n"
            "static inline void write_ptx(char *ptx) { memcpy(ptx, \"PTX\", 4); }\n"
            "static inline int opt_raw(uint8_t *p) { return p ? p[0] : 99; }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention xconv;\n"
            '@map(kind = "enum_scalar", foreign = "enum spa_direction", to = "i32")\nrule spa_dir;\n'
        )
        toml = (
            '[[native.bindings]]\nmodule = "XffiApp.Raw"\nconventions = "xconv"\nconventions-file = "x.btrd"\n'
            'header = ["x.h"]\n'
            'symbols = ["probe_sock", "size_inout", "bump_count", "bump_size", "map_mem", "map_ro_mem", '
            '"peek_ro_view", "pw_connect", "fill_dirs", "write_ptx", "opt_raw"]\n\n'
            '[native.bindings.overrides.probe_sock]\nstatus = "negative"\n'
            'parameters = { arg3 = "nullable_inout_buffer:arg4" }\n\n'
            '[native.bindings.overrides.size_inout]\nstatus = "negative"\n'
            'parameters = { dst = "nullable_inout_buffer:io_n" }\n\n'
            '[native.bindings.overrides.bump_count]\nrealtime = true\nparameters = { pCount = "inout" }\n\n'
            '[native.bindings.overrides.bump_size]\nstatus = "negative"\nparameters = { pSize = "inout" }\n\n'
            '[native.bindings.overrides.map_mem]\nrealtime = true\n'
            'parameters = { ppData = "out_view:ForeignWriteView" }\n\n'
            '[native.bindings.overrides.map_ro_mem]\nrealtime = true\n'
            'parameters = { ppData = "out_view:ForeignReadView" }\n\n'
            '[native.bindings.overrides.peek_ro_view]\nrealtime = true\n'
            'parameters = { p = "view:ForeignReadView" }\n\n'
            '[native.bindings.overrides.fill_dirs]\nstatus = "negative"\n'
            'parameters = { dirs = "nullable_inout_buffer:n" }\n\n'
            '[native.bindings.overrides.write_ptx]\nparameters = { ptx = "raw_buffer" }\n\n'
            '[native.bindings.overrides.opt_raw]\nparameters = { p = "nullable_raw_buffer" }\n'
        )
        main_src = (
            "import XffiApp.Raw;\n"
            "@realtime @noThrow (i32, u32, u8, i32) rtCheck() {\n"
            "\tvar (rc1, bumped) = bump_count(u32(5));\n"
            "\tvar (rc2, vw) = map_mem();\n"
            "\tvw.writeByteAt(1, u8(88));\n"
            "\tvar (rc3, rv) = map_ro_mem();\n"
            "\ti32 pk = peek_ro_view(rv);\n"
            "\treturn (rc1 + rc2 + rc3, bumped, vw.readByteAt(1), pk);\n"
            "}\n"
            "void main() {\n"
            "\tu32 sn = probe_sock(1, 2, 3, null);\n"
            "\tMemoryRange<u8> sb = MemoryRange.allocate<u8>(i64(sn));\n"
            "\tu32 sw = probe_sock(1, 2, 3, sb);\n"
            "\ti64 szNeed = size_inout(null);\n"
            "\tMemoryRange<u8> szb = MemoryRange.allocate<u8>(szNeed);\n"
            "\ti64 szWrote = size_inout(szb);\n"
            "\ti64 szBumped = bump_size(10);\n"
            "\tbool negSizeThrew = false;\n"
            "\ttry { i64 bad = bump_size(-1); } catch (PlatformError e) { negSizeThrew = true; }\n"
            "\tvar (rrc, bumped, mb1, pk) = rtCheck();\n"
            "\ti32 pwc = pw_connect(2);\n"
            "\tu32 dn = fill_dirs(null);\n"
            "\tMemoryRange<i32> dbuf = MemoryRange.allocate<i32>(i64(dn));\n"
            "\tu32 dw = fill_dirs(dbuf);\n"
            "\tMemoryRange<u8> ptx = MemoryRange.allocate<u8>(4);\n"
            "\twrite_ptx(ptx);\n"
            "\tMemoryRange<u8> rb = MemoryRange.allocate<u8>(1); rb[0] = u8(7);\n"
            "\ti32 k1 = opt_raw(rb);\n"
            "\ti32 k2 = opt_raw(null);\n"
            '\tConsole.print(f"{sn}:{sw}:{sb[3]}:{szWrote}:{szb[1]}:{szBumped}:{negSizeThrew}:{rrc}:{bumped}:{mb1}:{pk}:{pwc}:{dw}:{dbuf[1]}:{ptx[0]}:{k1}:{k2}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-xffi-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "XffiApp", {"x.h": hdr, "x.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "4:4:53:2:8:15:true:0:12:88:10:20:2:2:80:7:99")
            gen_btrc = next(p for p in (pkg / "build").rglob("XffiApp.Raw.btrc")).read_text()
            self.assertIn('@abiInout("size_t")', gen_btrc)
            self.assertIn('@abiInout("uint32_t")', gen_btrc)

    def test_contextless_callback_unified_cb_call_and_view_ergonomics(self):
        """A9, A10, B2, B8, B10: contextless WNDPROC, GTK unified emit_cb_call, H? cb null, view range/cstr."""
        hdr = (
            "#include <stdint.h>\n#include <stddef.h>\n#include <string.h>\n"
            "typedef int64_t (*wnd_proc_t)(void *hwnd, uint32_t msg, uint64_t wp);\n"
            "typedef struct { wnd_proc_t lpfnWndProc; } wnd_class_t;\n"
            "typedef struct _GtkDialog GtkDialog;\n"
            "typedef struct _GtkWindow GtkWindow;\n"
            "struct _GtkDialog { int32_t id; };\n"
            "struct _GtkWindow { int32_t id; };\n"
            "typedef int32_t (*gtk_done_cb_t)(GtkWindow *win, void *ctx);\n"
            "static struct _GtkDialog g_dlg = { 10 };\n"
            "static struct _GtkWindow g_win = { 33 };\n"
            "static uint8_t g_vbuf[32] = \"hello-world-view\";\n"
            "static inline int64_t dispatch_wnd(wnd_class_t *wc, uint32_t msg, uint64_t wp) {\n"
            "    return wc->lpfnWndProc((void *)&g_win, msg, wp);\n"
            "}\n"
            "static inline GtkDialog *get_dlg(void) { return &g_dlg; }\n"
            "static inline GtkWindow *get_win(void) { return &g_win; }\n"
            "static inline int32_t gtk_open_dialog(GtkDialog *dlg, GtkWindow *parent, gtk_done_cb_t cb, void *ctx) {\n"
            "    return (dlg ? dlg->id : 0) + cb(parent, ctx);\n"
            "}\n"
            "static inline int32_t gtk_win_id(GtkWindow *o) { return o ? o->id : -1; }\n"
            "static inline void *get_view_mem(void) { return g_vbuf; }\n"
        )
        conv = (
            "@extends(c) @reader(c)\nconvention uconv;\n"
            '@map(pattern = "^Gtk[A-Za-z0-9_]*\\\\s*\\\\*$", name = "GtkObj", ownership = "borrowed", '
            'cType = "void *", unify = "true")\nhandle h_gtk;\n'
        )
        toml = (
            '[[native.bindings]]\nmodule = "UiApp.Raw"\nconventions = "uconv"\nconventions-file = "u.btrd"\n'
            'header = ["u.h"]\nsymbols = ["dispatch_wnd", "get_dlg", "get_win", "gtk_win_id", "get_view_mem"]\n\n'
            '[native.bindings.overrides.get_view_mem]\nresult = "view:ForeignWriteView"\n\n'
            '[[native.bindings.callbacks]]\nname = "WndProcCb"\ncontextless = true\n'
            'c-result = "int64_t"\nresult = "i64"\nclosed-value = "-77"\n'
            'params = [\n'
            '    { name = "hwnd", role = "view", view = "ForeignReadView", c-type = "void *" },\n'
            '    { name = "msg", c-type = "uint32_t", type = "u32" },\n'
            '    { name = "wp", c-type = "uint64_t", type = "u64" },\n'
            ']\n\n'
            '[[native.bindings.records]]\nname = "WndClass"\nc-type = "wnd_class_t"\n'
            'fields = [{ name = "lpfnWndProc", btrc = "setProc", kind = "callback", '
            'callback = "WndProcCb", fn-c-type = "wnd_proc_t" }]\n\n'
            '[[native.bindings.callbacks]]\nname = "GtkDoneCb"\nc-result = "int32_t"\nresult = "i32"\n'
            'params = [\n'
            '    { name = "win", role = "handle", handle = "GtkObj", c-type = "GtkWindow *" },\n'
            '    { name = "ctx", role = "context", c-type = "void *" },\n'
            ']\n'
            'calls = [{ symbol = "gtk_open_dialog", fn = "cb", ctx = "ctx", '
            'fn-c-type = "gtk_done_cb_t", nullable = ["parent"] }]\n'
        )
        main_src = (
            "import UiApp.Raw;\n"
            "@realtime @noThrow void rtRangeCopy(ForeignWriteView vw, MemoryRange<u8> src, MemoryRange<u8> dst) {\n"
            "\tvw.writeBytesRangeAt(20, src, 1, 3);\n"
            "\tvw.copyBytesRangeAt(20, dst, 2, 3);\n"
            "\t// Out-of-bounds & negative offsets must safely no-op.\n"
            "\tvw.writeBytesRangeAt(-1, src, 0, 2);\n"
            "\tvw.copyBytesRangeAt(0, dst, 10, 5);\n"
            "}\n"
            "void main() {\n"
            "\tWndClass wc = WndClass();\n"
            "\ti64 w1 = 0; i64 wClosed = 0; i64 w2 = 0; bool dupThrew = false;\n"
            "\tWndProcCb p1 = WndProcCb((ForeignReadView h, u32 m, u64 w) => i64(m) + i64(w) + (h.isNull() ? 0 : 1));\n"
            "\ttry {\n"
            "\t\twc.setProc(p1);\n"
            "\t\tw1 = dispatch_wnd(wc, u32(10), u64(5));\n"
            "\t\ttry { WndProcCb dup = WndProcCb((ForeignReadView h, u32 m, u64 w) => 0); dup.close(); } "
            "catch (PlatformError e) { dupThrew = true; }\n"
            "\t} finally {\n"
            "\t\tp1.close();\n"
            "\t}\n"
            "\twClosed = dispatch_wnd(wc, u32(10), u64(5));\n"
            "\t// After closing p1, a second contextless token can install cleanly.\n"
            "\tWndProcCb p2 = WndProcCb((ForeignReadView h, u32 m, u64 w) => i64(m) * 2);\n"
            "\ttry {\n"
            "\t\twc.setProc(p2);\n"
            "\t\tw2 = dispatch_wnd(wc, u32(9), u64(0));\n"
            "\t} finally {\n"
            "\t\tp2.close();\n"
            "\t}\n"
            "\t// B2 + A10: unified GtkObj handle + nullable parent + H? callback null check.\n"
            "\tGtkObj? dlg = get_dlg(); GtkObj? win = get_win();\n"
            "\ti32 gReal = 0; i32 gNull = 0;\n"
            "\tGtkDoneCb gcb = GtkDoneCb((GtkObj? w) => {\n"
            "\t\tif (w == null) { return 5; }\n"
            "\t\ttry { return gtk_win_id(w); } catch (IError e) { return -9; }\n"
            "\t});\n"
            "\ttry {\n"
            "\t\tif (dlg != null && win != null) {\n"
            "\t\t\tgReal = gtk_open_dialog(gcb, dlg, win);\n"
            "\t\t\tgNull = gtk_open_dialog(gcb, dlg, null);\n"
            "\t\t}\n"
            "\t} finally {\n"
            "\t\tgcb.close();\n"
            "\t}\n"
            "\t// B10: view copyBytesRangeAt / writeBytesRangeAt / readCStringAt.\n"
            "\tForeignWriteView vw = get_view_mem();\n"
            "\tMemoryRange<u8> src = MemoryRange.allocate<u8>(5);\n"
            "\tsrc[1] = u8(65); src[2] = u8(66); src[3] = u8(67);\n"
            "\tMemoryRange<u8> dst = MemoryRange.allocate<u8>(6);\n"
            "\trtRangeCopy(vw, src, dst);\n"
            "\tstring sFull = vw.readCStringAt(0, 32);\n"
            "\tstring sCap = vw.readCStringAt(6, 5);\n"
            "\tstring sNeg = vw.readCStringAt(-1, 8);\n"
            '\tConsole.print(f"{w1}:{dupThrew}:{wClosed}:{w2}:{gReal}:{gNull}:{dst[2]}:{dst[4]}:{sFull}:{sCap}:{sNeg.length}");\n'
            "}\n"
        )
        with tempfile.TemporaryDirectory(prefix="btrc-ui-") as td:
            tmp, store = Path(td), Path(td) / "store"
            pkg = _make_pkg(tmp, "UiApp", {"u.h": hdr, "u.btrd": conv, "btrc.toml": toml, "Main.btrc": main_src})
            res, out = _run_pkg(pkg, store)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out.strip(), "16:true:-77:18:43:15:65:67:hello-world-view:world:0")

    def test_android_jni_ctor_overload_string_bytes_and_exception(self):
        """B9: JNI `<init>`, package-qualified + descriptor overloads, jstring/jbyteArray, jniRetain, jniException."""
        cc = shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(cc, "C11 compiler required")
        old_sdk = os.environ.get("SDKROOT")
        try:
            with tempfile.TemporaryDirectory(prefix="btrc-jni-full-") as td:
                tmp, store = Path(td), Path(td) / "store"
                sdk = tmp / "sdk"
                jar_p = sdk / "android.jar"
                jar_p.parent.mkdir(parents=True)
                with zipfile.ZipFile(jar_p, "w") as zf:
                    zf.writestr("android/content/Intent.class", _build_intent_class())
                os.environ["SDKROOT"] = str(sdk)
                pkg = _make_pkg(tmp, "JniApp", {
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "JniApp.Intent"\nconventions = "android"\n'
                        'sdk-jar = ["android.jar"]\n'
                        'symbols = [\n'
                        '    "android/content/Intent.new",\n'
                        '    "android/content/Intent.putExtra(Ljava/lang/String;I)Landroid/content/Intent;",\n'
                        '    "Intent.putExtra(Ljava/lang/String;Ljava/lang/String;)Landroid/content/Intent;",\n'
                        '    "Intent.getAction",\n'
                        '    "Intent.echoBytes",\n'
                        ']\n'
                    ),
                    "Main.btrc": (
                        "import JniApp.Intent;\n"
                        "void main() {\n"
                        '\tIntent it = Intent_new("ACTION_VIEW");\n'
                        '\tIntent? it2 = Intent_putExtra(it, "k", 7);\n'
                        '\tIntent? it3 = Intent_putExtra_1(it, "k2", "v2");\n'
                        "\tstring? act = Intent_getAction(it);\n"
                        "\tMemoryRange<u8> b = MemoryRange.allocate<u8>(2);\n"
                        "\tMemoryRange<u8>? eb = Intent_echoBytes(b);\n"
                        '\tConsole.print(f"{it2 != null}:{it3 != null}:{act != null}:{eb != null}");\n'
                        "}\n"
                    ),
                })
                res = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                gen_btrc = next(p for p in (pkg / "build").rglob("JniApp.Intent.btrc")).read_text()
                for needle in ("@externJniCheckException", "@externJniStrNew", "@externJniStrLen",
                               "@externJniCopyStr", "@externJniBytesNew", "@externJniBytesLen",
                               "@externJniCopyBytes", "@externJniReleaseRef", '"<init>"',
                               '"ctor"', '"static"', '"instance"', '"helper"'):
                    self.assertIn(needle, gen_btrc)
                self.assertNotIn("jniRetain", gen_btrc)
                intent_c = next(Path(p) for p in res.outputs if "JniApp.Intent" in p).read_text()
                for needle in ("NewObjectA", "DeleteGlobalRef", "NewString", "GetStringLength",
                               "GetStringChars", "ReleaseStringChars", "NewByteArray",
                               "SetByteArrayRegion", "GetArrayLength", "GetByteArrayRegion",
                               "ExceptionCheck", "ExceptionClear"):
                    self.assertIn(needle, intent_c)
                self.assertNotIn("jniRetain", intent_c)
                # Audit #33: unmarshaled `[I` array descriptor is rejected (no broken raw MemoryRange map).
                (pkg / "btrc.toml").write_text(
                    '[[native.bindings]]\nmodule = "JniApp.Intent"\nconventions = "android"\n'
                    'sdk-jar = ["android.jar"]\nsymbols = ["Intent.badInts"]\n'
                )
                (pkg / "Main.btrc").write_text("import JniApp.Intent;\nvoid main() {}\n")
                r_ints = build.build(pkg, store, language=LANGUAGE, target="android")
                self.assertTrue(_has_diag(r_ints, "E0144", "cannot classify"), r_ints.diagnostics)
        finally:
            if old_sdk is None:
                os.environ.pop("SDKROOT", None)
            else:
                os.environ["SDKROOT"] = old_sdk


if __name__ == "__main__":
    unittest.main()
