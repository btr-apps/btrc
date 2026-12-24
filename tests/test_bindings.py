"""End-to-end tests for Step 14 declarative SDK binding generator across all 6 convention families,
security/safety invariants, incremental caching, and live macOS SDK headers (`unistd.h`, `stdio.h`,
`CoreFoundation/CFString.h`, `IOKit` §6.4, and live Objective-C `Foundation/NSString.h`)."""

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
from manifests import here, manifest, tables  # noqa: E402

CORE = ROOT / "stdlib" / "Core"


def make_package(tmp: Path, pkg_name: str, files: dict[str, str], use_core: bool = True) -> Path:
    pkg = tmp / pkg_name
    pkg.mkdir(parents=True, exist_ok=True)
    files = {**files, "btrc.toml": f"{files.get('btrc.toml', '')}\n" + manifest(pkg_name, folders={"Library.Core": CORE} if use_core else {})}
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
                                 | set(cls.loaded.prelude) | set(cls.loaded.generic))
        cls.float_types = frozenset(name for name, t in cls.loaded.types.items() if t.mantissa is not None)
        cls.type_ranges = {name: (t.lowest, t.highest) for name, t in cls.loaded.types.items()
                           if t.lowest is not None and t.highest is not None and t.mantissa is None}
        cls.byte_types = frozenset(name for name, (lo, hi) in cls.type_ranges.items() if lo >= -128 and hi <= 255)
        cls.signed_types = frozenset(name for name, (lo, _) in cls.type_ranges.items() if lo < 0)

    def _classify_emit(self, conv_name: str, unit, symbols: list[str], headers: list[tuple[str, bool]],
                       overrides: dict | None = None):
        conv = self.convs[conv_name]
        int_types = frozenset(self.type_ranges.keys())
        clf = bind_classify.Classifier(f"Mod.{conv_name}", conv, self.surf, unit, self.reserved,
                                       overrides or {}, self.byte_types, int_types, self.signed_types, self.type_ranges)
        mod = clf.classify_all(symbols, headers)
        conventions.finalize_report(mod, conv, overrides or {})
        src = bind_gen.emit_module(self.surf, conv, mod, unit, self.float_types, self.type_ranges)
        return mod, src

    def test_all_six_convention_families_and_edge_cases(self):
        # 1. `eval_int`: precedence, binary, char/FourCC, validated casts, unsigned wrap, qualified casts, `~0U`.
        cw, cr, dq = bind_scan.cast_spec(self.convs["c"], self.type_ranges)
        self.assertEqual(bind_scan.eval_int("(1 << 0) | (1 << 2)", {}), 5)
        self.assertEqual(bind_scan.eval_int("(uint32_t)0x10 + 4", {}, cw, cr, dq), 20)
        self.assertEqual(bind_scan.eval_int("(uint32_t)-1", {}, cw, cr, dq), 0xFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("(const uint8_t)300", {}, cw, cr, dq), 44)
        self.assertEqual(bind_scan.eval_int("~0U", {}), 0xFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("~(0U)", {}), 0xFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("-1U", {}), 0xFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("~(0ULL)", {}), 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("1UL << 0", {}), 1)
        self.assertEqual(bind_scan.eval_int("1UL << 32", {}, cw, cr, dq), 1 << 32)
        self.assertEqual(bind_scan.eval_int("0x100000000U | 1", {}), 0x100000001)
        self.assertEqual(bind_scan.eval_int("-1 >> 1U", {}), -1)
        cw_w, cr_w, dq_w = bind_scan.cast_spec(self.convs["windows"], self.type_ranges)
        self.assertIsNone(bind_scan.eval_int("1UL << 32", {}, cw_w, cr_w, dq_w))
        self.assertIsNone(bind_scan.eval_int("~0UL", {}))
        self.assertEqual(bind_scan.eval_int("0b1010", {}), 10)
        self.assertEqual(bind_scan.eval_int("'A'", {}), 65)
        self.assertEqual(bind_scan.eval_int("'\\033'", {}), 27)
        self.assertEqual(bind_scan.eval_int("'lpcm'", {}), 0x6C70636D)
        self.assertIsNone(bind_scan.eval_int("1 << -1", {}))
        self.assertIsNone(bind_scan.eval_int("(UNKNOWN_MACRO) + 1", {}, cw, cr, dq))
        self.assertIsNone(bind_scan.eval_int("(UNKNOWN_MACRO) - 5", {}, cw, cr, dq))

        # 2. C base family: text, named buffer, out-scalar tuple, `restrict`, `[]`, multi-decl struct, bad enum/2D array.
        rc = bind_c.CReader(self.convs["c"], type_ranges=self.type_ranges)
        rc.read_text(
            "#define in(x) ((x) + 1)\n"
            "typedef struct _OVERLAPPED { int a; } OVERLAPPED, *LPOVERLAPPED;\n"
            "enum PartialBad { GoodA = 1, BadB = UNKNOWN_X + 1, PoisonC };\n"
            "struct passwd *getpwuid(int uid);\n"
            "int measure(const char * __restrict label, unsigned char *buf, size_t len, int *outValue);\n"
            "int measure_u32(unsigned char *buf, unsigned int len);\n"
            "void takes_unsized(unsigned char buf[], size_t len);\n"
            "void takes_2d(int mat[2][3]);\n"
            "int bad_const_ptr(char * const p);\n"
            "int bad_const_pp(int * const *out);\n"
            "struct BigStruct { int a[64]; };\n"
            "int bad_struct_buf(struct BigStruct *items, size_t count);\n"
            "int bad_ptr_len(unsigned char *buf, size_t *len);\n"
            "typedef char *MutStr;\n"
            "int bad_const_mutstr(const MutStr s);\n"
            "int bad_void_out(void *out);\n"
            "int bad_void_param(int a, void b);\n"
            "extern const void kBadVoid;\n"
            "int bad_unknown_arr(const char key[UNKNOWN_LEN]);\n"
            "typedef int MyInt;\n"
            "typedef const char *CStr;\n"
            "int bad_td_arr(MyInt vals[4]);\n"
            "int bad_const_td_arr(const MyInt pair[2]);\n"
            "int bad_cstr_arr(CStr argv[4]);\n"
            "int bad_int_text(int *p);\n"
            "uint32_t unsigned_ret(void);\n"
            "struct Foo { int z; };\n"
            "typedef struct __attribute__((packed)) _PackedHdr { int a; } PackedHdr, *PPackedHdr;\n"
            "typedef struct { int v; } *OnlyPtr;\n"
            "#define kOtherConst 77\n"
            "static const int kAliasConst = kOtherConst;\n"
            "static const char * const kNullText = 0;\n"
            "enum DupEnum { DupA = 0, DupB = 0 };\n"
            "enum BigEnum { BigVal = 0x80000000U };\n"
            "typedef uint64_t MyU64;\n"
            "static inline struct Foo *make_foo(int x) { (void)x; return 0; }\n"
            "int after_foo(int y);\n"
            "extern const char * _Nullable kOptStr;\n"
            "extern const char *kUnannStr;\n"
            "const char *col_str(int str_out_len);\n"
            "void col_buf(const char *a, int a_buf, unsigned char *buf, size_t len, int buf_len);\n"
            "int foo(void);\nint raw_foo(void);\n"
            "#if !defined(__OBJC__)\nint c11_ok(int v);\n#elif defined(OTHER)\n@interface DeadElif : NSObject\n@end\n#endif\n"
            "#if defined(__OBJC__) && !defined(SWIFT)\n@interface DeadAnd : NSObject\n@end\n#endif\n"
            "#if (defined(__OBJC__) && !defined(SWIFT))\n@interface DeadParen : NSObject\n@end\n#else\nint real_c11(void);\n#endif\n"
            "int default(int x);\n"
        )
        self.assertNotIn("in", rc.unit.consts)
        self.assertNotIn("PoisonC", rc.unit.consts)
        self.assertEqual(rc.unit.consts["kOtherConst"].value, "77")
        self.assertEqual(rc.unit.consts["kAliasConst"].value, "77")
        self.assertEqual(rc.unit.types["OVERLAPPED"].kind, "aggregate")
        self.assertEqual(rc.unit.types["LPOVERLAPPED"].kind, "type_alias")
        self.assertIn("_PackedHdr", rc.unit.tags)
        self.assertNotIn("__attribute__", rc.unit.tags)
        self.assertIn("PackedHdr", rc.unit.types)
        self.assertEqual(rc.unit.types["PPackedHdr"].target.raw, "_PackedHdr *")
        self.assertEqual(rc.unit.types["OnlyPtr"].target.base, "__anon_s")
        self.assertIn("getpwuid", rc.unit.functions)
        self.assertIn("after_foo", rc.unit.functions)
        self.assertIn("real_c11", rc.unit.functions)
        self.assertNotIn(("<memory>", False), rc.unit.objc_headers)
        m_c, s_c = self._classify_emit("c", rc.unit, ["measure", "measure_u32", "takes_unsized", "default", "after_foo", "c11_ok",
                                                      "kOptStr", "kUnannStr", "kNullText", "col_str", "col_buf",
                                                      "foo", "raw_foo"], [("m.h", False)])
        self.assertIn("if (buf.length > 4294967295)", s_c)
        self.assertNotIn("if (buf.length > 9223372036854775807)", s_c)
        self.assertIn("public string? kNullText()", s_c)
        for bad_en in ("DupEnum", "BigEnum"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("c", rc.unit, [bad_en], [("m.h", False)])
        self.assertIn("public i32 foo()", s_c)
        self.assertIn("public i32 raw_foo_1()", s_c)
        self.assertIn("public (i32, i32) measure(string label, MemoryRange<u8> buf)", s_c)
        self.assertIn("public void takes_unsized(MemoryRange<u8> buf)", s_c)
        self.assertIn("public i32 default_p(i32 x)", s_c)
        self.assertIn("public string? kOptStr()", s_c)
        self.assertIn("public string? kUnannStr()", s_c)
        self.assertIn("str_out_len_p", s_c)
        self.assertIn("a_buf_p", s_c)
        self.assertIn("buf_len_p", s_c)
        self.assertEqual([p.role for p in m_c.functions[0].params], ["text", "buffer", "out_scalar"])
        for bad_sym in ("bad_const_ptr", "bad_const_pp", "takes_2d", "PartialBad", "bad_struct_buf",
                        "bad_ptr_len", "bad_const_mutstr", "bad_void_out", "bad_void_param",
                        "kBadVoid", "bad_unknown_arr", "bad_td_arr", "bad_const_td_arr", "bad_cstr_arr"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("c", rc.unit, [bad_sym], [("m.h", False)])
        for bad_sym, ov in (
            ("bad_int_text", {"bad_int_text": {"parameters": {"p": "text"}}}),
            ("unsigned_ret", {"unsigned_ret": {"status": "errno"}}),
            ("unsigned_ret", {"unsigned_ret": {"status": "negative"}}),
            ("default", {"default": {"status": "jniException"}}),
            ("default", {"default": {"result": "retained"}}),
            ("default", {"typo_symbol": {"thread": "ui"}}),
        ):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("c", rc.unit, [bad_sym], [("m.h", False)], ov)

        # 3. POSIX family: unnamed buffer pair, pipe out-array, ssize_t + out-param preserves count, global FILE* refused.
        rp = bind_c.CReader(self.convs["posix"], type_ranges=self.type_ranges)
        rp.read_text(
            "pid_t getpid(void);\n"
            "int dup(int oldfd);\n"
            "int pipe(int [2]);\n"
            "ssize_t read(int, void *, size_t);\n"
            "ssize_t read_with_out(int fd, int *out);\n"
            "int bad_const_arr(const int pair[2]);\n"
            "int bad_ptr_arr(int *ptrs[2]);\n"
            "int bad_file_arr(FILE * const out[]);\n"
            "FILE *fopen(const char *path, const char *mode);\n"
            "int takes_file(FILE *f);\n"
            "extern FILE * const kGlobalFile;\n"
        )
        m_p, s_p = self._classify_emit("posix", rp.unit, ["getpid", "dup", "pipe", "read", "read_with_out"],
                                       [("unistd.h", True)])
        self.assertIn("public i32 getpid()", s_p)
        self.assertIn("public i32 dup(i32 oldfd)", s_p)
        self.assertIn("public (i32, i32) pipe()", s_p)
        self.assertEqual(m_p.report["functions"][1]["result"], "i32")
        self.assertEqual(m_p.report["functions"][2]["result"], "(i32, i32)")
        self.assertIn("public i64 read(i32 arg0, MemoryRange<u8> arg1)", s_p)
        self.assertIn("public (i64, i32) read_with_out(i32 fd)", s_p)
        self.assertIn("i32 err_code = @externErrno;\n\t\tthrow PlatformError(", s_p)
        for bad_p in ("kGlobalFile", "bad_const_arr", "bad_ptr_arr", "bad_file_arr"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("posix", rp.unit, [bad_p], [("stdio.h", True)])
        for bad_p, ov in (
            ("fopen", {"fopen": {"result": "borrowed"}}),
            ("takes_file", {"takes_file": {"parameters": {"f": "text"}}}),
            ("pipe", {"pipe": {"parameters": {"arg0": "consumed"}}}),
        ):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("posix", rp.unit, [bad_p], [("stdio.h", True)], ov)

        # 4. Apple family: CFRetain owned, ObjC prefix-only ownership (`stringWithCopy:` borrowed!), `_Nullable` in nonnull.
        ra = bind_c.CReader(self.convs["apple"], type_ranges=self.type_ranges)
        ra.read_text(
            "CF_ASSUME_NONNULL_BEGIN\n"
            "typedef uint32_t MyLen32;\n"
            "typedef CFErrorRef MyErrorRef;\n"
            "typedef NSString * _Nullable OptNSStr;\n"
            "typedef void (*CFMyCallbackRef)(void *ctx);\n"
            "typedef void (*RawCb)(void *ctx);\n"
            "typedef RawCb CFMyAliasedCbRef;\n"
            "CFMyCallbackRef get_cb_ref(void);\n"
            "CFMyAliasedCbRef get_aliased_cb(void);\n"
            "typedef uint64_t MyU64;\n"
            "typedef CF_ENUM(MyU64, MyU64Flags) { MyU64Hi = 1ULL << 40 };\n"
            "typedef CF_ENUM(CFIndex, FwdEmptyEnum);\n"
            "static const CFStringRef kNullCF = 0;\n"
            "CFStringRef CFStringCreatePair(CFStringRef _Nonnull * _Nonnull outValue);\n"
            "CFTypeRef CFRetain(CFTypeRef cf);\n"
            "CFStringRef CFStringCreateWithCString(CFAllocatorRef _Nullable alloc, const char *cStr, CFStringEncoding enc);\n"
            "const char * _Nullable CFStringGetCStringPtr(CFStringRef str, CFStringEncoding enc);\n"
            "CFStringRef getRenewedToken(void);\n"
            "NSString * _Nullable makeObjcFromC(void);\n"
            "OptNSStr get_opt_td(void);\n"
            "void use_opt_td(OptNSStr s, OptNSStr * _Nonnull outValue);\n"
            "void td_err_out(MyErrorRef *error);\n"
            "OSStatus sec_check_err(CFDataRef d, CFErrorRef *error);\n"
            "void pair_io(io_object_t a, io_object_t b);\n"
            "BOOL c_helper_err(NSError **error);\n"
            "BOOL c_outer_nn_err(NSError ** _Nonnull error);\n"
            "CFDataRef _Nullable copy_cert_err(SecCertificateRef cert, CFErrorRef *error);\n"
            "void c_cf_null_out(CFStringRef _Nullable * _Nonnull outValue);\n"
            "const char *fetch_text_and_ref(CFStringRef *outValue);\n"
            "extern const CFStringRef _Nullable kWeakKey;\n"
            "IOReturn IOPMAssertionCreateWithName(CFStringRef AssertionType, IOPMAssertionLevel AssertionLevel, "
            "CFStringRef AssertionName, IOPMAssertionID *AssertionID);\n"
            "io_service_t IOServiceGetMatchingService(mach_port_t mainPort, CFDictionaryRef matching);\n"
            "@protocol ForwardProto;\n"
            "@protocol ForwardA, ForwardB;\n"
            "NS_FUTURE_UNKNOWN_MACRO @interface NSString : NSObject\n"
            "- (NSUInteger)length;\n"
            "- (NSString *)stringWithCopy:(NSString *)other;\n"
            "- (NSString *)mutableCopy;\n"
            "- (instancetype)initWithUTF8String:(const char *)s;\n"
            "- (void)initCache;\n"
            "- (CFStringRef)initCFName;\n"
            "- (IOPMAssertionID)initAssertion;\n"
            "- (BOOL)saveLead:(nonnull NSError **)error;\n"
            "- (BOOL)writeToFile:(NSString *)path error:(NSError * _Nullable * _Nonnull)outError;\n"
            "- (void)fill:(uint8_t *)buf len:(MyLen32)len;\n"
            "- (void)dup;\n"
            "- (void)dup:(NSInteger)x;\n"
            "@property (readonly, getter=isCompiled) BOOL compiled;\n"
            "+ (instancetype)stringWithUTF8String:(const char *)s NS_SWIFT_NAME(init(from:));\n"
            "+ (instancetype)stringWithFormat:(NSString *)fmt, ...;\n"
            "CF_ASSUME_NONNULL_END\n"
            "@end\n"
            "NSString *after_nonnull_end(void);\n"
            "@interface WKWebView : NSObject\n"
            "- (void)reload\n"
            "@end\n"
            "@interface NSNext : NSObject\n"
            "- (NSInteger)ping;\n"
            "@end\n"
            "typedef NSUInteger NSStringEncoding;\n"
            "typedef NS_ENUM(NSInteger, NSURLRelationship) { NSURLRelationshipContains = 0 };\n"
            "typedef void (*RawCb)(void *);\n"
            "typedef RawCb NSMyCb;\n"
            "typedef struct _NSRange { NSUInteger location; NSUInteger length; } NSRange;\n"
            "typedef struct _NSZone NSZone;\n"
            "typedef NSString *NSNotificationName;\n"
            "typedef void NSUncaughtExceptionHandler(int code);\n"
            "typedef void (^NSMyBlock)(int x);\n"
            "typedef void (**NSMyCbPtr)(int);\n"
            "typedef void (^CFMyBlockRef)(int x);\n"
            "typedef uint8_t NSFixedBuf[16];\n"
            "typedef struct _NSBox NSBox, *NSBoxPtr;\n"
            "typedef int NSMyInt, *NSMyIntPtr;\n"
            "typedef int CFBadScalarRef;\n"
            "typedef struct { int x; } CFBadStructRef;\n"
            "typedef struct _CFVal CFValRef;\n"
            "typedef int *CFIntPtrRef;\n"
            "typedef struct __CFString **CFStrPPRef;\n"
            "enum _NSKind { KA = 0 };\ntypedef enum _NSKind NSKind;\n"
            "enum _CFKind { KB = 0 };\ntypedef enum _CFKind CFKindRef;\n"
            "typedef struct _CFRange (*CFRangeFnRef)(int x);\n"
            "typedef struct _NSBox (*NSBoxFn)(int x);\n"
            "typedef struct _NSBox2 { int x; } NSBoxArr[4];\n"
            "typedef int (*CFMatrixRef)[4];\n"
            "typedef enum { EA = 0 } *CFMyEPtrRef;\n"
            "typedef void (*NSRetFn(int))(double);\n"
            "typedef struct __sFILE FILE;\n"
            "UInt8 *get_mut_bytes(CFDataRef d);\n"
            "BOOL scan_enc(NSStringEncoding *out);\n"
            "void bad_enum_ptr(NSURLRelationship *out);\n"
            "void bad_cb_ptr(NSMyCb *p);\n"
            "void bad_range_ptr(NSRange *r);\n"
            "void bad_zone_ptr(NSZone *z);\n"
            "void NSSetUncaughtExceptionHandler(NSUncaughtExceptionHandler *h);\n"
            "void bad_blk_ptr(NSMyBlock *p);\n"
            "void bad_fnpp(NSMyCbPtr p);\n"
            "void bad_cf_blk(CFMyBlockRef b);\n"
            "void bad_inline_blk(void (^cb)(int));\n"
            "void bad_arr_ptr(NSFixedBuf *p);\n"
            "void bad_multi_struct(NSBox *b);\n"
            "void bad_multi_int(NSMyInt *p);\n"
            "void bad_cf_scalar(CFBadScalarRef x);\n"
            "void bad_cf_struct(CFBadStructRef x);\n"
            "void bad_cf_val(CFValRef v);\nvoid bad_cf_intptr(CFIntPtrRef p);\nvoid bad_cf_strpp(CFStrPPRef p);\n"
            "void bad_fwd_enum(NSKind *p);\nvoid take_cf_enum(CFKindRef k);\nvoid bad_s_fn(CFRangeFnRef cb);\n"
            "void bad_ns_sfn(NSBoxFn *cb);\nvoid bad_s_arr(NSBoxArr *p);\nvoid bad_mat(CFMatrixRef m);\n"
            "void bad_eptr(CFMyEPtrRef p);\nvoid bad_retfn(NSRetFn *p);\n"
            "int open_file_out(const char *p, FILE **out);\n"
            "void take_foo_under(NSFoo_Bar *a);\n"
            "void take_foo_camel(NSFooBar *b);\n"
            "BOOL get_note_name(NSNotificationName *out);\n"
            "@interface NSScanner : NSObject\n"
            "- (BOOL)scanInteger:(nullable NSInteger *)result;\n"
            "@end\n"
        )
        m_a, s_a = self._classify_emit(
            "apple", ra.unit,
            ["CFRetain", "CFStringCreateWithCString", "CFStringGetCStringPtr", "getRenewedToken", "makeObjcFromC",
             "get_opt_td", "use_opt_td", "td_err_out", "sec_check_err", "pair_io", "after_nonnull_end",
             "CFStringCreatePair", "c_helper_err", "c_outer_nn_err", "copy_cert_err", "c_cf_null_out",
             "fetch_text_and_ref", "kWeakKey", "IOPMAssertionCreateWithName", "IOServiceGetMatchingService",
             "NSString.length", "NSString.stringWithCopy:", "NSString.mutableCopy", "NSString.initWithUTF8String:",
             "NSString.initCache", "NSString.initCFName", "NSString.initAssertion", "NSString.saveLead:",
             "NSString.writeToFile:error:", "NSString.fill:len:", "NSString.dup", "NSString.dup:",
             "NSString.compiled", "NSString.stringWithUTF8String:", "NSNext.ping", "MyU64Flags", "kNullCF",
             "scan_enc", "get_note_name", "NSScanner.scanInteger:", "open_file_out", "bad_cf_scalar",
             "take_cf_enum"],
            [("CoreFoundation/CFString.h", True), ("IOKit/pwr_mgt/IOPMLib.h", True)],
            {"IOServiceGetMatchingService": {"parameters": {"matching": "consumed"}},
             "pair_io": {"parameters": {"a": "nullable_consumed", "b": "nullable_consumed"}}},
        )
        self.assertEqual(m_a.functions[0].ret_ownership, "retained")
        self.assertIn("public string? CFStringGetCStringPtr(", s_a)
        self.assertEqual(m_a.functions[3].ret_ownership, "borrowed")
        self.assertIn("public NSString? get_opt_td()", s_a)
        self.assertIn("public NSString? use_opt_td(NSString? s)", s_a)
        self.assertIn("public CFError? td_err_out()", s_a)
        self.assertIn("public NSString? after_nonnull_end()", s_a)
        self.assertIn("public (bool, NSError?) NSString_saveLead(NSString target)", s_a)
        self.assertIn("if (a != null && b != null && a_raw == b_raw)", s_a)
        # Non-object / cross-family `init...` MUST NOT retain/leak `self`!
        for fn_hdr in ("public void NSString_initCache", "public CFString NSString_initCFName",
                       "public IOPMAssertion NSString_initAssertion"):
            blk = s_a[s_a.index(fn_hdr):]
            self.assertNotIn("hlp_objc_retain(target_raw)", blk[:blk.index("\n}\n")])
        # Primary handle MUST be wrapped in RC local BEFORE throwing `outHandleGuard`!
        fn_pair = s_a[s_a.index("public (CFString, CFString) CFStringCreatePair"):]
        self.assertLess(fn_pair.index("CFString res_out = CFString(raw_res);"),
                        fn_pair.index("if (outValue_wrap == null)"))
        self.assertIn("public i64 NSNext_ping(NSNext target)", s_a)
        self.assertIn("public enum MyU64Flags : u64", s_a)
        self.assertIn("public CFString? kNullCF()", s_a)
        self.assertIn("public (bool, u64) scan_enc()", s_a)
        self.assertIn("public (bool, NSString?) get_note_name()", s_a)
        self.assertIn("public (bool, i64) NSScanner_scanInteger(NSScanner target)", s_a)
        self.assertIn("public CFile? open_file_out(string p)", s_a)
        self.assertIn("public void bad_cf_scalar(i32 x)", s_a)
        self.assertIn("public void take_cf_enum(i32 k)", s_a)
        self.assertNotIn("class CFKindRef", s_a)
        self.assertNotIn("class CFBadScalar", s_a)
        self.assertNotIn("class UInt8", s_a)
        self.assertNotIn("class NSInteger", s_a)
        for bad_a in ("get_cb_ref", "get_aliased_cb", "FwdEmptyEnum", "get_mut_bytes",
                      "bad_enum_ptr", "bad_cb_ptr", "bad_range_ptr", "bad_zone_ptr",
                      "NSSetUncaughtExceptionHandler", "bad_blk_ptr", "bad_fnpp", "bad_cf_blk",
                      "bad_inline_blk", "bad_arr_ptr", "bad_multi_struct", "bad_multi_int",
                      "bad_cf_struct", "bad_cf_val", "bad_cf_intptr", "bad_cf_strpp", "bad_fwd_enum",
                      "bad_s_fn", "bad_ns_sfn", "bad_s_arr", "bad_mat", "bad_eptr", "bad_retfn"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("apple", ra.unit, [bad_a], [("CoreFoundation/CFString.h", True)])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("apple", ra.unit, ["take_foo_under", "take_foo_camel"],
                                [("CoreFoundation/CFString.h", True)])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("apple", ra.unit, ["MyU64Flags", "MyU64Flags"], [("CoreFoundation/CFString.h", True)])
        # Status-throwing `sec_check_err` MUST wrap `error_out` BEFORE status check throw (zero CFError leak!).
        fn_sc = s_a[s_a.index("public CFError? sec_check_err"):]
        self.assertLess(fn_sc.index("error_wrap = CFError(error_out);"), fn_sc.index("if (raw_res != 0)"))
        self.assertIn("public (bool, NSError?) c_helper_err()", s_a)
        self.assertIn("public (bool, NSError?) c_outer_nn_err()", s_a)
        self.assertIn("public (CFData?, CFError?) copy_cert_err(", s_a)
        self.assertIn("public CFString? c_cf_null_out()", s_a)
        self.assertIn("public CFString? kWeakKey()", s_a)
        # Out-handle MUST be wrapped into RC local BEFORE throwing `wrapText` allocates!
        fn_ftr = s_a[s_a.index("public (string, CFString?) fetch_text_and_ref"):]
        self.assertLess(fn_ftr.index("outValue_wrap = CFString(outValue_out);"),
                        fn_ftr.index("MemoryRange.allocate<u8>(str_out_len)"))
        # ObjC ARC `init...` MUST retain `self` before `objc_msgSend`!
        fn_init = s_a[s_a.index("public NSString NSString_initWithUTF8String"):]
        self.assertIn("hlp_objc_retain(target_raw);", fn_init[:fn_init.index("\n}\n")])
        # Forward `@protocol` must NOT hijack `NSString`; `getter=isCompiled` must emit `isCompiled` selector!
        self.assertIn('@externObjcMsg("isCompiled", "BOOL") bool raw_NSString_isCompiled', s_a)
        # Colliding ObjC selectors `dup` and `dup:` MUST emit distinct extern bridges & wrappers!
        self.assertIn("raw_NSString_dup(", s_a)
        self.assertIn("raw_NSString_dup_1(", s_a)
        self.assertIn("public void NSString_dup_1(NSString target, i64 x)", s_a)
        self.assertIn("hlp_objc_retain(error_out);", s_a)
        self.assertEqual(m_a.functions[20].ret_ownership, "borrowed")
        self.assertEqual(m_a.functions[21].ret_ownership, "retained")
        self.assertIn("public (bool, NSError?) NSString_writeToFile_error(", s_a)
        self.assertIn("hlp_objc_retain(outError_out);", s_a)
        self.assertIn('@abi("MyLen32") u32 buf_len', s_a)
        self.assertIn("u32(buf.length)", s_a)
        self.assertIn("@externObjcRuntime;", s_a)
        self.assertIn("hlp_CFRetain(matching_raw);", s_a)
        self.assertIn("public u64 NSString_length(NSString target)", s_a)
        for bad_objc in ("NSString.stringWithFormat:", "WKWebView.reload"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("apple", ra.unit, [bad_objc], [("Foundation/NSString.h", True)])
        # Typo override and incompatible status override MUST fail E0144 (never silently accepted!).
        for bad_ov in (
            {"IOServiceGetMatchingService": {"parameters": {"matching": "consume"}}},
            {"IOServiceGetMatchingService": {"status": "nullErrno"}},
            {"IOServiceGetMatchingService": {"status": "non_zero"}},
            {"IOServiceGetMatchingService": {"parameters": {"nonexistent": "consumed"}}},
        ):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("apple", ra.unit, ["IOServiceGetMatchingService"],
                                    [("IOKit/IOKitLib.h", True)], bad_ov)

        # 5. Windows SAL & UTF-16 rejections: unmatched, shared, self-ref, pointer/float len, struct buf, LPCWSTR, etc.
        rw = bind_c.CReader(self.convs["windows"], type_ranges=self.type_ranges)
        rw.read_text(
            "struct BigW { int x[16]; };\n"
            "HRESULT WINAPI FixedWrite(_Out_writes_(16) BYTE *buf);\n"
            "HRESULT WINAPI SharedLen(_In_reads_(n) const BYTE *src, _Out_writes_(n) BYTE *dst, ULONG n);\n"
            "HRESULT WINAPI SelfLen(_Out_writes_(buf) BYTE *buf);\n"
            "HRESULT WINAPI PtrLen(_Out_writes_bytes_(pcb) BYTE *buf, ULONG *pcb);\n"
            "HRESULT WINAPI FloatLen(_Out_writes_(n) BYTE *buf, float n);\n"
            "HRESULT WINAPI StructBuf(_Out_writes_(n) struct BigW *buf, ULONG n);\n"
            "HRESULT WINAPI WideBytes(_Out_writes_bytes_(cb) DWORD *buf, ULONG cb);\n"
            "HRESULT WINAPI BadScalarSal(_Out_writes_(n) BYTE b, ULONG n);\n"
            "HRESULT WINAPI BadLpcstrSal(_In_reads_(n) LPCSTR s, ULONG n);\n"
            "HRESULT WINAPI BadFixedText(_In_reads_(16) const char *buf);\n"
            "typedef const WCHAR *LPCWSTR;\n"
            "HANDLE WINAPI CreateFileW(_In_ LPCWSTR lpFileName, _In_ DWORD dwDesiredAccess);\n"
            "BOOL WINAPI CreatePipe(_Out_ HANDLE *hRead, _Out_ HANDLE *hWrite);\n"
            "HRESULT WINAPI WeirdSal(_In_ BYTE *buf, _Out_writes_(n) ULONG len, ULONG n);\n"
            "HRESULT WINAPI BadSalArr(_Out_writes_(n) BYTE *buf[2], ULONG n);\n"
            "HRESULT WINAPI UpdateInOut(_Inout_ DWORD *result);\n"
            "BOOL WINAPI ReadItem(_Out_ DWORD *result, DWORD count);\n"
            "void WINAPI UseHwnd(_In_ HWND w);\n"
            "HRESULT WINAPI NonNullCom(_COM_Outptr_ ID3D12Device **ppDev);\n"
            "HRESULT WINAPI OptCom(_COM_Outptr_opt_ ID3D12Device **ppDev);\n"
            "BOOL WINAPI GetInt(_Out_ INT *out);\n"
            "BOOL WINAPI GetIntPtr(_Out_ INT_PTR *out);\n"
            "typedef void IMyCallback(int code);\n"
            "void WINAPI RegCb(IMyCallback *cb);\n"
            "typedef BYTE IBuf[16];\n"
            "void WINAPI BadWinArr(IBuf *p);\n"
            "typedef int IMyInt, *IMyIntPtr;\n"
            "void WINAPI BadWinMulti(IMyInt *p);\n"
        )
        for bad_sal in ("FixedWrite", "SharedLen", "SelfLen", "PtrLen", "FloatLen", "StructBuf", "WideBytes",
                        "BadScalarSal", "BadLpcstrSal", "BadFixedText", "CreateFileW", "CreatePipe",
                        "WeirdSal", "BadSalArr", "UpdateInOut", "RegCb", "BadWinArr", "BadWinMulti"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("windows", rw.unit, [bad_sal], [("win.h", True)])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("windows", rw.unit, ["CreateFileW"], [("win.h", True)],
                                {"CreateFileW": {"parameters": {"lpFileName": "text"}}})
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("windows", rw.unit, ["UseHwnd"], [("win.h", True)],
                                {"UseHwnd": {"parameters": {"w": "consumed"}}})
        _, s_com = self._classify_emit("windows", rw.unit, ["NonNullCom", "OptCom", "ReadItem", "GetInt", "GetIntPtr"],
                                       [("win.h", True)])
        self.assertIn("public ID3D12Device NonNullCom()", s_com)
        self.assertIn("public ID3D12Device? OptCom()", s_com)
        self.assertIn("public u32 ReadItem(u32 count)", s_com)
        self.assertIn("public i32 GetInt()", s_com)
        self.assertIn("public i64 GetIntPtr()", s_com)
        self.assertNotIn("class INT", s_com)
        # WebIDL typedefs (`GLenum`), `const GLenum`, 2D/nullable/Promise sequences, callbacks, duplicate consts.
        uw_bad = bind_foreign.WebIdlReader(self.convs["web"]).read_text(
            'typedef unsigned long GLenum;\n'
            'typedef sequence<octet> ByteSeq;\n'
            'typedef DOMString? OptStr;\n'
            'typedef Promise<unsigned long> AsyncU32;\n'
            'typedef Promise<sequence<octet>> AsyncBytes;\n'
            'callback EventHandler = undefined (long code);\n'
            'callback interface EventListener { undefined handleEvent(Element e); };\n'
            'enum RequestMode { "same-origin", "no-cors" };\n'
            'interface BadW {\n'
            '  const Element E = 1;\n'
            '  const GLenum TRIANGLES = 4;\n'
            '  const boolean OK = true;\n'
            '  const unsigned short MODE = 1;\n'
            '  Promise<undefined?> badRet();\n'
            '  Promise<Element>? optProm();\n'
            '  undefined pushBytes(ByteSeq b);\n'
            '  AsyncBytes pullBytes();\n'
            '  EventHandler getHandler();\n'
            '  undefined setHandlers(sequence<EventHandler> list);\n'
            '  undefined setListener(EventListener l);\n'
            '  undefined send(sequence<octet> data);\n'
            '  undefined draw(GLenum mode, sequence<GLenum> extras);\n'
            '  undefined bad2d(sequence<ByteSeq> rows);\n'
            '  undefined badOptSeq(sequence<OptStr> msgs);\n'
            '  sequence<AsyncU32> badPromSeq();\n'
            '  undefined onEvent(EventHandler cb);\n'
            '  undefined badPromiseParam(Promise<unsigned long> p);\n'
            '  undefined badEnumParam(RequestMode m);\n'
            '};\n'
            '[Exposed=Window]\n'
            'interface AsyncW { AsyncU32 fetch(); };\n'
            'interface OtherW { const unsigned short MODE = 2; };\n'
            'interface Function { readonly attribute unsigned long length; };\n'
            'interface Console { readonly attribute unsigned long level; };\n'
            'interface PlatformError { readonly attribute unsigned long code; };\n'
            'interface MemoryRange { readonly attribute unsigned long length; };\n'
            'interface Foo { const unsigned long Foo = 1; unsigned long bar(); };\n',
            "bad.idl",
        )
        _, s_wgl = self._classify_emit("web", uw_bad, ["BadW.draw", "BadW.OK", "BadW.TRIANGLES", "BadW.MODE",
                                                       "OtherW.MODE", "BadW.optProm", "AsyncW.fetch",
                                                       "BadW.pushBytes", "BadW.pullBytes"], [("bad.idl", False)])
        self.assertIn('@abi("sequence<octet>") MemoryRange<u8> b', s_wgl)
        self.assertIn('@blocking(io) public MemoryRange<u8> BadW_pullBytes(BadW target)', s_wgl)
        self.assertIn("@blocking(io) public u32 AsyncW_fetch(AsyncW target)", s_wgl)
        self.assertIn("public void BadW_draw(BadW target, u32 mode, MemoryRange<u32> extras)", s_wgl)
        self.assertIn("public u32 TRIANGLES() {\n\treturn 4;\n}", s_wgl)
        self.assertIn("public bool OK() {\n\treturn true;\n}", s_wgl)
        self.assertIn("public u16 MODE()", s_wgl)
        self.assertIn("public u16 MODE_1()", s_wgl)
        self.assertIn("@blocking(io) public Element? BadW_optProm(BadW target)", s_wgl)
        self.assertNotIn("class GLenum", s_wgl)
        for bad_w in ("BadW.badRet", "BadW.E", "BadW.badPromiseParam", "BadW.badEnumParam",
                      "BadW.bad2d", "BadW.badOptSeq", "BadW.badPromSeq", "BadW.onEvent",
                      "BadW.getHandler", "BadW.setHandlers", "BadW.setListener",
                      "Function.length", "Console.level", "PlatformError.code", "MemoryRange.length"):
            with self.assertRaises(bind_classify.BindingError):
                self._classify_emit("web", uw_bad, [bad_w], [("bad.idl", False)])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("web", uw_bad, ["Foo.Foo", "Foo.bar"], [("bad.idl", False)])
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("web", uw_bad, ["BadW.send"], [("bad.idl", False)],
                                {"BadW.send": {"parameters": {"data": "consumed"}}})
        # JVM ConstantValue range/tag mismatch (`CONSTANT_Long` on `I` field) -> E0144.
        bad_j_unit = conventions.RawUnit()
        bad_j_unit.consts["X.BIG"] = conventions.RawConst("BIG", str(1 << 40), "I", "x.class", False, True, "long")
        with self.assertRaises(bind_classify.BindingError):
            self._classify_emit("android", bad_j_unit, ["X.BIG"], [("x.jar", False)])
        # Verify status = "nullErrno" and `status = "errno"` preserve return values (respecting `consumes`).
        ra_ne = bind_c.CReader(self.convs["apple"], type_ranges=self.type_ranges)
        ra_ne.read_text("CFStringRef open_with_out(const char *p, int *out);\nint open_fd(const char *p);\n")
        _, s_ne = self._classify_emit("apple", ra_ne.unit, ["open_with_out", "open_fd"], [("m.h", False)],
                                      {"open_with_out": {"status": "nullErrno"}, "open_fd": {"status": "errno"}})
        self.assertIn("public (CFString, i32) open_with_out(string p)", s_ne)
        self.assertIn("public i32 open_fd(string p)", s_ne)

    def test_windows_android_and_web_generated_modules_compile_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="btrc-multi-fam-") as td:
            tmp = Path(td)
            store = tmp / "store"

            # 1. Windows SAL + @closes consumed unique handle + strPrep + nullable @closes + two @closes handles:
            #    must pass FULL btrc type-check AND closes.py (E0141) check via `build.build(check_only=True)`.
            pkg_win = make_package(tmp, "WinPkg", {
                "win_api.h": (
                    "typedef unsigned long DWORD;\n"
                    "typedef unsigned long ULONG;\n"
                    "typedef unsigned char BYTE;\n"
                    "typedef int BOOL;\n"
                    "typedef long HRESULT;\n"
                    "typedef long NTSTATUS;\n"
                    "typedef long LSTATUS;\n"
                    "typedef void *HANDLE;\n"
                    "typedef void *HKEY;\n"
                    "typedef void *BCRYPT_ALG_HANDLE;\n"
                    "typedef const char *LPCSTR;\n"
                    "typedef struct ID3D12Device ID3D12Device;\n"
                    "BOOL WINAPI CloseHandle(HANDLE h);\n"
                    "LSTATUS WINAPI RegCloseKey(HKEY k);\n"
                    "ULONG WINAPI IUnknown_AddRef(void *p);\n"
                    "ULONG WINAPI IUnknown_Release(void *p);\n"
                    "LSTATUS WINAPI RegOpenKeyA(_In_ HKEY base, _In_ LPCSTR sub, _Out_ HKEY *result);\n"
                    "BOOL WINAPI GetFileSizeEx(_In_ HANDLE h, _Out_ int64_t *out);\n"
                    "long WinLongTest(long x);\n"
                    "NTSTATUS WINAPI BCryptGenRandom(_In_opt_ BCRYPT_ALG_HANDLE hAlgorithm, "
                    "_Out_writes_bytes_(cbBuffer) BYTE *pbBuffer, _In_ ULONG cbBuffer, _In_ ULONG dwFlags);\n"
                    "HRESULT WINAPI FillRev(_In_ ULONG cb, _Out_writes_bytes_(cb) BYTE *buf);\n"
                    "HRESULT WINAPI MakeDev(_COM_Outptr_ ID3D12Device **ppDevice);\n"
                    "HRESULT WINAPI MakeOptDev(_COM_Outptr_opt_ ID3D12Device **ppDevice);\n"
                    "BOOL WINAPI TakeHandleWithName(_In_ HANDLE h, _In_ LPCSTR name);\n"
                    "BOOL WINAPI TakeOptHandle(_In_opt_ HANDLE h, _In_ LPCSTR name);\n"
                    "BOOL WINAPI SwapHandles(_In_ HANDLE a, _In_ HANDLE b);\n"
                ),
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "WinPkg.Api"\n'
                    'conventions = "windows"\n'
                    'header = ["win_api.h"]\n'
                    'symbols = ["WinLongTest", "BCryptGenRandom", "FillRev", "MakeDev", "MakeOptDev", '
                    '"TakeHandleWithName", "TakeOptHandle", "SwapHandles", "RegOpenKeyA", "GetFileSizeEx"]\n'
                    '[native.bindings.overrides.TakeHandleWithName]\n'
                    'thread = "ui"\n'
                    'parameters = { h = "consumed" }\n'
                    '[native.bindings.overrides.TakeOptHandle]\n'
                    'parameters = { h = "consumed" }\n'
                    '[native.bindings.overrides.SwapHandles]\n'
                    'parameters = { a = "consumed", b = "consumed" }\n'
                ),
                "Main.btrc": (
                    "import WinPkg.Api;\n"
                    "void touch(WinHandle? optH, MemoryRange<u8> buf) {\n"
                    "\ti32 v = WinLongTest(1);\n"
                    "\tFillRev(buf);\n"
                    "\tTakeOptHandle(optH, \"hi\");\n"
                    "}\n"
                    "void main() {}\n"
                ),
            })
            res_w = build.build(pkg_win, store, jobs=1, check_only=True)
            self.assertEqual(res_w.diagnostics, [], res_w.diagnostics)
            w_src = (pkg_win / "build" / "bindings" / here() / "WinPkg.Api.btrc").read_text()
            self.assertIn("@ui public void TakeHandleWithName(@closes WinHandle h, string name)", w_src)
            self.assertIn("public void TakeOptHandle(@closes WinHandle? h, string name)", w_src)
            self.assertIn("public void SwapHandles(@closes WinHandle a, @closes WinHandle b)", w_src)

            # 2. Android JVM .jar: compiles AND links end-to-end (int + bool + string literal consts + JNI helpers).
            pkg_and = make_package(tmp, "AndPkg", {
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "AndPkg.Power"\n'
                    'conventions = "android"\n'
                    'jar = ["android.jar"]\n'
                    'symbols = ["PowerManager.newWakeLock", "PowerManager.PARTIAL_WAKE_LOCK", '
                    '"PowerManager.FLAG_ON", "PowerManager.GREET"]\n'
                ),
                "Main.btrc": (
                    "import AndPkg.Power;\n"
                    "void main() {\n"
                    "\ti32 fl = PARTIAL_WAKE_LOCK();\n"
                    "\tbool on = FLAG_ON();\n"
                    "\tstring g = GREET();\n"
                    "\tstring.printLine(f\"flag={fl} on={on} gl={g.length}\");\n"
                    "}\n"
                ),
            })
            with zipfile.ZipFile(pkg_and / "android.jar", "w") as zf:
                zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())
            res_a = build.build(pkg_and, store, jobs=1)
            self.assertEqual(res_a.diagnostics, [], res_a.diagnostics)
            self.assertEqual(subprocess.check_output([res_a.executable], text=True).strip(), "flag=1 on=true gl=13")

            # 3. Web IDL: optional nullable DOMString?, sequence<octet>, hyphenated enum, literal const -> builds & runs!
            pkg_web = make_package(tmp, "WebPkg", {
                "battery.idl": (
                    "[Exposed=(Window, Worker)]\n"
                    "interface BatteryManager {\n"
                    "  const unsigned short MODE_FAST = 2;\n"
                    "  readonly attribute boolean charging;\n"
                    "  readonly attribute unsigned long width;\n"
                    "  unsigned long getCount(unsigned long limit, sequence<octet> data);\n"
                    "  Promise<undefined> disconnect(optional DOMString? reason);\n"
                    "  Element? querySelector(DOMString selector);\n"
                    "  undefined adoptNode(optional Element? el);\n"
                    "};\n"
                    'enum RequestMode { "same-origin", "no-cors" };\n'
                ),
                "btrc.toml": (
                    '[[native.bindings]]\n'
                    'module = "WebPkg.Dom"\n'
                    'conventions = "web"\n'
                    'idl = ["battery.idl"]\n'
                    'symbols = ["BatteryManager.MODE_FAST", "BatteryManager.charging", "BatteryManager.width", '
                    '"BatteryManager.getCount", "BatteryManager.disconnect", "BatteryManager.querySelector", '
                    '"BatteryManager.adoptNode", "RequestMode"]\n'
                    '[native.bindings.overrides."BatteryManager.adoptNode"]\n'
                    'parameters = { el = "consumed" }\n'
                ),
                "Main.btrc": (
                    "import WebPkg.Dom;\n"
                    "void main() {\n"
                    "\tu16 m = MODE_FAST();\n"
                    "\tRequestMode r = RequestMode.same_origin;\n"
                    "\tbool ok = r != RequestMode.no_cors;\n"
                    "\tstring.printLine(f\"mode={m} ok={ok}\");\n"
                    "}\n"
                ),
            })
            res_web = build.build(pkg_web, store, jobs=1)
            self.assertEqual(res_web.diagnostics, [], res_web.diagnostics)
            self.assertEqual(subprocess.check_output([res_web.executable], text=True).strip(), "mode=2 ok=true")

    def test_handle_closes_compile_error_and_runtime_exception_safety_traps(self):
        with tempfile.TemporaryDirectory(prefix="btrc-handle-safe-") as td:
            tmp = Path(td)
            store = tmp / "store"
            hdr = (
                "#include <stddef.h>\n"
                "#include <stdint.h>\n"
                "static int g_retains = 0, g_releases = 0, g_closes = 0;\n"
                "typedef struct FakeBox { int id; } FakeBox;\n"
                "typedef FakeBox *FakeBoxRef;\n"
                "typedef struct UniqueTag { int id; } UniqueTag;\n"
                "typedef UniqueTag *UniqueTagPtr;\n"
                "typedef struct OwnRes { int id; } OwnRes;\n"
                "typedef OwnRes *OwnResPtr;\n"
                "typedef struct ComObj { int id; } ComObj;\n"
                "struct WlDisplay { int fd; };\n"
                "typedef struct { int v; } AnonRec, *AnonRecPtr;\n"
                "static FakeBox g_box1 = {1};\n"
                "static UniqueTag g_tag1 = {7}, g_tag2 = {9};\n"
                "static OwnRes g_res1 = {10}, g_res2 = {20};\n"
                "static ComObj g_com1 = {42};\n"
                "static struct WlDisplay g_wl1 = {55};\n"
                "static AnonRec g_anon1 = {88};\n"
                "static inline void box_retain(FakeBoxRef b) { (void)b; g_retains += 1; }\n"
                "static inline void box_release(FakeBoxRef b) { (void)b; g_releases += 1; }\n"
                "static inline FakeBoxRef box_make(void) { return &g_box1; }\n"
                "static inline int box_fail_out(FakeBoxRef *out) { *out = &g_box1; return -1; }\n"
                "static inline int get_releases(void) { return g_releases; }\n"
                "static inline unsigned long com_addref(ComObj *c) { (void)c; g_retains += 1; return 2UL; }\n"
                "static inline unsigned long com_release(ComObj *c) { (void)c; g_releases += 1; return 1UL; }\n"
                "static inline ComObj *com_get(void) { return &g_com1; }\n"
                "static inline int com_read(ComObj *c) { return c->id; }\n"
                "static inline struct WlDisplay *wl_connect(void) { return &g_wl1; }\n"
                "static inline int wl_flush(const struct WlDisplay *d) { return d->fd; }\n"
                "static inline void wl_disconnect(struct WlDisplay *d) { (void)d; }\n"
                "static inline AnonRecPtr anon_get(void) { return &g_anon1; }\n"
                "static inline int anon_read(AnonRecPtr p) { return p->v; }\n"
                "static inline UniqueTagPtr tag_make(void) { return &g_tag1; }\n"
                "static inline UniqueTagPtr tag_make2(void) { return &g_tag2; }\n"
                "static inline void tag_free(UniqueTagPtr t) { (void)t; }\n"
                "static inline int tag_consume(UniqueTagPtr t) { return t->id; }\n"
                "static inline int tag_swap(UniqueTagPtr a, UniqueTagPtr b) { return a->id + b->id; }\n"
                "static inline int box_tag_combine(FakeBoxRef a, UniqueTagPtr t) { return a->id + t->id; }\n"
                "static inline int get_retains(void) { return g_retains; }\n"
                "static inline OwnResPtr res_open(int id) { return id == 1 ? &g_res1 : &g_res2; }\n"
                "static inline int res_open_fail(OwnResPtr *out) { *out = &g_res1; return -1; }\n"
                "static inline void res_close(OwnResPtr r) { (void)r; g_closes += 1; }\n"
                "static inline int res_consume_with_name(OwnResPtr r, const char *name) { (void)name; g_closes += 1; return r->id; }\n"
                "static inline int res_consume_opt(OwnResPtr r, const char *name) { (void)name; if (r) { g_closes += 1; return r->id; } return 0; }\n"
                "static inline int get_closes(void) { return g_closes; }\n"
            )
            conv_btrd = (
                "@extends(c) @reader(c)\n"
                "convention fake_handles;\n"
                '@map(pattern = "^FakeBoxRef$", name = "FakeBox", ownership = "rc", retain = "box_retain", '
                'release = "box_release", closes = "false", rawType = "Address<u8>", cType = "FakeBoxRef")\n'
                "handle h_box;\n"
                '@map(pattern = "^UniqueTagPtr$", name = "UniqueTag", ownership = "unique", release = "tag_free", '
                'closes = "false", rawType = "Address<u8>", cType = "UniqueTagPtr")\n'
                "handle h_tag;\n"
                '@map(pattern = "^OwnResPtr$", name = "OwnRes", ownership = "unique", release = "res_close", '
                'closes = "true", rawType = "Address<u8>", cType = "OwnResPtr")\n'
                "handle h_own;\n"
                '@map(pattern = "^ComObj\\\\s*\\\\*$", name = "ComObj", ownership = "rc", retain = "com_addref", '
                'release = "com_release", closes = "false", rawType = "Address<u8>", cType = "ComObj *")\n'
                "handle h_com;\n"
                '@map(pattern = "^(const )?WlDisplay\\\\s*\\\\*$", name = "WlDisplay", ownership = "unique", '
                'release = "wl_disconnect", closes = "false", rawType = "Address<u8>")\n'
                "handle h_wl;\n"
                '@map(pattern = "^AnonRec\\\\s*\\\\*$", name = "AnonRec", ownership = "borrowed", '
                'rawType = "Address<u8>")\n'
                "handle h_anon;\n"
            )
            toml = (
                '[[native.bindings]]\n'
                'module = "SafeH.Api"\n'
                'conventions = "fake_handles"\n'
                'conventions-file = "fake.btrd"\n'
                'header = ["fake.h"]\n'
                'symbols = ["box_make", "box_fail_out", "get_releases", "tag_make", "tag_make2", "tag_consume", '
                '"tag_swap", "box_tag_combine", "get_retains", "res_open", "res_open_fail", "res_consume_with_name", '
                '"res_consume_opt", "get_closes", "com_get", "com_read", "wl_connect", "wl_flush", "anon_get", "anon_read"]\n'
                '[native.bindings.overrides.box_fail_out]\n'
                'status = "negative"\n'
                '[native.bindings.overrides.res_open_fail]\n'
                'status = "negative"\n'
                '[native.bindings.overrides.tag_consume]\n'
                'parameters = { t = "consumed" }\n'
                '[native.bindings.overrides.tag_swap]\n'
                'parameters = { a = "consumed", b = "consumed" }\n'
                '[native.bindings.overrides.box_tag_combine]\n'
                'parameters = { a = "consumed", t = "borrowed" }\n'
                '[native.bindings.overrides.res_consume_with_name]\n'
                'parameters = { r = "consumed" }\n'
                '[native.bindings.overrides.res_consume_opt]\n'
                'parameters = { r = "nullable_consumed" }\n'
            )

            # 1. Compile-time E0141 rejection if caller forgets to close `OwnRes`.
            pkg_leak = make_package(tmp, "LeakH", {
                "fake.h": hdr, "fake.btrd": conv_btrd, "btrc.toml": toml,
                "Main.btrc": "import SafeH.Api;\nvoid main() {\n\tOwnRes? r = res_open(1);\n}\n",
            })
            res_leak = build.build(pkg_leak, store, jobs=1, check_only=True)
            self.assertTrue(any("E0141" in d for d in res_leak.diagnostics), res_leak.diagnostics)

            # 2. Runtime traps: @closes+strPrep, nullable @closes, double-consume trap, AND multi-handle zero-leak!
            pkg_ok = make_package(tmp, "SafeH", {
                "fake.h": hdr, "fake.btrd": conv_btrd, "btrc.toml": toml,
                "Main.btrc": (
                    "import SafeH.Api;\n"
                    "void main() {\n"
                    "\tOwnRes? r1 = res_open(1);\n"
                    "\ti32 got1 = 0;\n"
                    "\tif (r1 != null) {\n"
                    "\t\tgot1 = res_consume_with_name(r1, \"ok\");\n"
                    "\t}\n"
                    "\tOwnRes? r2 = res_open(2);\n"
                    "\ti32 got2 = res_consume_opt(r2, \"opt\");\n"
                    "\tFakeBox? a = box_make();\n"
                    "\tUniqueTag? t = tag_make();\n"
                    "\tUniqueTag? t2 = tag_make2();\n"
                    "\tstring dtrap = \"no\";\n"
                    "\tstring mtrap = \"no\";\n"
                    "\tstring atrap = \"no\";\n"
                    "\ti32 r_before = get_retains();\n"
                    "\tif (a != null && t != null && t2 != null) {\n"
                    "\t\ttry {\n"
                    "\t\t\t// Aliased consumed unique handles MUST throw BEFORE consuming either!\n"
                    "\t\t\ttag_swap(t2, t2);\n"
                    "\t\t} catch (PlatformError e) {\n"
                    "\t\t\tatrap = e.operation;\n"
                    "\t\t}\n"
                    "\t\ttag_consume(t);\n"
                    "\t\ttry {\n"
                    "\t\t\t// Double-consume MUST throw PlatformError(\"UniqueTag\", -1).\n"
                    "\t\t\ttag_consume(t);\n"
                    "\t\t} catch (PlatformError e) {\n"
                    "\t\t\tdtrap = e.operation;\n"
                    "\t\t}\n"
                    "\t\ttry {\n"
                    "\t\t\t// Closed `t` MUST throw BEFORE retaining consumed `a` (zero retain leak!).\n"
                    "\t\t\tbox_tag_combine(a, t);\n"
                    "\t\t} catch (PlatformError e) {\n"
                    "\t\t\tmtrap = e.operation;\n"
                    "\t\t}\n"
                    "\t}\n"
                    "\ti32 r_after = get_retains();\n"
                    "\ti32 rel_before = get_releases();\n"
                    "\ttry { box_fail_out(); } catch (PlatformError e) {}\n"
                    "\ti32 rel_delta = get_releases() - rel_before;\n"
                    "\ti32 cl_before = get_closes();\n"
                    "\ttry { OwnRes? ro = res_open_fail(); if (ro != null) { ro.close(); } } catch (PlatformError e) {}\n"
                    "\ti32 cl_delta = get_closes() - cl_before;\n"
                    "\tComObj? co = com_get();\n"
                    "\ti32 cid = co != null ? com_read(co) : -1;\n"
                    "\tWlDisplay? wd = wl_connect();\n"
                    "\ti32 wfd = wd != null ? wl_flush(wd) : -1;\n"
                    "\tAnonRec? ar = anon_get();\n"
                    "\ti32 av = ar != null ? anon_read(ar) : -1;\n"
                    "\tstring.printLine(f\"g1={got1} g2={got2} atrap={atrap} dtrap={dtrap} mtrap={mtrap} leaked={r_after - r_before} rel={rel_delta} cl={cl_delta} cid={cid} wfd={wfd} av={av}\");\n"
                    "}\n"
                ),
            })
            res_ok = build.build(pkg_ok, store, jobs=1)
            self.assertEqual(res_ok.diagnostics, [], res_ok.diagnostics)
            out = subprocess.check_output([res_ok.executable], text=True).strip()
            self.assertEqual(out, "g1=10 g2=20 atrap=tag_swap dtrap=UniqueTag mtrap=UniqueTag leaked=0 rel=1 cl=1 cid=42 wfd=55 av=88")

    def test_truthful_E0144_rejections_corrupt_inputs_and_E0145_report(self):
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
                "bad_enum.h": "enum BadEnum { BadItem = (UNKNOWN_MACRO) + 1 };\n",
                "bad_conv.btrd": "@extends(missing_parent)\nconvention broken_c;\n",
                "corrupt.jar": "not a zip archive",
                "trunc.class": "not-cafe",
                "Main.btrc": "import ErrApp.Bad;\nvoid main() {}\n",
            })
            for sym, hdr, snippet in (
                ("mystery", "bad.h", "opaque_ptr"),
                ("reg_cb", "bad.h", "callback"),
                ("var_fn", "bad.h", "variadic"),
                ("kRawPtr", "bad.h", "kRawPtr"),
                ("BadEnum", "bad_enum.h", "unevaluable"),
            ):
                tables(pkg,
                    f'[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\n'
                    f'header = ["{hdr}"]\nsymbols = ["{sym}"]\n'
                )
                res = build.build(pkg, store, jobs=1)
                self.assertTrue(any("E0144" in d and snippet in d for d in res.diagnostics), (sym, res.diagnostics))

            # Corrupt jar, truncated classfile, bad toml types, path traversal, bad conventions -> E0144 (NEVER E0900!).
            for bad_toml in (
                '[[native.bindings]]\nmodule = "../../Evil"\nconventions = "c"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n',
                '[[native.bindings]]\nmodule = 123\nconventions = "c"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\nheader = ["bad.h"]\nsymbols = "ok_add"\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n[native.bindings.overrides]\nok_add = "consumed"\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n[native.bindings.overrides.ok_add]\nparameters = ["consumed"]\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "android"\njar = ["corrupt.jar"]\nsymbols = ["X.y"]\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "android"\njar = ["trunc.class"]\nsymbols = ["X.y"]\n',
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "broken_c"\nconventions-file = "bad_conv.btrd"\nheader = ["bad.h"]\nsymbols = ["ok_add"]\n',
            ):
                tables(pkg, bad_toml)
                res_b = build.build(pkg, store, jobs=1)
                self.assertTrue(any("E0144" in d for d in res_b.diagnostics), (bad_toml, res_b.diagnostics))
                self.assertFalse(any("E0900" in d for d in res_b.diagnostics), (bad_toml, res_b.diagnostics))

            # Valid build -> canonical path-free report -> pin lock -> edit header -> E0145 AND report written!
            tables(pkg,
                '[[native.bindings]]\nmodule = "ErrApp.Bad"\nconventions = "c"\n'
                'header = ["bad.h"]\nsymbols = ["ok_add"]\n'
            )
            (pkg / "Main.btrc").write_text(
                "import ErrApp.Bad;\nvoid main() {\n\ti32 x = ok_add(2, 3);\n\tstring.printLine(f\"{x}\");\n}\n"
            )
            res2 = build.build(pkg, store, jobs=1)
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            rep_path = pkg / "build" / "bindings" / here() / "ErrApp.Bad.report.json"
            rep_text = rep_path.read_text()
            self.assertNotIn(str(tmp), rep_text)
            dig = hashlib.sha256(rep_text.encode("utf-8")).hexdigest()
            (pkg / "btrc.lock").write_text('[bindings]\n"ErrApp.Bad" = ""\n')
            res_emp = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0145" in d for d in res_emp.diagnostics), res_emp.diagnostics)
            (pkg / "btrc.lock").write_text(f'[bindings]\n"ErrApp.Bad" = "{dig}"\n')
            self.assertEqual(build.build(pkg, store, jobs=1).diagnostics, [])

            (pkg / "bad.h").write_text("static inline long ok_add(long a, long b) { return a + b; }\n")
            res4 = build.build(pkg, store, jobs=1)
            self.assertTrue(any("E0145" in d and "ErrApp.Bad" in d for d in res4.diagnostics), res4.diagnostics)
            self.assertTrue(rep_path.is_file())
            self.assertEqual(json.loads(rep_path.read_text())["functions"][0]["result"], "i64")

    def test_glibc_enum_identity_macro_preserved(self):
        """Glibc `enum { FOO = 0x4000, #define FOO FOO };` must keep enumerator constants while `#define X 1; #define X X` clears prior macros."""
        r = bind_c.CReader(self.convs["posix"], type_ranges=self.type_ranges)
        r.read_text(
            "enum {\n"
            "    MSG_NOSIGNAL = 0x4000,\n"
            "#define MSG_NOSIGNAL MSG_NOSIGNAL\n"
            "    _SC_CLK_TCK = 2,\n"
            "#define _SC_CLK_TCK _SC_CLK_TCK\n"
            "};\n"
            "#define PREV_MAC 99\n"
            "#define PREV_MAC PREV_MAC\n",
        )
        self.assertIn("MSG_NOSIGNAL", r.unit.consts)
        self.assertEqual(r.unit.consts["MSG_NOSIGNAL"].value, str(0x4000))
        self.assertEqual(r.unit.consts["_SC_CLK_TCK"].value, "2")
        self.assertEqual(r.source.macros["MSG_NOSIGNAL"][1], "MSG_NOSIGNAL")
        self.assertNotIn("PREV_MAC", r.unit.consts)
        _, src = self._classify_emit("posix", r.unit, ["MSG_NOSIGNAL", "_SC_CLK_TCK"], [("sys/socket.h", True)])
        self.assertIn("public i64 MSG_NOSIGNAL()", src)
        self.assertIn("public i64 SC_CLK_TCK()", src)

    def test_by_value_record_classification_and_emit(self):
        from btrc import bind_cb
        r = bind_c.CReader(self.convs["c"], type_ranges=self.type_ranges)
        r.read_text("typedef struct { double x; double y; } Pt;\nstruct Sz { int w; int h; };\n"
                    "Pt move_pt(Pt a, struct Sz s);\n")
        cfg = {"records": [
            {"name": "Pt", "c-type": "Pt", "by-value": True, "fields": [{"name": "x", "type": "f64"}, {"name": "y", "type": "f64"}]},
            {"name": "Sz", "c-type": "struct Sz", "by-value": True, "fields": [{"name": "w", "type": "i32"}, {"name": "h", "type": "i32"}]},
        ]}
        aug, skip = bind_cb.prepare_convention(self.convs["c"], cfg, self.surf)
        int_t = frozenset(self.type_ranges)
        clf = bind_classify.Classifier("M.V", aug, self.surf, r.unit, self.reserved, {}, self.byte_types, int_t, self.signed_types, self.type_ranges)
        mod = clf.classify_all(["move_pt"], [("v.h", False)])
        ex, _ = bind_cb.emit_extras(self.surf, aug, cfg, mod, r.unit, self.reserved, int_t | self.float_types | {"bool", "void"}, self.type_ranges, self.signed_types, int_t)
        src = bind_gen.emit_module(self.surf, aug, mod, r.unit, self.float_types, self.type_ranges, frozenset(skip), ex)
        self.assertIn('public struct Pt', src)
        self.assertIn('@externRecordMap("struct Sz", Sz)', src)
        self.assertIn('@externFn("move_pt", "Pt") Pt raw_move_pt(@abi("Pt") Pt a, @abi("struct Sz") Sz s);', src)


if __name__ == "__main__":
    unittest.main()
